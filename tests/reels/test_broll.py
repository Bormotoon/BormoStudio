"""Tests for T20: contextual Auto B-roll indexing, BM25 selection, stock opt-in, overlay."""

from __future__ import annotations

import subprocess
from pathlib import Path

from studio.core.media import probe
from studio.core.semantic_search import SearchSegment
from studio.reels.broll import (
    apply_broll_overlays,
    index_local_broll,
    search_stock_broll,
    select_broll_inserts,
)


def _make_clip(path: Path, *, color: str, duration_s: float = 2.0,
               size: str = "320x568", with_audio: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=25:d={duration_s}",
    ]
    if with_audio:
        cmd.extend([
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s}",
        ])
    cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"])
    cmd.extend(["-c:a", "aac", "-ar", "48000", "-ac", "2"] if with_audio else ["-an"])
    cmd.extend(["-shortest", str(path)])
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    return path


def test_broll_index_select_and_real_ffmpeg_overlay(tmp_path: Path) -> None:
    broll_dir = tmp_path / "broll"
    clip_code = _make_clip(broll_dir / "coding_laptop.mp4", color="lime", duration_s=1.5,
                           size="320x180", with_audio=False)
    clip_code.with_suffix(".txt").write_text("программирование код ноутбук", encoding="utf-8")
    _make_clip(broll_dir / "city_night.mp4", color="orange", duration_s=1.5,
               size="320x180", with_audio=False)

    assets = index_local_broll(broll_dir)
    assert len(assets) == 2

    segments = [
        SearchSegment(0, 0.5, 2.5, "Пишем чистый код на ноутбуке"),
        SearchSegment(1, 3.0, 5.0, "Прогулка по ночному city"),
    ]
    inserts = select_broll_inserts(segments, assets, max_inserts=2, clip_s=1.2,
                                   total_duration_s=5.0)
    assert len(inserts) == 2
    assert inserts[0].path.name == "coding_laptop.mp4"

    main = _make_clip(tmp_path / "reel.mp4", color="navy", duration_s=5.0, size="320x568")
    out = tmp_path / "reel_broll.mp4"
    apply_broll_overlays(main, inserts, out, settings={"encoder": "cpu"})
    info = probe(out)
    assert (info.width, info.height) == (320, 568)
    assert info.audio_codec is not None
    assert abs(info.duration_s - 5.0) < 0.25


def test_stock_broll_disabled_by_default_and_no_key() -> None:
    assert search_stock_broll("podcast", "off") == []
    assert search_stock_broll("podcast", "pexels") == []
    assert search_stock_broll("podcast", "pixabay") == []
