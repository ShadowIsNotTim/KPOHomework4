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


payment_module = load_module(
    "payments_domain_payment", "payments_service/app/domain/payment.py"
)
PaymentStatus = payment_module.PaymentStatus
FailureReason = payment_module.FailureReason
validate_amount = payment_module.validate_amount
result_event_type = payment_module.result_event_type
result_routing_key = payment_module.result_routing_key

from common.errors import ValidationError


@pytest.mark.parametrize("amount", [1, 100, 59000])
def test_validate_amount_accepts_positive_integers(amount):
    assert validate_amount(amount) == amount


@pytest.mark.parametrize("amount", [0, -100, True, 1.5, "100"])
def test_validate_amount_rejects_invalid_values(amount):
    with pytest.raises(ValidationError):
        validate_amount(amount)


def test_result_event_and_routing_key():
    assert result_event_type(PaymentStatus.SUCCESS) == "payment.succeeded"
    assert result_routing_key(PaymentStatus.SUCCESS) == "payment.succeeded"
    assert result_event_type(PaymentStatus.FAILED) == "payment.failed"
    assert result_routing_key(PaymentStatus.FAILED) == "payment.failed"
    with pytest.raises(ValidationError):
        result_event_type(PaymentStatus.PROCESSING)


def test_failure_reasons_are_stable():
    assert FailureReason.ACCOUNT_NOT_FOUND.value == "ACCOUNT_NOT_FOUND"
    assert FailureReason.INSUFFICIENT_FUNDS.value == "INSUFFICIENT_FUNDS"
    assert FailureReason.INTERNAL_ERROR.value == "INTERNAL_ERROR"
