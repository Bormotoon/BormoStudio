"""Focused tests for F15 and F16 Slint GUI features."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from studio.core import profiles
from studio.core.project import Asset, AssetKind, AssetRole, Project, SourcePlacement
from studio.core.transcript import Segment, Transcript, Word
from studio.slint_gui.i18n import TRANSLATIONS


def test_f15_f16_i18n_keys_synced_ru_en_and_slint() -> None:
    ru_keys = set(TRANSLATIONS["ru"].keys())
    en_keys = set(TRANSLATIONS["en"].keys())
    assert ru_keys == en_keys, f"RU/EN mismatch: {ru_keys ^ en_keys}"

    slint_text = (
        Path(__file__).resolve().parents[2] / "studio" / "slint_gui" / "ui" / "i18n.slint"
    ).read_text(encoding="utf-8")
    required = (
        "all-badge", "all-title", "out-episode-label", "out-nle-label",
        "out-reels-label", "out-publish-label", "profiles-title",
        "mod-denoise-fast-title", "mod-mossformer-title", "mod-dub-title",
        "btn-install-recommended", "timeline-result-title",
        "edit-text-title", "btn-cut-seg", "btn-keep-seg", "btn-make-reel",
    )
    for key in required:
        assert key in slint_text, f"missing i18n.slint key: {key}"


def test_f15_f16_controller_all_mode_profiles_timeline_and_edit_by_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    os.environ.setdefault("SLINT_BACKEND", "winit-software")
    from studio.slint_gui.controller import StudioController, load_slint_ui

    profiles_dir = tmp_path / "profiles"
    monkeypatch.setattr(profiles, "profiles_dir", lambda _base=None: profiles_dir)

    ui_module, window = load_slint_ui()
    ctrl = StudioController(ui_module, window)
    try:
        # (a) Unified mode "all" + build_changes()
        window.mode = "all"
        window.out_episode = True
        window.out_nle = True
        window.out_reels = True
        window.out_publish = True
        changes = ctrl.build_changes()
        assert changes["program"]["enabled"] is True
        assert changes["reels"]["enabled"] is True
        assert changes["publish"]["enabled"] is True
        assert changes["deliver"]["enabled"] is True
        assert len(changes["export"]["targets"]) >= 1  # type: ignore[arg-type]

        # (b) Module cards include denoise_fast, mossformer, dub
        mod_names = {str(m.name) for m in window.modules}
        assert {"denoise_fast", "mossformer", "dub"}.issubset(mod_names)

        # (c) Save & apply Show Profile
        src = tmp_path / "show"
        work = src / "_studio"
        work.mkdir(parents=True)
        ctrl.source = src
        window.has_source = True
        ctrl._save_show_profile("Demo Show")
        assert "demo-show" in [str(s) for s in window.show_profiles]
        (work / "settings.yaml").write_text("sync:\n  mode: auto\n", encoding="utf-8")
        ctrl._apply_show_profile("demo-show")
        assert (work / "settings.yaml").is_file()

        # (d) Result timeline + search + cut override + custom moment
        tx_dir = work / "stages" / "timeline"
        tx_dir.mkdir(parents=True)
        tx_path = tx_dir / "transcript.json"
        tx = Transcript(
            source_audio=str(src / "cam.mp4"),
            language="ru",
            duration=12.0,
            segments=[
                Segment(0.0, 5.0, words=[Word("Секрет", 0.0, 2.0), Word("роста", 2.0, 5.0)]),
                Segment(5.0, 12.0, words=[Word("Второй", 5.0, 8.0), Word("пример", 8.0, 12.0)]),
            ],
        )
        tx.save(tx_path)
        sync_dir = work / "stages" / "sync"
        sync_dir.mkdir(parents=True)
        (sync_dir / "verify.json").write_text(
            json.dumps({"clips": {"cam-a": {"max_drift_ms": 3.5}}}),
            encoding="utf-8",
        )
        project = Project(
            source_dir=src,
            work_dir=work,
            assets=[
                Asset("cam-a", Path("cam.mp4"), AssetKind.VIDEO, AssetRole.CAMERA)
            ],
            placements=[
                SourcePlacement("cam-a", 0.0, 0.0, 12.0, 1.0)
            ],
            transcripts={"timeline": tx_path},
        )
        ctrl._refresh_result_timeline_and_transcript(project)
        assert len(window.result_timeline_tracks) == 1
        assert len(window.transcript_segments) == 2

        ctrl._search_transcript("роста")
        assert len(window.transcript_segments) >= 1

        ctrl._toggle_transcript_cut(0, True)
        ov_path = work / "edit-overrides.json"
        assert ov_path.is_file()
        assert json.loads(ov_path.read_text(encoding="utf-8"))["manual_cuts"]

        ctrl._create_reel_from_segment(1)
        cm_path = work / "custom_moments.json"
        assert cm_path.is_file()
        assert len(json.loads(cm_path.read_text(encoding="utf-8"))) == 1
    finally:
        ctrl.cleanup()
