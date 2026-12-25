from __future__ import annotations

import logging
from pathlib import Path

from studio.core.logging_setup import configure_file_logging


def test_file_logging_creates_rotating_log_without_duplicate_handlers(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "bormostudio.log"
    p1 = configure_file_logging(log_path, level=logging.INFO, backup_count=7)
    p2 = configure_file_logging(log_path, level=logging.INFO, backup_count=7)
    assert p1 == p2 == log_path.resolve()

    logger = logging.getLogger("studio.test_logging_setup")
    logger.info("hello rotating log")
    for handler in logging.getLogger("studio").handlers:
        handler.flush()

    assert log_path.is_file()
    assert "hello rotating log" in log_path.read_text(encoding="utf-8")
    matching = [
        h for h in logging.getLogger("studio").handlers
        if getattr(h, "baseFilename", None) == str(log_path.resolve())
    ]
    assert len(matching) == 1
