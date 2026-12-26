"""Tests use the same ffmpeg the application would choose (libass, NVENC)."""

import os

from studio.core.ffmpeg_select import choose_ffmpeg


def pytest_configure() -> None:
    os.environ.setdefault("BORMOFACTORY_ARBITER_ENABLED", "0")
    choose_ffmpeg()
