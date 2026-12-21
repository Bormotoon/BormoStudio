"""Helpers for detecting the BormoFactory GPU Arbiter environment."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_SOCKET_PATH = "/run/bormofactory/arbiter.sock"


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
    sock = Path(os.environ.get("BORMOFACTORY_SOCKET_PATH") or DEFAULT_SOCKET_PATH)
    return sock.exists()
