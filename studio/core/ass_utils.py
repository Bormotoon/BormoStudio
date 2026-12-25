"""Shared ASS (Advanced SubStation Alpha) formatting helpers."""

from __future__ import annotations


def ass_color(hex_color: str, opacity: float = 1.0) -> str:
    """Convert ``#RRGGBB`` + opacity [0..1] to ``&HAABBGGRR``."""
    alpha = round(255 * (1 - max(0.0, min(1.0, opacity))))
    value = hex_color.lstrip("#")
    return f"&H{alpha:02X}{value[4:6]}{value[2:4]}{value[0:2]}".upper()


def ass_time(seconds: float) -> str:
    """Format seconds as ASS timestamp ``H:MM:SS.cc``."""
    ticks = round(max(0.0, seconds) * 100)
    hours, ticks = divmod(ticks, 360000)
    minutes, ticks = divmod(ticks, 6000)
    secs, ticks = divmod(ticks, 100)
    return f"{hours}:{minutes:02}:{secs:02}.{ticks:02}"


def ass_escape(text: str) -> str:
    """Strip ASS control characters and convert newlines to ``\\N``."""
    return (
        text.replace("\\", "")
        .replace("{", "")
        .replace("}", "")
        .replace("\r", "")
        .replace("\n", r"\N")
    )
