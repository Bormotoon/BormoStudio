"""Probe usable hardware encoding rather than trusting compiled-in support."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

VAAPI_DEVICE = "/dev/dri/renderD128"

# Hardware encoders by setting value: (ffmpeg codec, rate-control options).
HARDWARE: dict[str, tuple[str, tuple[str, ...]]] = {
    "nvenc": ("h264_nvenc", ()),
    "videotoolbox": ("h264_videotoolbox", ("-b:v", "12M")),
    "qsv": ("h264_qsv", ("-b:v", "12M")),
    "amf": ("h264_amf", ("-b:v", "12M")),
    "vaapi": ("h264_vaapi", ("-b:v", "12M")),
}

_LABELS: dict[str, str] = {
    "nvenc": "NVENC",
    "videotoolbox": "VideoToolbox",
    "qsv": "Intel QSV",
    "amf": "AMD AMF",
    "vaapi": "VAAPI",
}

_PROBE_CACHE: dict[tuple[str, str, bool], tuple[bool, str]] = {}


@dataclass(frozen=True)
class EncoderChoice:
    requested: str
    codec: str
    reason: str
    options: tuple[str, ...] = ()
    input_options: tuple[str, ...] = ()
    vf_suffix: str = ""


def clear_encoder_cache() -> None:
    """Clear cached hardware encode probe results."""
    _PROBE_CACHE.clear()


def _auto_hardware_candidates() -> tuple[str, ...]:
    if sys.platform == "darwin":
        return ("videotoolbox",)
    if sys.platform == "win32":
        return ("nvenc", "amf", "qsv")
    return ("nvenc", "vaapi", "qsv")


def _auto_hardware() -> str:
    return _auto_hardware_candidates()[0]


def _vaapi_device_exists() -> bool:
    return Path(VAAPI_DEVICE).exists()


def _probe_hardware(hardware: str, *, use_cache: bool = True) -> tuple[bool, str]:
    codec, options = HARDWARE[hardware]
    label = _LABELS[hardware]
    vaapi_ok = _vaapi_device_exists() if hardware == "vaapi" else True
    cache_key = (sys.platform, hardware, vaapi_ok)
    if use_cache and cache_key in _PROBE_CACHE:
        return _PROBE_CACHE[cache_key]

    if hardware == "vaapi" and not vaapi_ok:
        outcome = (False, f"{label} device {VAAPI_DEVICE} not found")
        if use_cache:
            _PROBE_CACHE[cache_key] = outcome
        return outcome

    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if hardware == "vaapi":
        cmd.extend(["-vaapi_device", VAAPI_DEVICE])
    cmd.extend(["-f", "lavfi", "-i", "color=c=black:s=256x256:r=25", "-frames:v", "1"])
    if hardware == "vaapi":
        cmd.extend(["-vf", "format=nv12,hwupload"])
    cmd.extend(["-c:v", codec, *options])
    if hardware != "vaapi":
        cmd.extend(["-pix_fmt", "yuv420p"])
    cmd.extend(["-f", "null", "-"])

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if result.returncode == 0:
            outcome = (True, f"{label} encode probe passed")
        else:
            err = (result.stderr or "").strip()[-2000:] or f"ffmpeg exited {result.returncode}"
            outcome = (False, err)
    except subprocess.TimeoutExpired:
        outcome = (False, f"{label} encode probe timed out after 20 seconds")
    except OSError as exc:
        outcome = (False, f"{label} encode probe failed: {exc}")

    if use_cache:
        _PROBE_CACHE[cache_key] = outcome
    return outcome


def _choice_for_hardware(requested: str, hardware: str, reason: str) -> EncoderChoice:
    codec, options = HARDWARE[hardware]
    if hardware == "vaapi":
        return EncoderChoice(
            requested,
            codec,
            reason,
            options=options,
            input_options=("-vaapi_device", VAAPI_DEVICE),
            vf_suffix="format=nv12,hwupload",
        )
    return EncoderChoice(requested, codec, reason, options=options)


def select_encoder(requested: str, *, use_cache: bool = False) -> EncoderChoice:
    """Select and probe a video encoder; ``auto`` walks platform candidates."""
    if requested not in {"auto", "cpu", "libx264", *HARDWARE}:
        raise ValueError(f"unknown program encoder: {requested}")
    if requested in {"cpu", "libx264"}:
        return EncoderChoice(requested, "libx264", "CPU explicitly requested")

    if requested != "auto":
        ok, reason = _probe_hardware(requested, use_cache=use_cache)
        if ok:
            return _choice_for_hardware(requested, requested, reason)
        raise RuntimeError(f"requested {_LABELS[requested]} is unavailable: {reason}")

    reasons: list[str] = []
    for hardware in _auto_hardware_candidates():
        ok, reason = _probe_hardware(hardware, use_cache=use_cache)
        if ok:
            return _choice_for_hardware(requested, hardware, reason)
        reasons.append(f"{_LABELS[hardware]} unavailable: {reason}")
    return EncoderChoice(requested, "libx264", "; ".join(reasons))
