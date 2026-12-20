from __future__ import annotations

from flask import Flask, g, request

from common.http_utils import get_correlation_id
from common.logging_utils import setup_logging

from .blueprints.api import bp as api_bp
from .blueprints.health import bp as health_bp
from .blueprints.pages import bp as pages_bp
from .config import GatewayConfig, load_config
from .errors import register_gateway_error_handlers


def create_app(config: GatewayConfig | None = None) -> Flask:
    cfg = config or load_config()
    setup_logging("gateway", cfg.log_level)

    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.json.ensure_ascii = False
    app.extensions["config"] = cfg

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(health_bp)
    register_gateway_error_handlers(app)

    @app.before_request
    def _before_request():
        g.correlation_id = get_correlation_id()

    @app.after_request
    def _after_request(response):
        if "X-Correlation-Id" not in response.headers:
            response.headers["X-Correlation-Id"] = g.correlation_id
        return response

    return app
