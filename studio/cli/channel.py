"""Bounded channel discovery and resumable project acquisition."""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio.core.workspace import project_lock, published
from studio.modules.cancellation import InstallationCancelled, check_cancelled, run_cancellable
from studio.stages.fetch import _yt_dlp_command, completed_fetch


def _normalize_date(value: Any) -> str:
    text = str(value or "").strip().replace("-", "")
    return text if len(text) == 8 and text.isdigit() else ""


def _expand_excludes(raw: Any, cancelled: Callable[[], bool]) -> set[str]:
    """Expand literal video IDs and playlist URLs into a set of excluded video IDs."""
    excluded: set[str] = set()
    items = [raw] if isinstance(raw, str) else list(raw or ())
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
            excluded.add(text)
            continue
        if text.startswith(("http://", "https://")):
            result = run_cancellable(
                [
                    *_yt_dlp_command(),
                    "--flat-playlist",
                    "--dump-single-json",
                    "--",
                    text,
                ],
                cancelled,
                timeout=120,
            )
            if result.returncode == 0 and result.stdout.strip():
                try:
                    payload = json.loads(result.stdout)
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    vid = str(payload.get("id") or "")
                    if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                        excluded.add(vid)
                    for entry in payload.get("entries") or ():
                        if isinstance(entry, dict):
                            eid = str(entry.get("id") or "")
                            if re.fullmatch(r"[A-Za-z0-9_-]{11}", eid):
                                excluded.add(eid)
    return excluded


def discover_channel(
    url: str, limit: int, cancelled: Callable[[], bool] = lambda: False,
    filters: dict[str, Any] | None = None,
) -> list[str]:
    if not 1 <= limit <= 1000:
        raise ValueError("channel limit must be between 1 and 1000")
    filters = filters or {}
    since = _normalize_date(filters.get("since"))
    until = _normalize_date(filters.get("until"))
    expanded_exclude = _expand_excludes(filters.get("exclude"), cancelled)
    effective_filters = {**filters, "exclude": expanded_exclude, "since": since, "until": until}
    filtered = bool(
        expanded_exclude
        or since
        or until
        or filters.get("skip_live", False)
        or filters.get("min_duration_s")
        or filters.get("max_duration_s")
    )
    # Filters apply before the limit, so look further when they can drop videos.
    depth = min(5000, limit * 5) if filtered else limit
    result = run_cancellable(
        [
            *_yt_dlp_command(),
            "--flat-playlist",
            "--dump-single-json",
            "--playlist-end",
            str(depth),
            "--",
            url,
        ],
        cancelled,
        timeout=120,
    )
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout,
                                            result.stderr)
    payload = json.loads(result.stdout)
    ids = []
    for entry in payload.get("entries", []):
        if isinstance(entry, dict) and re.fullmatch(r"[A-Za-z0-9_-]{11}", str(entry.get("id", ""))):
            if entry["id"] not in ids and _wanted(entry, effective_filters):
                ids.append(entry["id"])
    return ids[:limit]


def _wanted(entry: dict[str, Any], filters: dict[str, Any]) -> bool:
    if entry["id"] in set(filters.get("exclude", [])):
        return False
    since = _normalize_date(filters.get("since"))
    until = _normalize_date(filters.get("until"))
    upload_date = _normalize_date(entry.get("upload_date"))
    if upload_date:
        if since and upload_date < since:
            return False
        if until and upload_date > until:
            return False
    live = entry.get("live_status") in {"is_live", "is_upcoming", "post_live"}
    if filters.get("skip_live", False) and (live or entry.get("is_live")):
        return False
    # Zero or missing duration means unknown, not short: keep it.
    duration = entry.get("duration")
    if isinstance(duration, (int, float)) and duration > 0:
        minimum = float(filters.get("min_duration_s", 0) or 0)
        maximum = float(filters.get("max_duration_s", 0) or 0)
        if (minimum and duration < minimum) or (maximum and duration > maximum):
            return False
    return True


def acquire_channel(
    url: str,
    destination: Path,
    limit: int,
    fetch: Callable[[str, Path, Callable[[], bool]], Any],
    cancelled: Callable[[], bool] = lambda: False,
    filters: dict[str, Any] | None = None,
) -> tuple[list[Path], list[dict[str, str]]]:
    destination.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, str]] = []
    sources: list[Path] = []
    with project_lock(destination):
        for video_id in discover_channel(url, limit, cancelled, filters):
            check_cancelled(cancelled)
            folder = destination / video_id
            try:
                if (folder / "_studio" / "project.json").is_file():
                    from studio.core.project import Project

                    existing = Project.load(folder / "_studio" / "project.json")
                    if existing.source_dir.resolve() != folder.resolve():
                        raise ValueError("channel project belongs to another source directory")
                    status = "reused"
                elif completed_fetch(folder, video_id):
                    status = "downloaded"
                else:
                    # Incomplete downloads remain intact for inspection; never overwrite.
                    fetch(f"https://www.youtube.com/watch?v={video_id}", folder, cancelled)
                    status = "fetched"
                sources.append(folder)
                results.append({"id": video_id, "status": status, "source": str(folder)})
            except InstallationCancelled:
                results.append({"id": video_id, "status": "cancelled", "source": str(folder)})
                write_report(destination / "channel-acquisition.json",
                             {"schema_version": 1, "videos": results})
                raise
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                results.append({"id": video_id, "status": "failed", "error": str(exc)})
            write_report(
                destination / "channel-acquisition.json", {"schema_version": 1, "videos": results}
            )
    return sources, results


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with published(path) as temporary:
        temporary.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
