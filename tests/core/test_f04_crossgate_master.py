"""Real ffmpeg tests for F04: 32-bit float WAV Crossgate + audio mastering wiring."""

from __future__ import annotations

import subprocess
from pathlib import Path

from studio.core.project import Project, SourcePlacement
from studio.core.settings import Settings
from studio.stages.sync import SyncStage
from studio.stages.sync_outputs import render_voice_master


def _make_f32_wav(path: Path, expr: str, *, duration_s: float = 2.0, sr: int = 48000) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc='{expr}':s={sr}:d={duration_s}",
            "-c:a",
            "pcm_f32le",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_f04_crossgate_handles_32bit_float_wav_and_render_voice_master(tmp_path: Path) -> None:
    mic_a = tmp_path / "mic_a.wav"
    mic_b = tmp_path / "mic_b.wav"
    # mic_a loud during 0..1s, mic_b has quiet bleed during 0..1s and loud during 1..2s
    _make_f32_wav(mic_a, "if(lt(t,1),0.5*sin(2*PI*300*t),0.04*sin(2*PI*300*t))")
    _make_f32_wav(mic_b, "if(lt(t,1),0.04*sin(2*PI*420*t),0.5*sin(2*PI*420*t))")

    placements = [
        SourcePlacement(asset_id="cam_a", offset_s=0.0, in_s=0.0, duration_s=1.0, k=1.0),
        SourcePlacement(asset_id="cam_b", offset_s=1.0, in_s=0.0, duration_s=1.0, k=1.0),
    ]
    out_wav = tmp_path / "voice-master.wav"
    result = render_voice_master(
        placements,
        {"cam_a": mic_a, "cam_b": mic_b},
        out_wav,
        crossfade_ms=10.0,
        audio_master="podcast",
        target_lufs=-16.0,
        crossgate="on",
        crossgate_db=-18.0,
    )
    assert result.is_file()
    assert result.stat().st_size > 10000


def test_f04_sync_fingerprint_tracks_audio_master_and_loudness(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    project = Project(source_dir=src, work_dir=work)
    stage = SyncStage()

    s1 = Settings().to_dict()
    s2 = Settings().to_dict()
    s2["program"]["audio_master"] = "podcast"
    s2["program"]["loudness_lufs"] = -16.0
    assert stage.fingerprint(project, s1) != stage.fingerprint(project, s2)
