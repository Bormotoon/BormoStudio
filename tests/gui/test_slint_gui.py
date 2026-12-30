"""Comprehensive tests for the Slint-only BormoStudio desktop UI."""

from __future__ import annotations

from pathlib import Path

import pytest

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


def test_polling_stays_alive_while_pending_jobs_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(StudioController, "_rescan_llm_async", lambda self: None)
    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    try:
        ctrl._pending_jobs = 1
        ctrl._start_polling()
        ctrl._drain_events()
        assert ctrl._poll_timer.running is True

        ctrl._events.put(("job_done", None))
        ctrl._drain_events()
        assert ctrl._pending_jobs == 0
        assert ctrl._poll_timer.running is False
    finally:
        ctrl.cleanup()


def test_ui_prefs_migration_from_legacy_dir(tmp_path: Path) -> None:
    import json

    from studio.slint_gui.i18n import PREFS_PATH, load_ui_prefs

    assert "bormostudio" in str(PREFS_PATH).lower()
    legacy = tmp_path / "legacy" / "ui_prefs.json"
    current = tmp_path / "new" / "ui_prefs.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"lang": "en", "dark_mode": True}), encoding="utf-8")

    loaded = load_ui_prefs(path=current, legacy_path=legacy)
    assert loaded["lang"] == "en"
    assert loaded["dark_mode"] is True
    assert current.is_file()
    assert json.loads(current.read_text(encoding="utf-8"))["lang"] == "en"


def test_pick_native_paths_cross_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import sys

    from studio.slint_gui import controller

    def _fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in {"osascript", "powershell", "zenity"} else None

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="/tmp/video1.mp4\n", stderr="")

    monkeypatch.setattr(controller.shutil, "which", _fake_which)
    monkeypatch.setattr(controller.subprocess, "run", _fake_run)

    for platform in ("darwin", "win32", "linux"):
        monkeypatch.setattr(sys, "platform", platform)
        assert controller._pick_native_paths(select_folder=False, multiple=True) == [
            "/tmp/video1.mp4"
        ]


def test_slint_sync_ambience_saved_to_settings(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    try:
        win.mode = "multicam"
        ctrl._apply_manual_path(str(tmp_path))
        win.sync_ambience = True
        ctrl._update_summary()
        assert "Эмбиент" in win.summary_text or "Ambience" in win.summary_text
        changes = ctrl.build_changes()
        assert changes["sync"]["ambience"] is True
        save_settings(tmp_path / "_studio", changes)
        loaded = load_settings([tmp_path / "_studio" / "settings.yaml"])
        assert loaded.sync.ambience is True
        ctrl._load_project_settings(tmp_path / "_studio")
        assert win.sync_ambience is True
    finally:
        ctrl.cleanup()


def test_slint_youtube_fetch_command_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    launched: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        ctrl, "_launch_subprocess", lambda cmd, *, kind: launched.append((cmd, kind))
    )
    try:
        # Invalid URL rejected cleanly.
        ctrl._fetch_youtube("not-a-url")
        assert not launched
        assert win.status_hint != ""

        url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        ctrl._fetch_youtube(url)
        assert len(launched) == 1
        cmd, kind = launched[0]
        assert kind == "fetch"
        assert "fetch" in cmd and url in cmd and "--json" in cmd
    finally:
        ctrl.cleanup()


