from __future__ import annotations

from contextlib import contextmanager
import contextvars
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from typing import Any


_STANDARD_ATTRS = {
    "args",
    "asctime",
    "created",
    "exc_info",
    "exc_text",
    "filename",
    "funcName",
    "levelname",
    "levelno",
    "lineno",
    "module",
    "msecs",
    "message",
    "msg",
    "name",
    "pathname",
    "process",
    "processName",
    "relativeCreated",
    "stack_info",
    "taskName",
    "thread",
    "threadName",
}


@dataclass(frozen=True)
class LogConfig:
    level: str = "INFO"


class JsonFormatter(logging.Formatter):
    """Format log records as structured JSON with Ariadne task context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        task_name = getattr(record, "taskName", None) or getattr(record, "task", None)
        if task_name:
            payload["taskName"] = task_name

        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack_info"] = record.stack_info

        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key in payload:
                continue
            payload[key] = value

        return json.dumps(payload, ensure_ascii=True)


_LOGGING_CONFIGURED = False
_TASK_NAME: contextvars.ContextVar[str | None] = contextvars.ContextVar("ariadne_task_name", default=None)


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        task_value = getattr(record, "task", None)
        if task_value and not getattr(record, "taskName", None):
            record.taskName = task_value
            return True

        if not task_value:
            task_name = _TASK_NAME.get()
            if task_name:
                record.task = task_name
                if not getattr(record, "taskName", None):
                    record.taskName = task_name
        return True


def configure_logging(config: LogConfig | None = None) -> None:
    """Configure process-wide JSON logging once for Ariadne services."""

    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED:
        return

    cfg = config or LogConfig()
    level = logging.getLevelName(cfg.level.upper())
    if isinstance(level, str):
        level = logging.INFO

    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(_ContextFilter())

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    root.addHandler(handler)

    _LOGGING_CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a named logger using the shared Ariadne logging configuration."""

    return logging.getLogger(name)


@contextmanager
def task_context(name: str | None) -> Any:
    """Attach a task name to log records emitted inside the context."""

    token = _TASK_NAME.set(name)
    try:
        yield
    finally:
        _TASK_NAME.reset(token)
