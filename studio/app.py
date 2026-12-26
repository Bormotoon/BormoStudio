"""Studio application entry point."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from importlib.resources import files

from studio import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bstudio-gui",
        description="Local synchronized podcast production workflow.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--check-resources",
        action="store_true",
        help="verify resources required by packaged builds",
    )
    return parser


def packaged_resources() -> tuple[str, ...]:
    root = files("studio.resources")
    return (
        root.joinpath("prompts", "ru", "proofread_default.txt").read_text(encoding="utf-8"),
        root.joinpath("fonts", "MontserratBlack.ttf").read_bytes().hex(),
        root.joinpath("subtitle_editor", "subtitles.html").read_text(encoding="utf-8"),
        files("studio.slint_gui").joinpath("ui", "app.slint").read_text(encoding="utf-8"),
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.check_resources:
        resources = packaged_resources()
        if not all(resources):
            raise RuntimeError("one or more packaged resources are empty")
        print("Studio package resources: OK")
    return 0


def gui_main() -> int:
    import sys

    try:
        from studio.slint_gui.controller import launch_slint_gui
    except ModuleNotFoundError as exc:
        if exc.name == "slint" or sys.version_info < (3, 12):
            print(
                "BormoStudio desktop GUI requires Python 3.12+ and the 'slint' package "
                f"(current Python: {sys.version_info.major}.{sys.version_info.minor}). "
                "Use the 'bstudio' CLI instead or install BormoStudio on Python 3.12+.",
                file=sys.stderr,
            )
            return 1
        raise

    return launch_slint_gui()


if __name__ == "__main__":
    raise SystemExit(main())
