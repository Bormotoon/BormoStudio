"""The recorder in the NLE: which angles it makes and the PCM they point to.

One recorder is one angle (furry: Zoom H2essential, split into 2 GB parts
and kept as front, rear and mix tracks plus processed copies, became 30
angles). By default every kind of track is an angle of its own, all parts of
the take one after another in it; ``export.recorder_angles`` chooses instead:

    export:
      recorder_angles:
        - name: Recorder
          left: "Zoom H2essential/Processed voice_front/*"
          right: "Zoom H2essential/Processed voice_rear/*"
        - name: Mix
          files: "Zoom H2essential/*/*_MIX.WAV"

Patterns match file paths inside the material folder. ``left`` and ``right``
build one stereo track of two mono tracks recorded together; ``files`` keeps
the files as they are. Final Cut rejected the H2essential's 32-bit float WAV
("Invalid edit with no respective media"), so every piece is written as
24-bit integer PCM unless it already is integer PCM.
"""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from studio.core.project import Asset, AssetRole, Project
from studio.core.timeline import SourcePlacement

logger = logging.getLogger(__name__)

# Parts of one take start together; farther apart a right track is another take.
PAIR_SLACK_S = 0.5
_MAX_VOLUME_RE = re.compile(r"Peak level dB:\s*([+-]?\d+(?:\.\d+)?)")
_HEADROOM_DB = -0.5


@dataclass(frozen=True, slots=True)
class RecorderPiece:
    """One file of a recorder angle, placed like the recorder file it comes from."""

    asset_id: str
    path: Path
    placement: SourcePlacement
    angle: str
    label: str


def recorder_pieces(project: Project, settings: dict[str, Any], output_dir: Path,
                    ) -> list[RecorderPiece]:
    conf = settings.get("export", {})
    conf = conf if isinstance(conf, dict) else {}
    assets = {asset.id: asset for asset in project.assets}
    placed = [(assets[placement.asset_id], placement) for placement in project.placements
              if placement.asset_id in assets
              and assets[placement.asset_id].role is AssetRole.RECORDER]
    placed.sort(key=lambda item: item[1].offset_s)
    chosen = conf.get("recorder_angles")
    groups = (_configured(chosen, placed) if isinstance(chosen, list) and chosen
              else _by_track(placed))
    pieces: list[RecorderPiece] = []
    for name, members, right in groups:
        for number, (asset, placement) in enumerate(members, 1):
            label = f"{name} {number}" if len(members) > 1 else name
            piece_id = f"recorder-{_slug(name)}-{number}"
            target = output_dir / f"{piece_id}.wav"
            if right is not None:
                partner = _partner(placement, right)
                if partner is None:
                    raise ValueError(f"export.recorder_angles {name!r}: no right track "
                                     f"recorded with {asset.path}")
                _stereo(project, asset, placement, *partner, target)
                pieces.append(RecorderPiece(piece_id, target, placement, name, label))
                continue
            source = _audio(project, asset)
            codec = str(asset.manual.get("media_info", {}).get("audio_codec") or "")
            # A repaired copy is written by Studio as integer PCM.
            if source != project.source_dir / asset.path or codec.startswith("pcm_s"):
                pieces.append(RecorderPiece(asset.id, source, placement, name, label))
                continue
            _integer_copy(source, target)
            pieces.append(RecorderPiece(piece_id, target, placement, name, label))
    return pieces


Group = tuple[str, list[tuple[Asset, SourcePlacement]], list[tuple[Asset, SourcePlacement]] | None]


def _configured(chosen: list[Any], placed: list[tuple[Asset, SourcePlacement]]) -> list[Group]:
    groups: list[Group] = []
    for index, entry in enumerate(chosen, 1):
        if not isinstance(entry, dict):
            raise ValueError("export.recorder_angles: each angle is a mapping")
        name = str(entry.get("name") or f"Recorder {index}")

        def matching(pattern: Any) -> list[tuple[Asset, SourcePlacement]]:
            return [item for item in placed if fnmatch(str(item[0].path), str(pattern))]

        if "left" in entry or "right" in entry:
            left, right = matching(entry.get("left")), matching(entry.get("right"))
            if not left or not right:
                raise ValueError(f"export.recorder_angles {name!r}: no placed recorder file "
                                 f"matches {'left' if not left else 'right'}")
            groups.append((name, left, right))
        else:
            files = matching(entry.get("files", "*"))
            if not files:
                raise ValueError(f"export.recorder_angles {name!r}: no placed recorder file "
                                 "matches files")
            groups.append((name, files, None))
    return groups


