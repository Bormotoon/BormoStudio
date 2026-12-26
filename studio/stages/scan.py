"""Media discovery, classification, stable IDs, grouping, and chapters."""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from studio.core.media import MediaInfo, probe
from studio.core.project import Asset, AssetKind, AssetRole, Project, stable_fingerprint
from studio.core.recorded_at import recorded_at
from studio.stages.base import (
    Decision,
    GpuUse,
    Requirement,
    StageContext,
    StageOutput,
    select_settings,
)

# .webm is what yt-dlp saves YouTube videos as by default.
MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".wav", ".flac", ".mp3", ".m4a"}
IGNORED_SUFFIXES = {".lrf", ".lrv", ".thm"}
GOPRO_CHAPTER = re.compile(r"^G[HX](\d{2})(\d{4})$", re.IGNORECASE)


class ScanStage:
    id = "scan"
    title = "Material scan"
    after: tuple[str, ...] = ()
    # Settings that can change this stage's result; they alone enter its fingerprint.
    settings_keys: tuple[str, ...] = ("scan.grouping", "scan.channel_analysis",
                                      "scan.min_duration_s", "scan.extra_extensions")
    gpu = GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        return [Requirement("binary", "ffprobe", "read media metadata")]

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        return Decision.run() if project.source_dir.is_dir() else Decision.blocked(
            "source directory does not exist", "choose an existing directory"
        )

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        files = _media_paths(project.source_dir, _extensions(settings))
        identities = [
            (
                str(path.relative_to(project.source_dir)),
                path.stat().st_size,
                path.stat().st_mtime_ns,
            )
            for path in files
        ]
        overrides = {
            asset.id: asset.manual.get("overrides", {})
            for asset in project.assets
            if asset.manual.get("overrides")
        }
        prelim_path = project.work_dir / "preliminary_order.json"
        prelim_digest = (
            prelim_path.read_text(encoding="utf-8") if prelim_path.is_file() else ""
        )
        return stable_fingerprint("scan-v8", identities, overrides, prelim_digest,
                                  select_settings(settings, self.settings_keys))

    def run(self, context: StageContext) -> StageOutput:
        context.progress(0.01, "Listing media files…")
        assets, warnings = scan(
            context.project.source_dir,
            _extensions(context.settings),
            progress=context.progress,
        )
        conf = context.settings.get("scan", {})
        conf = conf if isinstance(conf, dict) else {}
        if conf.get("grouping", "auto") == "auto":
            group_by_camera(assets)
        warnings += ignore_short(assets, float(conf.get("min_duration_s", 3.0)))
        assets = apply_preliminary_order(context.project.work_dir, assets)
        assets = apply_manual_overrides(context.project.assets, assets)
        if conf.get("channel_analysis", "auto") != "off":
            analyze_assets(context.project.source_dir, assets, progress=context.progress)
        report = context.work_dir / "stages" / "scan" / "report.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        import json

        data = {"assets": [_asset_json(asset) for asset in assets], "warnings": warnings}
        report.write_text(
            json.dumps(data, indent=2) + "\n",
            encoding="utf-8",
        )
        from studio.core.recorder_tracks import refresh_tracks

        tracks = refresh_tracks(assets, context.project.recorder_tracks)
        context.progress(1.0, f"{len(assets)} files")
        return StageOutput((report,), {"assets": assets, "recorder_tracks": tracks},
                           tuple(warnings))


