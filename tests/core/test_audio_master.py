"""Real ffmpeg tests for studio audio mastering, censor beep/mute, and music ducking."""

from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from studio.core.audio_master import (
    censor_audio_file,
    find_censor_spans,
    master_audio_file,
    measure_loudness,
    mix_background_music,
    voice_chain_filters,
)
from studio.core.media import probe
from studio.core.settings import (
    LATER_DEFAULTS,
    Settings,
    SettingsError,
    load_settings,
    validate_settings,
)
from studio.core.settings_schema import items as schema_items


@dataclass(frozen=True)
class _Word:
    text: str
    start: float
    end: float


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int = 48000) -> None:
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr[:, None]
    pcm = np.clip(arr, -1.0, 32767.0 / 32768.0)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(arr.shape[1])
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes((pcm * 32768.0).astype("<i2").tobytes())


def _read_wav_f32(path: Path, sample_rate: int = 48000) -> np.ndarray:
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
            "-ar", str(sample_rate), "-ac", "1", "-f", "f32le", "-",
        ],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(res.stdout, dtype="<f4")


def test_audio_master_settings_schema_and_later_defaults() -> None:
    keys = schema_items()
    for dotted in (
        "program.audio_master",
        "program.loudness_lufs",
        "program.censor_audio",
        "program.music_path",
        "program.music_volume_db",
        "reels.censor_audio",
        "reels.music_path",
    ):
        assert dotted in keys
        assert dotted in LATER_DEFAULTS

    s = Settings()
    assert s.program.audio_master == "off"
    assert s.program.censor_audio == "off"
    assert s.reels.censor_audio == "off"

    ok = load_settings([], [
        "program.audio_master=broadcast",
        "program.loudness_lufs=-14",
        "program.censor_audio=beep",
        "reels.censor_audio=mute",
    ])
    assert ok.program.audio_master == "broadcast"
    assert ok.program.loudness_lufs == -14
    assert ok.program.censor_audio == "beep"
    assert ok.reels.censor_audio == "mute"

    with pytest.raises(SettingsError):
        load_settings([], ["program.audio_master=bogus"])
    with pytest.raises(SettingsError):
        load_settings([], ["program.loudness_lufs=-2"])
    with pytest.raises(SettingsError):
        load_settings([], ["program.music_volume_db=5"])
    bad = Settings()
    bad.program.music_path = "a\nb.wav"
    with pytest.raises(SettingsError):
        validate_settings(bad)


def test_voice_chain_profiles() -> None:
    assert voice_chain_filters("off") == []
    assert "highpass=f=80" in voice_chain_filters("natural")
    assert any("equalizer=" in f for f in voice_chain_filters("podcast"))
    assert any("acompressor=" in f for f in voice_chain_filters("broadcast"))
    with pytest.raises(ValueError, match="unknown audio master profile"):
        voice_chain_filters("unknown")


def test_broadcast_master_levels_quiet_and_loud_segments(tmp_path: Path) -> None:
    sr = 48000
    t = np.arange(sr * 3, dtype=np.float64) / sr
    # First 3 s at ~-28 dBFS, next 3 s at ~-6 dBFS (wide dynamic mismatch).
    quiet = (np.sin(2 * np.pi * 220 * t) * 10 ** (-28 / 20)).astype(np.float32)
    loud = (np.sin(2 * np.pi * 330 * t) * 10 ** (-6 / 20)).astype(np.float32)
    signal = np.concatenate([quiet, loud])
    src = tmp_path / "dynamic.wav"
    dst = tmp_path / "mastered.wav"
    _write_wav(src, signal, sr)

    report = master_audio_file(src, dst, profile="broadcast", target_lufs=-14.0)
    assert report["status"] == "mastered"
    measured = measure_loudness(dst, target_lufs=-14.0)
    assert measured is not None
    assert abs(measured["input_i"] - (-14.0)) <= 1.5
    assert measured["input_tp"] <= -0.9  # allow tiny float rounding on -1.0 dBTP


