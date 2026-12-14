from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Literal

request_id_var: ContextVar[str] = ContextVar("request_id", default="")

_HANDLER_ATTR = "_structured_handler"


def current_request_id() -> str:
    return request_id_var.get()


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    *,
    exc_info: bool = False,
    **fields: object,
) -> None:
    logger.log(
        level,
        event,
        exc_info=exc_info,
        extra={
            "event": event,
            "fields": {
                **fields,
                "request_id": fields.get("request_id", current_request_id() or "-"),
            },
        },
    )


class StructuredFormatter(logging.Formatter):
    def __init__(self, format: Literal["text", "json"] = "text") -> None:
        super().__init__()
        self._format = format

    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "event", None)
        fields = dict(getattr(record, "fields", None) or {})
        request_id = fields.pop("request_id", None) or current_request_id() or "-"

        if self._format == "json":
            payload: dict[str, object] = {
                "timestamp": self._timestamp(record),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
                "request_id": request_id,
            }
            if event is not None:
                payload["event"] = event
            payload.update(fields)
            if record.exc_info:
                payload["exception"] = self.formatException(record.exc_info)
            return json.dumps(payload, default=str)

        parts = [
            self._timestamp(record),
            record.levelname,
            record.name,
            f"request_id={request_id}",
        ]
        if event is not None:
            parts.append(f"event={event}")
        parts.extend(f"{key}={value}" for key, value in fields.items())
        parts.append(record.getMessage())
        line = " ".join(parts)
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line

    @staticmethod
    def _timestamp(record: logging.LogRecord) -> str:
        return datetime.fromtimestamp(
            record.created,
            tz=timezone.utc,
        ).isoformat(timespec="milliseconds")


def configure_logging(level: str, log_format: str = "text") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    handler = next(
        (
            existing
            for existing in root.handlers
            if getattr(existing, _HANDLER_ATTR, False)
        ),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler(sys.stderr)
        setattr(handler, _HANDLER_ATTR, True)
        root.addHandler(handler)
    handler.setFormatter(StructuredFormatter(log_format))
