"""Metrics, structured logs, and request IDs for the API.

* ``/metrics`` exposes Prometheus metrics (request counts, latency, and
  ledger health gauges you can alert on).
* Every request gets an ``X-Request-ID`` (echoed back if the client sent one)
  and one JSON log line with its route, status, and duration.
"""

from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from starlette.routing import Match

from .ledger import Ledger

access_log = logging.getLogger("ledgerline.access")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        return json.dumps(payload)


def configure_logging(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("ledgerline")
    root.handlers[:] = [handler]
    root.setLevel(level)
    root.propagate = False


def _route_template(app: FastAPI, request: Request) -> str:
    """Use the route pattern (``/cards/{card_id}``), not the raw path, to keep labels bounded."""
    for route in app.router.routes:
        match, _ = route.matches(request.scope)
        if match == Match.FULL:
            return str(getattr(route, "path", "unmatched"))
    return "unmatched"


def instrument(app: FastAPI, ledger: Ledger) -> CollectorRegistry:
    registry = CollectorRegistry()

    requests = Counter(
        "ledgerline_http_requests",
        "HTTP requests by route and status code.",
        ["method", "route", "status"],
        registry=registry,
    )
    latency = Histogram(
        "ledgerline_http_request_duration_seconds",
        "HTTP request latency.",
        ["method", "route"],
        buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
        registry=registry,
    )
    Gauge(
        "ledgerline_trial_balance_cents",
        "Sum of all ledger balances. Anything other than 0 means the books are broken.",
        registry=registry,
    ).set_function(ledger.trial_balance)
    Gauge(
        "ledgerline_journal_entries",
        "Journal entries currently loaded in the ledger.",
        registry=registry,
    ).set_function(lambda: ledger.entry_count)
    Gauge(
        "ledgerline_store_up",
        "1 if the journal store answers a health check, else 0.",
        registry=registry,
    ).set_function(lambda: 1 if ledger.is_store_healthy() else 0)

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        route = _route_template(app, request)
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            elapsed = time.perf_counter() - start
            if route != "/metrics":
                requests.labels(request.method, route, str(status)).inc()
                latency.labels(request.method, route).observe(elapsed)
            access_log.info(
                "request",
                extra={
                    "fields": {
                        "request_id": request_id,
                        "method": request.method,
                        "route": route,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    }
                },
            )
        response.headers["X-Request-ID"] = request_id
        return response

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    return registry
