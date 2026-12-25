"""Preliminary visual timeline analysis & manual clip ordering for the Source step.

The layout computed here is explicitly **preliminary**: it relies only on
filenames, parent folder / prefix grouping, and file metadata timestamps (or
cached scan report data if available). Users can reorder clips within a lane or
toggle camera/recorder roles; the saved order is read by sync/locate as a soft
ordering hint, never as ground truth.
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from studio.core.media import probe
from studio.core.recorded_at import recorded_at as extract_recorded_at
from studio.stages.scan import IGNORED_SUFFIXES, _natural_key

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".m2ts"})
AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"})

ORDER_FILENAME = "preliminary_order.json"
PROBE_CACHE_FILENAME = "preview_probe_cache.json"
ORDER_SCHEMA_VERSION = 1

# Rough filename heuristics for files without reliable video/audio streams.
_RECORDER_NAME_HINT = re.compile(
    r"(zoom|tascam|recorder|rec|lav|mic|petl|audio|mix|sound|f[368]|h[1456])",
    re.IGNORECASE,
)


@dataclass
class PreviewClip:
    """Single media file placed on a preliminary timeline track."""

    rel_path: str
    name: str
    role: str  # "camera" | "recorder"
    track: str
    sort_basis: str  # "filename" | "timestamp" | "manual"
    order_index: int
    mtime_epoch: float
    duration_s: float = 0.0
    recorded_at: str | None = None
    size_bytes: int = 0
    # Normalized display geometry within the whole timeline [0.0, 1.0].
    offset_frac: float = 0.0
    width_frac: float = 0.25


CAMERA_COLORS: tuple[str, ...] = (
    "#2563EB",  # Blue
    "#0891B2",  # Cyan
    "#059669",  # Emerald
    "#4F46E5",  # Indigo
    "#0284C7",  # Sky
    "#0D9488",  # Teal
)
RECORDER_COLORS: tuple[str, ...] = (
    "#7C3AED",  # Violet
    "#D97706",  # Amber
    "#DB2777",  # Pink
    "#EA580C",  # Orange
    "#9333EA",  # Purple
    "#E11D48",  # Rose
)


@dataclass
class PreviewTrack:
    """Grouped lane of clips belonging to one camera or recorder."""

    track_id: str
    label: str
    role: str  # "camera" | "recorder"
    clips: list[PreviewClip]
    color_hex: str = "#2563EB"
    total_duration_s: float = 0.0
    trailing_frac: float = 0.0


def _default_role(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in IGNORED_SUFFIXES:
        return None
    if ext in VIDEO_EXTENSIONS:
        return "camera"
    if ext in AUDIO_EXTENSIONS:
        return "recorder"
    return None


def _default_track(rel: Path, role: str) -> str:
    if rel.parent != Path("."):
        return rel.parent.parts[0]
    stem = rel.stem
    prefix = stem.split("_")[0] if "_" in stem else stem.split("-")[0] if "-" in stem else ""
    if prefix and len(prefix) <= 24:
        return prefix
    if role == "recorder" and _RECORDER_NAME_HINT.search(stem):
        return "Recorder"
    return "Cameras" if role == "camera" else "Recorders"


def _has_sequence_digits(name: str) -> bool:
    return any(ch.isdigit() for ch in Path(name).stem)


def _load_scan_metadata(folder: Path) -> dict[str, dict[str, Any]]:
    """Read cached scan metadata from ``_studio/stages/scan/report.json`` if present."""
    report = folder / "_studio" / "stages" / "scan" / "report.json"
    if not report.is_file():
        return {}
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for item in data.get("assets", []):
        if not isinstance(item, dict):
            continue
        rel = item.get("path")
        if not isinstance(rel, str):
            continue
        raw_manual = item.get("manual")
        manual = raw_manual if isinstance(raw_manual, dict) else {}
        raw_info = manual.get("media_info")
        info = raw_info if isinstance(raw_info, dict) else {}
        raw_rec = info.get("recorded_at")
        rec_str: str | None = (
            str(raw_rec.get("start"))
            if isinstance(raw_rec, dict) and isinstance(raw_rec.get("start"), str)
            else raw_rec
            if isinstance(raw_rec, str)
            else None
        )
        result[rel] = {
            "role": item.get("role"),
            "group_id": item.get("group_id"),
            "device": item.get("device"),
            "duration_s": float(info.get("duration_s") or 0.0),
            "recorded_at": rec_str,
        }
    return result


def order_file_path(work_dir: Path) -> Path:
    return work_dir / ORDER_FILENAME


def load_preliminary_order(work_dir: Path) -> dict[str, Any]:
    """Load saved preliminary order overrides from ``_studio/preliminary_order.json``."""
    path = order_file_path(work_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_preliminary_order(
    work_dir: Path,
    clips: list[PreviewClip],
    extra_tracks: list[tuple[str, str]] | None = None,
) -> Path:
    """Persist the user's preliminary ordering, track names, and role adjustments."""
    work_dir.mkdir(parents=True, exist_ok=True)
    path = order_file_path(work_dir)
    by_track: dict[str, list[str]] = {}
    roles: dict[str, str] = {}
    tracks: dict[str, str] = {}
    ordered = sorted(clips, key=lambda c: (c.role, c.track, c.order_index))
    for clip in ordered:
        key = f"{clip.role}:{clip.track}"
        by_track.setdefault(key, []).append(clip.rel_path)
        roles[clip.rel_path] = clip.role
        tracks[clip.rel_path] = clip.track
    extra_payload = [
        {"role": role, "label": label}
        for role, label in (extra_tracks or [])
        if role in {"camera", "recorder"} and label.strip()
    ]
    payload = {
        "schema_version": ORDER_SCHEMA_VERSION,
        "note": "Preliminary user-arranged order (soft hint for sync, not ground truth).",
        "tracks": by_track,
        "extra_tracks": extra_payload,
        "roles": roles,
        "clip_tracks": tracks,
        "order": [c.rel_path for c in ordered],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def clear_preliminary_order(work_dir: Path) -> None:
    path = order_file_path(work_dir)
    if path.is_file():
        path.unlink()


def format_duration_short(seconds: float) -> str:
    if seconds <= 0:
        return ""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_timestamp_short(epoch_s: float, recorded_at: str | None = None) -> str:
    if recorded_at:
        # Show compact HH:MM (or YYYY-MM-DD HH:MM if parsed cleanly)
        try:
            dt = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
            return dt.strftime("%d.%m %H:%M")
        except ValueError:
            pass
    if epoch_s > 0:
        return datetime.fromtimestamp(epoch_s).strftime("%d.%m %H:%M")
    return ""


def _clip_sort_key(clip: PreviewClip) -> tuple[Any, ...]:
    if clip.sort_basis == "timestamp":
        return (clip.recorded_at or "", clip.mtime_epoch, _natural_key(clip.name))
    return (_natural_key(clip.name), clip.mtime_epoch)


def recompute_layout(
    clips: list[PreviewClip],
    extra_tracks: list[tuple[str, str]] | None = None,
) -> list[PreviewTrack]:
    """Group clips into color-coded camera/recorder lanes scaled to the longest track."""
    grouped: dict[tuple[str, str], list[PreviewClip]] = {}
    for clip in clips:
        grouped.setdefault((clip.role, clip.track), []).append(clip)
    for role, label in extra_tracks or []:
        if role in {"camera", "recorder"} and label.strip():
            grouped.setdefault((role, label), [])

    tracks: list[PreviewTrack] = []
    max_weight = 0.0
    for (role, track_name), lane in grouped.items():
        lane.sort(key=lambda c: c.order_index)
        for idx, clip in enumerate(lane):
            clip.order_index = idx
        total_dur = sum(c.duration_s for c in lane if c.duration_s > 0)
        total_w = sum(c.duration_s if c.duration_s > 0 else 60.0 for c in lane)
        if total_w > max_weight:
            max_weight = total_w
        tracks.append(
            PreviewTrack(
                track_id=f"{role}:{track_name}",
                label=track_name,
                role=role,
                clips=lane,
                total_duration_s=total_dur,
            )
        )

    if max_weight <= 0:
        max_weight = 1.0

    for track in tracks:
        cursor = 0.0
        for clip in track.clips:
            weight = clip.duration_s if clip.duration_s > 0 else 60.0
            clip.offset_frac = cursor / max_weight
            clip.width_frac = max(0.025, weight / max_weight)
            cursor += weight
        track.trailing_frac = max(0.0, (max_weight - cursor) / max_weight)

    tracks.sort(key=lambda t: (0 if t.role == "camera" else 1, _natural_key(t.label)))
    cam_i = rec_i = 0
    for track in tracks:
        if track.role == "camera":
            track.color_hex = CAMERA_COLORS[cam_i % len(CAMERA_COLORS)]
            cam_i += 1
        else:
            track.color_hex = RECORDER_COLORS[rec_i % len(RECORDER_COLORS)]
            rec_i += 1
    return tracks


def _load_probe_cache(work_dir: Path) -> dict[str, dict[str, Any]]:
    cache_path = work_dir / PROBE_CACHE_FILENAME
    if not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_probe_cache(work_dir: Path, cache: dict[str, dict[str, Any]]) -> None:
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / PROBE_CACHE_FILENAME).write_text(
            json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError:
        pass


def probe_clip_durations(
    folder: Path, clips: list[PreviewClip]
) -> dict[str, tuple[float, str | None]]:
    """Probe durations (and ``recorded_at``) for clips missing duration metadata.

    Results are cached in ``_studio/preview_probe_cache.json`` keyed by
    ``(size_bytes, mtime_epoch)`` so reopening the same folder stays instant.
    """
    work_dir = folder / "_studio"
    cache = _load_probe_cache(work_dir)
    results: dict[str, tuple[float, str | None]] = {}
    to_probe: list[PreviewClip] = []

    for clip in clips:
        if clip.duration_s > 0:
            results[clip.rel_path] = (clip.duration_s, clip.recorded_at)
            continue
        cached = cache.get(clip.rel_path)
        if (
            isinstance(cached, dict)
            and cached.get("size_bytes") == clip.size_bytes
            and abs(float(cached.get("mtime_epoch") or 0.0) - clip.mtime_epoch) < 1e-3
            and float(cached.get("duration_s") or 0.0) > 0
        ):
            rec_at = (
                str(cached["recorded_at"])
                if isinstance(cached.get("recorded_at"), str)
                else clip.recorded_at
            )
            results[clip.rel_path] = (float(cached["duration_s"]), rec_at)
        else:
            to_probe.append(clip)

    if to_probe:
        def _probe_one(clip: PreviewClip) -> tuple[PreviewClip, float, str | None]:
            path = folder / clip.rel_path
            rec_at: str | None = clip.recorded_at
            try:
                info = probe(path)
                dur = float(info.duration_s or 0.0)
                rec_info = extract_recorded_at(
                    path, info.tags, info.duration_s, info.audio_sample_rate
                )
                if isinstance(rec_info, dict) and isinstance(rec_info.get("start"), str):
                    rec_at = str(rec_info["start"])
            except Exception:
                dur = 0.0
            return clip, dur, rec_at

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(to_probe)))) as pool:
            for clip, dur, rec_at in pool.map(_probe_one, to_probe):
                if dur > 0:
                    results[clip.rel_path] = (dur, rec_at)
                    cache[clip.rel_path] = {
                        "size_bytes": clip.size_bytes,
                        "mtime_epoch": clip.mtime_epoch,
                        "duration_s": dur,
                        "recorded_at": rec_at,
                    }
        _save_probe_cache(work_dir, cache)

    return results


