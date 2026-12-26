"""Real ffmpeg tests for Cold Open teaser generation and edited transcript alignment."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from studio.core.media import probe
from studio.core.project import Asset, AssetKind, AssetRole, Project
from studio.core.settings import LATER_DEFAULTS, Settings, SettingsError, load_settings
from studio.core.settings_schema import items as schema_items
from studio.core.timeline import SourcePlacement
from studio.core.transcript import Segment, TimeDomain, Transcript, Word
from studio.stages.base import StageContext
from studio.stages.program import ProgramStage, build_cold_open_ranges, program_edit


def _make_video(path: Path, duration: float = 10.0) -> None:
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=25:d={duration}",
        "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(path),
    ]
    subprocess.run(cmd, check=True)


def test_cold_open_settings_schema_and_later_defaults() -> None:
    keys = schema_items()
    for name in ("cold_open", "cold_open_clips", "cold_open_max_s", "cold_open_bumper"):
        dotted = f"program.{name}"
        assert dotted in keys
        assert dotted in LATER_DEFAULTS
    assert Settings().program.cold_open is False
    ok = load_settings([], [
        "program.cold_open=true",
        "program.cold_open_clips=2",
        "program.cold_open_max_s=15",
    ])
    assert ok.program.cold_open is True
    assert ok.program.cold_open_clips == 2
    assert ok.program.cold_open_max_s == 15.0
    with pytest.raises(SettingsError):
        load_settings([], ["program.cold_open_clips=0"])
    with pytest.raises(SettingsError):
        load_settings([], ["program.cold_open_max_s=-1"])


def test_build_cold_open_ranges_prefers_moments_and_caps_duration(tmp_path: Path) -> None:
    work = tmp_path / "_studio"
    work.mkdir()
    tl_path = work / "timeline.json"
    transcript = Transcript(
        source_audio=tmp_path / "cam.mp4",
        language="ru",
        duration=60.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[
            Segment(1.0, 6.0, words=(Word("Начало", 1.0, 6.0, 0.99),)),
            Segment(20.0, 28.0, words=(Word("Кульминация!", 20.0, 28.0, 0.99),)),
            Segment(40.0, 48.0, words=(Word("Инсайт?", 40.0, 48.0, 0.99),)),
        ],
    )
    transcript.save(tl_path)

    moments_path = work / "moments.json"
    moments_path.write_text(
        json.dumps([
            {"start": 40.0, "end": 55.0, "score": 9.5, "title": "Best"},
            {"start": 20.0, "end": 30.0, "score": 8.0, "title": "Second"},
        ]),
        encoding="utf-8",
    )
    project = Project(
        source_dir=tmp_path,
        work_dir=work,
        transcripts={"timeline": tl_path},
        outputs={"reels": [moments_path]},
    )
    settings = Settings().to_dict()
    settings["program"].update({
        "cold_open": True,
        "cold_open_clips": 2,
        "cold_open_max_s": 10.0,
    })
    ranges = build_cold_open_ranges(project, settings)
    assert len(ranges) == 2
    assert ranges[0].start_s == pytest.approx(40.0)
    assert sum(r.end_s - r.start_s for r in ranges) <= 10.0 + 1e-6

    # Without moments.json, fallback picks punchy transcript segments.
    project_no_reels = Project(
        source_dir=tmp_path,
        work_dir=work,
        transcripts={"timeline": tl_path},
    )
    fb_ranges = build_cold_open_ranges(project_no_reels, settings)
    assert len(fb_ranges) >= 1
    assert sum(r.end_s - r.start_s for r in fb_ranges) <= 10.0 + 1e-6


def test_real_program_render_with_cold_open_increases_duration_and_records_marker(
    tmp_path: Path,
) -> None:
    work = tmp_path / "_studio"
    work.mkdir()
    cam = tmp_path / "cam.mp4"
    _make_video(cam, duration=10.0)
    info = probe(cam)

    tl_path = work / "timeline.json"
    transcript = Transcript(
        source_audio=cam,
        language="ru",
        duration=10.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[
            Segment(0.2, 4.0, words=(Word("Начало", 0.2, 4.0, 0.99),)),
            Segment(6.2, 8.2, words=(Word("Ого!", 6.2, 8.2, 0.99),)),
        ],
    )
    transcript.save(tl_path)

    moments_path = work / "moments.json"
    moments_path.write_text(
        json.dumps([{"start": 6.0, "end": 8.5, "score": 9.8, "title": "Hook"}]),
        encoding="utf-8",
    )
    project = Project(
        source_dir=tmp_path,
        work_dir=work,
        assets=[
            Asset(
                "cam1", "cam.mp4", AssetKind.VIDEO, AssetRole.CAMERA,
                info.duration_s, 48000, 1, manual={"media_info": info.to_dict()},
            )
        ],
        placements=[SourcePlacement("cam1", 0.0, 0.0, info.duration_s, 1.0)],
        transcripts={"timeline": tl_path},
        outputs={"reels": [moments_path]},
    )

    settings = Settings().to_dict()
    settings["program"].update({
        "enabled": True,
        "encoder": "cpu",
        "fps": "25",
        "max_height": 180,
        "cold_open": True,
        "cold_open_clips": 1,
        "cold_open_max_s": 5.0,
    })

    co_ranges = build_cold_open_ranges(project, settings)
    assert len(co_ranges) == 1
    assert co_ranges[0].start_s == pytest.approx(6.0)
    assert co_ranges[0].end_s == pytest.approx(8.5)
    # Main episode EditMap stays strictly monotonic & non-overlapping.
    edit = program_edit(project, settings, 10.0)
    assert len(edit.keep) == 1

    ProgramStage().run(StageContext(project=project, settings=settings, work_dir=work))
    out_mp4 = work / "program" / "program.mp4"
    out_info = probe(out_mp4)
    # Episode (10 s) + Cold Open (2.5 s) = ~12.5 s.
    assert abs(out_info.duration_s - 12.5) < 0.25

    report = json.loads((work / "program" / "render.json").read_text("utf-8"))
    assert report["cold_open"]["enabled"] is True
    assert report["cold_open"]["duration_s"] == pytest.approx(2.5, abs=0.05)
    assert report["cold_open"]["marker"]["kind"] == "cold_open_end"
    assert report["cold_open"]["marker"]["at"] == pytest.approx(2.5, abs=0.05)

    edited = Transcript.load(work / "program" / "program.transcript.json")
    assert abs(edited.duration - 12.5) < 0.25
    assert edited.words[0].text == "Ого!"
    assert edited.words[0].start == pytest.approx(0.2, abs=0.05)
