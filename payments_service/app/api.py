from __future__ import annotations

from flask import Blueprint, current_app, jsonify

from common.http_utils import (
    get_header_user_id,
    get_idempotency_key,
    get_json_object,
    parse_positive_int,
)

bp = Blueprint("payments_api", __name__, url_prefix="/api/payments")


@bp.route("/accounts", methods=["POST"], strict_slashes=False)
def create_account():
    user_id = get_header_user_id()
    body, status = current_app.extensions["account_service"].create_account(user_id)
    return jsonify(body), status


@bp.route("/accounts/top-up", methods=["POST"], strict_slashes=False)
def top_up():
    user_id = get_header_user_id()
    data = get_json_object()
    amount = parse_positive_int(data.get("amount"), "amount")
    idempotency_key = get_idempotency_key()
    body, status = current_app.extensions["account_service"].top_up(
        user_id=user_id,
        amount=amount,
        idempotency_key=idempotency_key,
    )
    return jsonify(body), status


@bp.route("/accounts/balance", methods=["GET"], strict_slashes=False)
def get_balance():
    user_id = get_header_user_id()
    body = current_app.extensions["account_service"].get_balance(user_id)
    return jsonify(body), 200