def analyze_source_folder(folder: Path, *, max_depth: int = 3) -> list[PreviewClip]:
    """Discover media files quickly and arrange them on a preliminary timeline."""
    if not folder.is_dir():
        return []

    scan_meta = _load_scan_metadata(folder)
    probe_cache = _load_probe_cache(folder / "_studio")
    saved = load_preliminary_order(folder / "_studio")
    saved_roles: dict[str, str] = (
        saved.get("roles", {}) if isinstance(saved.get("roles"), dict) else {}
    )
    saved_tracks: dict[str, str] = (
        saved.get("clip_tracks", {}) if isinstance(saved.get("clip_tracks"), dict) else {}
    )
    saved_order_list: list[str] = (
        [str(x) for x in saved.get("order", [])] if isinstance(saved.get("order"), list) else []
    )
    saved_rank = {rel: idx for idx, rel in enumerate(saved_order_list)}

    clips: list[PreviewClip] = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "_studio")
        rel_root = Path(root).relative_to(folder)
        if len(rel_root.parts) >= max_depth:
            dirs.clear()
        for name in sorted(files, key=_natural_key):
            if name.startswith("."):
                continue
            path = Path(root) / name
            role = _default_role(path)
            if role is None:
                continue
            rel = path.relative_to(folder)
            rel_str = rel.as_posix()
            meta = scan_meta.get(rel_str, {})
            meta_role = meta.get("role")
            if meta_role in {"camera", "recorder"}:
                role = str(meta_role)
            if rel_str in saved_roles and saved_roles[rel_str] in {"camera", "recorder"}:
                role = saved_roles[rel_str]

            track = (
                saved_tracks[rel_str]
                if rel_str in saved_tracks and saved_tracks[rel_str]
                else str(meta.get("group_id") or meta.get("device") or _default_track(rel, role))
            )

            try:
                st = path.stat()
                mtime = float(st.st_mtime)
                size = int(st.st_size)
            except OSError:
                mtime = 0.0
                size = 0

            sort_basis = "filename" if _has_sequence_digits(name) else "timestamp"
            if rel_str in saved_rank:
                sort_basis = "manual"

            cached_probe = probe_cache.get(rel_str)
            probed_dur = 0.0
            probed_rec: str | None = None
            if (
                isinstance(cached_probe, dict)
                and cached_probe.get("size_bytes") == size
                and abs(float(cached_probe.get("mtime_epoch") or 0.0) - mtime) < 1e-3
            ):
                probed_dur = float(cached_probe.get("duration_s") or 0.0)
                if isinstance(cached_probe.get("recorded_at"), str):
                    probed_rec = str(cached_probe["recorded_at"])

            meta_dur = float(meta.get("duration_s") or 0.0)
            meta_rec = (
                meta.get("recorded_at")
                if isinstance(meta.get("recorded_at"), str)
                else None
            )

            clips.append(
                PreviewClip(
                    rel_path=rel_str,
                    name=name,
                    role=role,
                    track=track,
                    sort_basis=sort_basis,
                    order_index=saved_rank.get(rel_str, 0),
                    mtime_epoch=mtime,
                    duration_s=meta_dur if meta_dur > 0 else probed_dur,
                    recorded_at=meta_rec or probed_rec,
                    size_bytes=size,
                )
            )

    # Order within each lane: manual order first, else filename (or timestamp fallback).
    by_lane: dict[tuple[str, str], list[PreviewClip]] = {}
    for clip in clips:
        by_lane.setdefault((clip.role, clip.track), []).append(clip)

    for lane in by_lane.values():
        if all(c.rel_path in saved_rank for c in lane):
            lane.sort(key=lambda c: saved_rank[c.rel_path])
        else:
            # If any clip in the lane has no digits in its name, sort the lane by timestamp.
            use_ts = any(not _has_sequence_digits(c.name) for c in lane)
            if use_ts:
                for c in lane:
                    if c.rel_path not in saved_rank:
                        c.sort_basis = "timestamp"
                lane.sort(key=lambda c: (c.recorded_at or "", c.mtime_epoch, _natural_key(c.name)))
            else:
                lane.sort(key=_clip_sort_key)
        for idx, clip in enumerate(lane):
            clip.order_index = idx

    recompute_layout(clips)
    clips.sort(key=lambda c: (0 if c.role == "camera" else 1, _natural_key(c.track), c.order_index))
    return clips


