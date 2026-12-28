"""Tests for Audio-Only processing mode (preset, diarization fallback, delivery, GUI)."""

from __future__ import annotations

import json
from pathlib import Path

from studio.core.presets import list_presets, load_preset
from studio.core.project import Asset, AssetKind, AssetRole, Project
from studio.core.settings import Settings, load_settings
from studio.core.timeline import TimeDomain
from studio.core.transcript import Segment, Transcript, Word
from studio.stages.base import StageContext
from studio.stages.deliver import DeliverStage
from studio.stages.speakers import diarization_sources


def test_audio_only_preset_exists_and_validates() -> None:
    assert "audio-only" in list_presets()
    data = load_preset("audio-only")
    assert data["sync"]["mode"] == "auto"
    assert data["speakers"]["method"] == "pyannote"
    assert data["roughcut"]["enabled"] is False
    assert data["program"]["enabled"] is False
    assert data["text"]["proofread"] is True
    assert data["text"]["article"] is True
    assert data["reels"]["enabled"] is True
    assert data["reels"]["render"] is False
    assert data["reels"]["layout"] == "audiogram"
    assert data["publish"]["enabled"] is True
    assert data["publish"]["thumbnails"] is False
    assert data["deliver"]["enabled"] is True

    overrides = [
        f"{section}.{key}={json.dumps(val)}"
        for section, fields in data.items()
        for key, val in fields.items()
    ]
    validated = load_settings([], overrides)
    assert validated.speakers.method == "pyannote"
    assert validated.text.proofread is True
    assert validated.text.article is True
    assert validated.publish.enabled is True
    assert validated.publish.thumbnails is False


def test_diarization_sources_falls_back_to_identity_placement_for_single_audio(
    tmp_path: Path,
) -> None:
    src = tmp_path / "audio_ep"
    src.mkdir()
    audio = src / "ep.mp3"
    audio.write_bytes(b"mp3")
    asset = Asset(
        id="rec_1",
        path=Path("ep.mp3"),
        kind=AssetKind.AUDIO,
        role=AssetRole.RECORDER,
        manual={"media_info": {"duration_s": 120.5}},
    )
    project = Project(source_dir=src, work_dir=src / "_studio", assets=[asset], placements=[])
    transcript = Transcript(
        source_audio=audio,
        language="ru",
        duration=120.5,
        segments=[Segment(0.0, 2.0, (Word("привет", 0.0, 2.0, 0.99),))],
        time_domain=TimeDomain.TIMELINE,
        metadata={"source_asset_id": "rec_1"},
    )
    sources = diarization_sources(project, transcript)
    assert len(sources) == 1
    asset_id, placement, intervals = sources[0]
    assert asset_id == "rec_1"
    assert placement.offset_s == 0.0
    assert placement.duration_s == 120.5
    assert intervals == [(0.0, 120.5)]


def test_deliver_stage_collects_audio_only_outputs_to_custom_folder(tmp_path: Path) -> None:
    src = tmp_path / "ep"
    work = src / "_studio"
    out_desktop = tmp_path / "Desktop" / "pos-21 - end27"
    src.mkdir()
    work.mkdir()

    # Raw timeline transcript
    tl_dir = work / "stages" / "timeline"
    tl_dir.mkdir(parents=True)
    tl_path = tl_dir / "timeline.json"
    Transcript(
        source_audio=src / "ep.mp3",
        language="ru",
        duration=10.0,
        segments=[Segment(0.0, 2.0, (Word("Привет", 0.0, 2.0, 0.99),))],
        time_domain=TimeDomain.TIMELINE,
    ).save(tl_path)

    # Diarization
    sp_dir = work / "stages" / "speakers"
    sp_dir.mkdir(parents=True)
    diar_path = sp_dir / "diarization.json"
    diar_path.write_text(
        '[{"start": 0.0, "end": 2.0, "speaker": "SPEAKER_00"}]\n', encoding="utf-8"
    )

    # Text (proofread + article)
    txt_dir = work / "stages" / "text"
    txt_dir.mkdir(parents=True)
    pr_json = txt_dir / "proofread.json"
    pr_json.write_text("{}", encoding="utf-8")
    pr_srt = txt_dir / "proofread.srt"
    pr_srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nПривет\n", encoding="utf-8")
    pr_rep = txt_dir / "proofread-report.json"
    pr_rep.write_text("{}", encoding="utf-8")
    art_md = txt_dir / "article.md"
    art_md.write_text("# Статья\n", encoding="utf-8")
    art_json = txt_dir / "article.json"
    art_json.write_text("{}", encoding="utf-8")

    # Reels moments (no video render)
    reels_dir = work / "stages" / "reels"
    reels_dir.mkdir(parents=True)
    moments_json = reels_dir / "moments.json"
    moments_json.write_text("[]\n", encoding="utf-8")
    reels_md = reels_dir / "reels_summary.md"
    reels_md.write_text("# Reels\n", encoding="utf-8")
    reels_rep = reels_dir / "report.json"
    reels_rep.write_text("{}", encoding="utf-8")

    # Publish pack
    pp_dir = work / "stages" / "publish_pack"
    pp_dir.mkdir(parents=True)
    pp_md = pp_dir / "publish_pack.md"
    pp_md.write_text("# SEO\n", encoding="utf-8")
    pp_ch = pp_dir / "youtube_chapters.txt"
    pp_ch.write_text("00:00 Вступление\n", encoding="utf-8")
    pp_json = pp_dir / "publish_pack.json"
    pp_json.write_text("{}", encoding="utf-8")

    project = Project(
        source_dir=src,
        work_dir=work,
        transcripts={"timeline": tl_path, "proofread": pr_json},
        outputs={
            "speakers": [diar_path],
            "text": [pr_json, pr_srt, pr_rep, art_md, art_json],
            "reels": [moments_json, reels_md, reels_rep],
            "publish_pack": [pp_md, pp_ch, pp_json],
        },
    )
    settings = Settings().to_dict()
    settings["deliver"]["folder_name"] = str(out_desktop)

    DeliverStage().run(StageContext(project=project, settings=settings, work_dir=work))

    texts = out_desktop / "04_Texts_and_YouTube"
    assert (texts / "01_Whisper" / "transcript.whisper.json").is_file()
    assert (texts / "01_Whisper" / "transcript.whisper.srt").is_file()
    assert (texts / "01_Whisper" / "diarization.json").is_file()
    assert (texts / "02_Proofread" / "transcript.proofread.srt").is_file()
    assert (texts / "02_Proofread" / "transcript.proofread.json").is_file()
    assert (texts / "02_Proofread" / "proofread_report.json").is_file()
    assert (texts / "Article.md").is_file()
    assert (texts / "Article.json").is_file()
    assert (texts / "Reels_Moments.md").is_file()
    assert (texts / "Reels_Moments.json").is_file()
    assert (texts / "Reels_Report.json").is_file()
    assert (texts / "YouTube_SEO_and_Chapters.md").is_file()
    assert (texts / "YouTube_Chapters.txt").is_file()
    assert (texts / "Publish_Pack.json").is_file()
    assert (out_desktop / "MANIFEST.txt").is_file()


def test_publish_pack_does_not_evict_llm_via_arbiter_render_lease() -> None:
    from studio.stages.runner import _stage_arbiter_profile

    assert _stage_arbiter_profile(
        "publish_pack", {"publish": {"enabled": True, "chapters": True, "social_posts": True}}
    ) is None
