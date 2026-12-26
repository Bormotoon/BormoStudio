"""Tests for custom .ass subtitle style import, fingerprinting, rendering, and GUI wiring."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from studio.core.caption_styles import (
    CaptionOptions,
    TimedWord,
    build_cues,
    parse_ass_style,
    resolve_caption_ass_style,
    to_styled_ass,
)
from studio.core.project import Asset, AssetKind, AssetRole, Project, stable_fingerprint
from studio.core.settings import (
    LATER_DEFAULTS,
    Settings,
    SettingsError,
    fingerprint_view,
    load_settings,
    validate_settings,
)
from studio.core.settings_schema import items as schema_items
from studio.core.timeline import SourcePlacement, TimeDomain
from studio.core.transcript import Segment, Transcript, Word
from studio.stages.base import StageContext
from studio.stages.reel_render import ReelRenderStage

SAMPLE_ASS = (
    "\ufeff[Script Info]\n"
    "ScriptType: v4.00+\n"
    "PlayResX: 1080\n"
    "PlayResY: 1920\n"
    "WrapStyle: 0\n"
    "ScaledBorderAndShadow: yes\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
    "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
    "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,UnboundedBlack,84,&H0000FFAA,&H00FFFFFF,&H00112233,&H80000000,"
    "-1,0,0,0,100,100,2,0,1,6,3,2,120,120,420,1\n"
    "Style: Highlight,UnboundedBlack,84,&H00FF00AA,&H00FF00AA,&H00000000,&H80000000,"
    "-1,0,0,0,115,115,2,0,1,8,1,2,120,120,420,1\n"
)


def _make_video(path: Path, duration: float = 4.0) -> None:
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=0x223344:s=640x360:r=25:d={duration}",
        "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(path),
    ]
    subprocess.run(cmd, check=True)


def test_caption_ass_style_settings_schema_and_later_defaults() -> None:
    assert "reels.caption_ass_style" in schema_items()
    assert LATER_DEFAULTS["reels.caption_ass_style"] == ""
    s = Settings()
    assert s.reels.caption_ass_style == ""
    assert "caption_ass_style" not in fingerprint_view("reels", s.to_dict()["reels"])
    changed = {**s.to_dict()["reels"], "caption_ass_style": "custom_subtitles.ass"}
    assert fingerprint_view("reels", changed)["caption_ass_style"] == "custom_subtitles.ass"

    with pytest.raises(SettingsError):
        load_settings([], ["reels.caption_ass_style=style.txt"])
    bad_nl = Settings()
    bad_nl.reels.caption_ass_style = "bad\npath.ass"
    with pytest.raises(SettingsError):
        validate_settings(bad_nl)

    ok = load_settings([], ["reels.caption_ass_style=custom_subtitles.ass"])
    assert ok.reels.caption_ass_style == "custom_subtitles.ass"


def test_resolve_caption_ass_style_paths(tmp_path: Path) -> None:
    src = tmp_path / "src"
    work = src / "_studio"
    src.mkdir()
    work.mkdir()
    f_src = src / "from_src.ass"
    f_work = work / "from_work.ass"
    f_src.write_text(SAMPLE_ASS, encoding="utf-8")
    f_work.write_text(SAMPLE_ASS, encoding="utf-8")

    assert resolve_caption_ass_style("", work, src) is None
    assert resolve_caption_ass_style("missing.ass", work, src) is None
    assert resolve_caption_ass_style("from_work.ass", work, src) == f_work
    assert resolve_caption_ass_style("from_src.ass", work, src) == f_src
    assert resolve_caption_ass_style(str(f_src.resolve()), work, src) == f_src.resolve()


def test_parse_ass_style_colors_fonts_highlight_and_scaling(tmp_path: Path) -> None:
    ass_file = tmp_path / "custom стиль.ass"
    ass_file.write_text(SAMPLE_ASS, encoding="utf-8")

    look, res = parse_ass_style(ass_file)
    assert res == (1080, 1920)
    assert look["fontPath"] == "assets/fonts/UnboundedBlack.ttf"
    assert look["customFontName"] == ""
    assert look["fontSizePx"] == 84
    assert look["primaryColor"] == "#AAFF00"
    assert look["outlineColor"] == "#332211"
    assert look["hlEnabled"] is True
    assert look["hlColor"] == "#AA00FF"
    assert look["hlScaleX"] == pytest.approx(115.0)
    assert look["hlScaleY"] == pytest.approx(115.0)
    assert look["backOp"] == pytest.approx(1.0 - 0x80 / 255.0, abs=0.01)

    opts_9_16 = CaptionOptions.from_ass_file(
        ass_file, {"caption_censor": ["бля*"], "caption_highlight": "word"},
        play_res=(1080, 1920),
    )
    opts_16_9 = CaptionOptions.from_ass_file(
        ass_file, {"caption_censor": ["бля*"], "caption_highlight": "word"},
        play_res=(1920, 1080),
    )
    assert opts_16_9.scale == pytest.approx(opts_9_16.scale * 1080 / 1920)

    cues = build_cues([TimedWord("Привет", 0.0, 0.5), TimedWord("бляха", 0.5, 1.0)], opts_9_16)
    assert cues[0].text == "Привет б***а"
    script_9_16 = to_styled_ass(cues, opts_9_16)
    script_16_9 = to_styled_ass(cues, opts_16_9)
    assert "Style: Default,Unbounded Black,84," in script_9_16
    assert "Style: Highlight,Unbounded Black,84," in script_9_16
    assert "&H0000FFAA" in script_9_16
    assert "PlayResX: 1920" in script_16_9
    assert "Style: Default,Unbounded Black,47," in script_16_9  # round(84 * 1080/1920)


def test_parse_ass_style_custom_font_and_missing_default(tmp_path: Path) -> None:
    custom = tmp_path / "sysfont.ass"
    custom.write_text(
        "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,MyCustomFont,48,&H00FFFFFF,&H0000FFFF,&H00000000,&H00000000,"
        "0,0,-1,0,100,100,0,0,1,2,1,2,40,40,60,1\n",
        encoding="utf-8",
    )
    opts = CaptionOptions.from_ass_file(custom, {}, play_res=(1080, 1920))
    assert opts.look["customFontName"] == "MyCustomFont"
    assert opts.look["underline"] is True
    assert opts.look["fontSizePx"] == round(48 * 1920 / 1080)
    script = to_styled_ass([], opts)
    assert "Style: Default,MyCustomFont," in script

    bad = tmp_path / "bad.ass"
    bad.write_text("[Script Info]\nPlayResX: 1080\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Default"):
        parse_ass_style(bad)


def test_reel_render_uses_custom_ass_and_changes_fingerprint(tmp_path: Path) -> None:
    src = tmp_path / "проект с пробелами"
    work = src / "_studio"
    src.mkdir()
    work.mkdir()
    video = src / "камера 1.mp4"
    _make_video(video, duration=4.0)

    ass_path = work / "custom_subtitles.ass"
    ass_path.write_text(SAMPLE_ASS, encoding="utf-8")

    transcript = Transcript(
        source_audio=video,
        language="ru",
        duration=4.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[
            Segment(
                0.2,
                3.4,
                words=(
                    Word("Привет", 0.2, 0.9, 0.99),
                    Word("мир", 1.0, 1.8, 0.99),
                    Word("тест", 1.9, 2.8, 0.99),
                ),
            )
        ],
    )
    tl_dir = work / "stages" / "timeline"
    tl_dir.mkdir(parents=True)
    tl_path = tl_dir / "timeline.json"
    transcript.save(tl_path)

    reels_dir = work / "stages" / "reels"
    reels_dir.mkdir(parents=True)
    moments = [{"candidate_id": "m1", "start": 0.2, "end": 3.2, "title": "Тест", "score": 9.0}]
    moments_path = reels_dir / "moments.json"
    moments_path.write_text(json.dumps(moments, ensure_ascii=False), encoding="utf-8")
    report_path = reels_dir / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "time_domain": TimeDomain.TIMELINE.value,
                "transcript_fingerprint": stable_fingerprint(transcript.to_dict()),
            }
        ),
        encoding="utf-8",
    )

    project = Project(
        source_dir=src,
        work_dir=work,
        assets=[
            Asset(
                "cam1",
                "камера 1.mp4",
                AssetKind.VIDEO,
                AssetRole.CAMERA,
                4.0,
                48000,
                1,
            )
        ],
        placements=[SourcePlacement("cam1", 0.0, 0.0, 4.0, 1.0)],
        outputs={"timeline": [tl_path], "reels": [moments_path, report_path]},
        transcripts={"timeline": tl_path},
    )

    settings = Settings().to_dict()
    settings["reels"].update({
        "enabled": True,
        "render": True,
        "burn_subtitles": True,
        "framing": "source",
        "encoder": "cpu",
        "loudness_lufs": 0.0,
        "covers": False,
        "preview_reel": False,
        "caption_preset": "hormozi",
        "caption_ass_style": "custom_subtitles.ass",
        "caption_highlight": "word",
        "min_score": 0.0,
        "min_duration_s": 1.0,
    })

    stage = ReelRenderStage()
    fp1 = stage.fingerprint(project, settings)

    # Editing the .ass file MUST invalidate the fingerprint.
    ass_path.write_text(SAMPLE_ASS.replace("&H0000FFAA", "&H00123456"), encoding="utf-8")
    fp2 = stage.fingerprint(project, settings)
    assert fp1 != fp2

    # Restore original color and run real ffmpeg render.
    ass_path.write_text(SAMPLE_ASS, encoding="utf-8")
    out = stage.run(StageContext(project=project, settings=settings, work_dir=work))
    render_json = json.loads((work / "stages" / "reel_render" / "render.json").read_text("utf-8"))
    assert len(render_json["reels"]) == 1
    entry = render_json["reels"][0]
    assert entry["outcome"] == "ok"
    assert entry["caption_ass_style"] == str(ass_path)
    assert entry["caption_preset"] == "custom_ass"
    assert (work / "stages" / "reel_render" / "reel-001-captioned.mp4").is_file()

    generated_ass = (work / "stages" / "reel_render" / "reel-001.ass").read_text("utf-8")
    assert "Unbounded Black" in generated_ass
    assert "Style: Highlight," in generated_ass
    assert "&H0000FFAA" in generated_ass
    assert out.artifacts

    # Missing custom .ass style must warn and fall back gracefully to caption_preset.
    missing_settings = {
        **settings,
        "reels": {**settings["reels"], "caption_ass_style": "nonexistent.ass"},
    }
    out_missing = stage.run(StageContext(project=project, settings=missing_settings, work_dir=work))
    assert any("custom ASS style not found" in w for w in out_missing.warnings)
    rj_missing = json.loads((work / "stages" / "reel_render" / "render.json").read_text("utf-8"))
    assert rj_missing["reels"][0]["caption_preset"] == "hormozi"
    assert rj_missing["reels"][0]["caption_ass_style"] is None
