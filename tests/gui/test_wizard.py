"""Tests for the dual-mode macOS-style WorkflowWizard (Reels Forge & WhisperSync)."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from studio.core.settings import load_settings
from studio.gui.wizard import WorkflowWizard, prepare_single_video_source


def test_prepare_single_video_source_reuses_solo_folder_and_isolates_shared(
    tmp_path: Path,
) -> None:
    solo_dir = tmp_path / "solo"
    solo_dir.mkdir()
    solo_video = solo_dir / "podcast.mp4"
    solo_video.write_bytes(b"solo")
    assert prepare_single_video_source(solo_video) == solo_dir.resolve()

    shared_dir = tmp_path / "downloads"
    shared_dir.mkdir()
    target = shared_dir / "interview.mp4"
    other = shared_dir / "other.mp4"
    target.write_bytes(b"main")
    other.write_bytes(b"other")

    isolated = prepare_single_video_source(target)
    assert isolated == (shared_dir / "interview_bormostudio").resolve()
    linked = isolated / "interview.mp4"
    assert linked.exists()
    assert linked.read_bytes() == b"main"
    assert not (isolated / "other.mp4").exists()


def test_wizard_reels_mode_saves_validated_forge_settings(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    wizard = WorkflowWizard()
    wizard.set_mode("reels")
    assert wizard.mode == "reels"
    assert wizard.params_stack.currentIndex() == 0

    episode = tmp_path / "ep01.mp4"
    episode.write_bytes(b"fake-video")
    wizard._handle_dropped_path(episode)
    assert wizard.source == tmp_path.resolve()

    wizard.go_next()
    wizard.go_next()
    wizard.reels_count.setValue(7)
    wizard.stories_count.setValue(3)
    wizard.reel_min_s.setValue(25)
    wizard.reel_max_s.setValue(55)
    wizard.reels_layout.setCurrentIndex(wizard.reels_layout.findData("title"))
    wizard.reels_tracking.setChecked(True)
    wizard.reels_burn_subs.setChecked(True)
    wizard.reels_proofread.setChecked(True)
    wizard.reels_article.setChecked(True)
    wizard.go_next()
    assert wizard.stack.currentIndex() == 3
    assert "REELS FORGE" in wizard.summary_badge.text()
    assert wizard.process_button.isEnabled()

    work_dir = tmp_path / "_studio"
    wizard.save(work_dir)
    loaded = load_settings([work_dir / "settings.yaml"])
    assert loaded.reels.enabled is True
    assert loaded.reels.render is True
    assert loaded.reels.reel_count == 7
    assert loaded.reels.story_count == 3
    assert loaded.reels.target_min_s == 25.0
    assert loaded.reels.reel_max_s == 55.0
    assert loaded.reels.layout == "title"
    assert loaded.reels.tracking is True
    assert loaded.reels.burn_subtitles is True
    assert loaded.text.proofread is True
    assert loaded.text.article is True
    assert loaded.sync.mode == "camera"
    assert loaded.roughcut.enabled is False
    wizard.close()


def test_wizard_sync_mode_saves_validated_whispersync_settings(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    shoot = tmp_path / "shoot"
    shoot.mkdir()
    (shoot / "camA.mov").write_bytes(b"v")
    (shoot / "rec.wav").write_bytes(b"a")

    wizard = WorkflowWizard()
    wizard.set_mode("sync")
    assert wizard.mode == "sync"
    assert wizard.params_stack.currentIndex() == 1
    wizard.set_source(shoot)

    wizard.sync_mode.setCurrentIndex(wizard.sync_mode.findData("complex"))
    wizard.sync_enhance.setCurrentIndex(wizard.sync_enhance.findData("denoise"))
    wizard.sync_pause_duck.setChecked(True)
    wizard.sync_roughcut.setChecked(True)
    wizard.sync_roughcut_llm.setChecked(True)
    wizard.sync_speakers.setCurrentIndex(wizard.sync_speakers.findData("cascade"))
    wizard.exp_fcpxml.setChecked(True)
    wizard.exp_xmeml.setChecked(True)
    wizard.exp_otio.setChecked(True)
    wizard.sync_review.setChecked(True)

    work_dir = shoot / "_studio"
    wizard.save(work_dir)
    loaded = load_settings([work_dir / "settings.yaml"])
    assert loaded.sync.mode == "complex"
    assert loaded.sync.voice_enhance == "denoise"
    assert loaded.sync.pause_duck_enabled is True
    assert loaded.roughcut.enabled is True
    assert loaded.roughcut.llm is True
    assert loaded.speakers.method == "cascade"
    assert set(loaded.export.targets) == {"multicam", "xmeml", "otio"}
    assert loaded.program.enabled is True
    wizard.close()
