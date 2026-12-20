from __future__ import annotations

import logging

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class ValidationError(AppError):
    status_code = 400
    code = "validation_error"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class InvalidMessageError(Exception):
    """Сообщение из брокера не соответствует контракту и должно уйти в DLQ."""


def error_payload(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def register_api_error_handlers(app: Flask) -> None:
    @app.errorhandler(AppError)
    def handle_app_error(error: AppError):
        logger.warning(
            "Application error: %s",
            error.message,
            extra={"error_code": error.code},
        )
        return jsonify(error_payload(error.code, error.message)), error.status_code

    @app.errorhandler(HTTPException)
    def handle_http_exception(error: HTTPException):
        code_map = {
            400: "bad_request",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
        }
        code = code_map.get(error.code or 500, "http_error")
        message = error.description or "HTTP error"
        return jsonify(error_payload(code, message)), error.code or 500

    @app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception):
        logger.exception("Unhandled exception")
        return jsonify(error_payload("internal_error", "Internal server error")), 500
