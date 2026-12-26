"""Reel finishing: loudness, covers, QA, extra formats and the preview reel."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

from studio.core.audio_master import (
    LOUDNESS_RANGE,
    TRUE_PEAK_DB,
    master_audio_file,
)
from studio.core.audio_master import (
    measure_loudness as _measure_loudness,
)
from studio.core.media import BT709_TAG_ARGS, probe, should_tonemap
from studio.core.proc import run_logged


def measure_loudness(video: Path) -> dict[str, float] | None:
    """EBU R128 loudness of the first audio stream, or None without audio."""
    return _measure_loudness(
        video, target_lufs=-14.0, true_peak_db=TRUE_PEAK_DB, lra=LOUDNESS_RANGE
    )


def normalize_loudness(
    video: Path, target_lufs: float, audio_bitrate: str = "192k"
) -> dict[str, Any]:
    """Two-pass loudnorm in place; video is copied, audio re-encoded once."""
    result = master_audio_file(
        video,
        video,
        profile="off",
        target_lufs=target_lufs,
        true_peak_db=TRUE_PEAK_DB,
        audio_bitrate=audio_bitrate,
    )
    loudness = result.get("loudness")
    if isinstance(loudness, dict):
        return loudness
    return {"status": str(result.get("status", "source"))}


def render_cover(
    video: Path, output: Path, at_s: float, *, hdr_to_sdr: str = "auto"
) -> None:
    tonemap = should_tonemap(video, hdr_to_sdr)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{max(0.0, at_s):.3f}",
           "-i", str(video)]
    if tonemap:
        cmd.extend(["-vf", tonemap, *BT709_TAG_ARGS])
    cmd.extend(["-frames:v", "1", "-q:v", "2", str(output)])
    result = run_logged(cmd, timeout=120)
    if result.returncode or not output.is_file():
        raise RuntimeError(result.stderr or "ffmpeg wrote no cover frame")


_BLACK_DURATION = re.compile(r"black_duration:\s*(\d+(?:\.\d+)?)")


def black_seconds(video: Path) -> float:
    """Seconds of black picture (blackdetect decodes the whole clip)."""
    result = run_logged(
        ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(video),
         "-vf", "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"],
        timeout=600,
    )
    return sum(float(value) for value in _BLACK_DURATION.findall(result.stderr or ""))


def check_clip(video: Path, *, expected_s: float, blackdetect: bool = False) -> list[str]:
    """Problems of a rendered reel (Forge media QA); [] when it is fine.

    A truncated, silent or black reel would otherwise ship like any other.
    """
    if not video.is_file() or video.stat().st_size <= 0:
        return ["qa: empty or missing file"]
    try:
        info = probe(video)
    except (OSError, RuntimeError, ValueError) as exc:
        return [f"qa: ffprobe cannot read the file ({exc})"]
    problems = []
    if not info.video_codec:
        problems.append("qa: no video stream")
    if not info.audio_codec:
        problems.append("qa: no audio stream")
    tolerance = max(1.5, 0.05 * expected_s)
    if expected_s > 0 and abs(info.container_duration_s - expected_s) > tolerance:
        problems.append(
            f"qa: duration {info.container_duration_s:.1f}s, expected {expected_s:.1f}s")
    if blackdetect and info.container_duration_s > 0:
        black = black_seconds(video)
        if black > 0.5 * info.container_duration_s:
            problems.append(f"qa: {black:.1f}s of {info.container_duration_s:.1f}s is black")
    return problems


# Extra formats of a finished reel: suffix and ffmpeg arguments after the input.
EXPORTS = {
    "webm": (".webm", ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-c:a", "libopus"]),
    "audio": (".m4a", ["-vn", "-c:a", "aac", "-b:a", "192k"]),
}


def export_format(video: Path, kind: str) -> Path:
    """``webm``, ``audio`` (m4a) or ``gif`` (480 px, 12 fps, own palette) beside the reel."""
    if kind == "gif":
        output = video.with_suffix(".gif")
        scale = "fps=12,scale=480:-1:flags=lanczos"
        with tempfile.TemporaryDirectory(prefix="bstudio-gif-") as folder:
            palette = Path(folder) / "palette.png"
            for command in (
                ["-vf", f"{scale},palettegen", str(palette)],
                ["-i", str(palette), "-lavfi", f"{scale}[x];[x][1:v]paletteuse", str(output)],
            ):
                result = run_logged(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video),
                                     *command], timeout=1200)
                if result.returncode:
                    raise RuntimeError(result.stderr)
        return output
    suffix, arguments = EXPORTS[kind]
    output = video.with_suffix(suffix)
    result = run_logged(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video),
                         *arguments, str(output)], timeout=1800)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return output


def concat_preview(videos: list[Path], output: Path) -> bool:
    """All finished reels back to back, without re-encoding (Forge reels_preview)."""
    if not videos:
        return False
    with tempfile.TemporaryDirectory(prefix="bstudio-preview-") as folder:
        listing = Path(folder) / "reels.txt"
        listing.write_text("".join(
            "file '" + str(video.resolve()).replace("'", "'\\''") + "'\n" for video in videos),
            encoding="utf-8")
        result = run_logged(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat",
                             "-safe", "0", "-i", str(listing), "-c", "copy", str(output)],
                            timeout=1800)
    return result.returncode == 0 and output.is_file()