def test_slint_typed_settings_rows_and_validation_error(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    try:
        ctrl._apply_manual_path(str(tmp_path))
        ctrl._filter_settings("all", "")
        by_key = {row.key: row for row in win.settings_rows}

        assert by_key["text.proofread"].kind == "bool"
        assert by_key["sync.mode"].kind == "choice"
        assert "complex" in list(by_key["sync.mode"].choices)
        assert by_key["sync.strategy"].kind == "number"
        assert by_key["sync.strategy"].range_hint == "[1 .. 3]"
        assert by_key["export.targets"].kind == "text"
        assert "multicam" in by_key["export.targets"].range_hint

        # Choice update applies cleanly.
        ctrl._update_setting_choice("sync.mode", "complex")
        assert ctrl._edited_settings["sync.mode"] == "complex"

        # Optional int field (llm.n_gpu_layers: default None) accepts numeric string.
        ctrl._update_setting_text("llm.n_gpu_layers", "32")
        assert ctrl._edited_settings["llm.n_gpu_layers"] == 32

        # Out-of-range value produces error message on row and status.
        ctrl._update_setting_text("sync.strategy", "99")
        assert "sync.strategy" in win.settings_status
        ctrl._filter_settings("all", "sync.strategy")
        strat_row = next(r for r in win.settings_rows if r.key == "sync.strategy")
        assert strat_row.error_msg != ""

        # Saving while _setting_errors is non-empty must be blocked.
        settings_yaml = tmp_path / "_studio" / "settings.yaml"
        ctrl._save_all_settings()
        assert not settings_yaml.exists()
        assert "sync.strategy" in win.settings_status
    finally:
        ctrl.cleanup()


def test_slint_modules_panel_lists_all_recipes_and_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from studio.modules.manager import module_names

    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    launched: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        ctrl, "_launch_subprocess", lambda cmd, *, kind: launched.append((cmd, kind))
    )
    try:
        ctrl._refresh_modules_panel()
        names = [row.name for row in win.modules]
        assert set(names) == set(module_names())
        assert {"vision", "diarization", "youtube", "separator"}.issubset(names)

        ctrl._install_module("separator")
        assert len(launched) == 1
        cmd, kind = launched[0]
        assert kind == "module"
        assert "modules" in cmd and "install" in cmd and "separator" in cmd and "--events" in cmd
        sep_row = next(r for r in win.modules if r.name == "separator")
        assert sep_row.busy is True

        # Completing installation clears busy flag.
        ctrl._on_process_finished(0, "module")
        sep_row_after = next(r for r in win.modules if r.name == "separator")
        assert sep_row_after.busy is False
    finally:
        ctrl.cleanup()


def test_i18n_ru_en_and_slint_keys_are_in_sync() -> None:
    import re

    from studio.slint_gui.i18n import TRANSLATIONS

    slint_path = Path(__file__).resolve().parents[2] / "studio" / "slint_gui" / "ui" / "i18n.slint"
    text = slint_path.read_text(encoding="utf-8")
    slint_keys = {
        match.replace("-", "_")
        for match in re.findall(r"in-out\s+property\s+<string>\s+([a-z0-9-]+)\s*:", text)
        if match != "lang"
    }
    ru_keys = set(TRANSLATIONS["ru"].keys())
    en_keys = set(TRANSLATIONS["en"].keys())
    assert slint_keys == ru_keys, (
        f"RU mismatch: missing={slint_keys - ru_keys}, extra={ru_keys - slint_keys}"
    )
    assert slint_keys == en_keys, (
        f"EN mismatch: missing={slint_keys - en_keys}, extra={en_keys - slint_keys}"
    )


def test_slint_roughcut_review_toggles_cut_and_previews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from studio.core.project import Artifact, ArtifactStatus, Project, StageManifest
    from studio.core.timeline import TimeDomain
    from studio.core.transcript import Transcript
    from studio.stages import roughcut

    studio_dir = tmp_path / "_studio"
    edit_dir = studio_dir / "stages" / "roughcut"
    edit_dir.mkdir(parents=True)
    edit_file = edit_dir / "edit.json"
    cut = roughcut.Cut(
        start=2.0, end=5.0, reason="pause", accepted=True, confidence=0.92, note="long gap"
    )
    roughcut.EditList("cut", (), (cut,), ()).save(edit_file)
    tx_path = studio_dir / "stages" / "timeline" / "transcript.json"
    tx_path.parent.mkdir(parents=True)
    Transcript(tmp_path / "audio.wav", "en", 10.0, [], time_domain=TimeDomain.TIMELINE).save(
        tx_path
    )
    manifest_path = studio_dir / "manifests" / "roughcut.json"
    manifest_path.parent.mkdir(parents=True)
    StageManifest(
        stage="roughcut",
        fingerprint="fp",
        inputs={},
        artifacts=[Artifact("stages/roughcut/edit.json", "0" * 64, edit_file.stat().st_size)],
        status=ArtifactStatus.OK,
        producer_version="test",
    ).save(manifest_path)
    project = Project(
        tmp_path,
        studio_dir,
        transcripts={"timeline": tx_path},
        outputs={"roughcut": [edit_file]},
    )
    project.save(studio_dir / "project.json")

    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    opened: list[Path] = []
    launched: list[tuple[list[str], str]] = []
    monkeypatch.setattr(ctrl, "_open_path_cross_platform", lambda p: opened.append(p))
    monkeypatch.setattr(
        ctrl, "_launch_subprocess", lambda cmd, *, kind: launched.append((cmd, kind))
    )
    monkeypatch.setattr(
        "studio.core.preview.render_preview",
        lambda _proj, _ranges, out: (out, "test"),
    )
    try:
        ctrl.source = tmp_path
        ctrl._load_review_cuts(studio_dir)
        assert len(win.cuts) == 1
        assert win.cuts[0].accepted is True

        ctrl._toggle_cut_accepted(cut.id, False)
        assert win.cuts[0].accepted is False

        ctrl._preview_cut_audio(cut.id)
        assert len(opened) == 1 and opened[0].suffix == ".wav"

        ctrl._build_proxy_preview()
        assert len(launched) == 1 and launched[0][1] == "preview"
        assert "preview" in launched[0][0]
    finally:
        ctrl.cleanup()


