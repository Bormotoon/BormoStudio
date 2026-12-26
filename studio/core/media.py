"""Small ffprobe facade used by discovery stages."""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

WAV_MUX_ARGS = ["-rf64", "auto"]


def iter_audio_chunks_f32(
    path: Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    stream_index: int | None = None,
    pan: str | None = None,
    start_s: float | None = None,
    duration_s: float | None = None,
    chunk_frames: int = 65536,
) -> Iterator[np.ndarray]:
    """Stream float32 PCM samples from ``path`` via ffmpeg stdout without temp files."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if start_s is not None and start_s > 0:
        cmd += ["-ss", f"{start_s:.6f}"]
    if duration_s is not None:
        cmd += ["-t", f"{duration_s:.6f}"]
    cmd += ["-i", str(path)]
    if stream_index is not None:
        cmd += ["-map", f"0:{stream_index}"]
    else:
        cmd += ["-map", "0:a:0"]
    cmd += ["-vn"]
    if pan:
        cmd += ["-af", pan]
    cmd += ["-ar", str(sample_rate), "-ac", str(channels), "-f", "f32le", "-"]
    with tempfile.TemporaryFile() as err_file:
        # stderr goes to a temp file: a full pipe would deadlock ffmpeg while reading stdout.
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file)
        assert proc.stdout is not None
        frame_bytes = 4 * max(1, channels)
        read_size = max(1, chunk_frames) * frame_bytes
        leftover = b""
        finished = False
        try:
            while True:
                chunk = proc.stdout.read(read_size)
                if not chunk:
                    finished = True
                    break
                data = leftover + chunk
                usable = (len(data) // frame_bytes) * frame_bytes
                if usable:
                    arr: np.ndarray[Any, Any] = np.frombuffer(data[:usable], dtype="<f4")
                    if channels > 1:
                        arr = arr.reshape(-1, channels)
                    yield arr
                leftover = data[usable:]
        finally:
            proc.stdout.close()
            if not finished and proc.poll() is None:
                proc.kill()
            code = proc.wait()
            if finished and code:
                err_file.seek(0)
                stderr = err_file.read()
                raise RuntimeError(
                    f"ffmpeg audio decode failed for {path}: "
                    f"{stderr.decode('utf-8', 'replace')[-400:]}"
                )


def decode_audio_f32(
    path: Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    stream_index: int | None = None,
    pan: str | None = None,
    start_s: float | None = None,
    duration_s: float | None = None,
) -> np.ndarray:
    """Decode audio from ``path`` into a float32 numpy array via stdout pipe."""
    chunks = list(
        iter_audio_chunks_f32(
            path,
            sample_rate=sample_rate,
            channels=channels,
            stream_index=stream_index,
            pan=pan,
            start_s=start_s,
            duration_s=duration_s,
        )
    )
    if not chunks:
        return np.empty((0,) if channels == 1 else (0, channels), dtype=np.float32)
    return np.concatenate(chunks, axis=0)


def build_atempo_chain(factor: float) -> list[str]:
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError("tempo factor must be finite and positive")
    filters: list[str] = []
    remaining = factor
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    filters.append(f"atempo={remaining:.6f}")
    return filters


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration_s: float
    container_duration_s: float
    fps: str | None
    width: int | None
    height: int | None
    video_codec: str | None
    audio_codec: str | None
    audio_channels: int | None
    audio_sample_rate: int | None
    audio_stream_index: int | None
    is_cfr: bool
    tags: dict[str, str]
    audio_bits_per_sample: int | None = None
    audio_sample_fmt: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    color_space: str | None = None
    pix_fmt: str | None = None
    timecode: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def probe(path: Path, timeout_s: float = 30.0) -> MediaInfo:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    if result.returncode:
        detail = result.stderr.strip() or str(result.returncode)
        raise RuntimeError(f"ffprobe failed for {path}: {detail}")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audios = [stream for stream in streams if stream.get("codec_type") == "audio"]
    audio_index = next(
        (
            index
            for index, stream in enumerate(audios)
            if stream.get("disposition", {}).get("default")
        ),
        0 if audios else None,
    )
    audio = audios[audio_index] if audio_index is not None else None
    container_duration = _float(data.get("format", {}).get("duration"))
    if container_duration is None:
        container_duration = _float((video or audio or {}).get("duration"))
    if container_duration is None:
        raise RuntimeError(f"could not determine media duration for {path}")
    fps, is_cfr = _video_rate(video)
    picture_duration = _float((video or {}).get("duration")) or container_duration
    tags = {
        str(key).lower(): str(value)
        for source in (data.get("format", {}).get("tags", {}), (video or {}).get("tags", {}))
        for key, value in source.items()
    }
    from studio.core.timecode import extract_media_timecode

    return MediaInfo(
        duration_s=picture_duration,
        container_duration_s=container_duration,
        fps=str(fps) if fps else None,
        width=_int((video or {}).get("width")),
        height=_int((video or {}).get("height")),
        video_codec=(video or {}).get("codec_name"),
        audio_codec=(audio or {}).get("codec_name"),
        audio_channels=_int((audio or {}).get("channels")),
        audio_sample_rate=_int((audio or {}).get("sample_rate")),
        audio_stream_index=int(audio.get("index", audio_index)) if audio is not None else None,
        is_cfr=is_cfr,
        tags=tags,
        audio_bits_per_sample=(
            _int((audio or {}).get("bits_per_raw_sample"))
            or _int((audio or {}).get("bits_per_sample"))
        ),
        audio_sample_fmt=(audio or {}).get("sample_fmt"),
        color_transfer=((video or {}).get("color_transfer") or None),
        color_primaries=((video or {}).get("color_primaries") or None),
        color_space=((video or {}).get("color_space") or None),
        pix_fmt=((video or {}).get("pix_fmt") or None),
        timecode=extract_media_timecode(tags),
    )


HDR_TRANSFERS = frozenset({"arib-std-b67", "smpte2084"})
HDR_SPACES = frozenset({"bt2020nc", "bt2020c", "bt2020-10", "bt2020-12"})
HDR_PRIMARIES = frozenset({"bt2020"})
ZSCALE_TONEMAP_FILTER = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)
COLORSPACE_FALLBACK_FILTER = "colorspace=all=bt709:iall=bt2020:fast=1,format=yuv420p"
BT709_TAG_ARGS = ("-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709")


def is_hdr(info: MediaInfo) -> bool:
    """Return True when ``info`` describes HLG, PQ/HDR10, or BT.2020 HDR video."""
    transfer = (info.color_transfer or "").strip().lower()
    primaries = (info.color_primaries or "").strip().lower()
    space = (info.color_space or "").strip().lower()
    if transfer in HDR_TRANSFERS:
        return True
    if primaries in HDR_PRIMARIES or space in HDR_SPACES:
        return True
    return False


@lru_cache(maxsize=8)
def _ffmpeg_filters(ffmpeg_bin: str = "ffmpeg") -> frozenset[str]:
    """Cached set of video/audio filter names compiled into ``ffmpeg_bin``."""
    try:
        result = subprocess.run(
            [ffmpeg_bin, "-nostdin", "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    names: set[str] = set()
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and "->" in parts[2]:
            names.add(parts[1])
    return frozenset(names)


def hdr_to_sdr_filter(
    ffmpeg_bin: str = "ffmpeg",
    *,
    mode: str = "auto",
    info: MediaInfo | None = None,
) -> str | None:
    """Return an ffmpeg HDR→SDR Rec.709 filter expression, or ``None`` when not needed."""
    normalized = mode.strip().lower()
    if normalized == "off":
        return None
    if normalized == "auto" and (info is None or not is_hdr(info)):
        return None
    available = _ffmpeg_filters(ffmpeg_bin)
    if "zscale" in available and "tonemap" in available:
        return ZSCALE_TONEMAP_FILTER
    if "colorspace" in available:
        return COLORSPACE_FALLBACK_FILTER
    return "format=yuv420p"


def should_tonemap(
    path: Path | None,
    mode: str = "auto",
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> str | None:
    """Probe ``path`` (when ``mode == 'auto'``) and return the tone-map filter or ``None``."""
    normalized = mode.strip().lower()
    if normalized == "off":
        return None
    if normalized == "on":
        return hdr_to_sdr_filter(ffmpeg_bin, mode="on")
    if path is None or not path.is_file():
        return None
    try:
        info = probe(path)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return None
    return hdr_to_sdr_filter(ffmpeg_bin, mode="auto", info=info)


def _video_rate(video: dict[str, Any] | None) -> tuple[Fraction | None, bool]:
    if not video:
        return None, True
    nominal = _fraction(video.get("r_frame_rate"))
    average = _fraction(video.get("avg_frame_rate"))
    cfr = nominal is not None and (average is None or abs(float(nominal) - float(average)) < 1e-3)
    return nominal, cfr


def _fraction(value: object) -> Fraction | None:
    try:
        result = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return None
    return result if result > 0 else None


def _float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _int(value: object) -> int | None:
    try:
        result = int(str(value))
    except (TypeError, ValueError):
        return None
    return result or None


# Input seeking lands on a keyframe before the point; the trim filter then cuts
# frame-exactly from there. Without it ffmpeg decodes the file from its start.
SEEK_PREROLL_S = 2.0


def seek_input(start_s: float) -> tuple[list[str], float]:
    """``-ss`` arguments placed before ``-i`` and the trim start left after them."""
    seek = max(0.0, start_s - SEEK_PREROLL_S)
    return (["-ss", f"{seek:.6f}"] if seek > 0 else []), start_s - seek