def scan(
    source_dir: Path,
    extra: frozenset[str] = frozenset(),
    *,
    progress: Callable[[float, str], None] | None = None,
) -> tuple[list[Asset], list[str]]:
    paths = _media_paths(source_dir, extra)
    total = len(paths)
    if progress is not None:
        progress(0.02, f"0/{total} files")
    infos_by_path: dict[Path, MediaInfo] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, total))) as pool:
        futures = {pool.submit(probe, path): path for path in paths}
        done = 0
        for future in as_completed(futures):
            path = futures[future]
            infos_by_path[path] = future.result()
            done += 1
            if progress is not None and total > 0:
                progress(0.05 + 0.70 * (done / total), f"{done}/{total}: {path.name}")
    infos = [infos_by_path[path] for path in paths]
    records = list(zip(paths, infos, strict=True))
    ids = _stable_ids([path for path, _ in records], source_dir)
    assets: list[Asset] = []
    warnings: list[str] = []
    chapter_roots: dict[str, str] = {}
    for path, info in records:
        relative = path.relative_to(source_dir)
        kind = (
            AssetKind.VIDEO
            if info.video_codec
            else AssetKind.AUDIO
            if info.audio_codec
            else AssetKind.OTHER
        )
        role = (
            AssetRole.CAMERA
            if kind is AssetKind.VIDEO
            else AssetRole.RECORDER
            if kind is AssetKind.AUDIO
            else AssetRole.IGNORE
        )
        group = relative.parent.name if relative.parent != Path(".") else _device_group(path, info)
        chapter_key = _gopro_key(path)
        chapter_of = chapter_roots.setdefault(chapter_key, ids[path]) if chapter_key else None
        if chapter_of == ids[path]:
            chapter_of = None
        tc = info.timecode
        if not tc and info.audio_codec and info.duration_s >= 1.0:
            try:
                from studio.core.media import decode_audio_f32
                from studio.core.timecode import decode_ltc_timecode

                samples = decode_audio_f32(
                    path,
                    sample_rate=48000,
                    channels=1,
                    stream_index=info.audio_stream_index,
                    duration_s=min(5.0, float(info.duration_s)),
                )
                ltc_fps = info.fps or "25"
                tc = decode_ltc_timecode(samples, 48000, fps=ltc_fps)
            except (OSError, RuntimeError, ValueError):
                tc = None
        asset = Asset(
            ids[path],
            relative,
            kind,
            role,
            _device_name(info) or _sidecar_device(path),
            group,
            chapter_of,
            {"media_info": {
                **info.to_dict(),
                **({"timecode": tc} if tc else {}),
                "recorded_at": recorded_at(path, info.tags, info.duration_s,
                                           info.audio_sample_rate),
            }},
        )
        assets.append(asset)
        if kind is AssetKind.VIDEO and not info.audio_codec:
            warnings.append(f"{relative}: video has no audio; acoustic sync is unavailable")
    return assets, warnings


def ignore_short(assets: list[Asset], min_duration_s: float) -> list[str]:
    """Ignore files shorter than ``min_duration_s``: false starts, not material.

    A second-long clip (a camera switched on and off by mistake) has nothing to
    place on a recorder and nothing to edit. A manual role override still wins.
    """
    warnings = []
    for asset in assets:
        duration = float(asset.manual.get("media_info", {}).get("duration_s") or 0.0)
        if asset.role is AssetRole.IGNORE or not 0 < duration < min_duration_s:
            continue
        asset.role = AssetRole.IGNORE
        warnings.append(f"{asset.path}: {duration:.1f} s, shorter than scan.min_duration_s "
                        f"({min_duration_s:g} s); ignored as a false start")
    return warnings


def analyze_assets(
    source_dir: Path,
    assets: list[Asset],
    *,
    progress: Callable[[float, str], None] | None = None,
) -> None:
    """Add ``media_info.channel_analysis`` to audio files with two or more channels."""
    from studio.core.channels import analyze_channels

    candidates = [
        asset for asset in assets
        if asset.kind is AssetKind.AUDIO
        and int(asset.manual.get("media_info", {}).get("audio_channels") or 0) >= 2
    ]
    if not candidates:
        return

    def analyze(asset: Asset) -> Asset:
        info = asset.manual["media_info"]
        analysis = analyze_channels(
            source_dir / asset.path, channels=int(info["audio_channels"]),
            duration_s=float(info.get("duration_s") or 0.0),
            stream_index=info.get("audio_stream_index"),
        )
        if analysis is not None:
            info["channel_analysis"] = analysis
        return asset

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(candidates)))) as pool:
        futures = {pool.submit(analyze, asset): asset for asset in candidates}
        done = 0
        total = len(candidates)
        for future in as_completed(futures):
            asset = future.result()
            done += 1
            if progress is not None:
                progress(
                    0.75 + 0.22 * (done / total),
                    f"Channels {done}/{total}: {asset.path.name}",
                )


