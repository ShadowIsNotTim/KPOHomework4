from __future__ import annotations

from flask import Blueprint, current_app, request

from ..clients import proxy_request

bp = Blueprint("gateway_api", __name__)

PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _proxy(*, service_name: str):
    config = current_app.extensions["config"]
    if service_name == "orders":
        base_url = config.orders_service_url
    else:
        base_url = config.payments_service_url
    return proxy_request(base_url, config.request_timeout, service_name=service_name)


@bp.route("/api/orders", defaults={"subpath": ""}, methods=PROXY_METHODS, strict_slashes=False)
@bp.route("/api/orders/<path:subpath>", methods=PROXY_METHODS)
def orders_proxy(subpath: str = ""):
    return _proxy(service_name="orders")


@bp.route("/api/payments", defaults={"subpath": ""}, methods=PROXY_METHODS, strict_slashes=False)
@bp.route("/api/payments/<path:subpath>", methods=PROXY_METHODS)
def payments_proxy(subpath: str = ""):
    return _proxy(service_name="payments")