def test_slint_recorder_tracks_and_speaker_cameras_editing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from studio.core.project import Asset, AssetKind, AssetRole, Project, RecorderTrack

    studio_dir = tmp_path / "_studio"
    studio_dir.mkdir(parents=True)
    rec = tmp_path / "rec.wav"
    rec.write_bytes(b"wav")
    project = Project(
        tmp_path,
        studio_dir,
        assets=[
            Asset(
                "rec1",
                rec,
                AssetKind.AUDIO,
                AssetRole.RECORDER,
                manual={"media_info": {"audio_channels": 2}},
            )
        ],
        recorder_tracks=[RecorderTrack("rec1", (0,), speaker="Host", enabled=True)],
        speaker_cameras={"Host": "cam_a"},
    )
    project.save(studio_dir / "project.json")
    import json

    diar_dir = studio_dir / "stages" / "speakers"
    diar_dir.mkdir(parents=True, exist_ok=True)
    (diar_dir / "diarization.json").write_text(
        json.dumps([
            {"start": 0.0, "end": 1.0, "speaker": "unknown"},
            {"start": 1.0, "end": 2.0, "speaker": "overlap"},
            {"start": 2.0, "end": 3.0, "speaker": "SPEAKER_01"},
        ]),
        encoding="utf-8",
    )

    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    launched: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        ctrl, "_launch_subprocess", lambda cmd, *, kind: launched.append((cmd, kind))
    )
    try:
        ctrl.source = tmp_path
        ctrl._load_tracks_and_cameras(studio_dir)
        assert len(win.recorder_tracks) == 1
        assert win.recorder_tracks[0].speaker == "Host"
        speaker_names = [row.speaker for row in win.speaker_cameras]
        assert "SPEAKER_01" in speaker_names
        assert "unknown" not in speaker_names
        assert "overlap" not in speaker_names
        host_row = next(row for row in win.speaker_cameras if row.speaker == "Host")
        assert host_row.camera == "cam_a"

        ctrl._update_track("rec1", "0", "Alice", False)
        reloaded = Project.load(studio_dir / "project.json")
        assert reloaded.recorder_tracks[0].speaker == "Alice"
        assert reloaded.recorder_tracks[0].enabled is False

        ctrl._update_speaker_camera("Host", "cam_b")
        reloaded = Project.load(studio_dir / "project.json")
        assert reloaded.speaker_cameras["Host"] == "cam_b"

        ctrl._auto_bind_cameras()
        assert len(launched) == 1 and launched[0][1] == "cameras"
        assert "cameras" in launched[0][0] and "--auto" in launched[0][0]
    finally:
        ctrl.cleanup()


