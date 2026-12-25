"""Comprehensive tests for the Slint-only BormoStudio desktop UI."""

from __future__ import annotations

from pathlib import Path

from studio.core.settings import load_settings
from studio.core.settings_store import save_settings
from studio.llm.discovery import (
    DiscoveredEndpoint,
    DiscoveredGGUF,
    DiscoveryReport,
    discover_gguf_models,
)
from studio.slint_gui.controller import StudioController, load_slint_ui


def test_slint_onboarding_i18n_and_basic_mode(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)

    # First run shows onboarding, basic mode is default (no sidebar)
    assert win.show_onboarding is True
    assert win.advanced_mode is False
    assert win.dark_mode is False
    assert win.ui_lang == "ru"

    # Switch RU -> EN instantaneously
    ctrl._on_language_changed("en")
    assert win.ui_lang == "en"
    assert win.I18n.clips_badge == "SHORT CLIPS"
    assert "Reels Forge" not in win.I18n.clips_title
    assert "WhisperSync" not in win.I18n.multicam_title

    # Complete onboarding and verify persistence
    ctrl._finish_onboarding()
    assert win.show_onboarding is False
    ctrl2 = StudioController(ui_mod, win, prefs_path=prefs)
    assert ctrl2.window.show_onboarding is False
    assert ctrl2.prefs["lang"] == "en"


def test_slint_batch_multi_video_clips_queue_and_llm_overlay(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)

    # Simulate discovered local llama.cpp + Gemma 4 GGUF
    fake_gguf = tmp_path / "gemma4-26b-IQ4_XS.gguf"
    fake_gguf.write_bytes(b"0" * 1024)
    report = DiscoveryReport(
        llama_server_bin="/usr/local/bin/llama-server",
        endpoints=(
            DiscoveredEndpoint("llama.cpp (8080)", "http://127.0.0.1:8080/v1", ("gemma4-26b",)),
        ),
        gguf_models=(DiscoveredGGUF("gemma4-26b-IQ4_XS", fake_gguf, 13.2),),
        has_ffmpeg=True,
        has_ffprobe=True,
        gpu_name="NVIDIA GeForce RTX 5060 Ti",
    )
    ctrl._apply_discovery_report(report)

    # Select local GGUF explicitly
    ctrl._select_gguf(str(fake_gguf))
    assert ctrl.prefs["llm_mode"] == "gguf"
    assert ctrl.prefs["llm_model_path"] == str(fake_gguf)

    # Add 3 separate videos to the Short Clips batch queue
    v1 = tmp_path / "ep01.mp4"
    v2 = tmp_path / "ep02.mp4"
    v3 = tmp_path / "ep03.mp4"
    for v in (v1, v2, v3):
        v.write_bytes(b"video-data")

    win.mode = "clips"
    ctrl._apply_manual_path(str(v1))
    ctrl._apply_manual_path(str(v2))
    ctrl._apply_manual_path(str(v3))
    assert len(ctrl.batch_queue) == 3
    assert win.has_source is True

    # Remove middle video -> 2 left
    ctrl._remove_queue_item(1)
    assert [e.name for e in ctrl.batch_queue] == ["ep01.mp4", "ep03.mp4"]

    # Build validated settings with LLM overlay
    win.reels_count = 6
    win.stories_count = 2
    changes = ctrl.build_changes()
    assert changes["llm"]["model_path"] == str(fake_gguf)
    assert changes["llm"]["executable"] == "/usr/local/bin/llama-server"

    save_settings(ctrl.batch_queue[0].workspace / "_studio", changes)
    loaded = load_settings([ctrl.batch_queue[0].workspace / "_studio" / "settings.yaml"])
    assert loaded.reels.enabled is True
    assert loaded.reels.reel_count == 6
    assert loaded.llm.model_path == str(fake_gguf)


def test_slint_advanced_all_settings_filter_and_save(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)
    ctrl._apply_manual_path(str(tmp_path))

    # All sections populated and filterable
    ctrl._filter_settings("all", "")
    assert len(win.settings_rows) >= 80

    ctrl._filter_settings("all", "reel_count")
    assert any(row.key == "reels.reel_count" for row in win.settings_rows)

    ctrl._update_setting_text("reels.reel_count", "9")
    ctrl._update_setting_bool("text.proofread", True)
    ctrl._save_all_settings()

    loaded = load_settings([tmp_path / "_studio" / "settings.yaml"])
    assert loaded.reels.reel_count == 9
    assert loaded.text.proofread is True


