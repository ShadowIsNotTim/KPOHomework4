# Архитектура «ВышМаркет» — кратко

## Компоненты

| Компонент | Что делает |
|---|---|
| `gateway` | Отдаёт витрину и проксирует `/api/orders/**`, `/api/payments/**`. Без БД и бизнес-логики. |
| `orders-api` | Создаёт заказ `NEW` + событие в outbox, отдаёт список и статус заказов. |
| `orders-outbox-relay` | Публикует `payment.requested` из `orders_db.outbox` в RabbitMQ. |
| `orders-results-consumer` | Обрабатывает `payment.succeeded/failed`, меняет статус заказа. |
| `payments-api` | Счёт пользователя, пополнение, баланс. |
| `payments-command-consumer` | Сохраняет входящую команду оплаты в `payments_db.inbox` и делает ack. |
| `payments-inbox-processor` | Выполняет оплату из inbox, пишет платёж и событие результата в outbox. |
| `payments-outbox-relay` | Публикует `payment.succeeded/failed` из `payments_db.outbox`. |
| `orders-db`, `payments-db` | Две независимые PostgreSQL-базы (database-per-service). |
| `rabbitmq` | Брокер: durable exchange/queues, publisher confirms, manual ack, DLQ. |

## Путь оплаты

1. `POST /api/orders` одной транзакцией создаёт заказ `NEW` и запись `payment.requested` в `orders_db.outbox`.
2. `orders-outbox-relay` выбирает пачку `PENDING` в короткой транзакции, публикует в RabbitMQ и отдельной транзакцией обновляет outbox.
3. `payments-command-consumer` сохраняет команду в `inbox` (`message_id` уникален), после коммита делает ack.
4. `payments-inbox-processor` одной транзакцией: захватывает заказ в `payments` (`order_id` уникален), атомарно списывает деньги, пишет `account_operations`, результат оплаты в `outbox` и помечает inbox `PROCESSED`.
5. `payments-outbox-relay` публикует `payment.succeeded` или `payment.failed`.
6. `orders-results-consumer` идемпотентно меняет статус: `NEW → FINISHED/CANCELLED`.

## Почему это надёжно

- **Outbox** — бизнес-данные и событие фиксируются в одной локальной ACID-транзакции.
- **Inbox** — повторная доставка отсекается по `message_id`.
- **Один платёж на заказ** — `payments.order_id` первичный ключ; дубль с другим `message_id` не спишет деньги второй раз.
- **Баланс** — `UPDATE accounts ... WHERE balance >= amount RETURNING balance` + `CHECK (balance >= 0)`; параллельные операции не дают lost update и минуса.
- **Статусы** — `UPDATE orders ... WHERE status = 'NEW'`; `FINISHED`/`CANCELLED` терминальны.
- **Клиентский retry** — `Idempotency-Key` на создании заказа и пополнении.
- **Двухуровневый retry:**
  - транспорт: ошибка handler'а → перепубликация с `x-retry-count` и backoff, после `MESSAGE_MAX_ATTEMPTS` → DLQ; невалидный JSON/контракт → DLQ сразу;
  - Payments: ошибка обработки inbox → до `MAX_INBOX_ATTEMPTS`, затем inbox `FAILED` + `payment.failed(INTERNAL_ERROR)` → заказ `CANCELLED`.
- **Outbox-relay** — публикация вне DB-транзакции; ошибка одного события не блокирует остальные; после `OUTBOX_MAX_ATTEMPTS` событие карантинится (`attempts >= max_attempts`, остаётся `PENDING` с `last_error` и не выбирается).
- **False negative** — заказ не становится `FINISHED` без подтверждённой оплаты.

## Основные сбои

| Ситуация | Результат |
|---|---|
| Дубль сообщения / повторный ack | Inbox и уникальные ключи не дают применить эффект дважды |
| Падение после коммита заказа до публикации | Событие остаётся в outbox `PENDING`, relay дошлёт |
| Падение Payments до коммита | Транзакция откатывается, inbox остаётся `RECEIVED`, обработка повторится |
| Параллельные списания/пополнения | Сериализуются на строке счёта, баланс корректен |
| Нет счёта / не хватает денег | `payment.failed`, заказ `CANCELLED`, баланс не меняется |
| RabbitMQ недоступен | API работает, outbox копит события; попытки не сгорают до подключения |
| Невалидное сообщение / исчерпан лимит retry | DLQ `vymmarket.dlq` |
| Падение любого контейнера | После рестарта воркеры переподключаются, очередь/outbox догоняют состояние |

## RabbitMQ и настройки

- topic exchange `vymmarket.events`, очереди `payments.payment-commands` и `orders.payment-results`, DLX `vymmarket.dlx` → `vymmarket.dlq`.
- Сообщения persistent, publisher confirms, manual ack, prefetch; контракт: `message_id`, `event_type`, `schema_version`, `occurred_at`, `correlation_id`, `payload`.
- Переменные: `MESSAGE_MAX_ATTEMPTS=5`, `MESSAGE_RETRY_BASE_DELAY=1.0`, `MAX_INBOX_ATTEMPTS=5`, `OUTBOX_MAX_ATTEMPTS=5`.

## Решения и ограничения

- **PostgreSQL** — OLTP, ACID, явный SQL через `psycopg 3`; два независимых хранилища без общих таблиц.
- **RabbitMQ** — нужна очередь команд/событий с routing, retry и DLQ; replay/стриминг не требуются.
- **Без распределённых транзакций, Saga, 2PC, Redis, CQRS** — для сценария достаточно Outbox/Inbox и идемпотентности.
- Нет авторизации (`X-User-Id` приходит снаружи), склада и корзины — по ТЗ.
- Схема БД создаётся через `postgres/init/*.sql` при первом старте; при изменении схемы — `docker compose down -v`.

Подробности API — в [`api.md`](api.md), запуск и обзор — в корневом `README.md`.
