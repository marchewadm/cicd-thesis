"""Safe, single-line JSON logging of HTTP requests."""

import json
import logging
import sys
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

from starlette.responses import JSONResponse

from .config import Settings


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(record.msg, separators=(",", ":"), ensure_ascii=False)


class CurrentStdoutHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


def get_request_logger() -> logging.Logger:
    """Configure the shared request logger without adding duplicate handlers."""
    logger = logging.getLogger("cicd_thesis.http")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    if not logger.handlers:
        handler = CurrentStdoutHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    return logger


class RequestLoggingMiddleware:
    def __init__(self, app: Any, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.logger = get_request_logger()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        status_code = 500
        response_started = False

        async def send_with_status(message: dict[str, Any]) -> None:
            nonlocal response_started, status_code
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        except Exception:
            if response_started:
                raise
            response = JSONResponse(
                {"detail": "Internal Server Error"}, status_code=500
            )
            await response(scope, receive, send_with_status)
        finally:
            route = scope.get("route")
            path = route.path if route is not None else "<unmatched>"
            record = {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": self.settings.log_level,
                "event": "http_request",
                "method": scope["method"],
                "path": path,
                "status_code": status_code,
                "duration_ms": round((perf_counter() - started) * 1000, 3),
                "git_sha": self.settings.git_sha,
            }
            self.logger.log(self.settings.log_level_number, record)
