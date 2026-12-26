"""Video and audio encoder arguments of every reel encode (Forge's video.* keys)."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from studio.stages.program_encoder import EncoderChoice, select_encoder

# Smallest frame side every NVENC generation accepts, with margin.
NVENC_MIN_SIDE = 256


@lru_cache(maxsize=8)
def _choice(requested: str) -> EncoderChoice:
    # One encode probe per encoder and process, not one per reel and step.
    return select_encoder(requested, use_cache=True)


def video_codec_args(reels: dict[str, Any]) -> list[str]:
    """Build ffmpeg video codec arguments for NVENC, VideoToolbox, QSV, AMF, VAAPI, or x264."""
    bitrate = str(reels.get("video_bitrate", "8M"))
    codec = _choice(str(reels.get("encoder", "auto")))
    # NVENC refuses tiny frames ("Frame Dimension less than the minimum").
    small = min(int(reels.get("width", 1080)), int(reels.get("height", 1920))) < NVENC_MIN_SIDE
    if codec.codec == "h264_nvenc" and small:
        codec = EncoderChoice(codec.requested, "libx264", "frame below the NVENC minimum")
    if codec.codec == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", str(reels.get("nvenc_preset", "p5")),
                "-tune", "hq", "-rc", "vbr", "-cq", str(int(reels.get("nvenc_cq", 21))),
                "-b:v", "0", "-maxrate", bitrate, "-bufsize", bitrate, "-pix_fmt", "yuv420p"]
    if codec.codec == "h264_vaapi":
        return ["-c:v", "h264_vaapi", "-b:v", bitrate]
    if codec.codec in {"h264_qsv", "h264_amf", "h264_videotoolbox"}:
        return ["-c:v", codec.codec, "-b:v", bitrate, "-pix_fmt", "yuv420p"]
    if codec.codec != "libx264":
        return ["-c:v", codec.codec, "-b:v", bitrate, "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", str(reels.get("preset", "fast")), "-b:v", bitrate,
            "-pix_fmt", "yuv420p"]


def codec_input_args(reels: dict[str, Any]) -> list[str]:
    """Optional ffmpeg input flags required before ``-i`` (e.g. ``-vaapi_device``)."""
    codec = _choice(str(reels.get("encoder", "auto")))
    return list(codec.input_options)


def codec_vf_suffix(reels: dict[str, Any]) -> str:
    """Optional video filter suffix required by the encoder (e.g. VAAPI hwupload)."""
    codec = _choice(str(reels.get("encoder", "auto")))
    return codec.vf_suffix


def encoder_report(reels: dict[str, Any]) -> dict[str, str]:
    codec = _choice(str(reels.get("encoder", "auto")))
    return {"requested": codec.requested, "codec": codec.codec, "reason": codec.reason}
