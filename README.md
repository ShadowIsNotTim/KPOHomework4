# ВышМаркет

Учебный маркетплейс для ДЗ №4 по КПО: два микросервиса на Flask, асинхронная оплата через RabbitMQ, PostgreSQL и мини-витрина в браузере.

Заказ создаётся мгновенно в статусе `NEW`, оплата уходит в очередь и обрабатывается в фоне, а на странице магазина баланс и статус заказа обновляются сами. Деньги списываются не более одного раза за заказ — даже если RabbitMQ доставит сообщение повторно или контейнер упадёт в середине обработки.

## Быстрый старт

```bash
docker compose up --build -d
```

- Магазин: **http://localhost:8082/**
- Health gateway: **http://localhost:8082/health**
- RabbitMQ Management UI: **http://localhost:15672/** (`vymmarket` / `vymmarket`)
- Сквозная проверка: `python3 scripts/e2e.py`

Остановить: `docker compose down`. Полностью сбросить БД и очереди: `docker compose down -v`.

## Что умеет

**В браузере:**
- выбрать любого `user_id` без регистрации и пароля;
- создать счёт и пополнить баланс;
- купить товар с витрины или оформить произвольный заказ;
- следить за статусами заказов — они обновляются автоматически;
- увидеть, как после успешной оплаты баланс уменьшается без ручного обновления.

**Через API (Postman / curl):**
- `POST /api/payments/accounts` — открыть счёт;
- `POST /api/payments/accounts/top-up` — пополнить счёт;
- `GET /api/payments/accounts/balance` — посмотреть баланс;
- `POST /api/orders` — создать заказ и асинхронно запустить оплату;
- `GET /api/orders` — список заказов пользователя;
- `GET /api/orders/{id}` — статус заказа.

Во всех пользовательских запросах передаётся `X-User-Id`. Авторизации нет — так и задумано в ТЗ. Суммы в API — целые числа в копейках (`59000` = `590,00 ₽`), в интерфейсе можно вводить рубли.

## Как это выглядит внутри

```mermaid
flowchart LR
    U[Браузер / Postman] --> GW[Gateway<br/>Flask: сайт + proxy]

    GW -->|/api/orders| OA[orders-api]
    GW -->|/api/payments| PA[payments-api]

    OA --> ODB[(orders_db)]
    PA --> PDB[(payments_db)]

    OOR[orders-outbox-relay] --> ODB
    OOR -->|payment.requested| MQ[(RabbitMQ)]
    MQ --> PCC[payments-command-consumer]
    PCC --> PDB
    PIP[payments-inbox-processor] --> PDB
    POR[payments-outbox-relay] --> PDB
    POR -->|payment.succeeded / failed| MQ
    MQ --> ORC[orders-results-consumer]
    ORC --> ODB
```

### Путь оплаты

1. `POST /api/orders` в одной транзакции сохраняет заказ `NEW` и событие `payment.requested` в **Outbox** Orders Service.
2. Отдельный воркер публикует событие в RabbitMQ.
3. Payments Service сохраняет команду в **Inbox** и подтверждает доставку.
4. Inbox-процессор в одной транзакции захватывает заказ, атомарно списывает деньги и пишет результат в свой **Outbox**.
5. Outbox-relay Payments Service отправляет `payment.succeeded` или `payment.failed`.
6. Orders Service идемпотентно меняет статус заказа на `FINISHED` или `CANCELLED`.

### Почему не бывает двойного списания и потерянных заказов

- **Transactional Outbox** — заказ/платёж и событие сохраняются в одной ACID-транзакции;
- **Transactional Inbox** — повторные сообщения отсекаются по `message_id`;
- **`payments.order_id` — первичный ключ** — один заказ оплачивается максимум один раз;
- **атомарный `UPDATE ... WHERE balance >= amount`** и `CHECK (balance >= 0)` — параллельные операции не ломают баланс;
- **идемпотентный переход статуса** — `FINISHED`/`CANCELLED` уже не изменить;
- **`Idempotency-Key`** защищает создание заказа и пополнение от повторного клика/retry;
- **retry + DLQ** — ошибки обработчика ретраятся с backoff по заголовку `x-retry-count`, после лимита уходят в DLQ; невалидные сообщения — сразу в DLQ;
- **устойчивый outbox-relay** — пачка выбирается в короткой транзакции, публикация идёт вне неё; ошибка одного события не блокирует остальные, после лимита событие карантинится.

Подробный разбор сценариев отказа и таблицей «что упало → что произошло» — в [`docs/architecture.md`](docs/architecture.md).

## Стек

- **Backend:** Python 3.12, Flask 3, Gunicorn
- **БД:** PostgreSQL 16, `psycopg 3` + явный SQL (без ORM и миграций — схема в `postgres/init/*.sql`)
- **Брокер:** RabbitMQ 3.13 + `pika`
- **Frontend:** ванильные HTML/CSS/JS, стиль в духе учебных проектов НИУ ВШЭ
- **Инфраструктура:** Docker Compose, healthchecks, отдельные контейнеры под API и каждого воркера
- **Проверка:** pytest, Postman-коллекция, e2e и chaos-скрипты

## Структура

```text
gateway/            сайт-витрина + тонкий proxy без бизнес-логики
orders_service/     заказы, Outbox, relay, consumer результатов
payments_service/   счета, баланс, Inbox/Outbox, обработка оплаты
common/             общие утилиты: psycopg-pool, RabbitMQ, логи, ошибки
postgres/init/      SQL-схемы orders_db и payments_db
postman/            коллекция и environment для Postman
docs/               API и подробная архитектура
tests/              тесты
scripts/            e2e и проверка падений контейнеров
```

Внутри сервисов — слои `api` → `application` → `domain`, инфраструктура (SQL, RabbitMQ) вынесена в `repository.py` / `common`. API и воркеры запускаются из одного образа, но в разных контейнерах: падение одного воркера не останавливает остальные.

## API, Postman и тесты

- Подробное описание API и примеры curl — [`docs/api.md`](docs/api.md).
- Postman: импортируй `postman/VyshMarket.postman_collection.json` и `postman/VyshMarket.postman_environment.json`, выбери environment **VyshMarket Local**.
- Тесты:

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest -q
```

- Проверка живучести при падении контейнеров (нужен запущенный Docker Compose):

```bash
python3 scripts/chaos_test.py
```

- Сквозной сценарий: `python3 scripts/e2e.py`.

## Использование ИИ

ИИ использовался как вспомогательный инструмент: помогал обсуждать варианты архитектуры, набрасывать черновики кода и тестов, собирать Postman-коллекцию и вычитывать документацию. Стек, границы сервисов, схема данных и итоговые решения выбирались и проверялись мной: я запускал `docker compose`, e2e- и chaos-сценарии, разбирал логи падений и понимаю, как устроен каждый компонент — от Outbox/Inbox до ретраев и DLQ. Все результаты работы ИИ просмотрены, протестированы и при необходимости исправлены вручную.

## Ограничения

- Нет регистрации и авторизации: `X-User-Id` приходит снаружи.
- Нет склада и корзины — по условию ДЗ.
- Схема БД создаётся через `init.sql`; при её изменении нужно пересоздать volume (`docker compose down -v`).
