"""Tests for T11: auto punch-in zoom, Lower Thirds ASS, watermark, and intro/outro branding."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from studio.core.branding import (
    LowerThirdEntry,
    apply_watermark,
    build_lower_thirds_ass,
    burn_ass_overlay,
    compute_punch_in_scales,
    concat_intro_outro,
    escape_ass_text,
    extract_lower_thirds,
    punch_in_crop_filter,
    watermark_overlay_expr,
)
from studio.core.media import probe
from studio.core.project import Asset, AssetRole, Project
from studio.core.settings import Settings, SettingsError, validate_settings
from studio.core.timeline import EditMap, KeepRange, SourcePlacement, TimeDomain
from studio.core.transcript import Segment, Transcript, Word
from studio.stages.base import StageContext
from studio.stages.program import ProgramStage


def _make_video(path: Path, *, duration_s: float = 2.0, color: str = "navy",
                size: str = "320x180", fps: int = 25, with_audio: bool = True,
                draw_box: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={duration_s}",
    ]
    if with_audio:
        cmd.extend([
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s}",
        ])
    vf = "drawbox=x=20:y=20:w=280:h=140:color=yellow@1:t=8" if draw_box else "null"
    cmd.extend(["-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-ar", "48000", "-ac", "2"])
    else:
        cmd.extend(["-an"])
    cmd.extend(["-shortest", str(path)])
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    return path


def _make_png(path: Path, *, color: str = "red", size: str = "64x64") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=0.1",
            "-frames:v", "1", str(path),
        ],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
    return path


def test_compute_punch_in_scales() -> None:
    assert compute_punch_in_scales(["cam1", "cam1", "cam1"], enabled=True, scale=1.12) == [
        1.0, 1.12, 1.0
    ]
    assert compute_punch_in_scales(["cam1", "cam1", "cam2", "cam2"], enabled=True, scale=1.15) == [
        1.0, 1.15, 1.0, 1.15
    ]
    assert compute_punch_in_scales(["cam1", "cam1"], enabled=False, scale=1.12) == [1.0, 1.0]
    assert compute_punch_in_scales([None, None], enabled=True, scale=1.12) == [1.0, 1.0]


def test_punch_in_crop_filter() -> None:
    assert punch_in_crop_filter(1.0, 1920, 1080) == ""
    flt = punch_in_crop_filter(1.12, 1920, 1080)
    assert flt.startswith("crop=")
    assert flt.endswith(",scale=1920:1080")


def test_watermark_overlay_expr_all_corners() -> None:
    assert watermark_overlay_expr("top_left", 16) == "16:16"
    assert watermark_overlay_expr("top_right", 16) == "W-w-16:16"
    assert watermark_overlay_expr("bottom_left", 16) == "16:H-h-16"
    assert watermark_overlay_expr("bottom_right", 16) == "W-w-16:H-h-16"


def test_lower_thirds_extract_and_ass_escaping() -> None:
    edit = EditMap("roughcut", (KeepRange(0.0, 6.0), KeepRange(10.0, 16.0)))
    speakers = {
        "segments": [
            {"speaker": "Иван Петров", "start": 0.5, "end": 3.0},
            {"speaker": "Анна", "start": 1.0, "end": 4.0},
            {"speaker": "unknown", "start": 4.0, "end": 5.0},
            {"speaker": "Иван Петров", "start": 11.0, "end": 13.0},
        ]
    }
    report = {"duration_s": 12.0}
    entries = extract_lower_thirds(
        speakers, edit, report, {"Иван Петров": "Ведущий {pro}"}, duration_s=4.0
    )
    assert len(entries) == 2
    assert entries[0].speaker == "Иван Петров"
    assert entries[0].title == "Ведущий {pro}"
    assert entries[1].start_s >= entries[0].end_s + 0.1 - 1e-6

    ass = build_lower_thirds_ass(entries, 1280, 720)
    assert "PlayResX: 1280" in ass
    assert "Иван Петров" in ass
    assert r"Ведущий \{pro\}" in ass
    assert "\\fad(" in ass
    assert "\\move(" in ass
    assert escape_ass_text("a\\b{c}\nd") == r"a\\b\{c\} d"


def test_settings_validation_branding_bounds() -> None:
    s = Settings()
    s.program.punch_in_scale = 2.5
    with pytest.raises(SettingsError, match="punch_in_scale"):
        validate_settings(s)
    s = Settings()
    s.program.watermark_opacity = 1.5
    with pytest.raises(SettingsError, match="watermark_opacity"):
        validate_settings(s)
    s = Settings()
    s.program.watermark_position = "center"
    with pytest.raises(SettingsError, match="watermark_position"):
        validate_settings(s)
    s = Settings()
    s.reels.watermark_path = "bad\npath.png"
    with pytest.raises(SettingsError, match="reels.watermark_path"):
        validate_settings(s)


def test_real_ffmpeg_lower_thirds_and_watermark(tmp_path: Path) -> None:
    src = _make_video(tmp_path / "камера 'тест'.mp4", duration_s=3.0, size="320x180", fps=25)
    ass_path = tmp_path / "плашки 'тест'.ass"
    ass_path.write_text(
        build_lower_thirds_ass(
            [LowerThirdEntry("Иван", "Архитектор", 0.2, 2.5)], 320, 180
        ),
        encoding="utf-8",
    )
    lt_out = tmp_path / "lt.mp4"
    burn_ass_overlay(src, ass_path, lt_out, encoder="cpu")
    info_lt = probe(lt_out)
    assert info_lt.width == 320 and info_lt.height == 180
    assert abs(info_lt.duration_s - 3.0) < 0.2

    logo = _make_png(tmp_path / "logo.png", color="lime", size="48x48")
    wm_out = tmp_path / "wm.mp4"
    apply_watermark(lt_out, logo, wm_out, position="top_right", opacity=0.9, encoder="cpu")
    info_wm = probe(wm_out)
    assert info_wm.audio_codec is not None
    assert abs(info_wm.duration_s - 3.0) < 0.2


def test_real_ffmpeg_concat_intro_silent_and_outro(tmp_path: Path) -> None:
    intro = _make_video(tmp_path / "intro.mp4", duration_s=1.0, color="blue", with_audio=False)
    main = _make_video(tmp_path / "main.mp4", duration_s=2.0, color="green", with_audio=True)
    outro = _make_video(tmp_path / "outro.mp4", duration_s=1.0, color="red", with_audio=False)
    out = tmp_path / "branded.mp4"
    res = concat_intro_outro(
        main, out, intro_path=intro, outro_path=outro,
        width=320, height=180, fps="25", encoder="cpu",
    )
    assert abs(res["intro_duration_s"] - 1.0) < 0.15
    assert abs(res["outro_duration_s"] - 1.0) < 0.15
    info = probe(out)
    assert info.audio_codec is not None
    assert abs(info.duration_s - 4.0) < 0.25


def test_program_stage_punch_in_and_intro_shift(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    work_dir = tmp_path / "work"
    cam = _make_video(src_dir / "cam1.mp4", duration_s=6.0, size="320x180", fps=25, draw_box=True)
    intro = _make_video(src_dir / "intro.mp4", duration_s=1.0, color="purple", with_audio=False)
    cam_info = probe(cam)

    tl_path = work_dir / "transcripts" / "timeline.json"
    Transcript(
        source_audio=cam,
        language="ru",
        duration=6.0,
        segments=[
            Segment(0.2, 2.0, words=(Word("Привет", 0.2, 1.0, 0.99), Word("мир", 1.1, 1.8, 0.99))),
            Segment(3.2, 5.2, words=(Word("Второй", 3.2, 4.0, 0.99), Word("блок", 4.1, 5.0, 0.99))),
        ],
        time_domain=TimeDomain.TIMELINE,
    ).save(tl_path)

    edit_path = work_dir / "roughcut" / "edit.json"
    edit_path.parent.mkdir(parents=True, exist_ok=True)
    edit_path.write_text(
        json.dumps(
            {"mode": "cut", "keep": [{"start": 0.0, "end": 2.2}, {"start": 3.0, "end": 5.5}]}
        ),
        encoding="utf-8",
    )

    project = Project(
        source_dir=src_dir,
        work_dir=work_dir,
        assets=[
            Asset(
                id="cam1",
                path=Path("cam1.mp4"),
                kind="video",
                role=AssetRole.CAMERA,
                group_id="A",
                manual={"media_info": cam_info.to_dict()},
            )
        ],
        placements=[
            SourcePlacement(asset_id="cam1", in_s=0.0, offset_s=0.0, duration_s=6.0, k=1.0)
        ],
        transcripts={"timeline": tl_path},
        outputs={"roughcut": [edit_path]},
    )
    settings = Settings()
    settings.program.enabled = True
    settings.program.encoder = "cpu"
    settings.program.fps = "25"
    settings.program.max_height = 0
    settings.program.auto_punch_in = True
    settings.program.punch_in_scale = 1.15
    settings.program.intro_path = str(intro)
    ctx = StageContext(project=project, settings=settings.to_dict(), work_dir=work_dir)
    out = ProgramStage().run(ctx)

    report_path = out.project_changes["outputs"]["program_report"][0]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["punch_in_scales"] == [1.0, 1.15]
    assert report["branding"]["intro_duration_s"] > 0.8

    edited = Transcript.load(out.project_changes["transcripts"]["edited"])
    first_word_start = edited.words[0].start
    assert first_word_start >= 1.0  # shifted by intro duration (~1.0 s)
