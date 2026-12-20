from __future__ import annotations

import logging

import requests
from flask import Response, jsonify, request

logger = logging.getLogger(__name__)

HOP_BY_HOP_HEADERS = {
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "accept-encoding",
}

RESPONSE_HEADERS_TO_COPY = {
    "content-type",
    "x-correlation-id",
    "retry-after",
}


def proxy_request(base_url: str, timeout: float, *, service_name: str) -> Response:
    target = base_url.rstrip("/") + request.path
    if request.query_string:
        target += "?" + request.query_string.decode("utf-8")

    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in HOP_BY_HOP_HEADERS
    }

    body = None
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        body = request.get_data()

    try:
        upstream = requests.request(
            method=request.method,
            url=target,
            headers=headers,
            data=body,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.RequestException:
        logger.exception("Upstream request failed", extra={"service": service_name})
        return (
            jsonify(
                {
                    "error": {
                        "code": "upstream_unavailable",
                        "message": f"{service_name} service is unavailable",
                    }
                }
            ),
            502,
        )

    response_headers = [
        (key, value)
        for key, value in upstream.headers.items()
        if key.lower() in RESPONSE_HEADERS_TO_COPY
    ]
    return Response(upstream.content, status=upstream.status_code, headers=response_headers)
