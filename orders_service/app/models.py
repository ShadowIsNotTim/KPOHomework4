from __future__ import annotations

from .domain.order import Order


def order_to_dict(order: Order) -> dict:
    return {
        "id": str(order.id),
        "user_id": order.user_id,
        "amount": order.amount,
        "description": order.description,
        "status": order.status.value,
    }
