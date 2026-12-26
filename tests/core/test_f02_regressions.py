"""Regression tests for F02: T01, T02, T03, T09, T11."""

from __future__ import annotations

import os
from pathlib import Path

from studio.core.caption_styles import CaptionOptions, TimedWord, build_cues, to_styled_ass
from studio.core.project import Project
from studio.core.settings import Settings
from studio.stages.deliver import DeliverStage
from studio.stages.program import ProgramStage
from studio.stages.reel_render import ReelRenderStage


def test_t01_from_ass_file_with_default_settings_keeps_positive_fontsize(tmp_path: Path) -> None:
    ass_path = tmp_path / "custom.ass"
    ass_path.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,84,&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,4,0,2,40,40,120,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, "
        "MarginL, MarginR, MarginV, Effect, Text\n",
        encoding="utf-8",
    )
    reels = Settings().to_dict()["reels"]
    reels["caption_font_size"] = 0

    words = [
        TimedWord(text="Привет", start=0.0, end=0.5),
        TimedWord(text="мир", start=0.5, end=1.0),
    ]
    opts_916 = CaptionOptions.from_ass_file(ass_path, reels, play_res=(1080, 1920))
    assert opts_916.font_size > 0
    ass_916 = to_styled_ass(build_cues(words, opts_916), opts_916)
    assert ",84," in ass_916

    opts_169 = CaptionOptions.from_ass_file(ass_path, reels, play_res=(1920, 1080))
    ass_169 = to_styled_ass(build_cues(words, opts_169), opts_169)
    assert ",47," in ass_169


def test_t03_reel_render_tracks_hdr_to_sdr_in_keys_and_fingerprint(tmp_path: Path) -> None:
    stage = ReelRenderStage()
    assert "program.hdr_to_sdr" in stage.settings_keys
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    project = Project(source_dir=src, work_dir=work)
    s_auto = Settings().to_dict()
    s_off = Settings().to_dict()
    s_off["program"]["hdr_to_sdr"] = "off"
    assert stage.fingerprint(project, s_auto) != stage.fingerprint(project, s_off)


def test_t09_deliver_fingerprint_changes_on_atomic_replace_and_preserves_dual_fcpxml(
    tmp_path: Path,
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    prog_dir = work / "program"
    prog_dir.mkdir()
    prog_mp4 = prog_dir / "program.mp4"
    prog_mp4.write_bytes(b"version-1")

    exp_dir = work / "export"
    exp_dir.mkdir()
    fc_flat = exp_dir / "Studio.fcpxml"
    fc_mc = exp_dir / "Studio-multicam.fcpxml"
    xml_body = '<?xml version="1.0" encoding="UTF-8"?><fcpxml version="1.10"><resources/></fcpxml>'
    fc_flat.write_text(xml_body, encoding="utf-8")
    fc_mc.write_text(xml_body, encoding="utf-8")

    project = Project(
        source_dir=src,
        work_dir=work,
        outputs={"program": [prog_mp4], "export": [fc_flat, fc_mc]},
    )
    settings = Settings().to_dict()
    stage = DeliverStage()
    fp1 = stage.fingerprint(project, settings)

    tmp_new = prog_dir / "program.mp4.tmp"
    tmp_new.write_bytes(b"version-2-longer-content")
    os.replace(tmp_new, prog_mp4)

    fp2 = stage.fingerprint(project, settings)
    assert fp1 != fp2

    from studio.stages.base import StageContext

    ctx = StageContext(project=project, settings=settings, work_dir=work)
    stage.run(ctx)
    edit_dir = src / "READY" / "02_Edit_Projects"
    files = sorted(p.name for p in edit_dir.iterdir())
    assert any(name.endswith("_FinalCut.fcpxml") for name in files)
    assert any(name.endswith("_FinalCut_Multicam.fcpxml") for name in files)


def test_t11_program_fingerprint_tracks_branding_file_content(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    logo = work / "logo.png"
    logo.write_bytes(b"logo-a")
    project = Project(source_dir=src, work_dir=work)
    settings = Settings().to_dict()
    settings["program"]["watermark_path"] = str(logo)

    stage = ProgramStage()
    fp1 = stage.fingerprint(project, settings)
    logo.write_bytes(b"logo-b-changed")
    fp2 = stage.fingerprint(project, settings)
    assert fp1 != fp2
