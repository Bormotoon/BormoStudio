"""Multitrack Crossgate (mic-bleed suppression) and short mouth-noise/breath detection."""

from __future__ import annotations

import math
import subprocess
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from studio.core.media import decode_audio_f32, probe

CROSSGATE_MODES = ("auto", "on", "off")
MOUTH_NOISE_MIN_S = 0.05
MOUTH_NOISE_MAX_S = 0.80


def rms_envelope_db(
    samples: np.ndarray,
    sample_rate: int,
    *,
    step_s: float = 0.01,
    floor_db: float = -120.0,
) -> np.ndarray:
    """Compute a frame-wise RMS level envelope in dBFS for mono or multichannel PCM."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim == 2:
        arr = np.mean(arr, axis=1)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)
    hop = max(1, round(sample_rate * step_s))
    n_frames = max(1, math.ceil(arr.size / hop))
    padded = np.zeros(n_frames * hop, dtype=np.float32)
    padded[: arr.size] = arr
    frames = padded.reshape(n_frames, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    eps = 10.0 ** (floor_db / 20.0)
    db: np.ndarray = (20.0 * np.log10(np.maximum(rms, eps))).astype(np.float32)
    return db


def compute_crossgate_gains(
    envelopes_db: dict[str, np.ndarray],
    *,
    step_s: float = 0.05,
    duck_db: float = -15.0,
    margin_db: float = 6.0,
    silence_floor_db: float = -60.0,
    attack_ms: float = 30.0,
    release_ms: float = 180.0,
) -> dict[str, np.ndarray]:
    """Compute smooth linear gain envelopes ``[0, 1]`` for multitrack bleed reduction.

    When one microphone dominates by more than ``margin_db``, inactive mics are
    gently attenuated toward ``duck_db``. When two or more mics are within
    ``margin_db`` of the loudest (simultaneous speech / overlap), all active mics
    stay at ``0 dB`` (gain ``1.0``).
    """
    keys = list(envelopes_db.keys())
    if len(keys) < 2:
        return {k: np.ones(len(v), dtype=np.float32) for k, v in envelopes_db.items()}

    n_frames = min(len(envelopes_db[k]) for k in keys)
    if n_frames == 0:
        return {k: np.ones(len(v), dtype=np.float32) for k, v in envelopes_db.items()}

    stack = np.stack([np.asarray(envelopes_db[k][:n_frames], dtype=np.float32) for k in keys])
    max_per_frame = np.max(stack, axis=0)
    duck_lin = float(10.0 ** (min(0.0, duck_db) / 20.0))

    targets = np.ones((len(keys), n_frames), dtype=np.float32)
    for t in range(n_frames):
        top = float(max_per_frame[t])
        if top <= silence_floor_db:
            continue
        active = (stack[:, t] >= top - margin_db) & (stack[:, t] > silence_floor_db)
        if not np.all(active):
            targets[~active, t] = duck_lin

    dt_ms = max(0.1, step_s * 1000.0)
    attack_coeff = 1.0 - math.exp(-dt_ms / max(0.1, attack_ms))
    release_coeff = 1.0 - math.exp(-dt_ms / max(0.1, release_ms))

    smoothed = np.ones_like(targets)
    current = np.ones(len(keys), dtype=np.float32)
    for t in range(n_frames):
        tgt = targets[:, t]
        # Dropping gain (closing gate) uses attack; rising gain (opening gate) uses release.
        coeff = np.where(tgt < current, attack_coeff, release_coeff).astype(np.float32)
        current = current + (tgt - current) * coeff
        smoothed[:, t] = current

    result: dict[str, np.ndarray] = {}
    for idx, key in enumerate(keys):
        full_len = len(envelopes_db[key])
        gains = np.ones(full_len, dtype=np.float32)
        gains[:n_frames] = smoothed[idx]
        result[key] = gains
    return result


def apply_crossgate_to_tracks(
    tracks: dict[str, np.ndarray],
    sample_rate: int,
    *,
    step_s: float = 0.01,
    duck_db: float = -15.0,
    margin_db: float = 6.0,
    silence_floor_db: float = -60.0,
    attack_ms: float = 30.0,
    release_ms: float = 180.0,
) -> dict[str, np.ndarray]:
    """Apply smooth Crossgate attenuation directly to aligned PCM numpy arrays."""
    if len(tracks) < 2:
        return {k: np.asarray(v, dtype=np.float32).copy() for k, v in tracks.items()}

    envelopes = {
        k: rms_envelope_db(v, sample_rate, step_s=step_s)
        for k, v in tracks.items()
    }
    gains_env = compute_crossgate_gains(
        envelopes,
        step_s=step_s,
        duck_db=duck_db,
        margin_db=margin_db,
        silence_floor_db=silence_floor_db,
        attack_ms=attack_ms,
        release_ms=release_ms,
    )

    out: dict[str, np.ndarray] = {}
    hop = max(1, round(sample_rate * step_s))
    for key, raw in tracks.items():
        arr = np.asarray(raw, dtype=np.float32)
        n = arr.shape[0]
        if n == 0:
            out[key] = arr.copy()
            continue
        env = gains_env[key]
        if env.size == 0:
            out[key] = arr.copy()
            continue
        centers = np.arange(env.size, dtype=np.float64) * hop + hop * 0.5
        sample_idx = np.arange(n, dtype=np.float64)
        sample_gain = np.interp(sample_idx, centers, env).astype(np.float32)
        if arr.ndim == 2:
            out[key] = arr * sample_gain[:, None]
        else:
            out[key] = arr * sample_gain
    return out


def apply_crossgate_wav_files(
    track_paths: dict[str, Path],
    output_dir: Path,
    *,
    sample_rate: int = 48000,
    duck_db: float = -15.0,
    margin_db: float = 6.0,
    silence_floor_db: float = -60.0,
    attack_ms: float = 30.0,
    release_ms: float = 180.0,
    offsets_s: dict[str, float] | None = None,
    split_stereo_mics: bool = False,
) -> dict[str, Path]:
    """Decode WAV tracks (including 32-bit float), align by offset, apply Crossgate, write WAV."""
    if not track_paths:
        return {}
    if len(track_paths) < 2 and not split_stereo_mics:
        return dict(track_paths)

    decoded: dict[str, np.ndarray] = {}
    channels_map: dict[str, int] = {}
    for key, path in track_paths.items():
        info = probe(path)
        ch = max(1, int(info.audio_channels or 1))
        raw = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
                "-ar", str(sample_rate), "-f", "f32le", "-",
            ],
            capture_output=True,
            check=True,
        ).stdout
        arr = np.frombuffer(raw, dtype="<f4")
        usable = (arr.size // ch) * ch
        decoded[key] = arr[:usable].reshape(-1, ch) if ch > 1 else arr[:usable]
        channels_map[key] = ch

    # Single stereo file with 2 separate mic channels (L/R)
    if len(track_paths) == 1 and split_stereo_mics:
        only_key = next(iter(track_paths))
        if channels_map[only_key] != 2:
            return dict(track_paths)
        stereo = decoded[only_key]
        gated_lr = apply_crossgate_to_tracks(
            {"L": stereo[:, 0], "R": stereo[:, 1]},
            sample_rate,
            duck_db=duck_db,
            margin_db=margin_db,
            silence_floor_db=silence_floor_db,
            attack_ms=attack_ms,
            release_ms=release_ms,
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        src_path = track_paths[only_key]
        out_path = output_dir / f"{src_path.stem}_crossgated.wav"
        data = np.column_stack([gated_lr["L"], gated_lr["R"]])
        pcm16 = np.clip(data, -1.0, 32767.0 / 32768.0)
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes((pcm16 * 32768.0).astype("<i2").tobytes())
        return {only_key: out_path}

    if len(track_paths) < 2:
        return dict(track_paths)

    # Align tracks on a common timeline when placement offsets are supplied.
    start_samples: dict[str, int] = {}
    orig_lengths: dict[str, int] = {}
    if offsets_s:
        min_offset = min(float(offsets_s.get(k, 0.0)) for k in decoded)
        for k, arr in decoded.items():
            off_s = float(offsets_s.get(k, 0.0)) - min_offset
            start_samples[k] = max(0, round(off_s * sample_rate))
            orig_lengths[k] = arr.shape[0]
        total_len = max(start_samples[k] + orig_lengths[k] for k in decoded)
        aligned: dict[str, np.ndarray] = {}
        for k, arr in decoded.items():
            s = start_samples[k]
            canvas: np.ndarray[Any, Any]
            ch_k = channels_map[k]
            if ch_k > 1:
                canvas = np.zeros((total_len, ch_k), dtype=np.float32)
                canvas[s : s + arr.shape[0]] = arr
            else:
                canvas = np.zeros(total_len, dtype=np.float32)
                canvas[s : s + arr.shape[0]] = arr
            aligned[k] = canvas
        gated_aligned = apply_crossgate_to_tracks(
            aligned,
            sample_rate,
            duck_db=duck_db,
            margin_db=margin_db,
            silence_floor_db=silence_floor_db,
            attack_ms=attack_ms,
            release_ms=release_ms,
        )
        gated = {
            k: gated_aligned[k][start_samples[k] : start_samples[k] + orig_lengths[k]]
            for k in decoded
        }
    else:
        gated = apply_crossgate_to_tracks(
            decoded,
            sample_rate,
            duck_db=duck_db,
            margin_db=margin_db,
            silence_floor_db=silence_floor_db,
            attack_ms=attack_ms,
            release_ms=release_ms,
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {}
    for key, arr in gated.items():
        src_path = track_paths[key]
        out_path = output_dir / f"{src_path.stem}_crossgated.wav"
        ch = channels_map[key]
        data = arr if arr.ndim == 2 else arr[:, None]
        pcm16 = np.clip(data, -1.0, 32767.0 / 32768.0)
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes((pcm16 * 32768.0).astype("<i2").tobytes())
        result[key] = out_path
    return result


def classify_mouth_noise(
    samples: np.ndarray,
    sample_rate: int,
    start_s: float,
    end_s: float,
) -> dict[str, Any] | None:
    """Classify a short untranscribed pause burst as lip-smack/click or breath/cough."""
    duration_s = float(end_s) - float(start_s)
    if not (MOUTH_NOISE_MIN_S <= duration_s <= MOUTH_NOISE_MAX_S):
        return None
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size < 32:
        return None
    rms = float(np.sqrt(np.mean(arr * arr)))
    if rms <= 1e-5:
        return None
    rms_db = 20.0 * math.log10(rms)
    if rms_db < -55.0:
        return None

    window = arr * np.hanning(arr.size).astype(np.float32)
    spec = np.abs(np.fft.rfft(window))
    spec_sum = float(np.sum(spec))
    if spec_sum <= 1e-12:
        return None
    freqs = np.fft.rfftfreq(arr.size, 1.0 / float(sample_rate))
    centroid_hz = float(np.sum(freqs * spec) / spec_sum)
    zcr = float(np.mean(np.abs(np.diff(np.signbit(arr)))))

    if duration_s <= 0.25 and centroid_hz >= 1800.0:
        return {
            "kind": "click",
            "start": float(start_s),
            "end": float(end_s),
            "duration_s": round(duration_s, 3),
            "centroid_hz": round(centroid_hz, 1),
            "rms_db": round(rms_db, 1),
            "confidence": 0.78,
        }
    if centroid_hz >= 1500.0 or zcr >= 0.14:
        return {
            "kind": "breath",
            "start": float(start_s),
            "end": float(end_s),
            "duration_s": round(duration_s, 3),
            "centroid_hz": round(centroid_hz, 1),
            "rms_db": round(rms_db, 1),
            "confidence": 0.72,
        }
    return None


def detect_mouth_noise_cuts(
    audio_path: Path,
    spans: Sequence[tuple[float, float]],
    *,
    sample_rate: int = 16000,
) -> list[dict[str, Any]]:
    """Inspect candidate untranscribed spans in ``audio_path`` for mouth/breath artifacts."""
    findings: list[dict[str, Any]] = []
    if not audio_path.is_file() or not spans:
        return findings
    for start_s, end_s in spans:
        dur = float(end_s) - float(start_s)
        if not (MOUTH_NOISE_MIN_S <= dur <= MOUTH_NOISE_MAX_S):
            continue
        try:
            samples = decode_audio_f32(
                audio_path,
                sample_rate=sample_rate,
                channels=1,
                start_s=float(start_s),
                duration_s=dur,
            )
        except (OSError, RuntimeError, ValueError):
            continue
        classified = classify_mouth_noise(samples, sample_rate, start_s, end_s)
        if classified is not None:
            findings.append(classified)
    return findings
