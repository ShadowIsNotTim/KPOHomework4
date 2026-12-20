from __future__ import annotations

from flask import Flask, g, jsonify

from common.db import check_db, create_pool
from common.errors import register_api_error_handlers
from common.http_utils import remember_correlation_id
from common.logging_utils import setup_logging

from .api import bp as payments_bp
from .application.payments import AccountService
from .config import Config, load_config


def create_app(config: Config | None = None) -> Flask:
    cfg = config or load_config()
    setup_logging("payments-service", cfg.log_level)

    app = Flask(__name__)
    app.json.ensure_ascii = False

    pool = create_pool(cfg.database_url, name="payments-db")
    app.extensions["config"] = cfg
    app.extensions["db_pool"] = pool
    app.extensions["account_service"] = AccountService(pool)

    app.register_blueprint(payments_bp)
    register_api_error_handlers(app)

    @app.before_request
    def _before_request():
        remember_correlation_id()

    @app.after_request
    def _after_request(response):
        correlation_id = getattr(g, "correlation_id", None)
        if correlation_id and "X-Correlation-Id" not in response.headers:
            response.headers["X-Correlation-Id"] = correlation_id
        return response

    @app.get("/health")
    def health():
        ok = check_db(pool)
        return (
            jsonify({"status": "ok" if ok else "unavailable", "service": "payments"}),
            200 if ok else 503,
        )

    return app
