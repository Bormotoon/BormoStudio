"""Reel layouts beyond plain video: a hook-title band and an audiogram.

Both draw the title with libass from the packaged fonts. The title layout
places the framed picture under a band of ``title_band`` of the height; the
audiogram needs only audio and draws its waveform in the middle of the frame.
"""

from __future__ import annotations

import shutil
import tempfile
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any

from studio.core.proc import run_logged
from studio.stages.reel_codec import codec_input_args, codec_vf_suffix, video_codec_args


def title_band_height(settings: dict[str, Any]) -> int:
    height = int(settings.get("height", 1920))
    return max(2, round(height * float(settings.get("title_band", 0.22)) / 2) * 2)


def reel_title(moment: dict[str, Any], settings: dict[str, Any], override: str | None) -> str:
    """The text a title layout shows: the reel override, then the chosen field."""
    if override is not None and override.strip():
        return override.strip()
    first = str(settings.get("title_field", "hook"))
    second = "title" if first == "hook" else "hook"
    return str(moment.get(first) or moment.get(second) or "").strip()


def _ass_color(value: str) -> str:
    return "&H00" + value[5:7] + value[3:5] + value[1:3]


def _clock(seconds: float) -> str:
    ticks = round(seconds * 100)
    hours, ticks = divmod(ticks, 360000)
    minutes, ticks = divmod(ticks, 6000)
    secs, ticks = divmod(ticks, 100)
    return f"{hours}:{minutes:02}:{secs:02}.{ticks:02}"


def title_ass(text: str, duration: float, settings: dict[str, Any]) -> str:
    """One centered title event inside the top band, sized for the band."""
    width, height = int(settings.get("width", 1080)), int(settings.get("height", 1920))
    band = title_band_height(settings)
    seconds = float(settings.get("title_seconds", 0.0))
    end = duration if seconds <= 0 else min(duration, seconds)
    # Two lines of title fit in the band; long titles wrap within the margins.
    size = max(12, round(band * 0.3))
    margin = max(8, round(width * 0.06))
    color = _ass_color(str(settings.get("title_color", "#FFFFFF")))
    font = str(settings.get("title_font", "Montserrat Black"))
    clean = " ".join(text.replace("\\", "").replace("{", "").replace("}", "").split())
    return (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Title,{font},{size},{color},{color},&H00000000,&H00000000,"
        f"0,0,0,0,100,100,0,0,1,0,0,5,{margin},{margin},0,1\n"
        "\n[Events]\nFormat: Layer, Start, End, Style, Name, "
        "MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,{_clock(0)},{_clock(end)},Title,,0,0,0,,"
        f"{{\\an5\\pos({width // 2},{band // 2})}}{clean}\n"
    )


def _escape(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:")


def _encode(command: list[str], output: Path, timeout: float, settings: dict[str, Any]) -> None:
    in_args = codec_input_args(settings)
    vf_suffix = codec_vf_suffix(settings)
    patched = list(command)
    if in_args and "-y" in patched:
        pos = patched.index("-y") + 1
        patched[pos:pos] = in_args
    if vf_suffix:
        if "-vf" in patched:
            idx = patched.index("-vf") + 1
            patched[idx] = f"{patched[idx]},{vf_suffix}"
        elif "-filter_complex" in patched:
            idx = patched.index("-filter_complex") + 1
            graph = patched[idx]
            if graph.endswith("[v]"):
                patched[idx] = f"{graph[:-3]},{vf_suffix}[v]"
            else:
                patched[idx] = f"{graph},{vf_suffix}"
    result = run_logged(
        [*patched, *video_codec_args(settings), "-movflags", "+faststart", str(output)],
        timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError(result.stderr)


def packaged_fonts(folder: Path) -> str:
    """Copy the packaged fonts to a filter-safe folder; return it escaped for libass."""
    fonts = folder / "fonts"
    with as_file(files("studio.resources") / "fonts") as packaged:
        shutil.copytree(packaged, fonts, ignore=shutil.ignore_patterns("licenses"))
    return _escape(fonts)


def title_filter(folder: Path, text: str, duration: float, settings: dict[str, Any]) -> str:
    """A libass filter for the title, with fonts and script copied to a safe folder."""
    script = folder / "title.ass"
    script.write_text(title_ass(text, duration, settings), encoding="utf-8")
    return f"subtitles=filename='{_escape(script)}':fontsdir='{packaged_fonts(folder)}'"


_title_filter = title_filter


def compose_title(
    video: Path, output: Path, text: str, duration: float, settings: dict[str, Any]
) -> None:
    """Put a picture framed to width x (height - band) under the title band."""
    width, height = int(settings.get("width", 1080)), int(settings.get("height", 1920))
    band = title_band_height(settings)
    background = str(settings.get("background_color", "#111114")).replace("#", "0x")
    with tempfile.TemporaryDirectory(prefix="bstudio-title-") as temporary:
        filters = f"pad={width}:{height}:0:{band}:color={background},setsar=1"
        if text:
            filters += "," + _title_filter(Path(temporary), text, duration, settings)
        _encode(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video), "-vf", filters,
             "-map", "0:v:0", "-map", "0:a:0?", "-c:a", "copy"],
            output,
            timeout=max(600, duration * 20),
            settings=settings,
        )


