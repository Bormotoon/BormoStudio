"""Experimental Slint GPU-accelerated desktop UI for BormoStudio."""

from __future__ import annotations

from typing import Any

__all__ = ["launch_slint_gui"]


def __getattr__(name: str) -> Any:
    if name == "launch_slint_gui":
        from studio.slint_gui.controller import launch_slint_gui

        return launch_slint_gui
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
