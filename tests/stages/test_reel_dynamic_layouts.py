"""Tests for T15: dynamic reel layouts (screencast, aspects, Ken Burns, emoji, hook SFX)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from studio.core.media import probe
from studio.core.settings import Settings, SettingsError, validate_settings
from studio.stages.reel_layout import (
    apply_caption_emoji,
    compose_screencast,
    faceless_zoom_filter,
    mix_hook_sfx,
    resolve_aspect_size,
    synthesize_hook_sfx,
)


def _make_clip(path: Path, *, duration_s: float = 1.5, size: str = "640x360") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration={duration_s}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2",
            "-shortest", str(path),
        ],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    return path


def test_aspect_presets_and_emoji_and_validation() -> None:
    assert resolve_aspect_size({"aspect": "9:16"}) == (1080, 1920)
    assert resolve_aspect_size({"aspect": "1:1"}) == (1080, 1080)
    assert resolve_aspect_size({"aspect": "4:5"}) == (1080, 1350)
    assert resolve_aspect_size({"aspect": "16:9"}) == (1920, 1080)
    assert resolve_aspect_size({"aspect": "custom", "width": 720, "height": 1280}) == (720, 1280)

    assert "💰" in apply_caption_emoji("Как увеличить прибыль")
    assert "🤖" in apply_caption_emoji("Local AI model setup")
    assert apply_caption_emoji("Обычная фраза без триггеров") == "Обычная фраза без триггеров"

    s = Settings()
    s.reels.faceless_zoom = 0.5
    with pytest.raises(SettingsError, match="faceless_zoom"):
        validate_settings(s)


def test_real_ffmpeg_screencast_aspects_zoom_and_hook_sfx(tmp_path: Path) -> None:
    src = _make_clip(tmp_path / "screen.mp4", duration_s=1.5, size="640x360")

    for aspect, expected in (("9:16", (1080, 1920)), ("1:1", (1080, 1080)), ("4:5", (1080, 1350))):
        out = tmp_path / f"sc_{aspect.replace(':', 'x')}.mp4"
        compose_screencast(
            src, out, 1.5,
            {"aspect": aspect, "encoder": "cpu", "webcam_corner": "bottom_right"},
        )
        info = probe(out)
        assert (info.width, info.height) == expected
        assert abs(info.duration_s - 1.5) < 0.2

    # Real ffmpeg Ken Burns faceless zoom filtergraph validation.
    zf = faceless_zoom_filter(360, 640, 1.5, zoom=0.06, fps="25")
    zoom_out = tmp_path / "zoom.mp4"
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-i", str(src), "-filter_complex", zf,
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "copy", str(zoom_out),
        ],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    assert (probe(zoom_out).width, probe(zoom_out).height) == (360, 640)

    # Synthesized procedural SFX + mix preserving video & duration.
    assert synthesize_hook_sfx("off", tmp_path / "none.wav") is None
    for kind in ("whoosh", "pop"):
        sfx_out = tmp_path / f"sfx_{kind}.mp4"
        mix_hook_sfx(src, sfx_out, kind)
        info = probe(sfx_out)
        assert info.audio_codec is not None
        assert abs(info.duration_s - 1.5) < 0.2