def render_audiogram(
    audio: Path, output: Path, text: str, duration: float, settings: dict[str, Any]
) -> None:
    """A waveform reel from audio alone: background, title band and live waveform."""
    width, height = int(settings.get("width", 1080)), int(settings.get("height", 1920))
    fps = str(settings.get("render_fps", "25"))
    wave_height = max(2, round(height * 0.25 / 2) * 2)
    background = str(settings.get("background_color", "#111114")).replace("#", "0x")
    wave = str(settings.get("waveform_color", "#FFFFFF")).replace("#", "0x")
    with tempfile.TemporaryDirectory(prefix="bstudio-audiogram-") as temporary:
        graph = (
            f"[1:a]aformat=channel_layouts=mono,showwaves=s={width}x{wave_height}"
            f":mode=cline:scale=sqrt:draw=full:rate={fps}:colors={wave}[wave];"
            f"[0:v][wave]overlay=0:(H-h)/2:shortest=1,setsar=1"
        )
        if text:
            graph += "," + _title_filter(Path(temporary), text, duration, settings)
        graph += "[v]"
        _encode(
            ["ffmpeg", "-nostdin", "-v", "error", "-y",
             "-f", "lavfi", "-i", f"color=c={background}:s={width}x{height}:r={fps}"
             f":d={duration:.3f}",
             "-i", str(audio), "-filter_complex", graph, "-map", "[v]", "-map", "1:a:0",
             "-t", f"{duration:.3f}", "-c:a", "aac",
             "-b:a", str(settings.get("audio_bitrate", "192k"))],
            output,
            timeout=max(600, duration * 20),
            settings=settings,
        )


ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "16:9": (1920, 1080),
}

_EMOJI_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("деньги", "прибыль", "доход", "рубл", "доллар", "money", "profit", "revenue"), "💰"),
    (("ошибк", "провал", "нельзя", "стоп", "mistake", "error", "stop", "fail"), "⚠️"),
    (("огонь", "топ", "лучш", "супер", "fire", "best", "top", "amazing"), "🔥"),
    (("идея", "инсайт", "мысль", "секрет", "idea", "insight", "secret"), "💡"),
    (("время", "скорость", "быстр", "минут", "time", "fast", "speed"), "⏱️"),
    (("вопрос", "почему", "зачем", "question", "why"), "❓"),
    (("рост", "масштаб", "результат", "growth", "scale", "result"), "📈"),
    (("код", "нейросет", "модел", "алгоритм", "code", "ai", "model"), "🤖"),
)


def resolve_aspect_size(settings: dict[str, Any]) -> tuple[int, int]:
    """Resolve reel output dimensions from ``aspect`` preset or explicit width/height."""
    aspect = str(settings.get("aspect", "custom"))
    if aspect in ASPECT_DIMENSIONS:
        return ASPECT_DIMENSIONS[aspect]
    return int(settings.get("width", 1080)), int(settings.get("height", 1920))


def apply_caption_emoji(text: str) -> str:
    """Append at most one deterministic topical emoji for a RU/EN trigger word."""
    lower = text.lower()
    for keywords, emoji in _EMOJI_KEYWORDS:
        if any(kw in lower for kw in keywords):
            return text if emoji in text else f"{text} {emoji}"
    return text


def _eval_fps(fps: str) -> float:
    from fractions import Fraction

    return float(Fraction(str(fps)))


def faceless_zoom_filter(
    width: int,
    height: int,
    duration_s: float,
    *,
    zoom: float = 0.06,
    fps: str = "25",
) -> str:
    """Build a subtle Ken Burns zoom-in filter over a blurred background."""
    safe_zoom = max(0.0, min(0.3, float(zoom)))
    if safe_zoom <= 1e-4:
        return (
            f"split[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=20:5[bgb];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    frames = max(2, int(round(max(0.1, duration_s) * _eval_fps(fps))))
    step = safe_zoom / max(1, frames - 1)
    return (
        f"split[bg][fg];"
        f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},boxblur=20:5[bgb];"
        f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"zoompan=z='min(1+{safe_zoom:.4f},1+on*{step:.6f})':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={fps}[fgs];"
        f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2:shortest=1,setsar=1"
    )


