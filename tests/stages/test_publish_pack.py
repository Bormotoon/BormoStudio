"""Tests for publish_pack stage, YouTube chapters, prompts, and real thumbnail scoring."""

from __future__ import annotations

import json
import subprocess
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

import pytest

from studio.core.project import Asset, AssetKind, AssetRole, Project
from studio.core.settings import Settings, SettingsError, load_settings
from studio.core.settings_schema import items as schema_items
from studio.core.thumbnails import extract_thumbnails
from studio.core.transcript import Segment, TimeDomain, Transcript, Word
from studio.llm.schemas import PUBLISH_PACK_FALLBACK_SCHEMA, PUBLISH_PACK_SCHEMA
from studio.stages.base import GpuUse, StageContext
from studio.stages.publish_pack import (
    PublishPackStage,
    build_markdown,
    build_youtube_chapters_txt,
    format_timestamp,
    normalize_chapters,
)
from studio.stages.runner import _STAGE_ARBITER_PROFILES
from studio.stages.worker import stage_registry


def _make_mixed_sharpness_video(path: Path) -> None:
    """Create a 3 s video: 0–1 s black, 1–2 s heavily blurred, 2–3 s crisp checkerboard."""
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=1",
        "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=1,gblur=sigma=18",
        "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=1",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        str(path),
    ]
    subprocess.run(cmd, check=True)


def test_publish_settings_schema_and_validation() -> None:
    keys = schema_items()
    for field_name in (
        "enabled", "chapters", "social_posts", "thumbnails", "thumbnail_count", "prompt_language"
    ):
        assert f"publish.{field_name}" in keys
    assert Settings().publish.enabled is False
    ok = load_settings([], ["publish.enabled=true", "publish.thumbnail_count=4"])
    assert ok.publish.enabled is True
    assert ok.publish.thumbnail_count == 4
    with pytest.raises(SettingsError):
        load_settings([], ["publish.thumbnail_count=0"])
    with pytest.raises(SettingsError):
        load_settings([], ["publish.thumbnail_count=99"])


def test_publish_prompts_and_schemas() -> None:
    for lang in ("ru", "en"):
        text = (
            files("studio.resources") / "prompts" / lang / "publish_pack_default.txt"
        ).read_text(encoding="utf-8")
        for placeholder in ("{duration_s}", "{language}", "{moments_summary}", "{transcript}"):
            assert placeholder in text

    for schema in (PUBLISH_PACK_SCHEMA, PUBLISH_PACK_FALLBACK_SCHEMA):
        dumped = json.dumps(schema)
        assert "$ref" not in dumped
        assert "oneOf" not in dumped
        assert "anyOf" not in dumped


def test_normalize_chapters_enforces_monotonic_bounds_and_zero_start() -> None:
    raw = [
        {"start_s": 999.0, "title": "Fabricated past end"},
        {"start_s": -5.0, "title": "Negative"},
        {"start_s": 45.0, "title": "Topic B"},
        {"start_s": 5.0, "title": "Intro"},
        {"start_s": 48.0, "title": "Too close to Topic B"},
        {"start_s": 120.0, "title": "Outro"},
    ]
    chapters = normalize_chapters(raw, duration_s=180.0, min_gap_s=10.0)
    assert [c["start_s"] for c in chapters] == [0.0, 45.0, 120.0]
    assert [c["timestamp"] for c in chapters] == ["00:00", "00:45", "02:00"]
    assert format_timestamp(3725) == "01:02:05"
    txt = build_youtube_chapters_txt(chapters)
    assert txt.startswith("00:00 Intro\n00:45 Topic B\n02:00 Outro\n")
    empty = normalize_chapters([], duration_s=60.0, default_intro="Start")
    assert empty == [{"start_s": 0.0, "timestamp": "00:00", "title": "Start"}]


def test_real_thumbnails_reject_black_and_rank_sharp_first(tmp_path: Path) -> None:
    video = tmp_path / "mixed.mp4"
    _make_mixed_sharpness_video(video)
    thumbs = extract_thumbnails(
        video,
        tmp_path / "thumbs",
        count=1,
        candidates_s=[0.5, 1.5, 2.5],
        duration_s=3.0,
    )
    assert len(thumbs) == 1
    assert thumbs[0]["at_s"] == pytest.approx(2.5, abs=0.05)
    assert (tmp_path / "thumbs" / thumbs[0]["file"]).is_file()


def test_publish_pack_stage_contract_and_fallback(tmp_path: Path) -> None:
    assert "publish_pack" in stage_registry()
    assert "publish_pack" in _STAGE_ARBITER_PROFILES

    stage = PublishPackStage()
    settings = Settings().to_dict()
    assert stage.effective_gpu(settings) is GpuUse.NONE
    settings["publish"]["enabled"] = True
    assert stage.effective_gpu(settings) is GpuUse.LLM

    work = tmp_path / "_studio"
    work.mkdir()
    video = tmp_path / "cam.mp4"
    _make_mixed_sharpness_video(video)

    tl_path = work / "timeline.json"
    transcript = Transcript(
        source_audio=video,
        language="ru",
        duration=3.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[Segment(0.1, 2.9, words=(Word("Привет", 0.1, 0.9, 0.99),))],
    )
    transcript.save(tl_path)

    project = Project(
        source_dir=tmp_path,
        work_dir=work,
        assets=[Asset("cam1", "cam.mp4", AssetKind.VIDEO, AssetRole.CAMERA, 3.0, 48000, 1)],
        transcripts={"timeline": tl_path},
    )

    assert stage.decide(project, Settings().to_dict()).kind == "skip"
    assert stage.decide(project, settings).kind == "run"

    settings["publish"]["thumbnail_count"] = 2
    with patch(
        "studio.stages.publish_pack._call_llm_publish_pack",
        side_effect=RuntimeError("llm offline"),
    ):
        out = stage.run(StageContext(project=project, settings=settings, work_dir=work))

    assert out.warnings and "fallback" in out.warnings[0]
    pp_dir = work / "stages" / "publish_pack"
    assert (pp_dir / "publish_pack.json").is_file()
    assert (pp_dir / "publish_pack.md").is_file()
    assert (pp_dir / "youtube_chapters.txt").is_file()
    pack = json.loads((pp_dir / "publish_pack.json").read_text("utf-8"))
    assert pack["chapters"][0]["timestamp"] == "00:00"
    assert pack["thumbnails"]
    md = build_markdown(pack)
    assert "# Publish Pack" in md