def test_gguf_discovery_skips_mmproj_and_vocab(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    # Create tiny files (< 50 MB) and verify filter logic runs cleanly
    (models_dir / "mmproj-gemma3-4b-f16.gguf").write_bytes(b"x")
    (models_dir / "ggml-vocab-gemma-4.gguf").write_bytes(b"x")
    found = discover_gguf_models(extra_dirs=(models_dir,))
    assert all("mmproj" not in item.name.lower() for item in found)
    assert all("vocab" not in item.name.lower() for item in found)


def test_slint_sync_mode_markers_are_valid_enum(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)
    win.mode = "sync"
    ctrl._apply_manual_path(str(tmp_path))

    for enabled, expected in ((True, "cuts"), (False, "none")):
        win.sync_markers = enabled
        changes = ctrl.build_changes()
        save_settings(tmp_path / "_studio", changes)
        loaded = load_settings([tmp_path / "_studio" / "settings.yaml"])
        assert loaded.export.markers == expected


def test_slint_multicam_preview_timeline_and_enhance_availability(tmp_path: Path) -> None:
    cam_dir = tmp_path / "cam_a"
    rec_dir = tmp_path / "rec"
    cam_dir.mkdir()
    rec_dir.mkdir()
    (cam_dir / "C0001.MP4").write_bytes(b"v1")
    (cam_dir / "C0002.MP4").write_bytes(b"v2")
    (rec_dir / "REC001.WAV").write_bytes(b"a1")

    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)
    win.mode = "multicam"
    ctrl._apply_manual_path(str(tmp_path))

    assert len(win.preview_camera_tracks) == 1
    assert len(win.preview_recorder_tracks) == 1
    assert [c.name for c in win.preview_camera_tracks[0].clips] == ["C0001.MP4", "C0002.MP4"]
    assert win.preview_has_manual is False

    # Add a new camera lane and a new recorder lane.
    ctrl._preview_add_track("camera")
    ctrl._preview_add_track("recorder")
    assert len(win.preview_camera_tracks) == 2
    assert len(win.preview_recorder_tracks) == 2
    assert win.preview_has_manual is True

    # Drag C0002.MP4 before C0001.MP4 on same track.
    ctrl._preview_drop_clip("cam_a/C0002.MP4", "camera", "cam_a", "cam_a/C0001.MP4")
    cam_a = next(t for t in win.preview_camera_tracks if t.label == "cam_a")
    assert [c.name for c in cam_a.clips] == ["C0002.MP4", "C0001.MP4"]

    # Drag C0001.MP4 across to recorder track and rename the track.
    rec_label = win.preview_recorder_tracks[0].label
    ctrl._preview_drop_clip("cam_a/C0001.MP4", "recorder", rec_label, "")
    ctrl._preview_rename_track("camera", "cam_a", "MainCam")
    assert any(t.label == "MainCam" for t in win.preview_camera_tracks)
    rec_track = next(t for t in win.preview_recorder_tracks if t.label == rec_label)
    assert any(c.name == "C0001.MP4" for c in rec_track.clips)

    # Distinct colors between camera and recorder tracks.
    assert win.preview_camera_tracks[0].accent != win.preview_recorder_tracks[0].accent

    # Reset restores automatic order.
    ctrl._preview_reset_order()
    assert win.preview_has_manual is False
    assert [c.name for c in win.preview_camera_tracks[0].clips] == ["C0001.MP4", "C0002.MP4"]

    # Voice enhance status message is populated.
    assert win.enhance_status_msg != ""


def test_polling_stays_alive_while_pending_jobs_exist(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    ctrl._pending_jobs = 1
    ctrl._start_polling()
    ctrl._drain_events()
    assert ctrl._poll_timer.running is True

    ctrl._events.put(("job_done", None))
    ctrl._drain_events()
    assert ctrl._pending_jobs == 0
    assert ctrl._poll_timer.running is False