def compose_screencast(
    video: Path,
    output: Path,
    duration: float,
    settings: dict[str, Any],
    *,
    split_ratio: float = 0.65,
) -> None:
    """Render a 65/35 screencast layout: full screen on top, speaker webcam crop on bottom."""
    width, height = resolve_aspect_size(settings)
    top_h = max(2, int(round(height * split_ratio)) // 2 * 2)
    bot_h = max(2, height - top_h)
    corner = str(settings.get("webcam_corner", "auto"))
    if corner == "top_left":
        crop_expr = "crop=iw*0.32:ih*0.38:0:0"
    elif corner == "top_right":
        crop_expr = "crop=iw*0.32:ih*0.38:iw*0.68:0"
    elif corner == "bottom_left":
        crop_expr = "crop=iw*0.32:ih*0.38:0:ih*0.62"
    else:
        crop_expr = "crop=iw*0.32:ih*0.38:iw*0.68:ih*0.62"
    background = str(settings.get("background_color", "#111114")).replace("#", "0x")
    graph = (
        f"[0:v]split[scr][cam];"
        f"[scr]scale={width}:{top_h}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{top_h}:(ow-iw)/2:(oh-ih)/2:color={background},setsar=1[top];"
        f"[cam]{crop_expr},scale={width}:{bot_h}:force_original_aspect_ratio=increase,"
        f"crop={width}:{bot_h},setsar=1[bot];"
        f"[top][bot]vstack=inputs=2[v]"
    )
    _encode(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video),
         "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?", "-c:a", "copy"],
        output,
        timeout=max(600, duration * 20),
        settings=settings,
    )


def synthesize_hook_sfx(
    kind: str,
    output_wav: Path,
    *,
    sample_rate: int = 48000,
) -> Path | None:
    """Synthesize a clean procedural opening SFX ('whoosh' or 'pop') without external assets."""
    import wave

    import numpy as np

    if kind == "off":
        return None
    rng = np.random.default_rng(42)
    if kind == "whoosh":
        dur = 0.28
        n = int(sample_rate * dur)
        t = np.linspace(0.0, 1.0, n, dtype=np.float32)
        noise = rng.standard_normal(n).astype(np.float32)
        kernel = np.hanning(31).astype(np.float32)
        kernel /= kernel.sum()
        filtered = np.convolve(noise, kernel, mode="same")
        env = np.maximum(0.0, np.sin(np.pi * t)) ** 1.5
        signal = filtered * env * 0.45
    elif kind == "pop":
        dur = 0.14
        n = int(sample_rate * dur)
        t = np.linspace(0.0, dur, n, dtype=np.float32)
        freq = 520.0 * np.exp(-16.0 * t) + 140.0
        phase = 2.0 * np.pi * np.cumsum(freq) / sample_rate
        env = np.exp(-24.0 * t) * np.minimum(1.0, t / 0.005)
        signal = np.sin(phase) * env * 0.45
    else:
        raise ValueError(f"unsupported hook_sfx kind: {kind!r}")

    pcm = np.clip(signal * 32767.0, -32768, 32767).astype(np.int16)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return output_wav


def mix_hook_sfx(
    video: Path,
    output: Path,
    kind: str,
    *,
    gain_db: float = -8.0,
) -> None:
    """Mix a synthesized hook SFX at the beginning of ``video`` with video stream copy."""
    if kind == "off":
        return
    import subprocess

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".sfx-", dir=output.parent) as tmp_dir:
        tmp = Path(tmp_dir)
        sfx_wav = synthesize_hook_sfx(kind, tmp / "sfx.wav")
        if sfx_wav is None:
            return
        tmp_out = tmp / f"out{output.suffix or '.mp4'}"
        gain = 10.0 ** (float(gain_db) / 20.0)
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-i", str(video),
            "-i", str(sfx_wav),
            "-filter_complex",
            f"[1:a]aformat=channel_layouts=stereo,volume={gain:.4f},apad[sfx];"
            f"[0:a][sfx]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]",
            "-map", "0:v:0", "-map", "[a]",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            str(tmp_out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode:
            raise RuntimeError(f"hook sfx mix failed: {res.stderr.strip()}")
        tmp_out.replace(output)
