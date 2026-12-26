"""Tests for T16: Auto Shot Match CIELAB -> 17^3 .cube LUT, lut3d apply, and vidstab check."""

from __future__ import annotations

import subprocess
from pathlib import Path

from studio.core.color_match import (
    apply_cube_lut,
    extract_rgb_frame,
    generate_reinhard_cube_lut,
    has_vidstab,
    median_delta_e,
)


def _make_solid_video(path: Path, *, rgb_hex: str, size: str = "160x90") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={rgb_hex}:s={size}:r=25:d=0.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    return path


def test_auto_shot_match_reduces_delta_e_real_ffmpeg(tmp_path: Path) -> None:
    ref_vid = _make_solid_video(tmp_path / "cam_ref.mp4", rgb_hex="0xc8a888")  # warm neutral
    src_vid = _make_solid_video(tmp_path / "cam_blue.mp4", rgb_hex="0x204080")  # dark blue-shifted

    ref_rgb = extract_rgb_frame(ref_vid, 0.1)
    src_rgb = extract_rgb_frame(src_vid, 0.1)
    before_de = median_delta_e(ref_rgb, src_rgb)
    assert before_de > 25.0

    lut_path = generate_reinhard_cube_lut(
        ref_rgb, src_rgb, tmp_path / "matched 'камера'.cube", size=17, strength=0.85
    )
    lines = lut_path.read_text(encoding="utf-8").splitlines()
    data_lines = [ln for ln in lines if ln and not ln.startswith("#") and ln[0].isdigit()]
    assert len(data_lines) == 17 ** 3

    matched_vid = tmp_path / "matched.mp4"
    apply_cube_lut(src_vid, lut_path, matched_vid)
    after_rgb = extract_rgb_frame(matched_vid, 0.1)
    after_de = median_delta_e(ref_rgb, after_rgb)
    assert after_de < before_de / 2.0


def test_has_vidstab_returns_bool() -> None:
    assert isinstance(has_vidstab("ffmpeg"), bool)
    assert has_vidstab("nonexistent-ffmpeg-binary-xyz") is False