def test_censor_audio_beep_and_mute(tmp_path: Path) -> None:
    sr = 48000
    t = np.arange(sr * 3, dtype=np.float64) / sr
    # 3 seconds of 300 Hz speech proxy
    speech = (np.sin(2 * np.pi * 300 * t) * 0.25).astype(np.float32)
    src = tmp_path / "речь с пробелом.wav"
    _write_wav(src, speech, sr)

    words = [
        _Word("привет", 0.2, 0.7),
        _Word("бляха,", 1.0, 1.8),
        _Word("пока", 2.1, 2.7),
    ]
    spans = find_censor_spans(words, ["бля*"])
    assert len(spans) == 1

    beeped = tmp_path / "beeped.wav"
    censor_audio_file(src, beeped, spans, mode="beep")
    arr = _read_wav_f32(beeped, sr)

    # Inside censored window [1.1, 1.7] dominant frequency MUST be 1000 Hz.
    win = arr[int(1.1 * sr):int(1.7 * sr)]
    freqs = np.fft.rfftfreq(len(win), 1.0 / sr)
    peak_hz = float(freqs[int(np.argmax(np.abs(np.fft.rfft(win))))])
    assert abs(peak_hz - 1000.0) < 5.0

    # Neighboring word [0.25, 0.65] MUST stay 300 Hz untouched.
    neighbor = arr[int(0.25 * sr):int(0.65 * sr)]
    n_freqs = np.fft.rfftfreq(len(neighbor), 1.0 / sr)
    n_peak = float(n_freqs[int(np.argmax(np.abs(np.fft.rfft(neighbor))))])
    assert abs(n_peak - 300.0) < 5.0

    muted = tmp_path / "muted.wav"
    censor_audio_file(src, muted, spans, mode="mute")
    m_arr = _read_wav_f32(muted, sr)
    muted_rms = float(np.sqrt(np.mean(m_arr[int(1.1 * sr):int(1.7 * sr)] ** 2)))
    assert muted_rms < 1e-4


def test_background_music_auto_ducking(tmp_path: Path) -> None:
    sr = 48000
    t = np.arange(sr * 6, dtype=np.float64) / sr
    # Speech ONLY in [0.0..2.0] and [4.0..6.0], silence in [2.0..4.0]
    speech = np.zeros_like(t, dtype=np.float32)
    mask = ((t >= 0.2) & (t <= 1.8)) | ((t >= 4.2) & (t <= 5.8))
    speech[mask] = (np.sin(2 * np.pi * 250 * t[mask]) * 0.45).astype(np.float32)
    # Music bed is a distinct high tone (1500 Hz) so we can measure its exact level via FFT
    music = (np.sin(2 * np.pi * 1500 * t[: sr * 2]) * 0.5).astype(np.float32)

    speech_wav = tmp_path / "speech.wav"
    music_wav = tmp_path / "music.wav"
    out_wav = tmp_path / "mixed.wav"
    _write_wav(speech_wav, speech, sr)
    _write_wav(music_wav, music, sr)

    report = mix_background_music(
        speech_wav, music_wav, out_wav, music_volume_db=-10.0, music_duck_db=-14.0
    )
    assert report["status"] == "mixed"

    mixed = _read_wav_f32(out_wav, sr)

    def _tone_mag(start_s: float, end_s: float, target_hz: float) -> float:
        seg = mixed[int(start_s * sr):int(end_s * sr)]
        freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
        spec = np.abs(np.fft.rfft(seg)) / len(seg)
        idx = int(np.argmin(np.abs(freqs - target_hz)))
        return float(spec[idx])

    music_during_speech = _tone_mag(0.6, 1.6, 1500.0)
    music_during_pause = _tone_mag(2.6, 3.6, 1500.0)
    assert music_during_pause > music_during_speech * 1.5


def test_master_silent_wav_and_mp4_video_copy(tmp_path: Path) -> None:
    silent = tmp_path / "silent.wav"
    _write_wav(silent, np.zeros(48000, dtype=np.float32))
    rep = master_audio_file(silent, tmp_path / "silent_out.wav", profile="off", target_lufs=-14.0)
    assert rep["loudness"]["status"] == "no-audio"

    mp4 = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x112233:s=320x180:r=25:d=2",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(mp4),
        ],
        check=True,
    )
    out_mp4 = tmp_path / "clip_mastered.mp4"
    rep2 = master_audio_file(mp4, out_mp4, profile="podcast", target_lufs=-14.0)
    assert rep2["status"] == "mastered"
    info = probe(out_mp4)
    assert info.video_codec == "h264"
    assert abs(info.duration_s - 2.0) < 0.2
