"""Isolated pyannote worker; model credentials stay in the environment."""

import json
import math
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from studio.core.proc import gpu_device_env, run_logged
from studio.modules.manager import ModuleManager

WORKER = """
import json, os, sys
# pyannote.audio 3.x checkpoints are Lightning pickles; torch >= 2.6 (needed for
# Blackwell GPUs) loads weights only by default and rejects them. The weights
# come from the pinned pyannote repositories on Hugging Face.
os.environ.setdefault('TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD', '1')
import torch
from pyannote.audio import Pipeline
model, device, audio, output = sys.argv[1:5]
_mps = getattr(getattr(torch, 'backends', None), 'mps', None)
_has_mps = _mps is not None and bool(_mps.is_available())
if device == 'auto':
    device = 'cuda' if torch.cuda.is_available() else ('mps' if _has_mps else 'cpu')
elif device == 'mps' and not _has_mps:
    device = 'cpu'
known = {'num_speakers': int(sys.argv[5])} if len(sys.argv) > 5 and int(sys.argv[5]) else {}
token = os.environ.get('HF_TOKEN') or os.environ.get('HUGGINGFACE_TOKEN') or None
if not token:
    os.environ.setdefault('HF_HUB_OFFLINE', '1')
try:
    pipeline = Pipeline.from_pretrained(model, token=token)
except TypeError:
    pipeline = Pipeline.from_pretrained(model, use_auth_token=token)
if pipeline is None:
    raise RuntimeError('diarization model unavailable; check model access and HF_TOKEN')
pipeline.to(torch.device(device))
# One input, or a JSON list of [audio, output] pairs: one model load for many files.
jobs = json.load(open(audio[1:], encoding='utf-8')) if audio.startswith('@') else [[audio, output]]
for audio, output in jobs:
    embeddings = {}
    try:
        raw_out = pipeline(audio, return_embeddings=True, **known)
    except TypeError:
        raw_out = pipeline(audio, **known)
    if isinstance(raw_out, tuple) and len(raw_out) == 2:
        annotation, centroids = raw_out
        annotation = getattr(annotation, 'speaker_diarization', annotation)
        for label, vector in zip(annotation.labels(), centroids):
            values = [float(value) for value in vector]
            if all(value == value for value in values):
                embeddings[str(label)] = values
    else:
        annotation = getattr(raw_out, 'speaker_diarization', raw_out)
        centroids = getattr(raw_out, 'speaker_embeddings', None)
        if centroids is not None:
            for label, vector in zip(annotation.labels(), centroids):
                values = [float(value) for value in vector]
                if all(value == value for value in values):
                    embeddings[str(label)] = values
    turns = [{'start': float(segment.start), 'end': float(segment.end), 'speaker': str(speaker)}
             for segment, _, speaker in annotation.itertracks(yield_label=True)]
    with open(output, 'w', encoding='utf-8') as stream:
        json.dump({'turns': turns, 'embeddings': embeddings}, stream)
"""


def _has_pyannote_site(python_bin: Path) -> bool:
    """Fast filesystem check that ``python_bin`` belongs to a venv with pyannote.audio."""
    if not python_bin.is_file():
        return False
    venv_root = python_bin.parent.parent
    return any(
        (site / "pyannote" / "audio").is_dir()
        for site in venv_root.glob("lib/python*/site-packages")
    ) or (venv_root / "Lib" / "site-packages" / "pyannote" / "audio").is_dir()


def diarization_interpreter(manager: ModuleManager | None = None) -> Path | None:
    """Return a Python interpreter with ``pyannote.audio`` installed, or ``None``."""
    override = os.environ.get("BSTUDIO_DIARIZATION_PYTHON", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return candidate
    mgr = manager or ModuleManager()
    if mgr.installed("diarization"):
        return mgr.interpreter("diarization")
    if type(mgr).__name__ != "ModuleManager":
        return None
    # Sibling Podcast Reels Forge checkout (same BormoFactory workspace).
    repo_root = Path(__file__).resolve().parents[2]
    for sibling in (
        repo_root.parent / "Podcast Reels Forge" / "whisper-env" / "bin" / "python",
        repo_root.parent / "PodcastReelsForge" / "whisper-env" / "bin" / "python",
    ):
        if _has_pyannote_site(sibling):
            return sibling
    return None


def is_available(manager: ModuleManager | None = None) -> bool:
    """Whether a pyannote diarization interpreter is available."""
    return diarization_interpreter(manager) is not None


@dataclass(frozen=True, slots=True)
class Diarization:
    turns: list[dict[str, Any]]
    # Speaker centroid per label when the pipeline provides one.
    embeddings: dict[str, list[float]] = field(default_factory=dict)


def diarize(
    source: Path, directory: Path, *, model: str, device: str, num_speakers: int = 0
) -> Diarization:
    """pyannote turns of ``source``; ``num_speakers`` > 0 tells it how many people talk."""
    return diarize_many([source], directory, model=model, device=device,
                        num_speakers=num_speakers)[0]


def diarize_many(
    sources: list[Path], directory: Path, *, model: str, device: str, num_speakers: int = 0,
) -> list[Diarization]:
    """pyannote turns of each of ``sources`` with one model load."""
    interpreter = diarization_interpreter()
    if interpreter is None:
        raise RuntimeError("diarization module is missing; install the diarization module")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".diarize-", dir=directory) as temporary:
        jobs = []
        for index, source in enumerate(sources):
            audio = Path(temporary) / f"input-{index}.wav"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
                            "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", str(audio)],
                           capture_output=True, check=True)
            jobs.append([str(audio), str(Path(temporary) / f"turns-{index}.json")])
        if len(jobs) == 1:
            arguments = jobs[0]
        else:
            listing = Path(temporary) / "jobs.json"
            listing.write_text(json.dumps(jobs), encoding="utf-8")
            arguments = [f"@{listing}", ""]
        result = run_logged([str(interpreter), "-c", WORKER,
                             model, device, *arguments, str(num_speakers)],
                            log_dir=directory / "logs", timeout=7200 * len(jobs),
                            keep_logs=True, env=gpu_device_env())
        if result.returncode:
            raise RuntimeError("pyannote worker failed; inspect speakers backend logs")
        return [_checked(json.loads(Path(output).read_text(encoding="utf-8")))
                for _audio, output in jobs]


def _checked(payload: Any) -> Diarization:
    if not isinstance(payload, dict):
        raise ValueError("pyannote worker returned malformed output")
    turns, embeddings = payload.get("turns"), payload.get("embeddings", {})
    if not isinstance(embeddings, dict) or not all(
        isinstance(vector, list) and vector and all(isinstance(v, (int, float)) for v in vector)
        for vector in embeddings.values()
    ):
        raise ValueError("pyannote worker returned malformed embeddings")
    if not isinstance(turns, list) or not all(isinstance(turn, dict) for turn in turns):
        raise ValueError("pyannote worker returned malformed turns")
    checked: list[dict[str, Any]] = turns
    for turn in checked:
        start, end = float(turn["start"]), float(turn["end"])
        if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
            raise ValueError("invalid pyannote turn timing")
        if not isinstance(turn["speaker"], str) or not turn["speaker"]:
            raise ValueError("invalid pyannote speaker label")
    return Diarization(checked, {str(k): [float(v) for v in vector]
                                 for k, vector in embeddings.items()})
