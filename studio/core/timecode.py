"""SMPTE timecode parsing/formatting and pure NumPy LTC (SMPTE 12M) audio decoder."""

from __future__ import annotations

import re
from collections.abc import Mapping
from fractions import Fraction

import numpy as np

_TC_RE = re.compile(r"^\s*(\d{2}):(\d{2}):(\d{2})([:;])(\d{2})\s*$")
# Standard SMPTE 12M LTC sync word (bits 64..79, LSB first): 0011 1111 1111 1101
_LTC_SYNC_WORD: tuple[int, ...] = (0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1)


def _fps_value(fps: float | str | Fraction) -> float:
    if isinstance(fps, Fraction):
        return float(fps)
    if isinstance(fps, str):
        return float(Fraction(fps))
    return float(fps)


def parse_smpte_timecode(tc: str, fps: float | str | Fraction = 25.0) -> float:
    """Convert SMPTE timecode ``HH:MM:SS:FF`` or drop-frame ``HH:MM:SS;FF`` to seconds."""
    match = _TC_RE.match(tc)
    if not match:
        raise ValueError(f"invalid SMPTE timecode: {tc!r}")
    hh, mm, ss, sep, ff = (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        match.group(4),
        int(match.group(5)),
    )
    rate = _fps_value(fps)
    if rate <= 0:
        raise ValueError(f"fps must be positive: {fps!r}")
    nominal = round(rate)
    if nominal <= 0 or ff >= nominal:
        raise ValueError(f"frame {ff} out of range for fps {fps!r}")
    total_frames = ((hh * 60 + mm) * 60 + ss) * nominal + ff
    if sep == ";" and nominal in (30, 60):
        drop = 2 if nominal == 30 else 4
        total_minutes = hh * 60 + mm
        dropped = drop * (total_minutes - total_minutes // 10)
        total_frames -= dropped
    return total_frames / rate


def format_smpte_timecode(
    seconds: float,
    fps: float | str | Fraction = 25.0,
    *,
    drop_frame: bool = False,
) -> str:
    """Format seconds as SMPTE ``HH:MM:SS:FF`` (or ``;FF`` when ``drop_frame`` is True)."""
    rate = _fps_value(fps)
    if rate <= 0:
        raise ValueError(f"fps must be positive: {fps!r}")
    nominal = max(1, round(rate))
    total_frames = max(0, round(float(seconds) * rate))
    sep = ":"
    if drop_frame and nominal in (30, 60):
        drop = 2 if nominal == 30 else 4
        frames_per_10m = nominal * 600 - drop * 9
        frames_per_m = nominal * 60 - drop
        d, m = divmod(total_frames, frames_per_10m)
        if m >= drop:
            total_frames += drop * 9 * d + drop * ((m - drop) // frames_per_m)
        else:
            total_frames += drop * 9 * d
        sep = ";"
    ff = total_frames % nominal
    rem = total_frames // nominal
    ss = rem % 60
    rem //= 60
    mm = rem % 60
    hh = rem // 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}{sep}{ff:02d}"


def extract_media_timecode(tags: Mapping[str, str]) -> str | None:
    """Find a valid SMPTE timecode tag in ffprobe stream/format tags."""
    for key, value in tags.items():
        if key.lower() == "timecode" and _TC_RE.match(str(value)):
            return str(value).strip()
    return None


def _bits_from_bcd(value: int, width: int) -> list[int]:
    return [(value >> bit) & 1 for bit in range(width)]


def _bcd_to_int(bits: list[int]) -> int:
    return sum(b << i for i, b in enumerate(bits))


def encode_ltc_frame(
    hours: int,
    minutes: int,
    seconds: int,
    frames: int,
    *,
    fps: int = 25,
    sample_rate: int = 48000,
    amplitude: float = 0.5,
) -> np.ndarray:
    """Synthesize a single 80-bit SMPTE 12M LTC biphase-mark audio frame."""
    data, _ = _encode_ltc_frame_with_phase(
        hours, minutes, seconds, frames, fps=fps, sample_rate=sample_rate, level=amplitude
    )
    return data


def _encode_ltc_frame_with_phase(
    hours: int,
    minutes: int,
    seconds: int,
    frames: int,
    *,
    fps: int = 25,
    sample_rate: int = 48000,
    level: float = 0.5,
) -> tuple[np.ndarray, float]:
    bits = [0] * 80
    # Frame units (0..3) and tens (8..9)
    bits[0:4] = _bits_from_bcd(frames % 10, 4)
    bits[8:10] = _bits_from_bcd(frames // 10, 2)
    # Second units (16..19) and tens (24..26)
    bits[16:20] = _bits_from_bcd(seconds % 10, 4)
    bits[24:27] = _bits_from_bcd(seconds // 10, 3)
    # Minute units (32..35) and tens (40..42)
    bits[32:36] = _bits_from_bcd(minutes % 10, 4)
    bits[40:43] = _bits_from_bcd(minutes // 10, 3)
    # Hour units (48..51) and tens (56..57)
    bits[48:52] = _bits_from_bcd(hours % 10, 4)
    bits[56:58] = _bits_from_bcd(hours // 10, 2)
    # Sync word (64..79)
    bits[64:80] = list(_LTC_SYNC_WORD)

    # Biphase-mark encoding: transition at start of every bit; extra mid-bit transition for '1'.
    half_samples = max(2, int(round(sample_rate / (fps * 80 * 2))))
    out: list[float] = []
    for bit in bits:
        level = -level
        out.extend([level] * half_samples)
        if bit == 1:
            level = -level
        out.extend([level] * half_samples)
    return np.asarray(out, dtype=np.float32), level


def encode_ltc_stream(
    start_h: int,
    start_m: int,
    start_s: int,
    start_f: int,
    frame_count: int,
    *,
    fps: int = 25,
    sample_rate: int = 48000,
    amplitude: float = 0.5,
) -> np.ndarray:
    """Synthesize a phase-continuous sequence of SMPTE 12M LTC frames."""
    level = amplitude
    parts: list[np.ndarray] = []
    total_f = ((start_h * 60 + start_m) * 60 + start_s) * fps + start_f
    for offset in range(max(1, frame_count)):
        cur = total_f + offset
        ff = cur % fps
        rem = cur // fps
        ss = rem % 60
        rem //= 60
        mm = rem % 60
        hh = (rem // 60) % 24
        chunk, level = _encode_ltc_frame_with_phase(
            hh, mm, ss, ff, fps=fps, sample_rate=sample_rate, level=level
        )
        parts.append(chunk)
    return np.concatenate(parts)


def decode_ltc_timecode(
    samples: np.ndarray,
    sample_rate: int = 48000,
    *,
    max_seconds: float = 5.0,
) -> str | None:
    """Decode the first valid SMPTE 12M LTC timecode found in ``samples``."""
    data = np.asarray(samples, dtype=np.float32).ravel()
    limit = min(len(data), int(sample_rate * max(0.2, max_seconds)))
    if limit < 200:
        return None
    chunk = data[:limit]
    peak = float(np.max(np.abs(chunk)))
    if peak < 1e-3:
        return None

    # Find zero-crossing intervals (samples between transitions).
    signs = np.signbit(chunk)
    transitions = np.flatnonzero(signs[1:] != signs[:-1])
    if len(transitions) < 120:
        return None
    intervals = np.diff(transitions)
    # Filter obvious glitches (< 2 samples) and silence gaps.
    valid = intervals[intervals >= 2]
    if len(valid) < 100:
        return None
    med = float(np.median(valid))
    if med <= 0:
        return None
    # Biphase-mark has two pulse widths: short (half-bit, bit=1) and long (full-bit, bit=0).
    short_est = float(np.percentile(valid, 5))
    long_est = float(np.percentile(valid, 95))
    if long_est < short_est * 1.4 or long_est > short_est * 3.0:
        return None
    threshold = 0.5 * (short_est + long_est)

    bits: list[int] = []
    i = 0
    n = len(intervals)
    while i < n:
        dur = float(intervals[i])
        if dur < 2:
            i += 1
            continue
        if dur > long_est * 1.6:
            # Break in signal: reset bit buffer.
            bits.clear()
            i += 1
            continue
        if dur > threshold:
            bits.append(0)
            i += 1
        else:
            if i + 1 < n and float(intervals[i + 1]) <= threshold * 1.3:
                bits.append(1)
                i += 2
            else:
                i += 1

    if len(bits) < 80:
        return None
    sync = list(_LTC_SYNC_WORD)
    for end_idx in range(80, len(bits) + 1):
        if bits[end_idx - 16 : end_idx] == sync:
            frame = bits[end_idx - 80 : end_idx]
            ff = _bcd_to_int(frame[0:4]) + 10 * _bcd_to_int(frame[8:10])
            ss = _bcd_to_int(frame[16:20]) + 10 * _bcd_to_int(frame[24:27])
            mm = _bcd_to_int(frame[32:36]) + 10 * _bcd_to_int(frame[40:43])
            hh = _bcd_to_int(frame[48:52]) + 10 * _bcd_to_int(frame[56:58])
            if 0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60 and 0 <= ff < 60:
                return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"
    return None
