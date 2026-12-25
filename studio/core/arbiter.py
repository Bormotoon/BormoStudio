"""Helpers for detecting and inspecting the BormoFactory GPU Arbiter environment."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_SOCKET_PATH = "/run/bormofactory/arbiter.sock"


class ArbiterBlockedError(RuntimeError):
    """Raised when the host GPU Arbiter refuses to grant a GPU lease."""

    def __init__(self, reason: str, hint: str = "") -> None:
        self.reason = reason
        self.hint = hint
        detail = f"GPU arbiter blocked ({reason})"
        if hint:
            detail = f"{detail}. {hint}"
        super().__init__(detail)


def arbiter_socket_path() -> Path:
    """Return the configured arbiter Unix socket path."""
    return Path(os.environ.get("BORMOFACTORY_SOCKET_PATH") or DEFAULT_SOCKET_PATH)


def arbiter_active() -> bool:
    """Return True when the BormoFactory GPU Arbiter governs this process.

    ``BORMOFACTORY_ARBITER_ENABLED=0`` explicitly disables detection even if the
    default socket file exists on the host. ``BORMOFACTORY_ARBITER_ENABLED=1``
    explicitly enables it. Otherwise, presence of the arbiter Unix socket
    (``BORMOFACTORY_SOCKET_PATH`` or ``/run/bormofactory/arbiter.sock``) enables
    it; an empty ``BORMOFACTORY_SOCKET_PATH`` falls back to the default path.
    """
    enabled = os.environ.get("BORMOFACTORY_ARBITER_ENABLED")
    if enabled == "0":
        return False
    if enabled == "1":
        return True
    return arbiter_socket_path().exists()


def read_arbiter_status() -> dict[str, Any] | None:
    """Read the arbiter's ``status.json`` snapshot next to its socket, or None."""
    status_path = arbiter_socket_path().parent / "status.json"
    if not status_path.is_file():
        return None
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
