from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


order_module = load_module("orders_domain_order", "orders_service/app/domain/order.py")
Order = order_module.Order
OrderStatus = order_module.OrderStatus
status_for_payment_event = order_module.status_for_payment_event

from common.errors import ValidationError


def test_create_order_starts_new():
    order = Order.create(user_id="user-1", amount=150000, description="Кружка")
    assert order.user_id == "user-1"
    assert order.amount == 150000
    assert order.description == "Кружка"
    assert order.status is OrderStatus.NEW


@pytest.mark.parametrize("amount", [0, -1, True, "100"])
def test_create_order_rejects_invalid_amount(amount):
    with pytest.raises(ValidationError):
        Order.create(user_id="user-1", amount=amount, description="Кружка")


def test_create_order_rejects_empty_description():
    with pytest.raises(ValidationError):
        Order.create(user_id="user-1", amount=100, description="   ")


def test_payment_result_transitions_once():
    order = Order.create(user_id="user-1", amount=100, description="Шоппер")
    finished = order.with_payment_result(True)
    assert finished.status is OrderStatus.FINISHED
    cancelled_after = finished.with_payment_result(False)
    assert cancelled_after.status is OrderStatus.FINISHED

    cancelled = order.with_payment_result(False)
    assert cancelled.status is OrderStatus.CANCELLED
    assert cancelled.with_payment_result(True).status is OrderStatus.CANCELLED


def test_status_for_payment_event():
    assert status_for_payment_event("payment.succeeded") is OrderStatus.FINISHED
    assert status_for_payment_event("payment.failed") is OrderStatus.CANCELLED
    with pytest.raises(ValidationError):
        status_for_payment_event("payment.unknown")