def apply_preliminary_order(work_dir: Path, scanned: list[Asset]) -> list[Asset]:
    """Apply soft role/track hints from ``_studio/preliminary_order.json`` (before overrides)."""
    import json

    hint_path = work_dir / "preliminary_order.json"
    if not hint_path.is_file():
        return scanned
    try:
        data = json.loads(hint_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return scanned
    if not isinstance(data, dict):
        return scanned
    raw_roles = data.get("roles")
    roles = raw_roles if isinstance(raw_roles, dict) else {}
    # Prefer canonical "tracks" mapping ("role:track" -> [rel_path, ...]) written by
    # save_preliminary_order(); fall back to "clip_tracks" (rel_path -> track).
    track_by_rel: dict[str, str] = {}
    raw_clip_tracks = data.get("clip_tracks")
    if isinstance(raw_clip_tracks, dict):
        for rel_key, track_val in raw_clip_tracks.items():
            if isinstance(rel_key, str) and isinstance(track_val, str) and track_val.strip():
                track_by_rel[rel_key.replace("\\", "/")] = track_val.strip()
    raw_tracks = data.get("tracks")
    if isinstance(raw_tracks, dict):
        for group_key, members in raw_tracks.items():
            if not isinstance(group_key, str) or not isinstance(members, list):
                continue
            track_name = group_key.split(":", 1)[1] if ":" in group_key else group_key
            track_name = track_name.strip()
            if not track_name:
                continue
            for rel_item in members:
                if isinstance(rel_item, str):
                    track_by_rel[rel_item.replace("\\", "/")] = track_name
    for asset in scanned:
        rel = str(asset.path).replace("\\", "/")
        role_val = roles.get(rel)
        if isinstance(role_val, str):
            try:
                asset.role = AssetRole(role_val)
            except ValueError:
                pass
        track_val = track_by_rel.get(rel)
        if track_val:
            asset.group_id = track_val
    return scanned


def apply_manual_overrides(previous: list[Asset], scanned: list[Asset]) -> list[Asset]:
    """Keep explicit user choices while refreshing probe-derived asset metadata."""
    overrides = {
        asset.id: asset.manual.get("overrides")
        for asset in previous
        if isinstance(asset.manual.get("overrides"), dict)
    }
    for asset in scanned:
        values = overrides.get(asset.id)
        if not values:
            continue
        role = values.get("role")
        group_id = values.get("group_id")
        device = values.get("device")
        if isinstance(role, str):
            try:
                asset.role = AssetRole(role)
            except ValueError:
                pass
        if isinstance(group_id, str) or group_id is None:
            asset.group_id = group_id
        if isinstance(device, str) or device is None:
            asset.device = device
        asset.manual["overrides"] = values
    return scanned


def _extensions(settings: dict[str, Any]) -> frozenset[str]:
    conf = settings.get("scan", {})
    extra = conf.get("extra_extensions", []) if isinstance(conf, dict) else []
    return frozenset(str(item).lower() for item in extra)


def _media_paths(source_dir: Path, extra: frozenset[str] = frozenset()) -> list[Path]:
    return sorted(
        (
            path for path in source_dir.rglob("*")
            if path.is_file()
            and not any(
                part.startswith(".") or part == "_studio"
                for part in path.relative_to(source_dir).parts
            )
            and (path.suffix.lower() in MEDIA_SUFFIXES or path.suffix.lower() in extra)
            and path.suffix.lower() not in IGNORED_SUFFIXES
        ),
        key=lambda path: _natural_key(str(path.relative_to(source_dir))),
    )


def _stable_ids(paths: list[Path], source_dir: Path) -> dict[Path, str]:
    used: set[str] = set()
    result: dict[Path, str] = {}
    for path in paths:
        relative_stem = str(path.relative_to(source_dir).with_suffix("")).lower()
        base = re.sub(r"[^a-z0-9]+", "-", relative_stem).strip("-") or "source"
        candidate = base
        number = 2
        while candidate in used:
            candidate = f"{base}-{number}"
            number += 1
        used.add(candidate)
        result[path] = candidate
    return result


def _device_group(path: Path, info: MediaInfo) -> str:
    return _device_name(info) or path.stem.split("_")[0].lower()


def _device_name(info: MediaInfo) -> str | None:
    make = info.tags.get("com.apple.quicktime.make") or info.tags.get("make")
    model = info.tags.get("com.apple.quicktime.model") or info.tags.get("model")
    return " ".join(part for part in (make, model) if part) or None


# Sony writes this when the body does not know its serial number.
_NO_SERIAL = {"", "0", "4294967295"}


def _sidecar_device(path: Path) -> str | None:
    """The camera named in a Sony XAVC sidecar (``C0001M01.XML`` beside ``C0001.MP4``).

    Sony keeps the model out of the MP4 tags; the sidecar has it, and the
    serial number when the body reports one.
    """
    for suffix in (".XML", ".xml"):
        sidecar = path.with_name(f"{path.stem}M01{suffix}")
        if sidecar.is_file():
            break
    else:
        return None
    try:
        text = sidecar.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r"<Device\b([^>]*)>", text)
    if match is None:
        return None
    fields = dict(re.findall(r'(\w+)="([^"]*)"', match.group(1)))
    name = " ".join(part for part in (fields.get("manufacturer"), fields.get("modelName"))
                    if part)
    serial = fields.get("serialNo", "")
    if name and serial not in _NO_SERIAL:
        name += f" #{serial}"
    return name or None


