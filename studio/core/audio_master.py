"""Studio audio mastering: voice chain, leveler, EBU R128, censor beep/mute, music ducking."""

from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from studio.core.media import probe
from studio.core.proc import run_logged

MASTER_PROFILES = ("off", "natural", "podcast", "broadcast")
CENSOR_AUDIO_MODES = ("off", "beep", "mute")
TRUE_PEAK_DB = -1.0
LOUDNESS_RANGE = 11.0
BEEP_FREQ_HZ = 1000.0
BEEP_DBFS = -18.0
FADE_MS = 5.0
AUDIO_SUFFIXES = frozenset({".wav", ".flac", ".aiff", ".aif"})


class _TimedWordLike(Protocol):
    @property
    def text(self) -> str: ...
    @property
    def start(self) -> float: ...
    @property
    def end(self) -> float: ...


def voice_chain_filters(profile: str) -> list[str]:
    """Return the pre-loudnorm ffmpeg voice processing filters for ``profile``."""
    mode = profile.strip().lower()
    if mode not in MASTER_PROFILES:
        raise ValueError(f"unknown audio master profile: {profile}")
    if mode == "off":
        return []
    if mode == "natural":
        return [
            "highpass=f=80",
            "dynaudnorm=f=500:g=15:p=0.92:m=10.0:s=12.0",
        ]
    if mode == "podcast":
        return [
            "highpass=f=80",
            "equalizer=f=220:t=q:w=1.2:g=1.5",
            "equalizer=f=3200:t=q:w=1.5:g=1.5",
            "equalizer=f=6800:t=q:w=2.0:g=-2.5",
            "dynaudnorm=f=400:g=15:p=0.92:m=12.0:s=12.0",
        ]
    # "broadcast"
    return [
        "highpass=f=80",
        "equalizer=f=180:t=q:w=1.0:g=2.0",
        "equalizer=f=3500:t=q:w=1.4:g=2.0",
        "equalizer=f=7000:t=q:w=2.2:g=-3.0",
        "acompressor=threshold=-20dB:ratio=3:attack=10:release=120:makeup=2",
        "dynaudnorm=f=400:g=15:p=0.92:m=14.0:s=12.0",
    ]


def measure_loudness(
    path: Path,
    *,
    target_lufs: float = -14.0,
    true_peak_db: float = TRUE_PEAK_DB,
    lra: float = LOUDNESS_RANGE,
    pre_filters: Sequence[str] = (),
) -> dict[str, float] | None:
    """Measure EBU R128 loudness of the first audio stream, or ``None`` if silent/no audio."""
    chain = [
        *pre_filters,
        f"loudnorm=I={target_lufs}:TP={true_peak_db}:LRA={lra}:print_format=json",
    ]
    result = run_logged(
        [
            "ffmpeg", "-nostdin", "-hide_banner", "-i", str(path),
            "-map", "0:a:0?", "-af", ",".join(chain), "-f", "null", "-",
        ],
        timeout=600,
    )
    if result.returncode:
        raise RuntimeError(result.stderr)
    found = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", result.stderr, re.S)
    if found is None:
        return None
    data = json.loads(found.group(0))
    values = {
        key: float(data[key])
        for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    }
    if not math.isfinite(values["input_i"]):
        return None
    return values


def _word_matches_patterns(word: str, patterns: Sequence[str]) -> bool:
    core = re.sub(r"[^\w]", "", word.lower())
    if not core:
        return False
    for raw in patterns:
        pat = raw.lower().strip()
        if not pat:
            continue
        if pat.endswith("*"):
            if core.startswith(pat[:-1]):
                return True
        elif core == pat:
            return True
    return False


