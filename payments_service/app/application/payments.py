from __future__ import annotations

import hashlib
import json
import logging
from uuid import UUID

from common.db import transaction
from common.errors import ConflictError, NotFoundError
from common.rabbit import PAYMENT_FAILED_ROUTING_KEY

from ..domain.payment import (
    FailureReason,
    PaymentStatus,
    result_event_type,
    result_routing_key,
    validate_amount,
)
from ..models import account_to_dict
from ..repository import (
    AccountRepository,
    IdempotencyRepository,
    InboxRepository,
    OutboxRepository,
    PaymentRepository,
)

logger = logging.getLogger(__name__)


def _top_up_request_hash(user_id: str, amount: int) -> str:
    raw = json.dumps(
        {"user_id": user_id, "amount": amount, "operation": "TOP_UP"},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AccountService:
    def __init__(self, pool):
        self.pool = pool

    def create_account(self, user_id: str) -> tuple[dict, int]:
        with transaction(self.pool) as conn:
            row, created = AccountRepository(conn).create_if_absent(user_id)
        return account_to_dict(row), 201 if created else 200

    def get_balance(self, user_id: str) -> dict:
        with transaction(self.pool) as conn:
            row = AccountRepository(conn).get(user_id)
        if row is None:
            raise NotFoundError("Account not found", code="account_not_found")
        return account_to_dict(row)

    def top_up(
        self,
        *,
        user_id: str,
        amount: int,
        idempotency_key: str | None = None,
    ) -> tuple[dict, int]:
        amount = validate_amount(amount)
        request_hash = _top_up_request_hash(user_id, amount)

        with transaction(self.pool) as conn:
            accounts = AccountRepository(conn)
            idempotency = IdempotencyRepository(conn)

            if idempotency_key:
                if not idempotency.claim(user_id, idempotency_key, request_hash):
                    existing = idempotency.get(user_id, idempotency_key)
                    if existing is None:
                        raise ConflictError("Idempotency-Key is already in use")
                    if existing["request_hash"] != request_hash:
                        raise ConflictError(
                            "Idempotency-Key was reused with a different request payload"
                        )
                    return existing["response_body"], existing["response_status"] or 200

            row = accounts.top_up(user_id, amount)
            if row is None:
                raise NotFoundError("Account not found", code="account_not_found")

            body = account_to_dict(row)
            if idempotency_key:
                idempotency.store_response(user_id, idempotency_key, 200, body)
            return body, 200


class PaymentProcessingService:
    def __init__(self, pool, *, max_attempts: int = 5):
        self.pool = pool
        self.max_attempts = max_attempts

    def process_next(self) -> str:
        message_id = None
        try:
            with transaction(self.pool) as conn:
                inbox = InboxRepository(conn)
                row = inbox.claim_next_received()
                if row is None:
                    return "empty"
                message_id = row["message_id"]
                self._process_row(conn, row)
                return "processed"
        except Exception as exc:
            logger.exception(
                "Payment processing failed",
                extra={
                    "message_id": str(message_id) if message_id is not None else None,
                },
            )
            if message_id is not None:
                self._record_failure(message_id, exc)
            return "error"

    def _process_row(self, conn, row: dict) -> None:
        payload = row["payload"]
        if not isinstance(payload, dict):
            raise ValueError("Inbox payload must be a JSON object")

        try:
            order_id = UUID(str(payload["order_id"]))
            user_id = str(payload["user_id"])
            amount = int(payload["amount"])
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError("Inbox payload has invalid payment fields") from exc

        if not user_id.strip() or isinstance(payload["amount"], bool) or amount <= 0:
            raise ValueError("Inbox payload has invalid payment fields")

        payments = PaymentRepository(conn)
        accounts = AccountRepository(conn)
        outbox = OutboxRepository(conn)
        inbox = InboxRepository(conn)

        if not payments.claim(order_id, user_id, amount):
            inbox.mark_processed(row["message_id"])
            logger.info(
                "Duplicate payment command skipped",
                extra={
                    "message_id": str(row["message_id"]),
                    "order_id": str(order_id),
                },
            )
            return

        balance_row = accounts.withdraw(user_id, amount)
        if balance_row is not None:
            accounts.add_payment_operation(
                user_id=user_id,
                amount=amount,
                balance_after=balance_row["balance"],
                order_id=order_id,
            )
            status = PaymentStatus.SUCCESS
            payments.mark_result(order_id, status)
            result_payload = {
                "order_id": str(order_id),
                "user_id": user_id,
                "amount": amount,
                "status": status.value,
            }
        else:
            reason = (
                FailureReason.INSUFFICIENT_FUNDS
                if accounts.exists(user_id)
                else FailureReason.ACCOUNT_NOT_FOUND
            )
            status = PaymentStatus.FAILED
            payments.mark_result(order_id, status, reason)
            result_payload = {
                "order_id": str(order_id),
                "user_id": user_id,
                "amount": amount,
                "status": status.value,
                "reason": reason.value,
            }

        outbox.add(
            aggregate_id=order_id,
            event_type=result_event_type(status),
            routing_key=result_routing_key(status),
            payload=result_payload,
            correlation_id=row["correlation_id"],
        )
        inbox.mark_processed(row["message_id"])
        logger.info(
            "Payment processed",
            extra={
                "message_id": str(row["message_id"]),
                "order_id": str(order_id),
                "event_type": result_event_type(status),
                "correlation_id": row["correlation_id"],
            },
        )

    def _record_failure(self, message_id: UUID, error: Exception) -> None:
        try:
            with transaction(self.pool) as conn:
                inbox = InboxRepository(conn)
                row = inbox.get_for_update(message_id)
                if row is None:
                    return

                attempts = int(row["attempts"]) + 1
                error_text = str(error)[:1000]
                if attempts < self.max_attempts:
                    inbox.record_attempt(message_id, error_text, attempts)
                    return

                inbox.mark_failed(message_id, error_text, attempts)
                payload = row["payload"] if isinstance(row["payload"], dict) else {}
                try:
                    order_id = UUID(str(payload["order_id"]))
                    user_id = str(payload["user_id"])
                    amount = int(payload["amount"])
                    if not user_id.strip() or amount <= 0:
                        raise ValueError
                except (KeyError, ValueError, TypeError):
                    return

                payments = PaymentRepository(conn)
                if payments.claim(order_id, user_id, amount):
                    payments.mark_result(
                        order_id,
                        PaymentStatus.FAILED,
                        FailureReason.INTERNAL_ERROR,
                    )
                    OutboxRepository(conn).add(
                        aggregate_id=order_id,
                        event_type="payment.failed",
                        routing_key=PAYMENT_FAILED_ROUTING_KEY,
                        payload={
                            "order_id": str(order_id),
                            "user_id": user_id,
                            "amount": amount,
                            "status": PaymentStatus.FAILED.value,
                            "reason": FailureReason.INTERNAL_ERROR.value,
                        },
                        correlation_id=row["correlation_id"],
                    )
        except Exception:
            logger.exception(
                "Failed to record inbox processing error",
                extra={"message_id": str(message_id)},
            )