def test_slint_tools_autotune_doctor_and_subtitle_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import webbrowser

    ui_mod, win = load_slint_ui()
    ctrl = StudioController(ui_mod, win, prefs_path=tmp_path / "ui_prefs.json")
    launched: list[tuple[list[str], str]] = []
    opened_urls: list[str] = []
    monkeypatch.setattr(
        ctrl, "_launch_subprocess", lambda cmd, *, kind: launched.append((cmd, kind))
    )
    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    try:
        ctrl.source = tmp_path
        studio_dir = tmp_path / "_studio"
        studio_dir.mkdir(parents=True, exist_ok=True)
        (studio_dir / "tuning.json").write_text(
            json.dumps({
                "schema_version": 1,
                "recommendations": {"transcribe": {"batch_size": 4}},
            }),
            encoding="utf-8",
        )

        ctrl._run_autotune()
        assert launched[-1][1] == "tune" and "tune" in launched[-1][0]
        ctrl._on_process_finished(0, "tune")
        assert win.has_tuning_result is True
        assert "batch_size" in str(win.tuning_summary)
        ctrl._apply_tuning()
        loaded = load_settings([studio_dir / "settings.yaml"])
        assert loaded.transcribe.batch_size == 4

        ctrl._open_subtitle_editor()
        assert len(opened_urls) == 1 and "subtitles.html" in opened_urls[0]

        ctrl._run_doctor()
        assert launched[-1][1] == "doctor" and "doctor" in launched[-1][0]
    finally:
        ctrl.cleanup()


def test_summarize_project_surfaces_review_and_sync_verify_warnings(tmp_path: Path) -> None:
    import json

    from studio.core.project import Project
    from studio.slint_gui.controller import StudioController, load_slint_ui

    ui_module, window = load_slint_ui()
    ctrl = StudioController(ui_module, window)
    try:
        studio_dir = tmp_path / "_studio"
        studio_dir.mkdir(parents=True)
        project = Project(tmp_path, studio_dir)
        project.save(studio_dir / "project.json")
        (studio_dir / "report.json").write_text(
            json.dumps({"review": [{"camera": "camA", "status": "check_sync"}]}),
            encoding="utf-8",
        )
        verify_dir = studio_dir / "stages" / "sync"
        verify_dir.mkdir(parents=True)
        (verify_dir / "verify.json").write_text(
            json.dumps({
                "clips": [{"name": "camB.mp4", "status": "inconclusive", "shift_ms": 42.5}],
            }),
            encoding="utf-8",
        )
        summary = ctrl._summarize_project(tmp_path, 0)
        assert summary.startswith("⚠")
        assert "camA" in summary
        assert "camB.mp4" in summary
        assert "+42.5 ms" in summary
    finally:
        ctrl.cleanup()


def test_open_export_folder_prefers_reel_render_in_clips_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from studio.slint_gui import controller

    ui_module, window = load_slint_ui()
    ctrl = controller.StudioController(ui_module, window)
    try:
        reels_dir = tmp_path / "_studio" / "stages" / "reel_render"
        reels_dir.mkdir(parents=True)
        ctrl.source = tmp_path
        ctrl.workflow = "clips"
        opened: list[list[str]] = []
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(controller.shutil, "which", lambda name: "/usr/bin/xdg-open")
        monkeypatch.setattr(controller.subprocess, "Popen", lambda cmd: opened.append(cmd))
        ctrl._open_export_folder()
        assert opened == [["/usr/bin/xdg-open", str(reels_dir)]]
    finally:
        ctrl.cleanup()


