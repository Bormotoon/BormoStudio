"""Tests for DeliverStage: READY/ folder layout, Cyrillic reel names, NLE links, idempotency."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio.core.project import Project
from studio.core.settings import LATER_DEFAULTS, Settings, SettingsError, load_settings
from studio.core.settings_schema import items as schema_items
from studio.stages.base import GpuUse, StageContext
from studio.stages.deliver import DeliverStage, safe_filename
from studio.stages.worker import stage_registry


def test_deliver_settings_schema_and_validation() -> None:
    assert "deliver.enabled" in schema_items()
    assert "deliver.folder_name" in schema_items()
    assert LATER_DEFAULTS["deliver.enabled"] is True
    assert LATER_DEFAULTS["deliver.folder_name"] == "READY"
    assert Settings().deliver.folder_name == "READY"
    with pytest.raises(SettingsError):
        load_settings([], ["deliver.folder_name=../escape"])


def test_safe_filename_preserves_cyrillic_and_caps_utf8_bytes() -> None:
    name = safe_filename("Почему это работает? Часть 1/2!", max_bytes=80)
    assert "Почему_это_работает" in name
    assert "/" not in name and "?" not in name

    long_cyr = "Очень длинный заголовок на русском языке " * 5
    trimmed = safe_filename(long_cyr, max_bytes=80)
    assert len(trimmed.encode("utf-8")) <= 80
    # Must remain valid UTF-8 with no replacement characters.
    assert "\ufffd" not in trimmed
    assert safe_filename("!!!", fallback="reel") == "reel"


def test_deliver_stage_assembles_clean_ready_folder_and_verifies_nle(tmp_path: Path) -> None:
    assert "deliver" in stage_registry()
    stage = DeliverStage()
    settings = Settings().to_dict()
    assert stage.effective_gpu(settings) is GpuUse.NONE

    src = tmp_path / "Мой Подкаст"
    work = src / "_studio"
    src.mkdir()
    work.mkdir()

    cam_media = src / "cam1.mp4"
    cam_media.write_bytes(b"fake-media")

    # Episode files
    prog_dir = work / "program"
    prog_dir.mkdir()
    prog_mp4 = prog_dir / "program.mp4"
    prog_mp4.write_bytes(b"mp4")
    prog_srt = prog_dir / "program.srt"
    prog_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")

    # NLE files: one valid FCPXML ref, one broken XMEML ref
    exp_dir = work / "export"
    exp_dir.mkdir()
    fcpxml = exp_dir / "Studio.fcpxml"
    fcpxml.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<fcpxml version="1.9"><resources>'
        f'<asset id="r1" src="{cam_media.as_uri()}"/>'
        f'</resources></fcpxml>\n',
        encoding="utf-8",
    )
    xmeml = exp_dir / "Studio.xml"
    xmeml.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xmeml version="4"><file><pathurl>file:///does/not/exist.mp4</pathurl></file></xmeml>\n',
        encoding="utf-8",
    )

    # Reels with duplicate Cyrillic titles to test collision avoidance.
    reel_dir = work / "stages" / "reel_render"
    reel_dir.mkdir(parents=True)
    for stem in ("reel-001", "reel-002"):
        (reel_dir / f"{stem}.mp4").write_bytes(b"reel")
        (reel_dir / f"{stem}-cover.jpg").write_bytes(b"jpg")
        (reel_dir / f"{stem}.txt").write_text("caption", encoding="utf-8")
    (reel_dir / "reels-preview.mp4").write_bytes(b"preview")
    render_json = reel_dir / "render.json"
    render_json.write_text(
        json.dumps(
            {
                "reels": [
                    {
                        "outcome": "ok",
                        "video": "reel-001.mp4",
                        "cover": "reel-001-cover.jpg",
                        "title": "Главный инсайт",
                    },
                    {
                        "outcome": "ok",
                        "video": "reel-002.mp4",
                        "cover": "reel-002-cover.jpg",
                        "title": "Главный инсайт",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Publish pack + thumbnails + text
    pp_dir = work / "stages" / "publish_pack"
    (pp_dir / "thumbnails").mkdir(parents=True)
    pp_md = pp_dir / "publish_pack.md"
    pp_md.write_text("# SEO\n", encoding="utf-8")
    pp_ch = pp_dir / "youtube_chapters.txt"
    pp_ch.write_text("00:00 Intro\n", encoding="utf-8")
    thumb = pp_dir / "thumbnails" / "thumb-01.jpg"
    thumb.write_bytes(b"thumb")

    txt_dir = work / "stages" / "text"
    txt_dir.mkdir(parents=True)
    article = txt_dir / "article.md"
    article.write_text("# Article\n", encoding="utf-8")

    project = Project(
        source_dir=src,
        work_dir=work,
        outputs={
            "program": [prog_mp4],
            "program_subtitles": [prog_srt],
            "export": [fcpxml, xmeml],
            "reel_render": [render_json],
            "publish_pack": [pp_md, pp_ch, thumb],
            "text": [article],
        },
    )

    # Pre-create a stale file in READY/ to verify cleanup.
    ready = src / "READY"
    ready.mkdir()
    stale = ready / "stale_old_file.txt"
    stale.write_text("old", encoding="utf-8")

    out = stage.run(StageContext(project=project, settings=settings, work_dir=work))
    assert not stale.exists()
    assert (ready / "01_Episode" / "Мой_Подкаст_Master.mp4").is_file()
    assert (ready / "01_Episode" / "Мой_Подкаст_Master.srt").is_file()
    assert (ready / "02_Edit_Projects" / "Мой_Подкаст_FinalCut.fcpxml").is_file()
    assert (ready / "02_Edit_Projects" / "Мой_Подкаст_Premiere.xml").is_file()
    assert (ready / "03_Reels" / "01_Главный_инсайт.mp4").is_file()
    assert (ready / "03_Reels" / "02_Главный_инсайт.mp4").is_file()
    assert (ready / "03_Reels" / "00_All_Reels_Preview.mp4").is_file()
    assert (ready / "04_Texts_and_YouTube" / "YouTube_SEO_and_Chapters.md").is_file()
    assert (ready / "04_Texts_and_YouTube" / "YouTube_Chapters.txt").is_file()
    assert (ready / "04_Texts_and_YouTube" / "Article.md").is_file()
    assert (ready / "05_Thumbnails" / "thumb-01.jpg").is_file()
    assert (ready / "MANIFEST.txt").is_file()
    # Broken XMEML ref must be reported as a warning!
    assert any("missing media ref" in w for w in out.warnings)

    # Idempotent re-run succeeds with identical clean structure.
    stage.run(StageContext(project=project, settings=settings, work_dir=work))
    assert (ready / "MANIFEST.txt").is_file()
    # No technical JSON files polluted READY/.
    assert list(ready.rglob("*.json")) == []