def move_clip(clips: list[PreviewClip], rel_path: str, delta: int) -> bool:
    """Move a clip earlier (``delta < 0``) or later (``delta > 0``) within its lane."""
    target = next((c for c in clips if c.rel_path == rel_path), None)
    if target is None or delta == 0:
        return False
    lane = sorted(
        (c for c in clips if c.role == target.role and c.track == target.track),
        key=lambda c: c.order_index,
    )
    idx = lane.index(target)
    new_idx = max(0, min(len(lane) - 1, idx + delta))
    if new_idx == idx:
        return False
    lane.pop(idx)
    lane.insert(new_idx, target)
    for i, clip in enumerate(lane):
        clip.order_index = i
        clip.sort_basis = "manual"
    recompute_layout(clips)
    return True


def load_extra_tracks(work_dir: Path) -> list[tuple[str, str]]:
    """Return user-created (possibly empty) tracks saved in ``preliminary_order.json``."""
    saved = load_preliminary_order(work_dir)
    raw = saved.get("extra_tracks")
    if not isinstance(raw, list):
        return []
    result: list[tuple[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", ""))
        label = str(item.get("label", "")).strip()
        if role in {"camera", "recorder"} and label:
            pair = (role, label)
            if pair not in result:
                result.append(pair)
    return result


def add_track(
    clips: list[PreviewClip],
    extra_tracks: list[tuple[str, str]],
    role: str,
    prefix: str,
) -> str:
    """Create a new unique track label for ``role`` and register it in ``extra_tracks``."""
    existing = {c.track for c in clips if c.role == role} | {
        label for r, label in extra_tracks if r == role
    }
    idx = 1
    while f"{prefix} {idx}" in existing:
        idx += 1
    label = f"{prefix} {idx}"
    extra_tracks.append((role, label))
    return label


def rename_track(
    clips: list[PreviewClip],
    extra_tracks: list[tuple[str, str]],
    role: str,
    old_name: str,
    new_name: str,
) -> bool:
    """Rename a track and update every clip (and extra_tracks entry) belonging to it."""
    cleaned = new_name.strip()
    if not cleaned or cleaned == old_name:
        return False
    changed = False
    for clip in clips:
        if clip.role == role and clip.track == old_name:
            clip.track = cleaned
            clip.sort_basis = "manual"
            changed = True
    new_extra: list[tuple[str, str]] = []
    for r, label in extra_tracks:
        if r == role and label == old_name:
            pair = (r, cleaned)
            changed = True
        else:
            pair = (r, label)
        if pair not in new_extra:
            new_extra.append(pair)
    extra_tracks[:] = new_extra
    if changed:
        recompute_layout(clips, extra_tracks)
    return changed


def move_clip_to_track(
    clips: list[PreviewClip],
    rel_path: str,
    target_role: str,
    target_track: str,
    *,
    insert_before: str | None = None,
    extra_tracks: list[tuple[str, str]] | None = None,
) -> bool:
    """Move a clip to any track (same or different role) and optionally before another clip."""
    if target_role not in {"camera", "recorder"} or not target_track.strip():
        return False
    target = next((c for c in clips if c.rel_path == rel_path), None)
    if target is None:
        return False
    if insert_before == rel_path:
        return False

    old_role, old_track = target.role, target.track
    # Remove target from its old lane and re-index it.
    target.role = target_role
    target.track = target_track
    target.sort_basis = "manual"

    if (old_role, old_track) != (target_role, target_track):
        old_lane = sorted(
            (c for c in clips if c.role == old_role and c.track == old_track),
            key=lambda c: c.order_index,
        )
        for i, clip in enumerate(old_lane):
            clip.order_index = i

    dest_lane = sorted(
        (
            c
            for c in clips
            if c is not target and c.role == target_role and c.track == target_track
        ),
        key=lambda c: c.order_index,
    )
    if insert_before is not None:
        idx = next((i for i, c in enumerate(dest_lane) if c.rel_path == insert_before), None)
        if idx is not None:
            dest_lane.insert(idx, target)
        else:
            dest_lane.append(target)
    else:
        dest_lane.append(target)

    for i, clip in enumerate(dest_lane):
        clip.order_index = i
        clip.sort_basis = "manual"

    recompute_layout(clips, extra_tracks)
    return True


def toggle_clip_role(clips: list[PreviewClip], rel_path: str) -> bool:
    """Flip a clip between ``camera`` and ``recorder``."""
    target = next((c for c in clips if c.rel_path == rel_path), None)
    if target is None:
        return False
    target.role = "recorder" if target.role == "camera" else "camera"
    target.sort_basis = "manual"
    # Append at the end of its destination lane.
    same_lane = [
        c for c in clips if c is not target and c.role == target.role and c.track == target.track
    ]
    target.order_index = len(same_lane)
    recompute_layout(clips)
    return True