# Two clips of one body never overlap in its own clock; this much is clock slack.
_BODY_OVERLAP_S = 2.0


def group_by_camera(assets: list[Asset]) -> None:
    """One group per camera body, wherever its files were copied.

    Folders follow cards, not cameras: furry had one ZV-E10 in «гость» and in
    «Canon EOS/Card CLIP», one ILCE-6300 in «ведущий», «ведущий 2» and «NSFW»
    (counter reset to C0001 with each card), and each folder became an angle.
    Clips of a known device are one body unless they overlap in its own clock
    (two bodies of one model); the group keeps the folder name of the body's
    first clip. Files of an unknown device keep their folder.
    """
    from studio.core.recorded_at import epoch

    by_device: dict[str, list[tuple[float, float, Asset]]] = {}
    for asset in assets:
        info = asset.manual.get("media_info", {})
        start = epoch(info)
        if asset.role is not AssetRole.CAMERA or not asset.device or start is None:
            continue
        by_device.setdefault(asset.device, []).append(
            (start, start + float(info.get("duration_s") or 0.0), asset))
    used: set[str] = set()
    for clips in by_device.values():
        bodies: list[list[tuple[float, float, Asset]]] = []
        for clip in sorted(clips, key=lambda item: item[0]):
            body = next((body for body in bodies if body[-1][1] <= clip[0] + _BODY_OVERLAP_S),
                        None)
            if body is None:
                bodies.append([clip])
            else:
                body.append(clip)
        for body in bodies:
            name = base = body[0][2].group_id or body[0][2].device or body[0][2].id
            number = 2
            while name in used:
                name, number = f"{base} ({number})", number + 1
            used.add(name)
            for _, _, asset in body:
                asset.group_id = name


def _gopro_key(path: Path) -> str | None:
    match = GOPRO_CHAPTER.match(path.stem)
    return f"gopro-{match.group(2)}" if match else None


def _natural_key(value: str) -> list[tuple[int, int, str]]:
    return [
        (0, int(part), "") if part.isdigit() else (1, 0, part.lower())
        for part in re.split(r"(\d+)", value)
        if part
    ]


def _asset_json(asset: Asset) -> dict[str, object]:
    return {
        "id": asset.id, "path": str(asset.path), "kind": asset.kind.value,
        "role": asset.role.value, "device": asset.device, "group_id": asset.group_id,
        "chapter_of": asset.chapter_of, "manual": asset.manual,
    }
