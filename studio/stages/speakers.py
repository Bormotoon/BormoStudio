"""Assign transcript words to isolated microphone tracks by relative energy."""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np

from studio.core.channels import effective_audio
from studio.core.project import (
    Asset,
    AssetRole,
    Project,
    describe_artifact,
    stable_fingerprint,
)
from studio.core.timeline import AudioWarpMap, SourcePlacement, TimeDomain
from studio.core.transcript import Transcript, Word
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput


@dataclass(frozen=True, slots=True)
class SpeakerTurn:
    start: float
    end: float
    speaker: str
    source: str = "mics"


class SpeakersStage:
    id = "speakers"
    title = "Speakers"
    after: tuple[str, ...] = ("timeline",)
    # Settings that can change this stage's result; they alone enter its fingerprint.
    settings_keys: tuple[str, ...] = ("speakers",)
    gpu = GpuUse.NONE

    def effective_gpu(self, settings: dict[str, Any]) -> GpuUse:
        sp = settings.get("speakers") or {}
        method = str(sp.get("method", "auto")).lower()
        if method in {"pyannote", "cascade"}:
            if str(sp.get("device", "auto")).lower() not in {"cpu", "mps"}:
                return GpuUse.TORCH
            if method == "cascade" and sp.get("cascade_vision", True):
                return GpuUse.TORCH
            if method == "cascade" and sp.get("cascade_llm"):
                return GpuUse.LLM
        return GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        speakers = settings.get("speakers", {})
        if isinstance(speakers, dict) and speakers.get("method") in {"pyannote", "cascade"}:
            from studio.stages import speaker_backend

            reqs: list[Requirement] = []
            if not speaker_backend.is_available():
                reqs.append(Requirement("module", "diarization", "pyannote speaker diarization"))
            if (
                speakers.get("method") == "cascade"
                and speakers.get("cascade_llm")
                and settings.get("llm", {}).get("managed")
            ):
                reqs.append(
                    Requirement("llama", str(settings.get("llm", {}).get("model_path", "")),
                                "cascade speaker LLM verification")
                )
            return reqs
        return [Requirement("binary", "ffmpeg", "decode microphone channels")]

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        speakers = settings.get("speakers", {})
        conf = speakers if isinstance(speakers, dict) else {}
        method = str(conf.get("method", "auto"))
        if method == "off":
            return Decision.skip("speaker detection is off")
        if method in {"pyannote", "cascade"}:
            from studio.stages import speaker_backend

            if "timeline" not in project.transcripts:
                return Decision.blocked("timeline transcript is missing", "run timeline")
            if not speaker_backend.is_available():
                return Decision.blocked("diarization module is missing",
                                        "install diarization module")
            return Decision.run({"method": method})
        tracks = microphone_tracks(project, conf)
        if len(set(tracks.values())) < 2:
            return (Decision.skip("fewer than two microphone speakers") if method == "auto"
                    else Decision.blocked("two microphone speakers are required",
                                          "configure speakers.tracks"))
        if "timeline" not in project.transcripts:
            return Decision.blocked("timeline transcript is missing", "run timeline")
        missing = {key.split(":", 1)[0] for key in tracks} - {
            placement.asset_id for placement in project.placements
        }
        if missing:
            return Decision.blocked(f"microphone placements are missing: {sorted(missing)}",
                                    "align recorder tracks before speaker attribution")
        return Decision.run({"method": "mics", "tracks": tracks})

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        transcript = project.transcripts.get("timeline")
        content = (
            transcript.read_text(encoding="utf-8")
            if transcript and transcript.is_file()
            else ""
        )
        conf = settings.get("speakers", {})
        conf = conf if isinstance(conf, dict) else {}
        method = conf.get("method")
        tracks = {} if method in {"pyannote", "cascade"} else microphone_tracks(project, conf)
        selected = {key.split(":", 1)[0] for key in tracks}
        llm_identity: object = None
        if method == "cascade" and transcript and transcript.is_file():
            from studio.stages.speaker_cascade import CASCADE_VERSION, cascade_sources

            selected = {asset.id for asset, _placement in cascade_sources(
                project, Transcript.load(transcript),
                float(conf.get("cascade_min_source_s", 30.0)))}
            if conf.get("cascade_llm", True):
                from studio.llm.session import model_identity

                llm = settings.get("llm", {})
                roles = llm.get("roles", {}) if isinstance(llm, dict) else {}
                llm_identity = (model_identity(settings), roles.get("speakers", {}),
                                bool(isinstance(llm, dict) and llm.get("managed")))
            llm_identity = (CASCADE_VERSION, llm_identity)
        if method == "pyannote":
            from studio.stages.timeline import _primary_source_id

            source_id = (Transcript.load(transcript).metadata.get("source_asset_id")
                         or _primary_source_id(project) if transcript and transcript.is_file()
                         else _primary_source_id(project))
            selected = {source_id} if source_id is not None else set()
            if transcript and transcript.is_file() and conf.get("match_files", True):
                try:
                    selected = {item[0] for item in diarization_sources(
                        project, Transcript.load(transcript))}
                except ValueError:
                    pass
        identities = [describe_artifact(project.source_dir, project.source_dir / asset.path,
                                        project.work_dir)
                      for asset in project.assets if asset.id in selected]
        from studio.core.settings import fingerprint_view

        profile_digest = ""
        profile_name = str(conf.get("profile", "") or "").strip()
        if profile_name:
            try:
                from studio.core.profiles import voices_path

                vp = voices_path(profile_name)
                if vp.is_file():
                    profile_digest = vp.read_text(encoding="utf-8")
            except (OSError, ValueError):
                profile_digest = ""

        return stable_fingerprint(
            "speakers-v7", content, tracks, identities, project.placements,
            [warp for warp in project.audio_warp_maps if warp.source_asset_id in selected],
            # num_speakers came later: at its default it leaves results reusable.
            {key: value for key, value in fingerprint_view("speakers", conf).items()
             if not (key == "num_speakers" and not value)},
            *([] if not profile_digest else [profile_digest]),
            *([] if llm_identity is None else [llm_identity]),
        )

    def run(self, context: StageContext) -> StageOutput:
        conf = context.settings.get("speakers", {})
        conf = conf if isinstance(conf, dict) else {}
        transcript = Transcript.load(context.project.transcripts["timeline"])
        if conf.get("method") == "pyannote":
            return run_pyannote(context, transcript, conf)
        if conf.get("method") == "cascade":
            return run_cascade_stage(context, transcript, conf)
        step = float(conf.get("step_s", 0.05))
        context.progress(0.1, "building microphone envelopes")
        tracks = microphone_tracks(context.project, conf)
        placements = {item.asset_id: item for item in context.project.placements}
        assets = {asset.id: asset for asset in context.project.assets}
        from studio.stages.speaker_identity import voice_signature

        match_files = bool(conf.get("match_files", True))
        # One recorder file in memory at a time: a long session has dozens of
        # files, and holding them all decoded runs the machine out of memory.
        signatures: dict[str, np.ndarray | None] = {}
        lane_envelopes: dict[str, np.ndarray] = {}
        warped_assets: set[str] = set()
        by_asset: dict[str, list[str]] = {}
        for track in tracks:
            by_asset.setdefault(track.rsplit(":", 1)[0], []).append(track)
        for asset_id, asset_tracks in by_asset.items():
            context.progress(0.1 + 0.7 * (len(lane_envelopes) / max(1, len(tracks))),
                             f"processing {asset_id}")
            asset = assets[asset_id]
            audio_path = recorder_audio(context.project, asset)
            n_channels = int(asset.manual.get("media_info", {}).get("audio_channels") or 1)
            warp = recorder_warp(context.project, asset_id)
            warped_assets.update([asset_id] if warp else [])
            for track in asset_tracks:
                ch_idx = int(track.rsplit(":", 1)[1])
                pan = f"pan=mono|c0=c{ch_idx}" if n_channels > 1 else None
                lane_envelopes[track] = timeline_envelope_stream(
                    audio_path, placements[asset_id], transcript.duration,
                    step_s=step, pan=pan, warp=warp,
                )
                if match_files:
                    from studio.core.media import decode_audio_f32

                    sig_samples = decode_audio_f32(
                        audio_path,
                        sample_rate=16000,
                        channels=1,
                        pan=pan,
                        duration_s=120.0,
                    )
                    signatures[track] = voice_signature(sig_samples)
        identities: dict[str, object] | None = None
        if match_files:
            tracks, identities = match_microphone_lanes(
                context.project, conf, tracks, signatures, placements,
                threshold=float(conf.get("match_threshold", 0.9)),
            )
        profile_slug = str(conf.get("profile", "") or "").strip()
        profile_matches: dict[str, dict[str, object]] = {}
        if profile_slug and signatures:
            from studio.core.profiles import enroll_voice, match_tracks_to_profile

            matched = match_tracks_to_profile(
                profile_slug,
                signatures,
                threshold=float(conf.get("match_threshold", 0.9)),
            )
            if matched:
                old_to_new: dict[str, str] = {}
                for track_id, (saved_name, score) in matched.items():
                    if track_id in tracks:
                        old_label = tracks[track_id]
                        old_to_new[old_label] = saved_name
                        profile_matches[track_id] = {
                            "previous": old_label,
                            "speaker": saved_name,
                            "similarity": score,
                        }
                if old_to_new:
                    tracks = {k: old_to_new.get(v, v) for k, v in tracks.items()}
            if bool(conf.get("update_profile_voices", False)):
                for track_id, sig in signatures.items():
                    if sig is None or track_id not in tracks:
                        continue
                    speaker_name = tracks[track_id]
                    if speaker_name.startswith(("SPEAKER_", "mic", "track")):
                        continue
                    enroll_voice(profile_slug, speaker_name, mfcc=sig)
        envelopes: dict[str, np.ndarray] = {}
        for track, speaker in tracks.items():
            envelope = lane_envelopes[track]
            # Several files/channels assigned to one speaker share one lane.
            envelopes[speaker] = np.maximum(envelopes.get(speaker, np.zeros_like(envelope)),
                                            envelope)
        turns = assign_words_to_mics(
            transcript.words, envelopes, step_s=step,
            margin_db=float(conf.get("margin_db", 6.0)),
            silence_floor_db=float(conf.get("silence_floor_db", -60.0)),
            max_gap_s=float(conf.get("max_gap_s", 0.3)),
        )
        raw_turns = turns
        turns = smooth_short_turns(
            turns, min_turn_s=float(conf.get("min_turn_s", 0.3)),
            max_gap_s=float(conf.get("max_gap_s", 0.3)),
        )
        output = context.work_dir / "stages" / "speakers" / "diarization.json"
        save_turns(output, turns)
        raw_output = output.with_name("diarization.raw.json")
        save_turns(raw_output, raw_turns)
        report = output.with_name("report.json")
        report.write_text(json.dumps({
            "schema_version": 1, "time_domain": "timeline", "method": "mics",
            "tracks": tracks, "step_s": step,
            "map": {asset_id: "AudioWarpMap" if asset_id in warped_assets else "SourcePlacement"
                    for asset_id in sorted({key.rsplit(":", 1)[0] for key in tracks})},
            "smoothing": {"min_turn_s": float(conf.get("min_turn_s", 0.3)),
                          "max_gap_s": float(conf.get("max_gap_s", 0.3)),
                          "policy": "isolated A-B-A known-speaker islands only"},
            "identities": identities,
            "profile_matches": profile_matches or None,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return StageOutput((output, report, raw_output), {
            "outputs": {**context.project.outputs, "speakers": [output, report],
                        "speakers_raw": [raw_output]},
        })


def named_microphone_tracks(project: Project, conf: dict[str, object]) -> dict[str, str]:
    """Lanes whose speaker the user named in settings or on the Material screen."""
    from studio.core.recorder_tracks import microphone_map

    configured = conf.get("tracks", {})
    return {**(configured if isinstance(configured, dict) else {}), **microphone_map(project)}


def _overlap_s(first: SourcePlacement, second: SourcePlacement) -> float:
    def span(item: SourcePlacement) -> tuple[float, float]:
        return item.offset_s, item.offset_s + item.duration_s * item.k

    (a, b), (c, d) = span(first), span(second)
    return max(0.0, min(b, d) - max(a, c))


def match_microphone_lanes(
    project: Project,
    conf: dict[str, object],
    tracks: dict[str, str],
    signatures: dict[str, np.ndarray | None],
    placements: dict[str, SourcePlacement],
    *,
    threshold: float,
) -> tuple[dict[str, str], dict[str, object] | None]:
    """Give one person one name across recorder files that do not play together.

    Lanes in one file, or in files that overlap on the timeline, are different
    people. Names the user gave are kept and can be inherited by matching lanes.
    """
    from studio.stages.speaker_identity import VoiceLabel, match_labels

    groups = sorted({track.rsplit(":", 1)[0] for track in tracks})
    simultaneous = {
        frozenset((first, second))
        for index, first in enumerate(groups) for second in groups[index + 1:]
        if first in placements and second in placements
        and _overlap_s(placements[first], placements[second]) > 1.0
    }
    if len(groups) < 2 or len(simultaneous) == len(groups) * (len(groups) - 1) // 2:
        return tracks, None
    named = named_microphone_tracks(project, conf)
    labels: list[VoiceLabel] = []
    for track, speaker in tracks.items():
        asset_id = track.rsplit(":", 1)[0]
        signature = signatures.get(track)
        if signature is None:
            continue
        placement = placements.get(asset_id)
        labels.append(VoiceLabel(
            asset_id, track, signature, placement.offset_s if placement else 0.0,
            fixed_name=speaker if track in named else None,
        ))
    match = match_labels(labels, threshold=threshold, simultaneous=simultaneous)
    renamed = dict(tracks)
    for label in labels:
        name = match.names[(label.group, label.label)]
        renamed[label.label] = name if name not in tracks else tracks[name]
    changes = {track: renamed[track] for track in tracks if renamed[track] != tracks[track]}
    return renamed, {
        "method": "voice-signature", "threshold": threshold,
        "simultaneous": sorted(sorted(pair) for pair in simultaneous),
        "renamed": changes, "pairs": match.similarities,
    }


def _separate_session(
    asset_id: str, named_assets: set[str], placements: dict[str, SourcePlacement],
    conf: dict[str, object],
) -> bool:
    """An unnamed recorder of another session: its lanes join by voice matching.

    Naming the lanes of one session must not hide the next session's lanes;
    cross-file matching then gives them the names of the same people.
    """
    if asset_id in named_assets or not conf.get("match_files", True):
        return False
    placement = placements.get(asset_id)
    named = [placements[item] for item in named_assets if item in placements]
    return placement is not None and bool(named) and all(
        _overlap_s(placement, other) <= 1.0 for other in named)


def microphone_tracks(project: Project, conf: dict[str, object]) -> dict[str, str]:
    configured = conf.get("tracks", {})
    if not isinstance(configured, dict):
        raise ValueError("speakers.tracks must map asset:channel to speaker")
    from studio.core.recorder_tracks import microphone_map

    # Lanes named on the Material screen are project choices and win over
    # settings defaults for the same channel.
    tracks = {**configured, **microphone_map(project)}
    assets = {asset.id: asset for asset in project.assets if asset.role is AssetRole.RECORDER}
    disabled = {
        f"{track.asset_id}:{channel}"
        for track in project.recorder_tracks if not track.enabled
        for channel in track.channels
    }
    named_assets = {key.rsplit(":", 1)[0] for key in tracks if isinstance(key, str)}
    placements = {item.asset_id: item for item in project.placements}
    for asset in assets.values():
        if named_assets and not _separate_session(asset.id, named_assets, placements, conf):
            # Unnamed files beside named ones (a backup recorder) stay out.
            continue
        # Identical or linked channels are one microphone, not two speakers.
        distinct = effective_audio(asset).channels or (0,)
        if len(distinct) > 1 and conf.get("method", "auto") == "auto":
            continue
        for channel in distinct:
            if f"{asset.id}:{channel}" not in disabled:
                tracks[f"{asset.id}:{channel}"] = f"{asset.id}-ch{channel + 1}"
    for key, speaker in tracks.items():
        if not isinstance(key, str) or not isinstance(speaker, str) or not speaker.strip():
            raise ValueError("speaker tracks require nonempty string names")
        try:
            asset_id, channel_text = key.rsplit(":", 1)
            number = int(channel_text)
        except ValueError as exc:
            raise ValueError(f"invalid microphone track: {key}; use asset_id:channel") from exc
        if asset_id not in assets:
            raise ValueError(f"unknown recorder asset: {asset_id}")
        count = int(assets[asset_id].manual.get("media_info", {}).get("audio_channels") or 1)
        if not 0 <= number < count:
            raise ValueError(f"microphone channel out of range: {key}")
    return tracks


Interval = tuple[float, float]


def _subtract(span: Interval, covered: list[Interval]) -> list[Interval]:
    pieces = [span]
    for start, end in covered:
        pieces = [
            part for left, right in pieces
            for part in ((left, min(right, start)), (max(left, end), right))
            if part[1] - part[0] > 1e-6
        ]
    return pieces


def diarization_sources(
    project: Project, transcript: Transcript, *, all_files: bool = True
) -> list[tuple[str, SourcePlacement, list[Interval]]]:
    """Placed sources to diarize and the timeline each one is responsible for.

    The transcript source comes first. Another placed file is added when it
    covers mostly new timeline (a separate session), so overlapping copies of
    one conversation are not diarized twice.
    """
    from studio.stages.timeline import _primary_source_id

    primary = transcript.metadata.get("source_asset_id") or _primary_source_id(project)
    placements = {item.asset_id: item for item in project.placements}
    if primary not in placements:
        asset = next((item for item in project.assets if item.id == primary), None)
        if asset is not None and not project.placements:
            duration = float(
                asset.manual.get("media_info", {}).get("duration_s") or transcript.duration or 0.0
            )
            placements[str(primary)] = SourcePlacement(
                str(primary), 0.0, 0.0, max(duration, 1e-6), provenance="metadata"
            )
        else:
            raise ValueError("pyannote source placement is missing; run sync")
    roles = {asset.id: asset.role for asset in project.assets}
    others = sorted(
        (item for item in project.placements
         if item.asset_id != primary
         and roles.get(item.asset_id) in {AssetRole.CAMERA, AssetRole.RECORDER}),
        key=lambda item: -item.duration_s * item.k,
    )
    chosen: list[tuple[str, SourcePlacement, list[Interval]]] = []
    covered: list[Interval] = []
    for item in [placements[str(primary)], *(others if all_files else [])]:
        span = (max(0.0, item.offset_s),
                min(transcript.duration, item.offset_s + item.duration_s * item.k))
        if span[1] <= span[0]:
            continue
        new = _subtract(span, covered)
        length = sum(end - start for start, end in new)
        if chosen and (length < 5.0 or length < 0.5 * (span[1] - span[0])):
            continue
        chosen.append((item.asset_id, item, new))
        covered.extend(new)
    return chosen


def _timeline_turns(
    raw: list[dict[str, Any]], placement: SourcePlacement, intervals: list[Interval],
    duration: float, label: Callable[[str], str],
) -> list[SpeakerTurn]:
    turns = []
    for item in raw:
        start = max(float(item["start"]), placement.in_s)
        end = min(float(item["end"]), placement.in_s + placement.duration_s)
        if end <= start:
            continue
        left = max(0.0, placement.offset_s + (start - placement.in_s) * placement.k)
        right = min(duration, placement.offset_s + (end - placement.in_s) * placement.k)
        for low, high in intervals:
            clipped = (max(left, low), min(right, high))
            if clipped[1] > clipped[0]:
                turns.append(SpeakerTurn(*clipped, label(item["speaker"]), "pyannote"))
    return turns


def run_pyannote(context: StageContext, transcript: Transcript, conf: dict) -> StageOutput:
    from studio.stages import speaker_backend
    from studio.stages.speaker_identity import VoiceLabel, match_labels, voice_signature

    project = context.project
    directory = context.work_dir / "stages" / "speakers"
    sources = diarization_sources(project, transcript,
                                  all_files=bool(conf.get("match_files", True)))
    assets = {asset.id: asset for asset in project.assets}
    results = []
    for order, (asset_id, placement, intervals) in enumerate(sources):
        path = recorder_audio(project, assets[asset_id])
        diarization = speaker_backend.diarize(
            path, directory if order == 0 else directory / "sources" / asset_id,
            model=str(conf.get("model", "pyannote/speaker-diarization-3.1")),
            device=str(conf.get("device", "auto")),
            num_speakers=int(conf.get("num_speakers", 0) or 0),
        )
        results.append((asset_id, placement, intervals, path, diarization))
    names: dict[tuple[str, str], str] = {
        (asset_id, str(turn["speaker"])): str(turn["speaker"])
        for asset_id, _p, _i, _path, result in results[:1] for turn in result.turns
    }
    identities: dict[str, object] | None = None
    if len(results) > 1:
        labels = sorted({(asset_id, str(turn["speaker"]))
                         for asset_id, _p, _i, _path, result in results
                         for turn in result.turns})
        embedded = all(label in result.embeddings
                       for asset_id, _p, _i, _path, result in results
                       for owner, label in labels if owner == asset_id)
        voices = []
        for order, (asset_id, placement, _intervals, path, result) in enumerate(results):
            samples = None if embedded else decode_channels(path, 1)[:, 0]
            for owner, label in labels:
                if owner != asset_id:
                    continue
                own = [turn for turn in result.turns if turn["speaker"] == label]
                if embedded:
                    signature = np.asarray(result.embeddings[label], dtype=np.float64)
                else:
                    assert samples is not None
                    pieces = [samples[int(float(turn["start"]) * 16000):
                                      int(float(turn["end"]) * 16000)] for turn in own]
                    found = voice_signature(np.concatenate(pieces)) if pieces else None
                    if found is None:
                        continue
                    signature = found
                start = min(float(turn["start"]) for turn in own)
                first = placement.offset_s + (start - placement.in_s) * placement.k
                # Labels of the transcript source name the shared speakers.
                voices.append(VoiceLabel(asset_id, label, signature, order * 1e7 + first))
        threshold = float(conf.get("embedding_threshold" if embedded else "match_threshold",
                                   0.5 if embedded else 0.9))
        match = match_labels(voices, threshold=threshold)
        names.update(match.names)
        identities = {
            "method": "pyannote-embedding" if embedded else "voice-signature",
            "threshold": threshold,
            "sources": [asset_id for asset_id, *_rest in results],
            "names": {f"{group}:{label}": name for (group, label), name in names.items()},
            "pairs": match.similarities,
        }
    def namer(owner: str) -> Callable[[str], str]:
        return lambda label: names.get((owner, label), f"{label}@{owner}")

    turns = [
        turn
        for asset_id, placement, intervals, _path, result in results
        for turn in _timeline_turns(
            result.turns, placement, intervals, transcript.duration, namer(asset_id)
        )
    ]
    turns.sort(key=lambda turn: (turn.start, turn.end))
    # Preserve intersecting turns as explicit overlap for camera selection.
    boundaries = sorted({value for turn in turns for value in (turn.start, turn.end)})
    resolved = []
    for start, end in zip(boundaries, boundaries[1:], strict=False):
        active = {turn.speaker for turn in turns if turn.start <= start and turn.end >= end}
        if active:
            resolved.append(SpeakerTurn(start, end,
                                       next(iter(active)) if len(active) == 1 else "overlap",
                                       "pyannote"))
    output = directory / "diarization.json"
    raw_output = directory / "diarization.raw.json"
    save_turns(raw_output, turns)
    save_turns(output, smooth_short_turns(merge_adjacent_turns(resolved, 0),
                                        min_turn_s=float(conf.get("min_turn_s", 0.3)),
                                        max_gap_s=0))
    report = directory / "report.json"
    report.write_text(json.dumps({"schema_version": 1, "time_domain": "timeline",
                                 "method": "pyannote", "source_asset_id": sources[0][0],
                                 "model": conf.get("model", "pyannote/speaker-diarization-3.1"),
                                 "device": conf.get("device", "auto"),
                                 "labels": "anonymous; matched across sources"
                                 if identities else "anonymous, local to one primary source",
                                 "identities": identities},
                                ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    logs = tuple(sorted(directory.rglob("logs/*.log")))
    return StageOutput((output, raw_output, report, *logs), {"outputs": {
        **project.outputs, "speakers": [output, report], "speakers_raw": [raw_output],
    }})


def run_cascade_stage(
    context: StageContext, transcript: Transcript, conf: dict,
) -> StageOutput:
    from studio.stages.speaker_cascade import LLM_SCHEMA, run_cascade

    project = context.project
    directory = context.work_dir / "stages" / "speakers"
    session, complete = _cascade_llm(context, conf)
    try:
        segments, report = run_cascade(
            project, transcript, conf, directory,
            lambda asset: recorder_audio(project, asset), context.progress,
            complete=None if complete is None else lambda prompt: complete(
                prompt, LLM_SCHEMA),
        )
    finally:
        if session is not None:
            session.close()
    turns = [SpeakerTurn(item.start, item.end, item.final_speaker(), f"cascade:{item.step}")
             for item in segments]
    output = directory / "diarization.json"
    raw_output = directory / "diarization.raw.json"
    details = directory / "cascade.json"
    save_turns(raw_output, turns)
    max_gap = float(conf.get("max_gap_s", 0.3))
    merged = merge_adjacent_turns(
        [SpeakerTurn(turn.start, turn.end, turn.speaker, "cascade") for turn in turns], max_gap)
    save_turns(output, smooth_short_turns(merged, min_turn_s=float(conf.get("min_turn_s", 0.3)),
                                        max_gap_s=max_gap))
    details.write_text(json.dumps([item.to_dict() for item in segments], ensure_ascii=False)
                       + "\n", encoding="utf-8")
    report_path = directory / "report.json"
    report_path.write_text(json.dumps({
        "schema_version": 1, "time_domain": "timeline", "method": "cascade",
        "model": conf.get("model", "pyannote/speaker-diarization-3.1"),
        "device": conf.get("device", "auto"), **report,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    logs = tuple(sorted(directory.rglob("logs/*.log")))
    return StageOutput((output, raw_output, details, report_path, *logs), {"outputs": {
        **project.outputs, "speakers": [output, report_path], "speakers_raw": [raw_output],
    }})


def _cascade_llm(context: StageContext, conf: dict) -> tuple[Any, Any]:
    """The cascade's own llama session, started only when its step needs it.

    The stage does not declare the LLM to the runner: the model would hold the
    GPU through diarization and Light-ASD, which need it first.
    """
    if not conf.get("cascade_llm", True):
        return None, None
    settings = context.settings
    llm = settings.get("llm", {}) if isinstance(settings.get("llm"), dict) else {}
    if not llm.get("managed") and not conf.get("base_url"):
        return None, None
    from studio.llm.providers import LlamaProvider
    from studio.llm.retries import JsonRequestBudget
    from studio.llm.roles import role_provider
    from studio.llm.session import ManagedLlamaSession

    session = ManagedLlamaSession(llm, context.work_dir) if llm.get("managed") else None
    provider = role_provider(settings, "speakers", "speakers",
                             context.project.work_dir / "cache" / "llm", LlamaProvider)
    budget = JsonRequestBudget(1, 20)
    started = False

    def complete(prompt: str, schema: dict) -> Any:
        nonlocal started
        if session is not None and not started:
            session.ensure()
            started = True
        return budget.request(provider, prompt, schemas=(schema,))

    return session, complete


def recorder_audio(project: Project, asset: Asset) -> Path:
    """The recorder's sound on its repaired clock when sync repaired it."""
    repaired = next((path for path in project.outputs.get(f"recorder:{asset.id}", [])
                     if path.is_file()), None)
    return repaired or project.source_dir / asset.path


def decode_channels(path: Path, channels: int, sample_rate: int = 16000) -> np.ndarray:
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
         "-vn", "-ar", str(sample_rate), "-ac", str(channels), "-f", "f32le", "-"],
        capture_output=True,
    )
    if result.returncode:
        raise RuntimeError(f"microphone decode failed: {result.stderr.decode(errors='replace')}")
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, channels)


def timeline_envelope_stream(
    path: Path, placement: SourcePlacement, duration_s: float,
    *, step_s: float = 0.05, sample_rate: int = 16000,
    stream_index: int | None = None, pan: str | None = None,
    warp: tuple[AudioWarpMap, SourcePlacement] | None = None,
) -> np.ndarray:
    """Compute RMS timeline envelope in O(1) RAM by streaming chunks via ffmpeg."""
    from studio.core.media import iter_audio_chunks_f32

    count = math.ceil(duration_s / step_s)
    boundaries = np.arange(count + 1) * step_s
    source_times = placement.in_s + (boundaries - placement.offset_s) / placement.k
    if warp is not None:
        warped = warped_source_times(boundaries, *warp)
        source_times = np.where(np.isnan(warped), source_times, warped)
    source_times = np.clip(source_times, placement.in_s, placement.in_s + placement.duration_s)
    positions = np.round(source_times * sample_rate).astype(np.int64)
    lengths = np.maximum(np.diff(positions), 1)
    energy_sums = np.zeros(count, dtype=np.float64)

    bin_starts = positions[:-1]
    bin_ends = positions[1:]
    sample_cursor = 0
    for chunk in iter_audio_chunks_f32(
        path, sample_rate=sample_rate, channels=1, stream_index=stream_index, pan=pan
    ):
        chunk_len = int(chunk.shape[0])
        if not chunk_len:
            continue
        chunk_end = sample_cursor + chunk_len
        # Restrict to bins overlapping [sample_cursor, chunk_end).
        lo_bin = int(np.searchsorted(bin_ends, sample_cursor, side="right"))
        hi_bin = int(np.searchsorted(bin_starts, chunk_end, side="left"))
        if lo_bin < hi_bin:
            sq = np.square(chunk, dtype=np.float64)
            cs = np.concatenate(([0.0], np.cumsum(sq)))
            local_starts = np.clip(bin_starts[lo_bin:hi_bin] - sample_cursor, 0, chunk_len)
            local_ends = np.clip(bin_ends[lo_bin:hi_bin] - sample_cursor, 0, chunk_len)
            energy_sums[lo_bin:hi_bin] += cs[local_ends] - cs[local_starts]
        sample_cursor = chunk_end
    return cast(np.ndarray, np.sqrt(np.maximum(energy_sums / lengths, 0.0)))


def timeline_envelope(
    samples: np.ndarray, placement: SourcePlacement, duration_s: float,
    *, step_s: float = 0.05, sample_rate: int = 16000,
    warp: tuple[AudioWarpMap, SourcePlacement] | None = None,
) -> np.ndarray:
    # Integrate sample energy over each mapped bin rather than interpolating a
    # single sample; affine drift and negative offsets preserve RMS evidence.
    count = math.ceil(duration_s / step_s)
    cumulative = np.concatenate(([0.0], np.cumsum(np.square(samples), dtype=np.float64)))
    boundaries = np.arange(count + 1) * step_s
    source_times = placement.in_s + (boundaries - placement.offset_s) / placement.k
    if warp is not None:
        # Piecewise (complex) sync: timeline → target camera file → recorder file.
        warped = warped_source_times(boundaries, *warp)
        source_times = np.where(np.isnan(warped), source_times, warped)
    source_times = np.clip(source_times, placement.in_s,
                           placement.in_s + placement.duration_s)
    positions = np.clip(np.round(source_times * sample_rate).astype(np.int64), 0, len(samples))
    lengths = np.diff(positions)
    energies = np.diff(cumulative[positions]) / np.maximum(lengths, 1)
    return cast(np.ndarray, np.sqrt(np.maximum(energies, 0)))


def warped_source_times(
    timeline_s: np.ndarray, warp: AudioWarpMap, camera: SourcePlacement,
) -> np.ndarray:
    """Recorder file times for timeline times through a warp map; NaN outside it."""
    rendered = camera.in_s + (timeline_s - camera.offset_s) / camera.k
    result = np.full(timeline_s.shape, np.nan)
    for piece in warp.pieces:
        inside = ((rendered >= piece.rendered_start_s)
                  & (rendered <= piece.rendered_start_s + piece.rendered_duration_s))
        ratio = piece.source_duration_s / piece.rendered_duration_s
        result[inside] = (piece.source_start_s
                          + (rendered[inside] - piece.rendered_start_s) * ratio)
    return result


def recorder_warp(
    project: Project, asset_id: str,
) -> tuple[AudioWarpMap, SourcePlacement] | None:
    """The piecewise map of a recorder onto the camera covering the most timeline."""
    cameras = {item.asset_id: item for item in project.placements}
    candidates = [
        (warp, cameras[warp.target_asset_id]) for warp in project.audio_warp_maps
        if warp.source_asset_id == asset_id and warp.target_asset_id in cameras
        and warp.source_domain is TimeDomain.FILE and len(warp.pieces) > 1
    ]
    return max(candidates, key=lambda item: item[1].duration_s * item[1].k, default=None)


def assign_words_to_mics(
    words: list[Word],
    envelopes: dict[str, np.ndarray],
    *,
    step_s: float = 0.05,
    margin_db: float = 6.0,
    silence_floor_db: float = -60.0,
    max_gap_s: float = 0.3,
) -> list[SpeakerTurn]:
    assignments: list[SpeakerTurn] = []
    for word in words:
        start = max(0, int(word.start / step_s))
        end = max(start + 1, math.ceil(word.end / step_s))
        energies = sorted(
            (
                (speaker, float(np.mean(np.square(values[start:end]))))
                for speaker, values in envelopes.items()
                if len(values[start:end])
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        if not energies or 10 * math.log10(max(energies[0][1], 1e-12)) < silence_floor_db:
            speaker = "unknown"
        elif len(energies) == 1:
            speaker = energies[0][0]
        else:
            first_db = 10 * math.log10(max(energies[0][1], 1e-12))
            second_db = 10 * math.log10(max(energies[1][1], 1e-12))
            speaker = energies[0][0] if first_db - second_db >= margin_db else "overlap"
        assignments.append(SpeakerTurn(word.start, word.end, speaker))
    return merge_adjacent_turns(assignments, max_gap_s)


def smooth_short_turns(
    turns: list[SpeakerTurn], *, min_turn_s: float = 0.3, max_gap_s: float = 0.3,
) -> list[SpeakerTurn]:
    """Relabel isolated short known-speaker islands using original neighbors."""
    if any(not math.isfinite(value) or value < 0 for value in (min_turn_s, max_gap_s)):
        raise ValueError("speaker smoothing thresholds must be finite and non-negative")
    if min_turn_s == 0:
        return list(turns)
    result = list(turns)
    for index in range(1, len(turns) - 1):
        previous, current, following = turns[index - 1:index + 2]
        if (previous.speaker in {"unknown", "overlap"}
                or current.speaker in {"unknown", "overlap"}
                or previous.speaker != following.speaker
                or previous.speaker == current.speaker
                or current.end - current.start >= min_turn_s
                or previous.end - previous.start < min_turn_s
                or following.end - following.start < min_turn_s
                or not 0 <= current.start - previous.end <= max_gap_s
                or not 0 <= following.start - current.end <= max_gap_s
                or not previous.source == current.source == following.source):
            continue
        result[index] = SpeakerTurn(current.start, current.end, previous.speaker, current.source)
    return merge_adjacent_turns(result, max_gap_s)


def merge_adjacent_turns(turns: list[SpeakerTurn], max_gap_s: float = 0.3) -> list[SpeakerTurn]:
    merged: list[SpeakerTurn] = []
    for turn in turns:
        same_speaker = merged and merged[-1].speaker == turn.speaker
        close = merged and turn.start - merged[-1].end <= max_gap_s
        if same_speaker and close:
            previous = merged[-1]
            merged[-1] = SpeakerTurn(previous.start, turn.end, turn.speaker, turn.source)
        else:
            merged.append(turn)
    return merged


def save_turns(path: Path, turns: list[SpeakerTurn]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(turn) for turn in turns], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
