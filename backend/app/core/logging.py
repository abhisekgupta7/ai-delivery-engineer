import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from app.modules.ci.redaction import redact_secrets


class StructuredJSONFormatter(logging.Formatter):
    _safe_fields = {
        "action",
        "attempt",
        "delivery_id",
        "duration_ms",
        "error_category",
        "event",
        "event_type",
        "http_status",
        "job_id",
        "specialist",
        "status",
        "worker_id",
    }

    def format(self, record: logging.LogRecord) -> str:
        message = redact_secrets(record.getMessage())[:1000]
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created,
                timezone.utc,
            ).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": message,
        }
        for field in self._safe_fields:
            value = getattr(record, field, None)
            if isinstance(value, (str, int, float, bool)):
                safe_value = redact_secrets(str(value))
                payload[field] = (
                    safe_value
                    if isinstance(value, str)
                    else value
                )
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_category"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def configure_logging() -> None:
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    formatter = StructuredJSONFormatter()
    for handler in root.handlers:
        handler.setFormatter(formatter)
