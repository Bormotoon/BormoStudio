"""Extract and rank sharp, non-black thumbnail candidates from a video."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from studio.core.media import BT709_TAG_ARGS, probe, should_tonemap
from studio.core.proc import run_logged


def sharpness_score(rgb: np.ndarray) -> float:
    """Compute discrete 2D Laplacian variance as a fast focus/sharpness metric."""
    arr = np.asarray(rgb, dtype=np.float32)
    if arr.ndim == 3:
        gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    else:
        gray = arr
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    lap = (
        gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
        - 4.0 * gray[1:-1, 1:-1]
    )
    return float(np.var(lap))


def is_black_or_flat(rgb: np.ndarray) -> bool:
    """Return True for black, near-black, or solid-colour frames."""
    arr = np.asarray(rgb, dtype=np.float32)
    if arr.size == 0:
        return True
    return float(np.mean(arr)) < 12.0 or float(np.std(arr)) < 5.0


def _decode_preview_rgb(
    video: Path, at_s: float, width: int = 320, *, hdr_to_sdr: str = "auto"
) -> np.ndarray | None:
    """Decode one small RGB24 frame at ``at_s`` for sharpness scoring."""
    tonemap = should_tonemap(video, hdr_to_sdr)
    vf = f"{tonemap},scale={width}:-2" if tonemap else f"scale={width}:-2"
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-ss", f"{max(0.0, at_s):.3f}",
        "-i", str(video),
        "-frames:v", "1",
        "-vf", vf,
        "-f", "image2pipe", "-vcodec", "ppm", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=30)
    if res.returncode or not res.stdout:
        return None
    return _parse_ppm(res.stdout)


def _parse_ppm(data: bytes) -> np.ndarray | None:
    """Parse a binary P6 PPM image into an ``(H, W, 3)`` uint8 numpy array."""
    if not data.startswith(b"P6"):
        return None
    pos = 2
    tokens: list[bytes] = []
    n = len(data)
    while len(tokens) < 3 and pos < n:
        while pos < n and data[pos : pos + 1] in b" \t\r\n":
            pos += 1
        if pos < n and data[pos : pos + 1] == b"#":
            while pos < n and data[pos : pos + 1] != b"\n":
                pos += 1
            continue
        start = pos
        while pos < n and data[pos : pos + 1] not in b" \t\r\n":
            pos += 1
        if pos > start:
            tokens.append(data[start:pos])
    if len(tokens) < 3 or pos >= n:
        return None
    # Skip the single whitespace byte after maxval.
    pos += 1
    try:
        w, h, _maxval = int(tokens[0]), int(tokens[1]), int(tokens[2])
    except ValueError:
        return None
    expected = w * h * 3
    if w <= 0 or h <= 0 or pos + expected > n:
        return None
    arr = np.frombuffer(data[pos : pos + expected], dtype=np.uint8).reshape((h, w, 3))
    return arr.copy()


def _save_full_frame(
    video: Path, at_s: float, output: Path, *, hdr_to_sdr: str = "auto"
) -> bool:
    tonemap = should_tonemap(video, hdr_to_sdr)
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-ss", f"{max(0.0, at_s):.3f}",
        "-i", str(video),
        "-frames:v", "1",
    ]
    if tonemap:
        cmd.extend(["-vf", tonemap, *BT709_TAG_ARGS])
    cmd.extend(["-q:v", "2", str(output)])
    res = run_logged(cmd, timeout=60)
    return res.returncode == 0 and output.is_file()


def extract_thumbnails(
    video: Path,
    output_dir: Path,
    *,
    count: int = 8,
    candidates_s: Sequence[float] | None = None,
    duration_s: float | None = None,
    hdr_to_sdr: str = "auto",
) -> list[dict[str, Any]]:
    """Score candidate frames by sharpness (dropping black/flat ones) and save top JPEGs."""
    if count <= 0 or not video.is_file():
        return []
    if duration_s is None:
        try:
            duration_s = probe(video).duration_s
        except (OSError, RuntimeError, ValueError):
            return []
    dur = max(0.0, float(duration_s))
    if dur <= 0.1:
        return []

    if candidates_s:
        raw_times = [t for t in candidates_s if 0.0 <= t < dur]
    else:
        raw_times = []
    if not raw_times:
        samples = max(count * 2, 6)
        raw_times = [
            dur * (0.05 + 0.90 * (i / max(1, samples - 1)))
            for i in range(samples)
        ]

    # Deduplicate timestamps closer than 0.25 s while preserving order.
    deduped: list[float] = []
    for t in sorted(raw_times):
        if not deduped or t - deduped[-1] >= 0.25:
            deduped.append(t)

    scored: list[tuple[float, float]] = []
    for t in deduped:
        rgb = _decode_preview_rgb(video, t, hdr_to_sdr=hdr_to_sdr)
        if rgb is None or is_black_or_flat(rgb):
            continue
        score = sharpness_score(rgb)
        scored.append((score, t))

    if not scored:
        # Fallback: take first valid frame even if dark/flat so callers aren't left empty
        scored = [(0.0, deduped[0])]

    scored.sort(key=lambda item: item[0], reverse=True)
    selected = sorted(scored[:count], key=lambda item: item[1])

    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for idx, (score, at_s) in enumerate(selected, 1):
        out = output_dir / f"thumb-{idx:02d}.jpg"
        if _save_full_frame(video, at_s, out, hdr_to_sdr=hdr_to_sdr):
            results.append({
                "file": out.name,
                "at_s": round(at_s, 3),
                "sharpness": round(score, 2),
            })
    return results