def find_censor_spans(
    words: Sequence[_TimedWordLike],
    patterns: Sequence[str],
    *,
    pad_s: float = 0.01,
) -> list[tuple[float, float]]:
    """Return merged ``(start_s, end_s)`` intervals for words matching ``patterns``."""
    clean_patterns = [p.strip() for p in patterns if p.strip()]
    if not clean_patterns or not words:
        return []
    spans: list[tuple[float, float]] = []
    for word in words:
        if _word_matches_patterns(word.text, clean_patterns):
            s = max(0.0, float(word.start) - pad_s)
            e = float(word.end) + pad_s
            if e > s:
                spans.append((s, e))
    if not spans:
        return []
    spans.sort()
    merged: list[tuple[float, float]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe + 0.02:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _apply_censor_to_pcm(
    samples: np.ndarray,
    sample_rate: int,
    spans: Sequence[tuple[float, float]],
    *,
    mode: str,
    beep_freq_hz: float = BEEP_FREQ_HZ,
    beep_dbfs: float = BEEP_DBFS,
    fade_ms: float = FADE_MS,
) -> np.ndarray:
    """Replace ``spans`` in float32 ``(frames, channels)`` audio with beep or silence."""
    out = samples.copy()
    n_frames = out.shape[0]
    if n_frames == 0 or not spans:
        return out
    fade_frames = max(1, round(sample_rate * fade_ms / 1000.0))
    beep_amp = 10.0 ** (beep_dbfs / 20.0)
    for start_s, end_s in spans:
        i0 = max(0, min(n_frames, round(start_s * sample_rate)))
        i1 = max(i0, min(n_frames, round(end_s * sample_rate)))
        if i1 <= i0:
            continue
        length = i1 - i0
        f = min(fade_frames, max(1, length // 4))
        env = np.ones(length, dtype=np.float32)
        if f > 0 and length >= 2:
            ramp = np.linspace(0.0, 1.0, f, dtype=np.float32)
            env[:f] = ramp
            env[-f:] = ramp[::-1]
        if mode == "beep":
            t = (np.arange(length, dtype=np.float64) + i0) / float(sample_rate)
            tone = (np.sin(2.0 * np.pi * beep_freq_hz * t) * beep_amp).astype(np.float32)
            replacement = tone[:, None] * env[:, None]
        else:
            replacement = np.zeros((length, out.shape[1]), dtype=np.float32)
        out[i0:i1] = out[i0:i1] * (1.0 - env[:, None]) + replacement
    return out


def _codec_args_for_output(output_path: Path, audio_bitrate: str) -> list[str]:
    if output_path.suffix.lower() in AUDIO_SUFFIXES:
        return ["-c:a", "pcm_s24le"]
    return ["-c:a", "aac", "-b:a", audio_bitrate, "-movflags", "+faststart"]


def censor_audio_file(
    input_path: Path,
    output_path: Path,
    spans: Sequence[tuple[float, float]],
    *,
    mode: str = "beep",
    sample_rate: int = 48000,
    audio_bitrate: str = "192k",
) -> dict[str, Any]:
    """Censor ``spans`` in ``input_path`` with a 1 kHz beep or mute, preserving video."""
    if mode not in CENSOR_AUDIO_MODES:
        raise ValueError(f"unknown audio censor mode: {mode}")
    if mode == "off" or not spans:
        if input_path.resolve() != output_path.resolve():
            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(input_path, output_path)
        return {"status": "skipped", "spans": 0}

    info = probe(input_path)
    if info.audio_stream_index is None:
        return {"status": "no-audio", "spans": 0}
    channels = max(1, int(info.audio_channels or 2))

    with tempfile.TemporaryDirectory(prefix="bstudio-censor-") as tmp:
        raw_in = Path(tmp) / "in.f32"
        wav_out = Path(tmp) / "censored.wav"
        dec = run_logged(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(input_path),
                "-map", "0:a:0", "-vn", "-ar", str(sample_rate), "-ac", str(channels),
                "-f", "f32le", str(raw_in),
            ],
            timeout=600,
        )
        if dec.returncode:
            raise RuntimeError(dec.stderr)
        data = np.fromfile(raw_in, dtype="<f4")
        usable = (data.size // channels) * channels
        samples = data[:usable].reshape(-1, channels)
        censored = _apply_censor_to_pcm(samples, sample_rate, spans, mode=mode)
        pcm16 = np.clip(censored, -1.0, 32767.0 / 32768.0)
        with wave.open(str(wav_out), "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes((pcm16 * 32768.0).astype("<i2").tobytes())

        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_out = Path(tmp) / f"out{output_path.suffix}"
        has_video = bool(info.video_codec) and output_path.suffix.lower() not in AUDIO_SUFFIXES
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
        if has_video:
            cmd.extend(["-i", str(input_path), "-i", str(wav_out),
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"])
        else:
            cmd.extend(["-i", str(wav_out), "-map", "0:a:0"])
        cmd.extend(["-ar", str(sample_rate), *_codec_args_for_output(output_path, audio_bitrate),
                    str(temp_out)])
        enc = run_logged(cmd, timeout=600)
        if enc.returncode:
            raise RuntimeError(enc.stderr)
        shutil.move(str(temp_out), output_path)
    return {"status": "censored", "mode": mode, "spans": len(spans)}


def mix_background_music(
    speech_path: Path,
    music_path: Path,
    output_path: Path,
    *,
    music_volume_db: float = -18.0,
    music_duck_db: float = -10.0,
    fade_in_s: float = 1.0,
    fade_out_s: float = 1.5,
    audio_bitrate: str = "192k",
) -> dict[str, Any]:
    """Loop/trim ``music_path`` under ``speech_path`` with sidechain auto-ducking."""
    if not music_path.is_file():
        return {"status": "missing-music"}
    info = probe(speech_path)
    if info.audio_stream_index is None:
        return {"status": "no-audio"}
    duration = max(0.05, float(info.duration_s))
    fi = min(fade_in_s, duration * 0.25)
    fo = min(fade_out_s, duration * 0.25)
    fo_start = max(0.0, duration - fo)
    # Stronger ducking when music_duck_db is more negative.
    duck_amount = abs(float(music_duck_db))
    ratio = max(2.0, min(20.0, 2.0 + duck_amount / 2.0))
    threshold = 0.03
    has_video = bool(info.video_codec) and output_path.suffix.lower() not in AUDIO_SUFFIXES

    fc = (
        f"[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=2[voice][sc];"
        f"[1:a]aresample=48000,aformat=channel_layouts=stereo,"
        f"atrim=0:{duration:.6f},asetpts=PTS-STARTPTS,"
        f"volume={music_volume_db:.2f}dB,"
        f"afade=t=in:st=0:d={fi:.3f},"
        f"afade=t=out:st={fo_start:.3f}:d={fo:.3f}[mus];"
        f"[mus][sc]sidechaincompress=threshold={threshold}:ratio={ratio:.2f}"
        f":attack=20:release=350:level_sc=1[ducked];"
        f"[voice][ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[outa]"
    )

    with tempfile.TemporaryDirectory(prefix="bstudio-music-") as tmp:
        temp_out = Path(tmp) / f"out{output_path.suffix}"
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-i", str(speech_path),
            "-stream_loop", "-1", "-i", str(music_path),
            "-filter_complex", fc,
        ]
        if has_video:
            cmd.extend(["-map", "0:v:0", "-c:v", "copy"])
        cmd.extend([
            "-map", "[outa]",
            "-ar", "48000",
            *_codec_args_for_output(output_path, audio_bitrate),
            str(temp_out),
        ])
        result = run_logged(cmd, timeout=1200)
        if result.returncode:
            raise RuntimeError(result.stderr)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(temp_out), output_path)
    return {
        "status": "mixed",
        "music": music_path.name,
        "music_volume_db": music_volume_db,
        "music_duck_db": music_duck_db,
    }


def master_audio_file(
    input_path: Path,
    output_path: Path,
    *,
    profile: str = "broadcast",
    target_lufs: float = -14.0,
    true_peak_db: float = TRUE_PEAK_DB,
    audio_bitrate: str = "192k",
    censor_spans: Sequence[tuple[float, float]] = (),
    censor_mode: str = "off",
    music_path: Path | None = None,
    music_volume_db: float = -18.0,
    music_duck_db: float = -10.0,
) -> dict[str, Any]:
    """Run censor -> music ducking -> voice chain -> 2-pass EBU R128 loudnorm."""
    pre_filters = voice_chain_filters(profile)
    do_loudnorm = bool(target_lufs) and -70.0 <= float(target_lufs) <= -5.0
    do_censor = censor_mode != "off" and bool(censor_spans)
    do_music = music_path is not None and music_path.is_file()

    if not pre_filters and not do_loudnorm and not do_censor and not do_music:
        if input_path.resolve() != output_path.resolve():
            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(input_path, output_path)
        return {"status": "source"}

    report: dict[str, Any] = {"status": "mastered", "profile": profile}
    with tempfile.TemporaryDirectory(prefix="bstudio-master-") as tmp:
        tmp_dir = Path(tmp)
        current = input_path
        ext = output_path.suffix or input_path.suffix

        if do_censor:
            censored = tmp_dir / f"censored{ext}"
            report["censor"] = censor_audio_file(
                current, censored, censor_spans, mode=censor_mode, audio_bitrate=audio_bitrate
            )
            if report["censor"]["status"] == "censored":
                current = censored

        if do_music and music_path is not None:
            mixed = tmp_dir / f"mixed{ext}"
            report["music"] = mix_background_music(
                current,
                music_path,
                mixed,
                music_volume_db=music_volume_db,
                music_duck_db=music_duck_db,
                audio_bitrate=audio_bitrate,
            )
            if report["music"]["status"] == "mixed":
                current = mixed

        if pre_filters or do_loudnorm:
            info = probe(current)
            has_video = bool(info.video_codec) and output_path.suffix.lower() not in AUDIO_SUFFIXES
            if do_loudnorm:
                measured = measure_loudness(
                    current,
                    target_lufs=float(target_lufs),
                    true_peak_db=true_peak_db,
                    pre_filters=pre_filters,
                )
            else:
                measured = None
            if do_loudnorm and measured is None:
                report["loudness"] = {"status": "no-audio"}
                chain = list(pre_filters)
            elif do_loudnorm and measured is not None:
                loudnorm = (
                    f"loudnorm=I={float(target_lufs)}:TP={true_peak_db}:LRA={LOUDNESS_RANGE}"
                    f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
                    f":measured_LRA={measured['input_lra']}"
                    f":measured_thresh={measured['input_thresh']}"
                    f":offset={measured['target_offset']}:linear=true"
                )
                chain = [*pre_filters, loudnorm]
                report["loudness"] = {
                    "status": "normalized",
                    "target_lufs": float(target_lufs),
                    "true_peak_db": true_peak_db,
                    "input_lufs": measured["input_i"],
                }
            else:
                chain = list(pre_filters)

            if chain:
                temp_out = tmp_dir / f"final{ext}"
                cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(current)]
                if has_video:
                    cmd.extend(["-map", "0:v:0", "-map", "0:a:0", "-c:v", "copy"])
                else:
                    cmd.extend(["-map", "0:a:0"])
                cmd.extend([
                    "-af", ",".join(chain),
                    "-ar", "48000",
                    *_codec_args_for_output(output_path, audio_bitrate),
                    str(temp_out),
                ])
                res = run_logged(cmd, timeout=1200)
                if res.returncode:
                    raise RuntimeError(res.stderr)
                current = temp_out

        output_path.parent.mkdir(parents=True, exist_ok=True)
        if current.resolve() != output_path.resolve():
            shutil.move(str(current), output_path)
    return report
