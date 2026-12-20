from __future__ import annotations

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from common.errors import error_payload


def register_gateway_error_handlers(app: Flask) -> None:
    @app.errorhandler(HTTPException)
    def handle_http_exception(error: HTTPException):
        status_code = error.code or 500
        if request.path.startswith("/api/"):
            code_map = {
                400: "bad_request",
                404: "not_found",
                405: "method_not_allowed",
            }
            return (
                jsonify(
                    error_payload(
                        code_map.get(status_code, "http_error"),
                        error.description or "HTTP error",
                    )
                ),
                status_code,
            )
        return (
            render_template(
                "error.html",
                code=status_code,
                title=error.name,
                message=error.description or "Произошла ошибка",
            ),
            status_code,
        )

    @app.errorhandler(Exception)
    def handle_unexpected(error: Exception):
        app.logger.exception("Unhandled gateway error")
        if request.path.startswith("/api/"):
            return jsonify(error_payload("internal_error", "Internal server error")), 500
        return (
            render_template(
                "error.html",
                code=500,
                title="Внутренняя ошибка",
                message="Попробуйте обновить страницу чуть позже.",
            ),
            500,
        )
