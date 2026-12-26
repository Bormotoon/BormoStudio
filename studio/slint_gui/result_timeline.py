"""Post-sync visual timeline model and Edit-by-Text helper actions."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from studio.core.project import Project, find_project_artifact


@dataclass(frozen=True, slots=True)
class TimelineClip:
    asset_id: str
    start_s: float
    end_s: float
    drift_ms: float | None
    color: str  # "green" | "yellow" | "red" | "neutral"


@dataclass(frozen=True, slots=True)
class TimelineTrack:
    track_id: str
    label: str
    role: str
    clips: list[TimelineClip] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class TimelineMarker:
    start_s: float
    end_s: float
    kind: str  # "cut" | "reel" | "repair"
    label: str


@dataclass(frozen=True, slots=True)
class ResultTimelineModel:
    duration_s: float
    tracks: list[TimelineTrack] = field(default_factory=list)
    markers: list[TimelineMarker] = field(default_factory=list)


def drift_color(drift_ms: float | None) -> str:
    """Classify sync drift into WhisperSync-compatible status colors."""
    if drift_ms is None:
        return "neutral"
    abs_drift = abs(float(drift_ms))
    if abs_drift <= 10.0:
        return "green"
    if abs_drift <= 20.0:
        return "yellow"
    return "red"


def _load_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def build_result_timeline(project: Project) -> ResultTimelineModel:
    """Build a visual post-sync timeline model from project artifacts."""
    verify_path = find_project_artifact(project, "sync", "verify.json")
    verify_data = _load_json(verify_path) if verify_path is not None else None
    drift_by_asset: dict[str, float] = {}
    if isinstance(verify_data, dict):
        items = verify_data.get("clips") or verify_data.get("assets") or {}
        if isinstance(items, dict):
            for key, value in items.items():
                if isinstance(value, dict):
                    raw = value.get("max_drift_ms", value.get("p95_ms", value.get("drift_ms")))
                    if isinstance(raw, (int, float)):
                        drift_by_asset[str(key)] = float(raw)

    assets = {a.id: a for a in project.assets}
    grouped: dict[str, TimelineTrack] = {}
    max_end = 0.0
    for placement in project.placements:
        asset = assets.get(placement.asset_id)
        role = asset.role.value if asset is not None else "unknown"
        track_id = (asset.group_id or asset.id) if asset is not None else placement.asset_id
        label = track_id
        start_s = float(placement.offset_s)
        end_s = start_s + float(placement.duration_s) * float(placement.k)
        max_end = max(max_end, end_s)
        drift = drift_by_asset.get(placement.asset_id)
        clip = TimelineClip(
            asset_id=placement.asset_id,
            start_s=round(start_s, 3),
            end_s=round(end_s, 3),
            drift_ms=round(drift, 2) if drift is not None else None,
            color=drift_color(drift),
        )
        if track_id not in grouped:
            grouped[track_id] = TimelineTrack(track_id=track_id, label=label, role=role, clips=[])
        grouped[track_id].clips.append(clip)

    markers: list[TimelineMarker] = []
    # Recorder repair markers.
    sync_out_path = find_project_artifact(project, "sync", "output.json")
    sync_out = _load_json(sync_out_path) if sync_out_path is not None else None
    if isinstance(sync_out, dict):
        repairs = sync_out.get("repairs", [])
        for repair in repairs if isinstance(repairs, list) else ():
            if isinstance(repair, dict):
                s = float(repair.get("start_s") or repair.get("start") or 0.0)
                e = float(repair.get("end_s") or repair.get("end") or s)
                markers.append(TimelineMarker(round(s, 3), round(e, 3), "repair", "repaired loss"))

    # Rough-cut markers.
    edit_path = find_project_artifact(project, "roughcut", "edit.json")
    edit_data = _load_json(edit_path) if edit_path is not None else None
    if isinstance(edit_data, dict):
        cuts = edit_data.get("cuts")
        if isinstance(cuts, list):
            for cut in cuts:
                if not isinstance(cut, dict) or not cut.get("accepted", True):
                    continue
                s = float(cut.get("start") or cut.get("start_s") or 0.0)
                e = float(cut.get("end") or cut.get("end_s") or s)
                markers.append(
                    TimelineMarker(round(s, 3), round(e, 3), "cut", str(cut.get("reason", "cut")))
                )

    # Reel moments.
    moments_path = find_project_artifact(project, "reels", "moments.json")
    moments = _load_json(moments_path) if moments_path is not None else None
    if isinstance(moments, list):
        for moment in moments:
            if not isinstance(moment, dict):
                continue
            s = float(moment.get("start", 0.0))
            e = float(moment.get("end", s))
            markers.append(
                TimelineMarker(round(s, 3), round(e, 3), "reel", str(moment.get("title", "reel")))
            )

    markers.sort(key=lambda m: (m.start_s, m.kind))
    return ResultTimelineModel(
        duration_s=round(max_end, 3),
        tracks=list(grouped.values()),
        markers=markers,
    )


def toggle_cut_override(
    work_dir: Path,
    start_s: float,
    end_s: float,
    *,
    cut: bool,
    reason: str = "manual",
) -> Path:
    """Persist an Edit-by-Text keep/cut decision to ``_studio/edit-overrides.json``."""
    if end_s <= start_s:
        raise ValueError("cut range must satisfy end_s > start_s")
    target = work_dir / "edit-overrides.json"
    data: dict[str, Any] = _load_json(target) or {}
    if not isinstance(data, dict):
        data = {}
    manual = data.get("manual_cuts")
    if not isinstance(manual, list):
        manual = []
    # Remove any exact existing override for this span.
    manual = [
        item for item in manual
        if not (
            isinstance(item, dict)
            and abs(float(item.get("start", -1.0)) - start_s) < 1e-3
            and abs(float(item.get("end", -1.0)) - end_s) < 1e-3
        )
    ]
    manual.append({
        "start": round(float(start_s), 3),
        "end": round(float(end_s), 3),
        "accepted": bool(cut),
        "reason": reason,
    })
    manual.sort(key=lambda item: float(item["start"]))
    data["manual_cuts"] = manual
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


def add_custom_moment(
    work_dir: Path,
    start_s: float,
    end_s: float,
    title: str = "",
    *,
    hook: str = "",
) -> Path:
    """Append a user-selected reel range to ``_studio/custom_moments.json``."""
    if end_s <= start_s:
        raise ValueError("custom moment range must satisfy end_s > start_s")
    target = work_dir / "custom_moments.json"
    loaded = _load_json(target)
    moments: list[dict[str, Any]] = loaded if isinstance(loaded, list) else []
    moments.append({
        "start": round(float(start_s), 3),
        "end": round(float(end_s), 3),
        "title": title.strip() or f"Custom {start_s:.1f}-{end_s:.1f}s",
        "hook": hook.strip(),
        "score": 10.0,
        "source": "manual",
    })
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(moments, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target
