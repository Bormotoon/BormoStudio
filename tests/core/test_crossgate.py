"""Tests for multitrack Crossgate bleed suppression and mouth/breath artifact detection."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from studio.core.audio_spans import Span
from studio.core.crossgate import (
    apply_crossgate_to_tracks,
    apply_crossgate_wav_files,
    classify_mouth_noise,
    detect_mouth_noise_cuts,
)
from studio.core.settings import LATER_DEFAULTS, Settings, SettingsError, load_settings
from studio.core.settings_schema import items as schema_items
from studio.core.transcript import Segment, TimeDomain, Transcript, Word
from studio.stages.roughcut import build_edit_list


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


def _rms_db(arr: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(np.asarray(arr, dtype=np.float64) ** 2)))
    return 20.0 * np.log10(max(rms, 1e-12))


def test_crossgate_settings_schema_and_later_defaults() -> None:
    keys = schema_items()
    for dotted in ("sync.crossgate", "sync.crossgate_db", "roughcut.clean_mouth_noise"):
        assert dotted in keys
        assert dotted in LATER_DEFAULTS
    s = Settings()
    assert s.sync.crossgate == "auto"
    assert s.sync.crossgate_db == -15.0
    assert s.roughcut.clean_mouth_noise is False

    ok = load_settings([], [
        'sync.crossgate="on"',
        "sync.crossgate_db=-18",
        "roughcut.clean_mouth_noise=true",
    ])
    assert ok.sync.crossgate == "on"
    assert ok.sync.crossgate_db == -18
    assert ok.roughcut.clean_mouth_noise is True

    with pytest.raises(SettingsError):
        load_settings([], ["sync.crossgate=invalid"])
    with pytest.raises(SettingsError):
        load_settings([], ["sync.crossgate_db=3"])


def test_crossgate_reduces_bleed_and_preserves_overlap() -> None:
    sr = 48000
    dur_s = 6.0
    t = np.arange(int(sr * dur_s), dtype=np.float64) / sr

    voice_a = np.zeros_like(t, dtype=np.float32)
    voice_b = np.zeros_like(t, dtype=np.float32)
    # [0..2]: A speaks alone; [2..4]: overlap (both speak); [4..6]: B speaks alone.
    voice_a[t < 4.0] = (np.sin(2 * np.pi * 260 * t[t < 4.0]) * 0.4).astype(np.float32)
    voice_b[t >= 2.0] = (np.sin(2 * np.pi * 340 * t[t >= 2.0]) * 0.4).astype(np.float32)

    bleed_gain = 10.0 ** (-12.0 / 20.0)
    mic_a = voice_a + bleed_gain * voice_b
    mic_b = voice_b + bleed_gain * voice_a

    gated = apply_crossgate_to_tracks(
        {"mic_a": mic_a, "mic_b": mic_b},
        sr,
        duck_db=-15.0,
        margin_db=6.0,
    )

    # Mic B bleed during A-only segment [0.6..1.8] must drop by >= 12 dB.
    before_b_bleed = _rms_db(mic_b[int(0.6 * sr):int(1.8 * sr)])
    after_b_bleed = _rms_db(gated["mic_b"][int(0.6 * sr):int(1.8 * sr)])
    assert before_b_bleed - after_b_bleed >= 12.0

    # Active mic A during A-only segment stays untouched (~0 dB change).
    assert abs(_rms_db(gated["mic_a"][int(0.6 * sr):int(1.8 * sr)])
               - _rms_db(mic_a[int(0.6 * sr):int(1.8 * sr)])) < 0.5

    # Overlap [2.6..3.8]: BOTH mics stay at 0 dB (no dropouts!).
    assert abs(_rms_db(gated["mic_a"][int(2.6 * sr):int(3.8 * sr)])
               - _rms_db(mic_a[int(2.6 * sr):int(3.8 * sr)])) < 0.5
    assert abs(_rms_db(gated["mic_b"][int(2.6 * sr):int(3.8 * sr)])
               - _rms_db(mic_b[int(2.6 * sr):int(3.8 * sr)])) < 0.5

    # Single track is returned untouched.
    single = apply_crossgate_to_tracks({"only": mic_a}, sr)
    assert np.allclose(single["only"], mic_a)


def test_crossgate_wav_files_roundtrip(tmp_path: Path) -> None:
    sr = 48000
    t = np.arange(sr * 2, dtype=np.float64) / sr
    mic_a = (np.sin(2 * np.pi * 240 * t) * 0.4).astype(np.float32)
    mic_b = mic_a * float(10.0 ** (-12.0 / 20.0))
    pa = tmp_path / "спикер А.wav"
    pb = tmp_path / "спикер Б.wav"
    _write_wav(pa, mic_a, sr)
    _write_wav(pb, mic_b, sr)

    out = apply_crossgate_wav_files({"a": pa, "b": pb}, tmp_path / "out", duck_db=-15.0)
    assert out["a"].is_file() and out["b"].is_file()


def test_mouth_noise_detection_and_roughcut_integration(tmp_path: Path) -> None:
    sr = 16000
    rng = np.random.default_rng(42)

    # Sharp 0.12 s click (high-frequency burst).
    click = rng.normal(0.0, 0.35, int(0.12 * sr)).astype(np.float32)
    hit_click = classify_mouth_noise(click, sr, 1.0, 1.12)
    assert hit_click is not None
    assert hit_click["kind"] == "click"

    # Low-frequency hum (0.3 s at 120 Hz) must NOT be flagged as mouth noise.
    t = np.arange(int(0.3 * sr), dtype=np.float64) / sr
    hum = (np.sin(2 * np.pi * 120 * t) * 0.25).astype(np.float32)
    assert classify_mouth_noise(hum, sr, 1.0, 1.3) is None

    # Full WAV + build_edit_list integration with clean_mouth_noise=True.
    audio = np.zeros(sr * 4, dtype=np.float32)
    audio[int(1.4 * sr):int(1.55 * sr)] = rng.normal(0.0, 0.35, int(0.15 * sr)).astype(np.float32)
    wav_path = tmp_path / "ep.wav"
    _write_wav(wav_path, audio, sr)

    found = detect_mouth_noise_cuts(wav_path, [(1.35, 1.6)], sample_rate=sr)
    assert len(found) == 1

    transcript = Transcript(
        source_audio=wav_path,
        language="ru",
        duration=4.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[
            Segment(0.2, 0.9, words=(Word("привет", 0.2, 0.9, 0.99),)),
            Segment(2.1, 2.9, words=(Word("пока", 2.1, 2.9, 0.99),)),
        ],
    )
    edit = build_edit_list(
        transcript,
        mode="cut",
        minimum_pause_s=10.0,
        keep_pause_s=0.4,
        edge_pad_s=0.1,
        silence=[Span(0.0, 1.35), Span(1.6, 4.0)],
        unknown_sound_min_s=0.1,
        clean_mouth_noise=True,
        noise_audio=wav_path,
    )
    breath_cuts = [c for c in edit.cuts if c.reason == "breath_noise"]
    assert len(breath_cuts) == 1
    assert breath_cuts[0].accepted is True
