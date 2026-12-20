from __future__ import annotations

from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .domain.order import Order, OrderStatus


def _row_to_order(row: dict) -> Order:
    return Order(
        id=row["id"],
        user_id=row["user_id"],
        amount=row["amount"],
        description=row["description"],
        status=OrderStatus(row["status"]),
    )


class OrderRepository:
    def __init__(self, conn):
        self.conn = conn

    def create(self, order: Order) -> Order:
        self.conn.execute(
            """
            INSERT INTO orders (id, user_id, amount, description, status)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                order.id,
                order.user_id,
                order.amount,
                order.description,
                order.status.value,
            ),
        )
        return order

    def list_by_user(self, user_id: str) -> list[Order]:
        rows = self.conn.execute(
            """
            SELECT id, user_id, amount, description, status
            FROM orders
            WHERE user_id = %s
            ORDER BY created_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
        return [_row_to_order(row) for row in rows]

    def get_for_user(self, order_id: UUID, user_id: str) -> Order | None:
        row = self.conn.execute(
            """
            SELECT id, user_id, amount, description, status
            FROM orders
            WHERE id = %s AND user_id = %s
            """,
            (order_id, user_id),
        ).fetchone()
        return _row_to_order(row) if row else None

    def get_by_id(self, order_id: UUID) -> Order | None:
        row = self.conn.execute(
            """
            SELECT id, user_id, amount, description, status
            FROM orders
            WHERE id = %s
            """,
            (order_id,),
        ).fetchone()
        return _row_to_order(row) if row else None

    def apply_payment_result(self, order_id: UUID, new_status: OrderStatus) -> int:
        cursor = self.conn.execute(
            """
            UPDATE orders
            SET status = %s, updated_at = now()
            WHERE id = %s AND status = 'NEW'
            """,
            (new_status.value, order_id),
        )
        return cursor.rowcount


class OutboxRepository:
    def __init__(self, conn):
        self.conn = conn

    def add(
        self,
        *,
        aggregate_id: UUID,
        event_type: str,
        routing_key: str,
        payload: dict,
        correlation_id: str | None,
    ) -> UUID:
        event_id = uuid4()
        self.conn.execute(
            """
            INSERT INTO outbox (
                event_id, aggregate_id, event_type, routing_key,
                payload, correlation_id
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                event_id,
                aggregate_id,
                event_type,
                routing_key,
                Jsonb(payload),
                correlation_id,
            ),
        )
        return event_id


class IdempotencyRepository:
    def __init__(self, conn):
        self.conn = conn

    def claim(self, user_id: str, key: str, request_hash: str) -> bool:
        row = self.conn.execute(
            """
            INSERT INTO idempotency_keys (user_id, key, request_hash)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id, key) DO NOTHING
            RETURNING user_id
            """,
            (user_id, key, request_hash),
        ).fetchone()
        return row is not None

    def get(self, user_id: str, key: str) -> dict | None:
        return self.conn.execute(
            """
            SELECT request_hash, response_status, response_body
            FROM idempotency_keys
            WHERE user_id = %s AND key = %s
            """,
            (user_id, key),
        ).fetchone()

    def store_response(
        self,
        user_id: str,
        key: str,
        status_code: int,
        body: dict,
    ) -> None:
        self.conn.execute(
            """
            UPDATE idempotency_keys
            SET response_status = %s, response_body = %s
            WHERE user_id = %s AND key = %s
            """,
            (status_code, Jsonb(body), user_id, key),
        )
