"""Visual branding helpers: auto punch-in zoom, Lower Thirds, watermark, intro/outro."""

from __future__ import annotations

import math
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from studio.core.media import probe
from studio.core.timeline import EditMap
from studio.stages.program_encoder import select_encoder

WATERMARK_POSITIONS: tuple[str, ...] = (
    "top_right",
    "top_left",
    "bottom_right",
    "bottom_left",
)


@dataclass(frozen=True)
class LowerThirdEntry:
    speaker: str
    title: str
    start_s: float
    end_s: float


def resolve_optional_path(raw: str, work_dir: Path, source_dir: Path) -> Path | None:
    """Resolve an absolute or work/source-relative path, returning None if absent."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    candidate = Path(cleaned).expanduser()
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None
    for base in (work_dir, source_dir):
        resolved = base / candidate
        if resolved.is_file():
            return resolved
    return None


def escape_ass_text(text: str) -> str:
    """Escape text for safe embedding in an ASS Dialogue line."""
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
        .strip()
    )


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for use inside an ffmpeg filter argument."""
    value = path.resolve().as_posix()
    for ch in ("\\", ":", "'", "[", "]", ",", ";"):
        value = value.replace(ch, f"\\{ch}")
    return value


def format_ass_time(seconds: float) -> str:
    """Format seconds as ASS timestamp H:MM:SS.cc."""
    clamped = max(0.0, float(seconds))
    total_cs = round(clamped * 100)
    hours, rem = divmod(total_cs, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def compute_punch_in_scales(
    source_keys: Sequence[str | None],
    *,
    enabled: bool,
    scale: float = 1.12,
) -> list[float]:
    """Return per-piece zoom scales alternating 1.00 <-> scale on same-camera cuts."""
    if not source_keys:
        return []
    safe_scale = max(1.0, min(2.0, float(scale)))
    if not enabled or safe_scale <= 1.001:
        return [1.0] * len(source_keys)

    scales: list[float] = [1.0]
    for prev_key, curr_key in zip(source_keys, source_keys[1:], strict=False):
        if curr_key is not None and curr_key == prev_key:
            scales.append(safe_scale if scales[-1] <= 1.001 else 1.0)
        else:
            scales.append(1.0)
    return scales


def punch_in_crop_filter(
    scale: float,
    width: int,
    height: int,
    *,
    center_x: float = 0.5,
    center_y: float = 0.35,
) -> str:
    """Build ffmpeg crop+scale filter for a static punch-in zoom, or '' for 1.0x."""
    if not math.isfinite(scale) or scale <= 1.001:
        return ""
    safe_w = max(2, int(width) - (int(width) % 2))
    safe_h = max(2, int(height) - (int(height) % 2))
    cx = max(0.0, min(1.0, float(center_x)))
    cy = max(0.0, min(1.0, float(center_y)))
    crop_w = max(2, int(round(safe_w / scale)) // 2 * 2)
    crop_h = max(2, int(round(safe_h / scale)) // 2 * 2)
    x = max(0, min(safe_w - crop_w, int(round((safe_w - crop_w) * cx))))
    y = max(0, min(safe_h - crop_h, int(round((safe_h - crop_h) * cy))))
    return f"crop={crop_w}:{crop_h}:{x}:{y},scale={safe_w}:{safe_h}"


def extract_lower_thirds(
    speakers_data: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    edit: EditMap,
    render_report: Mapping[str, Any],
    titles: Mapping[str, str],
    *,
    duration_s: float = 4.0,
) -> list[LowerThirdEntry]:
    """Find the first appearance of each named speaker in edited program time."""
    turns: list[Mapping[str, Any]] = []
    if isinstance(speakers_data, Mapping):
        for key in ("segments", "turns", "diarization"):
            val = speakers_data.get(key)
            if isinstance(val, list):
                turns = [item for item in val if isinstance(item, Mapping)]
                break
    else:
        turns = [item for item in speakers_data if isinstance(item, Mapping)]

    if not turns:
        return []

    total_dur = max(0.0, float(render_report.get("duration_s", 0.0) or 0.0))
    display_dur = max(0.5, min(30.0, float(duration_s)))

    # Build timeline -> edited mapping intervals.
    tl_map = render_report.get("timeline_to_rendered")
    intervals: list[tuple[float, float, float]] = []
    if isinstance(tl_map, list) and tl_map:
        for item in tl_map:
            if not isinstance(item, Mapping):
                continue
            try:
                ts = float(item["timeline_start"])
                te = float(item["timeline_end"])
                es = float(item["edited_start"])
            except (KeyError, TypeError, ValueError):
                continue
            if te > ts:
                intervals.append((ts, te, es))
    else:
        cursor = 0.0
        for keep in edit.keep:
            intervals.append((keep.start_s, keep.end_s, cursor))
            cursor += keep.end_s - keep.start_s
        if total_dur <= 0.0:
            total_dur = cursor

    first_seen: dict[str, float] = {}
    for turn in turns:
        speaker = str(turn.get("speaker") or turn.get("label") or "").strip()
        if not speaker or speaker.lower() in {"unknown", "none", "silence"}:
            continue
        if speaker in first_seen:
            continue
        try:
            t_start = float(turn.get("start", turn.get("start_s", 0.0)))
            t_end = float(turn.get("end", turn.get("end_s", t_start)))
        except (TypeError, ValueError):
            continue
        for ts, te, es in intervals:
            if t_end > ts and t_start < te:
                edited_start = es + max(0.0, t_start - ts)
                first_seen[speaker] = edited_start
                break

    ordered = sorted(first_seen.items(), key=lambda pair: pair[1])
    entries: list[LowerThirdEntry] = []
    prev_end = -1.0
    for speaker, raw_start in ordered:
        start = max(0.0, raw_start)
        if prev_end >= 0.0 and start < prev_end + 0.1:
            start = prev_end + 0.1
        end = start + display_dur
        if total_dur > 0.0:
            if start >= total_dur - 0.3:
                continue
            end = min(end, total_dur)
        if end - start < 0.3:
            continue
        entries.append(
            LowerThirdEntry(
                speaker=speaker,
                title=str(titles.get(speaker, "") or "").strip(),
                start_s=round(start, 3),
                end_s=round(end, 3),
            )
        )
        prev_end = end
    return entries


def build_lower_thirds_ass(
    entries: Sequence[LowerThirdEntry],
    width: int,
    height: int,
    *,
    font_name: str = "DejaVu Sans",
) -> str:
    """Render an ASS subtitle document containing animated speaker lower thirds."""
    w = max(64, int(width))
    h = max(64, int(height))
    name_size = max(18, int(round(h * 0.042)))
    title_size = max(13, int(round(h * 0.026)))
    margin_x = max(24, int(round(w * 0.05)))
    base_y = max(40, int(round(h * 0.86)))
    title_y = base_y + int(round(name_size * 1.15))
    slide_px = max(20, int(round(w * 0.03)))

    safe_font = escape_ass_text(font_name) or "DejaVu Sans"
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        (
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
            "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding"
        ),
        (
            f"Style: LTName,{safe_font},{name_size},&H00FFFFFF,&H00FFFFFF,"
            f"&H40000000,&H99111114,1,0,0,0,100,100,0,0,3,6,0,7,{margin_x},{margin_x},20,1"
        ),
        (
            f"Style: LTTitle,{safe_font},{title_size},&H00DCDCE4,&H00DCDCE4,"
            f"&H40000000,&H80111114,0,0,0,0,100,100,0,0,3,4,0,7,{margin_x},{margin_x},20,1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for entry in entries:
        t0 = format_ass_time(entry.start_s)
        t1 = format_ass_time(entry.end_s)
        name_text = escape_ass_text(entry.speaker)
        if not name_text:
            continue
        start_x = max(0, margin_x - slide_px)
        name_tag = f"{{\\an7\\fad(300,300)\\move({start_x},{base_y},{margin_x},{base_y},0,350)}}"
        lines.append(f"Dialogue: 2,{t0},{t1},LTName,,0,0,0,,{name_tag}{name_text}")
        if entry.title:
            title_text = escape_ass_text(entry.title)
            if title_text:
                title_tag = (
                    f"{{\\an7\\fad(350,300)\\move({start_x},{title_y},{margin_x},{title_y},0,380)}}"
                )
                lines.append(f"Dialogue: 2,{t0},{t1},LTTitle,,0,0,0,,{title_tag}{title_text}")
    return "\n".join(lines) + "\n"


def watermark_overlay_expr(position: str, margin_px: int = 24) -> str:
    """Return ffmpeg overlay x:y expression for the requested corner."""
    m = max(0, int(margin_px))
    if position == "top_left":
        return f"{m}:{m}"
    if position == "bottom_left":
        return f"{m}:H-h-{m}"
    if position == "bottom_right":
        return f"W-w-{m}:H-h-{m}"
    return f"W-w-{m}:{m}"


def _encode_args(encoder: str) -> tuple[list[str], str, list[str], str]:
    choice = select_encoder(encoder)
    return list(choice.input_options), choice.codec, list(choice.options), choice.vf_suffix


def burn_ass_overlay(
    video_path: Path,
    ass_path: Path,
    output_path: Path,
    *,
    encoder: str = "auto",
) -> None:
    """Burn an ASS overlay (e.g. lower thirds) onto ``video_path`` with audio stream copy."""
    in_opts, codec, enc_opts, vf_suffix = _encode_args(encoder)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".lt-", dir=output_path.parent) as tmp_dir:
        tmp_root = Path(tmp_dir)
        safe_ass = tmp_root / "overlay.ass"
        safe_ass.write_bytes(ass_path.read_bytes())
        tmp_path = tmp_root / f"out{output_path.suffix or '.mp4'}"
        vf = "ass=overlay.ass" + (f",{vf_suffix}" if vf_suffix else "")
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            *in_opts,
            "-i", str(video_path.resolve()),
            "-vf", vf,
            "-c:v", codec, *enc_opts,
            *([] if codec == "h264_vaapi" else ["-pix_fmt", "yuv420p"]),
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(tmp_path),
        ]
        res = subprocess.run(cmd, cwd=tmp_root, capture_output=True, text=True, check=False)
        if res.returncode:
            raise RuntimeError(f"lower thirds burn failed: {res.stderr.strip()}")
        tmp_path.replace(output_path)


def apply_watermark(
    video_path: Path,
    watermark_path: Path,
    output_path: Path,
    *,
    position: str = "top_right",
    opacity: float = 0.85,
    scale_ratio: float = 0.12,
    margin_px: int = 24,
    encoder: str = "auto",
) -> None:
    """Composite a logo/watermark image onto ``video_path`` keeping audio untouched."""
    alpha = max(0.0, min(1.0, float(opacity)))
    if alpha <= 0.0:
        if video_path != output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(video_path.read_bytes())
        return

    info = probe(video_path)
    vw = max(64, int(info.width or 1920))
    wm_w = max(24, int(round(vw * max(0.03, min(0.5, float(scale_ratio))))) // 2 * 2)
    xy = watermark_overlay_expr(position, margin_px)
    in_opts, codec, enc_opts, vf_suffix = _encode_args(encoder)
    vaapi_tail = f",{vf_suffix}" if vf_suffix else ""
    filter_complex = (
        f"[1:v]scale={wm_w}:-2,format=rgba,colorchannelmixer=aa={alpha:.3f}[wm];"
        f"[0:v][wm]overlay={xy}:format=auto{vaapi_tail}[v]"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".wm-", suffix=output_path.suffix or ".mp4", dir=output_path.parent, delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
    try:
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            *in_opts,
            "-i", str(video_path),
            "-i", str(watermark_path),
            "-filter_complex", filter_complex,
            "-map", "[v]", "-map", "0:a?",
            "-c:v", codec, *enc_opts,
            *([] if codec == "h264_vaapi" else ["-pix_fmt", "yuv420p"]),
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(tmp_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode:
            raise RuntimeError(f"watermark overlay failed: {res.stderr.strip()}")
        tmp_path.replace(output_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def concat_intro_outro(
    main_video: Path,
    output_path: Path,
    *,
    intro_path: Path | None = None,
    outro_path: Path | None = None,
    width: int,
    height: int,
    fps: str,
    encoder: str = "auto",
) -> dict[str, float]:
    """Prepend optional intro and append optional outro, normalized to project specs."""
    main_dur = float(probe(main_video).duration_s or 0.0)
    if intro_path is None and outro_path is None:
        if main_video != output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(main_video.read_bytes())
        return {"intro_duration_s": 0.0, "main_duration_s": main_dur, "outro_duration_s": 0.0}

    output_path.parent.mkdir(parents=True, exist_ok=True)
    parts: list[tuple[Path, float, bool]] = []
    intro_dur = 0.0
    outro_dur = 0.0
    if intro_path is not None:
        intro_info = probe(intro_path)
        intro_dur = max(0.0, float(intro_info.duration_s or 0.0))
        if intro_dur <= 0.0:
            raise RuntimeError(f"intro clip has zero duration: {intro_path}")
        parts.append((intro_path, intro_dur, bool(intro_info.audio_codec)))
    main_info = probe(main_video)
    parts.append((main_video, max(0.0, main_dur), bool(main_info.audio_codec)))
    if outro_path is not None:
        outro_info = probe(outro_path)
        outro_dur = max(0.0, float(outro_info.duration_s or 0.0))
        if outro_dur <= 0.0:
            raise RuntimeError(f"outro clip has zero duration: {outro_path}")
        parts.append((outro_path, outro_dur, bool(outro_info.audio_codec)))

    with tempfile.TemporaryDirectory(prefix=".brand-", dir=output_path.parent) as tmp_dir:
        in_opts, codec, enc_opts, vf_suffix = _encode_args(encoder)
        vaapi_tail = f",{vf_suffix}" if vf_suffix else ""
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", *in_opts]
        filter_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, (part_path, part_dur, has_audio) in enumerate(parts):
            cmd.extend(["-i", str(part_path)])
            filter_parts.append(
                f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},setpts=PTS-STARTPTS"
                f"[v{idx}]"
            )
            if has_audio:
                fade_filters: list[str] = []
                fade_s = min(0.25, max(0.0, part_dur * 0.25))
                if idx > 0 and fade_s >= 0.02:
                    fade_filters.append(f"afade=t=in:st=0:d={fade_s:.4f}")
                if idx < len(parts) - 1 and fade_s >= 0.02:
                    fade_out_st = max(0.0, part_dur - fade_s)
                    fade_filters.append(f"afade=t=out:st={fade_out_st:.4f}:d={fade_s:.4f}")
                fade_tail = ("," + ",".join(fade_filters)) if fade_filters else ""
                filter_parts.append(
                    f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                    f"asetpts=PTS-STARTPTS{fade_tail}[a{idx}]"
                )
            else:
                dur = max(0.05, part_dur)
                filter_parts.append(
                    f"anullsrc=r=48000:cl=stereo,atrim=duration={dur:.6f}[a{idx}]"
                )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        filter_parts.append(
            f"{''.join(concat_inputs)}concat=n={len(parts)}:v=1:a=1[vout_raw][aout];"
            f"[vout_raw]null{vaapi_tail}[vout]"
        )
        out_tmp = Path(tmp_dir) / "branded.mp4"
        cmd.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", codec, *enc_opts,
            *([] if codec == "h264_vaapi" else ["-pix_fmt", "yuv420p"]),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            str(out_tmp),
        ])
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode:
            raise RuntimeError(f"intro/outro concat failed: {res.stderr.strip()}")
        out_tmp.replace(output_path)

    return {
        "intro_duration_s": round(intro_dur, 4),
        "main_duration_s": round(main_dur, 4),
        "outro_duration_s": round(outro_dur, 4),
    }
