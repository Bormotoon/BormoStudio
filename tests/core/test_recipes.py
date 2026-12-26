"""Tests for Drop Anything recipe detection, bstudio auto CLI, and one-button GUI mode."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio.cli.main import main as cli_main
from studio.core.recipes import (
    ALL_OUTPUT_KINDS,
    detect_recipe,
    parse_only_outputs,
    recipe_settings_overlay,
)
from studio.core.settings import load_settings


def test_detect_recipe_all_three_scenarios_and_ignores_internal_dirs(tmp_path: Path) -> None:
    # Audio podcast
    pod = tmp_path / "pod"
    pod.mkdir()
    (pod / "ep.wav").write_bytes(b"wav")
    (pod / "_studio").mkdir()
    (pod / "_studio" / "fake.mp4").write_bytes(b"ignore")
    (pod / "READY").mkdir()
    (pod / "READY" / "out.mp4").write_bytes(b"ignore")
    r_audio = detect_recipe([pod])
    assert r_audio.id == "audio_podcast"
    assert r_audio.video_count == 0
    assert r_audio.audio_count == 1

    # Solo video
    solo = tmp_path / "solo"
    solo.mkdir()
    (solo / "cam.mp4").write_bytes(b"mp4")
    r_solo = detect_recipe([solo])
    assert r_solo.id == "solo_video"
    assert r_solo.video_count == 1

    # URL
    r_url = detect_recipe(["https://youtube.com/watch?v=abc"])
    assert r_url.id == "solo_video"
    assert r_url.is_url is True

    # Multicam (2 videos)
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "camA.mp4").write_bytes(b"mp4")
    (mc / "camB.mov").write_bytes(b"mov")
    r_mc = detect_recipe([mc])
    assert r_mc.id == "multicam_studio"
    assert r_mc.video_count == 2

    # Multicam (1 video + 1 recorder)
    hybrid = tmp_path / "hybrid"
    hybrid.mkdir()
    (hybrid / "cam.mp4").write_bytes(b"mp4")
    (hybrid / "zoom.wav").write_bytes(b"wav")
    r_hyb = detect_recipe([hybrid])
    assert r_hyb.id == "multicam_studio"


def test_parse_only_outputs_and_overlay_validates_against_settings(tmp_path: Path) -> None:
    assert parse_only_outputs("") == ALL_OUTPUT_KINDS
    assert parse_only_outputs("reels, publish") == frozenset({"reels", "publish"})
    with pytest.raises(ValueError, match="unknown output kinds"):
        parse_only_outputs("reels,bogus")

    (tmp_path / "a.mp4").write_bytes(b"mp4")
    (tmp_path / "b.wav").write_bytes(b"wav")
    recipe = detect_recipe([tmp_path])
    overlay = recipe_settings_overlay(recipe)
    assert overlay["program"]["enabled"] is True
    assert overlay["reels"]["enabled"] is True
    assert overlay["reels"]["render"] is True
    assert overlay["publish"]["enabled"] is True
    assert overlay["deliver"]["enabled"] is True
    assert overlay["export"]["targets"]

    # Every key/value produced by the overlay must pass strict Settings validation.
    overrides = [
        f"{section}.{key}={json.dumps(val)}"
        for section, fields in overlay.items()
        for key, val in fields.items()
    ]
    validated = load_settings([], overrides)
    assert validated.program.enabled is True
    assert validated.publish.enabled is True
    assert validated.deliver.enabled is True


def test_cli_auto_dry_run_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "cam1.mp4").write_bytes(b"mp4")
    (tmp_path / "rec.wav").write_bytes(b"wav")
    code = cli_main([
        "auto", str(tmp_path), "--only-outputs", "episode,reels,publish", "--dry-run", "--json"
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["recipe"]["id"] == "multicam_studio"
    assert payload["settings_overlay"]["program"]["enabled"] is True
    assert payload["settings_overlay"]["reels"]["render"] is True
    assert payload["settings_overlay"]["publish"]["enabled"] is True
    assert payload["settings_overlay"]["deliver"]["enabled"] is True
    assert payload["settings_overlay"]["export"]["targets"] == []
