from __future__ import annotations

import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_DIR = ROOT / "gateway"
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

from app import create_app  # noqa: E402
from app.config import GatewayConfig  # noqa: E402
import app.clients as gateway_clients  # noqa: E402


class FakeUpstreamResponse:
    def __init__(self, *, status_code=200, json_body=b'{"ok": true}', headers=None):
        self.status_code = status_code
        self.content = json_body
        self.headers = headers or {"Content-Type": "application/json"}


@pytest.fixture()
def gateway_app():
    config = GatewayConfig(
        orders_service_url="http://orders.test:5001",
        payments_service_url="http://payments.test:5002",
        request_timeout=3.0,
        log_level="CRITICAL",
    )
    app = create_app(config)
    app.testing = True
    return app


def test_index_page_renders_storefront(gateway_app):
    client = gateway_app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "ВышМаркет" in html
    assert "Витрина" in html
    assert "Как проходит оплата" not in html


def test_health_endpoint(gateway_app):
    client = gateway_app.test_client()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "service": "gateway"}


def test_proxy_forwards_method_path_headers_and_body(gateway_app, monkeypatch):
    captured = {}

    def fake_request(**kwargs):
        captured.update(kwargs)
        return FakeUpstreamResponse(
            status_code=201,
            json_body=b'{"id": "order-1"}',
            headers={"Content-Type": "application/json", "X-Correlation-Id": "corr-1"},
        )

    monkeypatch.setattr(gateway_clients.requests, "request", fake_request)

    client = gateway_app.test_client()
    response = client.post(
        "/api/orders",
        json={"amount": 1000, "description": "Кружка"},
        headers={"X-User-Id": "user-42", "Idempotency-Key": "key-1"},
    )

    assert response.status_code == 201
    assert response.get_json() == {"id": "order-1"}
    assert response.headers["X-Correlation-Id"] == "corr-1"
    assert captured["method"] == "POST"
    assert captured["url"] == "http://orders.test:5001/api/orders"
    assert captured["headers"]["X-User-Id"] == "user-42"
    assert captured["headers"]["Idempotency-Key"] == "key-1"
    assert captured["headers"]["Content-Type"] == "application/json"
    assert b"description" in captured["data"]


def test_proxy_forwards_payments_and_query_string(gateway_app, monkeypatch):
    captured = {}

    def fake_request(**kwargs):
        captured.update(kwargs)
        return FakeUpstreamResponse(status_code=200, json_body=b'{"balance": 100}')

    monkeypatch.setattr(gateway_clients.requests, "request", fake_request)

    client = gateway_app.test_client()
    response = client.get(
        "/api/payments/accounts/balance?debug=1",
        headers={"X-User-Id": "user-7"},
    )

    assert response.status_code == 200
    assert captured["method"] == "GET"
    assert captured["url"] == "http://payments.test:5002/api/payments/accounts/balance?debug=1"
    assert captured["headers"]["X-User-Id"] == "user-7"
    assert captured["data"] is None


def test_proxy_returns_502_when_upstream_unavailable(gateway_app, monkeypatch):
    def failing_request(**kwargs):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(gateway_clients.requests, "request", failing_request)

    client = gateway_app.test_client()
    response = client.get("/api/orders", headers={"X-User-Id": "user-1"})
    assert response.status_code == 502
    payload = response.get_json()
    assert payload["error"]["code"] == "upstream_unavailable"
