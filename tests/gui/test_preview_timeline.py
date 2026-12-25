"""Tests for preliminary visual timeline analysis, manual reordering, and locate hints."""

from __future__ import annotations

import os
from pathlib import Path

from studio.core.project import Asset, AssetKind, AssetRole
from studio.slint_gui.preview_timeline import (
    analyze_source_folder,
    clear_preliminary_order,
    load_preliminary_order,
    move_clip,
    recompute_layout,
    save_preliminary_order,
    toggle_clip_role,
)
from studio.stages.locate import _groups, _load_order_hint


def test_analyze_groups_cameras_and_recorders_by_filename_and_mtime(tmp_path: Path) -> None:
    cam_dir = tmp_path / "cam_a"
    cam_dir.mkdir()
    c2 = cam_dir / "C0002.MP4"
    c1 = cam_dir / "C0001.MP4"
    c1.write_bytes(b"a")
    c2.write_bytes(b"b")

    rec_dir = tmp_path / "zoom"
    rec_dir.mkdir()
    later = rec_dir / "alpha.wav"
    earlier = rec_dir / "zeta.wav"
    later.write_bytes(b"x")
    earlier.write_bytes(b"y")
    os.utime(earlier, (1_700_000_100, 1_700_000_100))
    os.utime(later, (1_700_000_200, 1_700_000_200))

    clips = analyze_source_folder(tmp_path)
    tracks = recompute_layout(clips)

    cam_track = next(t for t in tracks if t.role == "camera")
    rec_track = next(t for t in tracks if t.role == "recorder")
    assert [c.name for c in cam_track.clips] == ["C0001.MP4", "C0002.MP4"]
    assert all(c.sort_basis == "filename" for c in cam_track.clips)

    # No sequence digits in alpha.wav / zeta.wav -> sorted by timestamp (mtime).
    assert [c.name for c in rec_track.clips] == ["zeta.wav", "alpha.wav"]
    assert all(c.sort_basis == "timestamp" for c in rec_track.clips)


def test_move_toggle_save_load_and_reset(tmp_path: Path) -> None:
    cam_dir = tmp_path / "cam_a"
    cam_dir.mkdir()
    (cam_dir / "C0001.MP4").write_bytes(b"a")
    (cam_dir / "C0002.MP4").write_bytes(b"b")

    clips = analyze_source_folder(tmp_path)
    assert move_clip(clips, "cam_a/C0002.MP4", -1) is True
    assert move_clip(clips, "cam_a/C0002.MP4", -1) is False

    work_dir = tmp_path / "_studio"
    save_preliminary_order(work_dir, clips)
    reloaded = analyze_source_folder(tmp_path)
    assert [c.name for c in reloaded] == ["C0002.MP4", "C0001.MP4"]
    assert all(c.sort_basis == "manual" for c in reloaded)

    assert toggle_clip_role(reloaded, "cam_a/C0001.MP4") is True
    save_preliminary_order(work_dir, reloaded)
    saved = load_preliminary_order(work_dir)
    assert saved["roles"]["cam_a/C0001.MP4"] == "recorder"

    clear_preliminary_order(work_dir)
    reset = analyze_source_folder(tmp_path)
    assert [c.name for c in reset] == ["C0001.MP4", "C0002.MP4"]
    assert all(c.role == "camera" for c in reset)


def test_locate_groups_respect_preliminary_order_hint(tmp_path: Path) -> None:
    cam_dir = tmp_path / "cam_a"
    cam_dir.mkdir()
    (cam_dir / "C0001.MP4").write_bytes(b"a")
    (cam_dir / "C0002.MP4").write_bytes(b"b")

    clips = analyze_source_folder(tmp_path)
    assert move_clip(clips, "cam_a/C0002.MP4", -1) is True
    save_preliminary_order(tmp_path / "_studio", clips)

    assets = [
        Asset(
            "c1", Path("cam_a/C0001.MP4"), AssetKind.VIDEO, AssetRole.CAMERA,
            None, "cam_a", None, {},
        ),
        Asset(
            "c2", Path("cam_a/C0002.MP4"), AssetKind.VIDEO, AssetRole.CAMERA,
            None, "cam_a", None, {},
        ),
    ]
    hint = _load_order_hint(tmp_path)
    ordered = _groups(assets, order_hint=hint)["cam_a"]
    assert [a.id for a in ordered] == ["c2", "c1"]

    default_ordered = _groups(assets)["cam_a"]
    assert [a.id for a in default_ordered] == ["c1", "c2"]


def test_recompute_layout_scales_tracks_proportionally_to_longest() -> None:
    from studio.slint_gui.preview_timeline import PreviewClip

    clips = [
        PreviewClip("cam/short.mp4", "short.mp4", "camera", "cam", "filename", 0, 0.0, 300.0),
        PreviewClip("rec/long.wav", "long.wav", "recorder", "rec", "filename", 0, 0.0, 1200.0),
    ]
    tracks = recompute_layout(clips)
    cam = next(t for t in tracks if t.role == "camera")
    rec = next(t for t in tracks if t.role == "recorder")

    assert rec.total_duration_s == 1200.0
    assert cam.total_duration_s == 300.0
    assert abs(rec.clips[0].width_frac - 1.0) < 1e-6
    assert abs(rec.trailing_frac - 0.0) < 1e-6
    assert abs(cam.clips[0].width_frac - 0.25) < 1e-6
    assert abs(cam.trailing_frac - 0.75) < 1e-6
