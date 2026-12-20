from __future__ import annotations

import hashlib
import json
from uuid import UUID

from common.db import transaction
from common.errors import ConflictError, NotFoundError
from common.rabbit import PAYMENT_REQUESTED_ROUTING_KEY

from ..domain.order import Order, status_for_payment_event
from ..models import order_to_dict
from ..repository import IdempotencyRepository, OrderRepository, OutboxRepository


def _create_order_request_hash(user_id: str, amount: int, description: str) -> str:
    raw = json.dumps(
        {"user_id": user_id, "amount": amount, "description": description},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class OrderService:
    def __init__(self, pool):
        self.pool = pool

    def create_order(
        self,
        *,
        user_id: str,
        amount: int,
        description: str,
        correlation_id: str,
        idempotency_key: str | None = None,
    ) -> tuple[dict, int]:
        order = Order.create(user_id=user_id, amount=amount, description=description)
        request_hash = _create_order_request_hash(
            order.user_id, order.amount, order.description
        )

        with transaction(self.pool) as conn:
            orders = OrderRepository(conn)
            outbox = OutboxRepository(conn)
            idempotency = IdempotencyRepository(conn)

            if idempotency_key:
                if not idempotency.claim(order.user_id, idempotency_key, request_hash):
                    existing = idempotency.get(order.user_id, idempotency_key)
                    if existing is None:
                        raise ConflictError("Idempotency-Key is already in use")
                    if existing["request_hash"] != request_hash:
                        raise ConflictError(
                            "Idempotency-Key was reused with a different request payload"
                        )
                    return existing["response_body"], existing["response_status"] or 200

            orders.create(order)
            outbox.add(
                aggregate_id=order.id,
                event_type="payment.requested",
                routing_key=PAYMENT_REQUESTED_ROUTING_KEY,
                payload={
                    "order_id": str(order.id),
                    "user_id": order.user_id,
                    "amount": order.amount,
                    "description": order.description,
                },
                correlation_id=correlation_id,
            )

            body = order_to_dict(order)
            if idempotency_key:
                idempotency.store_response(order.user_id, idempotency_key, 201, body)
            return body, 201

    def list_orders(self, user_id: str) -> dict:
        with transaction(self.pool) as conn:
            orders = OrderRepository(conn).list_by_user(user_id)
        return {"orders": [order_to_dict(order) for order in orders]}

    def get_order(self, *, user_id: str, order_id: UUID) -> dict:
        with transaction(self.pool) as conn:
            order = OrderRepository(conn).get_for_user(order_id, user_id)
        if order is None:
            raise NotFoundError("Order not found", code="order_not_found")
        return order_to_dict(order)

    def apply_payment_result(self, *, order_id: UUID, event_type: str) -> str:
        new_status = status_for_payment_event(event_type)
        with transaction(self.pool) as conn:
            orders = OrderRepository(conn)
            updated = orders.apply_payment_result(order_id, new_status)
            if updated > 0:
                return "updated"
            existing = orders.get_by_id(order_id)
            if existing is None:
                return "missing"
            return "noop"