def test_parse_dropped_paths_and_all_mode_single_file_and_gpu_selection(
    tmp_path: Path,
) -> None:
    import slint

    from studio.core.proc import gpu_device_env
    from studio.slint_gui.controller import parse_dropped_paths

    video = tmp_path / "POS-21 - Results pf 2026.mov"
    video.write_bytes(b"mov-data")
    sibling = tmp_path / "other_video.mov"
    sibling.write_bytes(b"other-data")

    # file:// URI with %20 spaces parses cleanly, while relative timeline clip paths are ignored
    uri = f"file://{video.as_posix().replace(' ', '%20')}\nrelative/clip.mp4\n"
    assert parse_dropped_paths(uri) == [video.resolve()]
    assert parse_dropped_paths("cam_a/clip1.mp4") == []

    # gpu_device_env respects explicit device_spec ("0", "1", "cpu")
    env_gpu0 = gpu_device_env({"CUDA_VISIBLE_DEVICES": "1"}, device_spec="0")
    assert env_gpu0["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert env_gpu0["CUDA_VISIBLE_DEVICES"] == "0"
    env_cpu = gpu_device_env({"CUDA_VISIBLE_DEVICES": "0"}, device_spec="cpu")
    assert env_cpu["CUDA_VISIBLE_DEVICES"] == ""

    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)
    try:
        # Auto mode labels in RU have plain descriptions and no cryptic "NLE"
        assert "NLE" not in win.I18n.out_nle_label
        assert win.I18n.out_nle_desc != ""
        assert win.I18n.out_episode_desc != ""

        # Drag-and-drop a single file in "all" mode creates isolated workspace & moves to Step 1
        win.mode = "all"
        win.wizard_step = 0
        dt = slint.DataTransfer()
        dt.plain_text = uri
        assert ctrl._can_drop_external(dt) is True
        ctrl._drop_external_files(dt)
        assert win.wizard_step == 1
        assert win.has_source is True
        assert len(ctrl.batch_queue) == 1
        assert ctrl.batch_queue[0].source_path == video.resolve()
        # Isolated workspace since sibling exists
        assert ctrl.batch_queue[0].workspace != tmp_path

        # GPU selection persists and propagates to build_changes() + settings.yaml
        ctrl._select_compute_gpu("cpu")
        assert win.compute_gpu == "cpu"
        win.out_episode = False
        win.out_nle = False
        win.out_reels = False
        win.out_publish = False
        changes = ctrl.build_changes()
        assert changes["compute"]["gpu"] == "cpu"
        assert changes["compute"]["allow_cpu"] is True
        assert changes["transcribe"]["device"] == "cpu"
        assert changes["roughcut"]["enabled"] is False
        save_settings(ctrl.batch_queue[0].workspace / "_studio", changes)
        loaded = load_settings([ctrl.batch_queue[0].workspace / "_studio" / "settings.yaml"])
        assert loaded.compute.gpu == "cpu"
    finally:
        ctrl.cleanup()


def test_slint_quick_settings_wizard_screen_and_persistence(tmp_path: Path) -> None:
    ui_mod, win = load_slint_ui()
    prefs = tmp_path / "ui_prefs.json"
    ctrl = StudioController(ui_mod, win, prefs_path=prefs)
    try:
        # Defaults: cut pauses (>1.0s), retakes on, fillers off, delete + marker ("cut")
        assert win.quick_cut_pauses is True
        assert win.quick_pause_min_ds == 10
        assert win.quick_cut_fillers is False
        assert win.quick_cut_retakes is True
        assert win.quick_cut_action == "cut"

        # Configure Quick Settings on wizard step 2
        win.mode = "multicam"
        ctrl._apply_manual_path(str(tmp_path))
        win.wizard_step = 2
        win.quick_cut_pauses = True
        win.quick_pause_min_ds = 15  # 1.5s
        win.quick_cut_fillers = True
        win.quick_cut_retakes = False
        win.quick_cut_action = "disable"

        changes = ctrl.build_changes()
        assert changes["roughcut"]["enabled"] is True
        assert changes["roughcut"]["mode"] == "disable"
        assert changes["roughcut"]["cut_pauses"] is True
        assert changes["roughcut"]["pause_min_s"] == 1.5
        assert changes["roughcut"]["cut_fillers"] is True
        assert changes["roughcut"]["detect_retakes"] is False
        assert changes["export"]["markers"] == "cuts"

        # Persist and reload into UI properties
        save_settings(tmp_path / "_studio", changes)
        loaded = load_settings([tmp_path / "_studio" / "settings.yaml"])
        assert loaded.roughcut.mode == "disable"
        assert loaded.roughcut.pause_min_s == 1.5
        assert loaded.roughcut.cut_fillers is True
        assert loaded.roughcut.detect_retakes is False

        win.quick_pause_min_ds = 10
        win.quick_cut_fillers = False
        win.quick_cut_retakes = True
        win.quick_cut_action = "cut"
        ctrl._load_project_settings(tmp_path / "_studio")
        assert win.quick_pause_min_ds == 15
        assert win.quick_cut_fillers is True
        assert win.quick_cut_retakes is False
        assert win.quick_cut_action == "disable"

        # Summary text includes quick cut description
        ctrl._update_summary()
        assert "1.5" in win.summary_text
        assert "ohs/ahs" in win.summary_text
    finally:
        ctrl.cleanup()
