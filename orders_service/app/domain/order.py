from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from uuid import UUID, uuid4

from common.errors import ValidationError


class OrderStatus(str, Enum):
    NEW = "NEW"
    FINISHED = "FINISHED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class Order:
    id: UUID
    user_id: str
    amount: int
    description: str
    status: OrderStatus

    @classmethod
    def create(cls, *, user_id: str, amount: int, description: str) -> "Order":
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValidationError("'user_id' must be a non-empty string")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValidationError("'amount' must be a positive integer")
        if not isinstance(description, str) or not description.strip():
            raise ValidationError("'description' must be a non-empty string")
        return cls(
            id=uuid4(),
            user_id=user_id.strip(),
            amount=amount,
            description=description.strip(),
            status=OrderStatus.NEW,
        )

    def with_payment_result(self, success: bool) -> "Order":
        if self.status is not OrderStatus.NEW:
            return self
        return replace(
            self,
            status=OrderStatus.FINISHED if success else OrderStatus.CANCELLED,
        )


def status_for_payment_event(event_type: str) -> OrderStatus:
    if event_type == "payment.succeeded":
        return OrderStatus.FINISHED
    if event_type == "payment.failed":
        return OrderStatus.CANCELLED
    raise ValidationError(f"Unsupported payment event type: {event_type}")
