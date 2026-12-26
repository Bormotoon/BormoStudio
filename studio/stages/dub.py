"""Optional local dubbing stage (DubStage) fitting translated TTS phrases to timeline slots."""

from __future__ import annotations

import json
import subprocess
import tempfile
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from studio.core.media import build_atempo_chain, probe
from studio.core.project import Project, stable_fingerprint
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput


@dataclass(frozen=True, slots=True)
class DubClip:
    wav_path: Path
    start_s: float
    end_s: float


def assemble_dub_track(
    clips: Sequence[DubClip],
    total_duration_s: float,
    output_wav: Path,
    *,
    sample_rate: int = 48000,
) -> Path:
    """Time-fit each synthesized WAV into its slot and mix into a single stereo PCM track."""
    total_samples = max(1, int(round(max(0.1, float(total_duration_s)) * sample_rate)))
    canvas = np.zeros((total_samples, 2), dtype=np.float32)

    with tempfile.TemporaryDirectory(prefix=".dub-") as tmp_dir:
        tmp = Path(tmp_dir)
        for idx, clip in enumerate(clips):
            if not clip.wav_path.is_file() or clip.end_s <= clip.start_s:
                continue
            target_dur = clip.end_s - clip.start_s
            info = probe(clip.wav_path)
            src_dur = max(0.01, float(info.duration_s or target_dur))
            ratio = src_dur / target_dur
            # Clamp tempo change gently so voices stay natural.
            clamped_ratio = max(0.6, min(1.8, ratio))
            af = ",".join([
                *build_atempo_chain(clamped_ratio),
                f"aresample={sample_rate}",
                "aformat=channel_layouts=stereo",
                f"atrim=duration={target_dur:.6f}",
            ])
            fitted = tmp / f"clip-{idx}.wav"
            res = subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-v", "error", "-y",
                    "-i", str(clip.wav_path),
                    "-af", af,
                    "-c:a", "pcm_s16le",
                    "-ar", str(sample_rate), "-ac", "2",
                    str(fitted),
                ],
                capture_output=True, text=True, check=False,
            )
            if res.returncode or not fitted.is_file():
                continue
            with wave.open(str(fitted), "rb") as wf:
                raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
            if raw.size < 2:
                continue
            stereo = (raw.reshape(-1, 2).astype(np.float32)) / 32768.0
            start_idx = max(0, int(round(clip.start_s * sample_rate)))
            end_idx = min(total_samples, start_idx + len(stereo))
            length = end_idx - start_idx
            if length > 0:
                canvas[start_idx:end_idx] += stereo[:length]

    pcm = np.clip(canvas * 32767.0, -32768, 32767).astype(np.int16)
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_wav.with_suffix(".wav.tmp")
    with wave.open(str(tmp_out), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    tmp_out.replace(output_wav)
    return output_wav


def _synthesize_with_dub_module(
    python_exe: Path,
    text: str,
    lang: str,
    out_wav: Path,
    *,
    speaker_ref_wav: Path | None = None,
    timeout_s: float = 120.0,
) -> Path | None:
    """Invoke the isolated ``dub`` module venv to synthesize ``text`` into ``out_wav``."""
    if not text.strip():
        return None
    script = (
        "import json, sys, subprocess\n"
        "payload = json.loads(sys.stdin.read())\n"
        "text, lang, out_wav = payload['text'], payload['lang'], payload['out_wav']\n"
        "try:\n"
        "    import piper  # type: ignore[import-not-found]\n"
        "    model = payload.get('model') or f'{lang}.onnx'\n"
        "    voice = piper.PiperVoice.load(model)\n"
        "    import wave\n"
        "    with wave.open(out_wav, 'wb') as wf:\n"
        "        voice.synthesize(text, wf)\n"
        "except Exception:\n"
        "    res = subprocess.run(\n"
        "        [sys.executable, '-m', 'piper', '--output_file', out_wav],\n"
        "        input=text, text=True, capture_output=True, check=False,\n"
        "    )\n"
        "    if res.returncode:\n"
        "        sys.exit(res.returncode)\n"
    )
    payload = {
        "text": text,
        "lang": lang,
        "out_wav": str(out_wav),
        "speaker_ref_wav": str(speaker_ref_wav) if speaker_ref_wav else None,
    }
    try:
        res = subprocess.run(
            [str(python_exe), "-c", script],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode == 0 and out_wav.is_file():
        return out_wav
    return None


class DubStage:
    id = "dub"
    title = "Dubbing"
    after: tuple[str, ...] = ("timeline", "speakers", "program")
    optional_after: tuple[str, ...] = ("speakers", "program")
    settings_keys: tuple[str, ...] = ("dub",)
    gpu = GpuUse.NONE

    def effective_gpu(self, settings: dict[str, Any]) -> GpuUse:
        dub = settings.get("dub", {})
        if isinstance(dub, dict) and dub.get("enabled", False):
            return GpuUse.TORCH
        return GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        dub = settings.get("dub", {})
        if isinstance(dub, dict) and dub.get("enabled", False):
            return [Requirement("binary", "ffmpeg", "assemble dubbed audio track")]
        return []

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        dub = settings.get("dub", {})
        conf = dub if isinstance(dub, dict) else {}
        if not conf.get("enabled", False):
            return Decision.skip("dubbing is disabled")
        target_lang = str(conf.get("target_language", "") or "").strip()
        if not target_lang:
            return Decision.blocked("dub.target_language is empty", "set dub.target_language")
        if "edited" not in project.transcripts and "timeline" not in project.transcripts:
            return Decision.blocked("transcript is missing", "run timeline")
        return Decision.run({"target_language": target_lang})

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        tl = project.transcripts.get("edited") or project.transcripts.get("timeline")
        tl_text = tl.read_text(encoding="utf-8") if (tl and tl.is_file()) else ""
        return stable_fingerprint("dub-v1", tl_text, settings.get("dub", {}))

    def run(
        self,
        context: StageContext,
        *,
        synthesize_fn: Any = None,
        translator_fn: Any = None,
    ) -> StageOutput:
        conf = context.settings.get("dub", {})
        conf = conf if isinstance(conf, dict) else {}
        lang = str(conf.get("target_language", "") or "en").strip() or "en"
        context.progress(0.1, f"preparing dubbing track ({lang})")
        dub_dir = context.work_dir / "dub"
        dub_dir.mkdir(parents=True, exist_ok=True)
        out_wav = dub_dir / f"dub_{lang}.wav"
        report_path = dub_dir / "dub_report.json"

        tl_path = context.project.transcripts.get("edited") or context.project.transcripts.get(
            "timeline"
        )
        duration_s = 1.0
        segments: list[Any] = []
        if tl_path is not None and tl_path.is_file():
            from studio.core.transcript import Transcript

            tx = Transcript.load(tl_path)
            duration_s = max(0.5, float(tx.duration))
            segments = [s for s in tx.segments if s.text.strip()]

        from studio.core.translate import SourceCue, make_llm_translator, translate_cues

        src_cues = [
            SourceCue(idx, float(s.start), float(s.end), s.text.strip())
            for idx, s in enumerate(segments, 1)
        ]
        translator = (
            translator_fn
            if callable(translator_fn)
            else make_llm_translator(context.settings, context.project.work_dir)
        )
        translated = translate_cues(
            src_cues,
            lang,
            translator=translator,
            cache_path=context.project.work_dir / "cache" / "translations.json",
        )
        context.progress(0.4, f"synthesizing {len(translated)} segment(s)")

        warnings: list[str] = []
        clips: list[DubClip] = []
        synth = synthesize_fn
        if synth is None:
            from studio.modules.manager import ModuleManager

            mgr = ModuleManager()
            if mgr.installed("dub"):
                py_exe = mgr.interpreter("dub")

                def _module_synth(text: str, target_lang: str, wav_path: Path) -> Path | None:
                    return _synthesize_with_dub_module(py_exe, text, target_lang, wav_path)

                synth = _module_synth
            else:
                warnings.append(
                    "optional module 'dub' is not installed; install it via Modules & LLM "
                    "to synthesize speech"
                )
        if callable(synth):
            with tempfile.TemporaryDirectory(prefix=".dub-synth-", dir=dub_dir) as tmp_dir:
                tmp = Path(tmp_dir)
                for cue in translated:
                    wav_out = tmp / f"seg_{cue.id:04d}.wav"
                    produced = synth(cue.translated, lang, wav_out)
                    if produced is not None and Path(produced).is_file():
                        clips.append(DubClip(Path(produced), cue.start_s, cue.end_s))
                assemble_dub_track(clips, duration_s, out_wav)
        else:
            assemble_dub_track([], duration_s, out_wav)

        artifacts: list[Path] = [out_wav, report_path]
        prog_mp4 = next(
            (p for p in context.project.outputs.get("program", ())
             if p.is_file() and p.suffix.lower() == ".mp4"),
            None,
        )
        dub_video: Path | None = None
        if prog_mp4 is not None and clips:
            candidate = dub_dir / f"Episode_{lang}.mp4"
            res = subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-v", "error", "-y",
                    "-i", str(prog_mp4), "-i", str(out_wav),
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-shortest", "-movflags", "+faststart", str(candidate),
                ],
                capture_output=True, text=True, check=False,
            )
            if not res.returncode and candidate.is_file():
                dub_video = candidate
                artifacts.append(dub_video)
            else:
                warnings.append(f"dub video mux failed: {res.stderr.strip()}")

        report_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "target_language": lang,
                    "duration_s": round(duration_s, 3),
                    "audio_path": str(out_wav),
                    "video_path": str(dub_video) if dub_video is not None else None,
                    "segments_total": len(translated),
                    "segments_synthesized": len(clips),
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
        context.progress(1.0, "dubbing report ready")
        outputs = {**context.project.outputs, "dub": artifacts}
        return StageOutput(tuple(artifacts), {"outputs": outputs}, warnings=tuple(warnings))
