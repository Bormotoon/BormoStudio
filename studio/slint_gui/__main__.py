"""Run the Slint edition of BormoStudio: ``python -m studio.slint_gui``."""

from __future__ import annotations

from studio.slint_gui.controller import launch_slint_gui

if __name__ == "__main__":
    raise SystemExit(launch_slint_gui())
