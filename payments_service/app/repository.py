from __future__ import annotations

from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .domain.payment import FailureReason, PaymentStatus


class AccountRepository:
    def __init__(self, conn):
        self.conn = conn

    def create_if_absent(self, user_id: str) -> tuple[dict, bool]:
        row = self.conn.execute(
            """
            INSERT INTO accounts (user_id, balance)
            VALUES (%s, 0)
            ON CONFLICT (user_id) DO NOTHING
            RETURNING user_id, balance
            """,
            (user_id,),
        ).fetchone()
        if row is not None:
            return row, True
        existing = self.conn.execute(
            "SELECT user_id, balance FROM accounts WHERE user_id = %s",
            (user_id,),
        ).fetchone()
        return existing, False

    def get(self, user_id: str) -> dict | None:
        return self.conn.execute(
            "SELECT user_id, balance FROM accounts WHERE user_id = %s",
            (user_id,),
        ).fetchone()

    def exists(self, user_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 AS present FROM accounts WHERE user_id = %s",
            (user_id,),
        ).fetchone()
        return row is not None

    def top_up(self, user_id: str, amount: int) -> dict | None:
        row = self.conn.execute(
            """
            UPDATE accounts
            SET balance = balance + %s,
                version = version + 1,
                updated_at = now()
            WHERE user_id = %s
            RETURNING user_id, balance
            """,
            (amount, user_id),
        ).fetchone()
        if row is None:
            return None
        self.conn.execute(
            """
            INSERT INTO account_operations (
                user_id, operation_type, amount, balance_after
            )
            VALUES (%s, 'TOP_UP', %s, %s)
            """,
            (user_id, amount, row["balance"]),
        )
        return row

    def withdraw(self, user_id: str, amount: int) -> dict | None:
        return self.conn.execute(
            """
            UPDATE accounts
            SET balance = balance - %s,
                version = version + 1,
                updated_at = now()
            WHERE user_id = %s AND balance >= %s
            RETURNING user_id, balance
            """,
            (amount, user_id, amount),
        ).fetchone()

    def add_payment_operation(
        self,
        *,
        user_id: str,
        amount: int,
        balance_after: int,
        order_id: UUID,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO account_operations (
                user_id, operation_type, amount, balance_after, order_id
            )
            VALUES (%s, 'PAYMENT', %s, %s, %s)
            """,
            (user_id, amount, balance_after, order_id),
        )


class PaymentRepository:
    def __init__(self, conn):
        self.conn = conn

    def claim(self, order_id: UUID, user_id: str, amount: int) -> bool:
        row = self.conn.execute(
            """
            INSERT INTO payments (order_id, user_id, amount, status)
            VALUES (%s, %s, %s, 'PROCESSING')
            ON CONFLICT (order_id) DO NOTHING
            RETURNING order_id
            """,
            (order_id, user_id, amount),
        ).fetchone()
        return row is not None

    def mark_result(
        self,
        order_id: UUID,
        status: PaymentStatus,
        failure_reason: FailureReason | str | None = None,
    ) -> None:
        reason_value = failure_reason.value if isinstance(failure_reason, FailureReason) else failure_reason
        self.conn.execute(
            """
            UPDATE payments
            SET status = %s,
                failure_reason = %s,
                updated_at = now()
            WHERE order_id = %s
            """,
            (status.value, reason_value, order_id),
        )


class InboxRepository:
    def __init__(self, conn):
        self.conn = conn

    def insert_received(
        self,
        *,
        message_id: UUID,
        event_type: str,
        payload: dict,
        correlation_id: str | None,
    ) -> bool:
        row = self.conn.execute(
            """
            INSERT INTO inbox (
                message_id, event_type, payload, correlation_id, status
            )
            VALUES (%s, %s, %s, %s, 'RECEIVED')
            ON CONFLICT (message_id) DO NOTHING
            RETURNING message_id
            """,
            (message_id, event_type, Jsonb(payload), correlation_id),
        ).fetchone()
        return row is not None

    def claim_next_received(self) -> dict | None:
        return self.conn.execute(
            """
            SELECT message_id, event_type, payload, correlation_id,
                   attempts, received_at
            FROM inbox
            WHERE status = 'RECEIVED'
            ORDER BY received_at, message_id
            LIMIT 1
            FOR UPDATE SKIP LOCKED
            """
        ).fetchone()

    def get_for_update(self, message_id: UUID) -> dict | None:
        return self.conn.execute(
            """
            SELECT message_id, event_type, payload, correlation_id, attempts, status
            FROM inbox
            WHERE message_id = %s
            FOR UPDATE
            """,
            (message_id,),
        ).fetchone()

    def mark_processed(self, message_id: UUID) -> None:
        self.conn.execute(
            """
            UPDATE inbox
            SET status = 'PROCESSED',
                processed_at = now(),
                last_error = NULL
            WHERE message_id = %s
            """,
            (message_id,),
        )

    def record_attempt(self, message_id: UUID, error: str, attempts: int) -> None:
        self.conn.execute(
            """
            UPDATE inbox
            SET attempts = %s,
                last_error = %s
            WHERE message_id = %s
            """,
            (attempts, error, message_id),
        )

    def mark_failed(self, message_id: UUID, error: str, attempts: int) -> None:
        self.conn.execute(
            """
            UPDATE inbox
            SET status = 'FAILED',
                attempts = %s,
                last_error = %s,
                processed_at = now()
            WHERE message_id = %s
            """,
            (attempts, error, message_id),
        )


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
