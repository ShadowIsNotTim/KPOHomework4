# API «ВышМаркет»

Базовый URL при запуске через Docker Compose: `http://localhost:8082`.

Все запросы к API проходят через API Gateway:
- `/api/orders/**` → Orders Service (`orders-api:5001`)
- `/api/payments/**` → Payments Service (`payments-api:5002`)

## Общие правила

### Заголовки

| Заголовок | Обязательность | Назначение |
|---|---|---|
| `X-User-Id` | обязателен для всех пользовательских запросов | ID пользователя. Авторизации нет: можно указать любой непустой ID (например, `user-1`). |
| `Idempotency-Key` | опционален для `POST /api/orders` и `POST /api/payments/accounts/top-up` | Защита от повторного создания заказа/пополнения при retry клиента. Повтор с тем же ключом и тем же телом возвращает сохранённый результат; другое тело → `409 Conflict`. |
| `X-Correlation-Id` | опционален | Идентификатор бизнес-операции для логов и трассировки; если не передан, генерируется автоматически и возвращается в ответе. |

### Деньги

Все суммы (`amount`, `balance`) — **целые числа в копейках**. Например, `150000` = `1500.00 ₽`. Числа с плавающей точкой не используются.

### Формат ошибок

```json
{
  "error": {
    "code": "validation_error",
    "message": "'amount' must be a positive integer"
  }
}
```

Основные коды: `validation_error` (400), `account_not_found` / `order_not_found` (404), `conflict` (409), `upstream_unavailable` (502), `internal_error` (500).

---

## Orders Service

### Создать заказ

`POST /api/orders`

Создаёт заказ в статусе `NEW` и в той же транзакции кладёт команду `payment.requested` в Transactional Outbox. Оплата запускается асинхронно; ответ возвращается сразу.

Заголовки: `X-User-Id`, опционально `Idempotency-Key`.

Тело:
```json
{
  "amount": 59000,
  "description": "Шоппер «ВышМаркет»"
}
```

Ответ `201 Created`:
```json
{
  "id": "8e2c0f1e-6e0c-4e8c-9d1d-5b6f3a1f2c10",
  "user_id": "user-1",
  "amount": 59000,
  "description": "Шоппер «ВышМаркет»",
  "status": "NEW"
}
```

Ошибки: `400` — нет `X-User-Id`, неверный JSON, `amount <= 0`, пустой `description`; `409` — `Idempotency-Key` использован с другим телом.

### Список заказов пользователя

`GET /api/orders`

Заголовок: `X-User-Id`. Возвращает заказы только текущего пользователя, сначала новые.

Ответ `200 OK`:
```json
{
  "orders": [
    {
      "id": "8e2c0f1e-6e0c-4e8c-9d1d-5b6f3a1f2c10",
      "user_id": "user-1",
      "amount": 59000,
      "description": "Шоппер «ВышМаркет»",
      "status": "NEW"
    }
  ]
}
```

### Статус заказа

`GET /api/orders/{order_id}`

Заголовок: `X-User-Id`. Ответ `200 OK` — объект заказа. Если заказа нет или он принадлежит другому пользователю — `404 order_not_found`; если `order_id` не UUID — `400 validation_error`.

Статусы:
- `NEW` — заказ создан, оплата ещё обрабатывается;
- `FINISHED` — оплата прошла успешно;
- `CANCELLED` — оплата не удалась (нет счёта, недостаточно средств или внутренняя ошибка после исчерпания retry).

---

## Payments Service

### Создать счёт

`POST /api/payments/accounts`

Заголовок: `X-User-Id`. У пользователя может быть только один счёт. Повторный вызов не создаёт второй счёт.

Ответ `201 Created` (новый счёт) или `200 OK` (счёт уже был):
```json
{
  "user_id": "user-1",
  "balance": 0
}
```

### Пополнить счёт

`POST /api/payments/accounts/top-up`

Заголовки: `X-User-Id`, опционально `Idempotency-Key`.

Тело:
```json
{
  "amount": 100000
}
```

Ответ `200 OK`:
```json
{
  "user_id": "user-1",
  "balance": 100000
}
```

Ошибки: `400` — неверная сумма/нет заголовка; `404 account_not_found` — счёт не создан; `409` — `Idempotency-Key` с другим телом.

### Посмотреть баланс

`GET /api/payments/accounts/balance`

Заголовок: `X-User-Id`.

Ответ `200 OK`:
```json
{
  "user_id": "user-1",
  "balance": 41000
}
```

Ошибка `404 account_not_found`, если счёт ещё не создан.

---

## Служебные endpoint'ы

- `GET /health` (gateway) → `{"status":"ok","service":"gateway"}`
- `GET /health` (orders-api, payments-api) → проверяет подключение к своей БД и возвращает `200`/`503`.

## Пример через curl

```bash
curl -X POST http://localhost:8082/api/payments/accounts \
  -H 'X-User-Id: user-1'

curl -X POST http://localhost:8082/api/payments/accounts/top-up \
  -H 'X-User-Id: user-1' -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: topup-1' \
  -d '{"amount": 100000}'

curl -X POST http://localhost:8082/api/orders \
  -H 'X-User-Id: user-1' -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: order-1' \
  -d '{"amount": 59000, "description": "Шоппер «ВышМаркет»"}'

curl http://localhost:8082/api/orders \
  -H 'X-User-Id: user-1'
```
