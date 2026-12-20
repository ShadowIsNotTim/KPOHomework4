from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify

from common.http_utils import (
    get_header_user_id,
    get_idempotency_key,
    get_json_object,
    parse_non_empty_str,
    parse_positive_int,
    parse_uuid,
)

bp = Blueprint("orders_api", __name__, url_prefix="/api/orders")


@bp.route("", methods=["POST"], strict_slashes=False)
def create_order():
    user_id = get_header_user_id()
    data = get_json_object()
    amount = parse_positive_int(data.get("amount"), "amount")
    description = parse_non_empty_str(data.get("description"), "description")
    idempotency_key = get_idempotency_key()

    body, status = current_app.extensions["order_service"].create_order(
        user_id=user_id,
        amount=amount,
        description=description,
        correlation_id=getattr(g, "correlation_id", None),
        idempotency_key=idempotency_key,
    )
    return jsonify(body), status


@bp.route("", methods=["GET"], strict_slashes=False)
def list_orders():
    user_id = get_header_user_id()
    body = current_app.extensions["order_service"].list_orders(user_id)
    return jsonify(body), 200


@bp.route("/<order_id>", methods=["GET"])
def get_order(order_id: str):
    user_id = get_header_user_id()
    parsed_order_id = parse_uuid(order_id, "order_id")
    body = current_app.extensions["order_service"].get_order(
        user_id=user_id,
        order_id=parsed_order_id,
    )
    return jsonify(body), 200
