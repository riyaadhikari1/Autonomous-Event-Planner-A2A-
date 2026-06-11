import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path


LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = _PROJECT_ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "app.log"

_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 5
_FORMATTER = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
_init_lock = threading.Lock()
_initialized = False

_NOISY_LOGGERS = (
    "httpcore",
    "httpx",
    "uvicorn.access",
    "sse_starlette.sse",
    "a2a.server.routes.jsonrpc_dispatcher",
    "a2a.server.tasks.task_manager",
    "a2a.server.events.event_queue_v2",
    "a2a.utils.telemetry",
    "google_genai.models",
)


def _configure_root_logger() -> None:
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        from shared.config import settings
        root = logging.getLogger()
        root.setLevel(settings.log_level)
        has_console = any(
            isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
            for h in root.handlers
        )
        if not has_console:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(_FORMATTER)
            root.addHandler(sh)
        has_file = any(isinstance(h, RotatingFileHandler) for h in root.handlers)
        if not has_file:
            fh = RotatingFileHandler(
                LOG_FILE, maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8"
            )
            fh.setFormatter(_FORMATTER)
            root.addHandler(fh)
        for name in _NOISY_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)
        _initialized = True


def get_logger(name: str) -> logging.Logger:
    _configure_root_logger()
    return logging.getLogger(name)