def _by_track(placed: list[tuple[Asset, SourcePlacement]]) -> list[Group]:
    """One angle per kind of track: the file name without its take and part numbers."""
    tracks: dict[str, list[tuple[Asset, SourcePlacement]]] = {}
    for item in placed:
        tracks.setdefault(track_key(item[0].path), []).append(item)
    if len(tracks) == 1:
        return [("Recorder", next(iter(tracks.values())), None)]
    return [(f"Recorder {key}" if key else f"Recorder {index}", members, None)
            for index, (key, members) in enumerate(tracks.items(), 1)]


def track_key(path: Path) -> str:
    """``030326_153740_001_FRONT.WAV`` and ``030326_145845_FRONT_RAW.WAV`` → ``FRONT``."""
    stem = re.sub(r"\d+", " ", path.stem)
    stem = re.sub(r"(?i)\braw\b", " ", stem.replace("_", " "))
    return " ".join(stem.split()).upper()


def _partner(placement: SourcePlacement, right: list[tuple[Asset, SourcePlacement]],
             ) -> tuple[Asset, SourcePlacement] | None:
    best = min(right, key=lambda item: abs(item[1].offset_s - placement.offset_s))
    return best if abs(best[1].offset_s - placement.offset_s) <= PAIR_SLACK_S else None


def _audio(project: Project, asset: Asset) -> Path:
    """The recorder file its placement was measured on: repaired when it was."""
    repaired = project.outputs.get(f"recorder:{asset.id}", [])
    return next((path for path in repaired if path.is_file()), project.source_dir / asset.path)


def _mono(asset: Asset) -> str:
    from studio.core.channels import effective_audio

    channels = effective_audio(asset).channels or (0,)
    gain = 1.0 / len(channels)
    return "pan=mono|c0=" + "+".join(f"{gain:g}*c{channel}" for channel in channels)


def _stereo(project: Project, left: Asset, placement: SourcePlacement,
            right: Asset, right_placement: SourcePlacement, target: Path) -> None:
    """Left track in the left channel, the right one beside it, sample for sample."""
    # Seconds of the right file before the left one starts (negative: after).
    left_path = _audio(project, left)
    right_path = _audio(project, right)
    lead = (placement.offset_s - right_placement.offset_s) / right_placement.k
    shift = (f"atrim=start={lead:.6f},asetpts=PTS-STARTPTS" if lead > 0
             else f"adelay=delays={-lead * 1000:.3f}:all=1")
    duration = placement.duration_s
    peaks = [p for p in (_detect_peak_db(left_path), _detect_peak_db(right_path)) if p is not None]
    peak_db = max(peaks) if peaks else None
    post = ""
    if peak_db is not None and peak_db > 0.0:
        gain_db = _HEADROOM_DB - peak_db
        logger.warning(
            "Stereo recorder pair (%s, %s) peaks at +%.2f dBFS; applying %.2f dB gain before "
            "24-bit export to prevent clipping",
            left_path.name, right_path.name, peak_db, gain_db,
        )
        post = f",volume={gain_db:.3f}dB"
    _ffmpeg(["-i", str(left_path), "-i", str(right_path),
             "-filter_complex",
             f"[0:a]{_mono(left)}[l];[1:a]{_mono(right)},{shift},apad[r];"
             f"[l][r]join=inputs=2:channel_layout=stereo:map=0.0-FL|1.0-FR{post}[a]",
             "-map", "[a]", "-t", f"{duration:.6f}"], target)


def _detect_peak_db(source: Path) -> float | None:
    """Measure true floating-point peak level (dBFS) of stream 0:a:0 via ffmpeg astats.

    ``volumedetect`` converts float audio to s16 and saturates at 0.0 dB, so it
    cannot detect 32-bit float overs > 0 dBFS. ``astats`` reports Peak level dB
    in float precision (e.g. +6.02 dB for amplitude 2.0).
    """
    try:
        done = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "info", "-i", str(source),
                "-map", "0:a:0", "-af", "astats=measure_overall=Peak_level:measure_perchannel=0",
                "-f", "null", "-",
            ],
            capture_output=True, text=True,
        )
    except OSError:
        return None
    if done.returncode:
        return None
    match = _MAX_VOLUME_RE.search(done.stderr or "")
    if not match:
        return None
    return float(match.group(1))


def _integer_copy(source: Path, target: Path) -> None:
    peak_db = _detect_peak_db(source)
    args = ["-i", str(source), "-map", "0:a:0"]
    if peak_db is not None and peak_db > 0.0:
        gain_db = _HEADROOM_DB - peak_db
        logger.warning(
            "Recorder source %s peaks at +%.2f dBFS; applying %.2f dB gain before 24-bit export "
            "to prevent clipping",
            source.name, peak_db, gain_db,
        )
        args += ["-af", f"volume={gain_db:.3f}dB"]
    _ffmpeg(args, target)


def _ffmpeg(arguments: list[str], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *arguments,
                           "-c:a", "pcm_s24le", "-rf64", "auto", str(target)],
                          capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"recorder export failed for {target.name}: {done.stderr}")


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "recorder"
