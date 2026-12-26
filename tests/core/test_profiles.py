"""Tests for T12: Show Profiles and cross-project speaker voice memory."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from studio.core.profiles import (
    apply_profile_to_settings,
    delete_profile,
    enroll_voice,
    list_profiles,
    load_profile,
    load_voices,
    match_tracks_to_profile,
    match_voice_to_profile,
    save_profile,
    slugify_profile,
)
from studio.core.settings import Settings, SettingsError, validate_settings
from studio.stages.speaker_identity import SAMPLE_RATE, voice_signature


def _synth_voice(f0: float, *, duration_s: float = 3.0, seed: int = 0) -> np.ndarray:
    """Create a deterministic synthetic harmonic voice signal."""
    t = np.arange(int(SAMPLE_RATE * duration_s)) / SAMPLE_RATE
    rng = np.random.default_rng(seed)
    sig = (
        0.5 * np.sin(2 * np.pi * f0 * t)
        + 0.3 * np.sin(2 * np.pi * 2 * f0 * t)
        + 0.15 * np.sin(2 * np.pi * 3 * f0 * t)
        + 0.01 * rng.standard_normal(len(t))
    )
    # Amplitude modulation to mimic syllables.
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 3.0 * t)
    return (sig * env).astype(np.float32)


def test_slugify_and_crud(tmp_path: Path) -> None:
    assert slugify_profile("Подкаст про AI #1") == "подкаст-про-ai-1"
    with pytest.raises(ValueError):
        slugify_profile("   ")
    with pytest.raises(ValueError):
        slugify_profile("..")

    save_profile(
        "Подкаст про AI",
        {"program": {"loudness_lufs": -16.0}},
        speaker_cameras={"Иван": "camA", "Анна": "camB"},
        base_dir=tmp_path,
    )
    profiles = list_profiles(base_dir=tmp_path)
    assert len(profiles) == 1
    loaded = load_profile(profiles[0].slug, base_dir=tmp_path)
    assert loaded.name == "Подкаст про AI"
    assert loaded.speaker_cameras == {"Иван": "camA", "Анна": "camB"}

    merged = apply_profile_to_settings(
        loaded.slug, {"program": {"encoder": "cpu", "loudness_lufs": -14.0}}, base_dir=tmp_path
    )
    assert merged["program"]["loudness_lufs"] == -16.0
    assert merged["program"]["encoder"] == "cpu"
    assert merged["program"]["speaker_cameras"] == {"Иван": "camA", "Анна": "camB"}
    assert merged["speakers"]["profile"] == loaded.slug

    assert delete_profile(loaded.slug, base_dir=tmp_path) is True
    assert list_profiles(base_dir=tmp_path) == []


def test_cross_project_voice_matching(tmp_path: Path) -> None:
    slug = "my-show"
    save_profile("My Show", {}, base_dir=tmp_path)

    # Project 1: enroll voices of Ivan (120 Hz) and Anna (240 Hz).
    sig_ivan_1 = voice_signature(_synth_voice(120.0, seed=1))
    sig_anna_1 = voice_signature(_synth_voice(240.0, seed=2))
    assert sig_ivan_1 is not None and sig_anna_1 is not None
    enroll_voice(slug, "Иван", mfcc=sig_ivan_1, base_dir=tmp_path)
    enroll_voice(slug, "Анна", mfcc=sig_anna_1, base_dir=tmp_path)

    voices = load_voices(slug, base_dir=tmp_path)
    assert set(voices) == {"Иван", "Анна"}

    # Project 2: new recordings of the same voices with different noise seeds.
    sig_ivan_2 = voice_signature(_synth_voice(120.0, seed=101))
    sig_anna_2 = voice_signature(_synth_voice(240.0, seed=202))
    assert sig_ivan_2 is not None and sig_anna_2 is not None

    name_a, score_a = match_voice_to_profile(slug, mfcc=sig_ivan_2, mfcc_threshold=0.85,
                                             base_dir=tmp_path)
    assert name_a == "Иван" and score_a >= 0.85

    matched = match_tracks_to_profile(
        slug,
        {"rec:0": sig_anna_2, "rec:1": sig_ivan_2},
        threshold=0.85,
        base_dir=tmp_path,
    )
    assert matched["rec:0"][0] == "Анна"
    assert matched["rec:1"][0] == "Иван"


def test_settings_profile_validation() -> None:
    s = Settings()
    s.speakers.profile = "../escape"
    with pytest.raises(SettingsError, match="speakers.profile"):
        validate_settings(s)
    s.speakers.profile = "valid-show_01"
    validate_settings(s)
