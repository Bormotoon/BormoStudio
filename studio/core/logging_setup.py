"""Rotating file logger configuration for BormoStudio CLI and GUI."""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from platformdirs import user_state_dir

from studio.core.names import APP

LOG_FILENAME = "bormostudio.log"


def default_log_path() -> Path:
    return Path(user_state_dir(APP)) / "logs" / LOG_FILENAME


def configure_file_logging(
    path: Path | None = None,
    *,
    level: int = logging.INFO,
    backup_count: int = 14,
) -> Path:
    """Attach a daily rotating INFO file handler (idempotent per target path)."""
    target = (path or default_log_path()).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("studio")
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    for existing in root.handlers:
        if (
            isinstance(existing, TimedRotatingFileHandler)
            and Path(existing.baseFilename).resolve() == target
        ):
            return target
    handler = TimedRotatingFileHandler(
        str(target), when="midnight", backupCount=backup_count, encoding="utf-8"
    )
    handler.setLevel(level)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    return target
