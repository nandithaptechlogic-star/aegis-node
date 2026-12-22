from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
from . import config as C

_EXTRA_KEYS = ("node_id", "rid", "client_ip", "user_id", "status", "http_status", "error_code", "component")


class JsonLogFormatter(logging.Formatter):
    """Formats Python log records as single-line JSON with optional operational context fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in _EXTRA_KEYS:
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(log_format: str | None = None, level: int = logging.INFO, log_file: str | None = None):
    fmt = (log_format or C.LOG_FORMAT).strip().lower()
    root = logging.getLogger()
    root.setLevel(level)
    formatter = (
        JsonLogFormatter()
        if fmt == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    handlers: list[logging.Handler] = []
    if sys.stdout is not None:
        stream_h = logging.StreamHandler(sys.stdout)
        stream_h.setFormatter(formatter)
        handlers.append(stream_h)

    target_file = log_file or os.path.join(C.LOG_DIR, "aegis_server.log")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target_file)), exist_ok=True)
        file_h = RotatingFileHandler(target_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        file_h.setFormatter(formatter)
        handlers.append(file_h)
    except Exception:
        pass

    root.handlers = handlers
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = handlers
        lg.propagate = False
