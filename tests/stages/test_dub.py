"""Tests for T21: DubStage contract and real ffmpeg WAV slot assembly."""

from __future__ import annotations

import subprocess
from pathlib import Path

from studio.core.media import probe
from studio.core.project import Project
from studio.core.settings import Settings
from studio.stages.dub import DubClip, DubStage, assemble_dub_track


def test_dub_stage_disabled_by_default(tmp_path: Path) -> None:
    project = Project(source_dir=tmp_path, work_dir=tmp_path / "_studio", assets=[], placements=[])
    stage = DubStage()
    assert stage.decide(project, Settings().to_dict()).kind.value == "skip"

    s = Settings()
    s.dub.enabled = True
    s.dub.target_language = ""
    assert stage.decide(project, s.to_dict()).kind.value == "blocked"


def test_assemble_dub_track_real_ffmpeg(tmp_path: Path) -> None:
    c1 = tmp_path / "c1.wav"
    c2 = tmp_path / "c2.wav"
    for path, freq, dur in ((c1, 440, 1.0), (c2, 880, 0.8)):
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-y",
                "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={dur}",
                "-c:a", "pcm_s16le", "-ac", "1", str(path),
            ],
            capture_output=True, text=True, check=False,
        )
        assert res.returncode == 0, res.stderr

    out = tmp_path / "dub_en.wav"
    assemble_dub_track(
        [DubClip(c1, 0.5, 1.3), DubClip(c2, 2.0, 3.0)],
        total_duration_s=4.0,
        output_wav=out,
    )
    info = probe(out)
    assert info.audio_channels == 2
    assert info.audio_sample_rate == 48000
    assert abs(info.duration_s - 4.0) < 0.1
