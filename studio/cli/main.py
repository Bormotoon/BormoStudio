"""Headless Studio commands."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from studio import __version__
from studio.core.digest import configure_from_settings, set_rehash
from studio.core.host_memory import held_host_memory
from studio.core.project import AssetRole, Project
from studio.core.publication import recover_publications
from studio.core.settings import SettingsError, load_settings
from studio.core.workspace import project_lock
from studio.llm.session import BatchLlamaSession, ManagedLlamaSession, effective_llm_settings
from studio.modules.cancellation import InstallationCancelled
from studio.modules.manager import ModuleManager, module_names
from studio.stages.base import stage_uses_llm
from studio.stages.events import EventType, StageEvent
from studio.stages.fetch import fetch_to_directory
from studio.stages.planner import (
    apply_resource_fallbacks,
    build_plan,
    fingerprint_parts,
    preflight_requirements,
    preflight_resources,
)
from studio.stages.runner import StageProcessError, run_stage_process
from studio.stages.worker import stage_registry


def _project(source: Path) -> tuple[Project, Path, Path]:
    source = source.resolve()
    work = source / "_studio"
    project_path = work / "project.json"
    settings_path = work / "settings.yaml"
    if project_path.is_file():
        project = Project.load(project_path)
    else:
        project = Project(source, work, producer_version=__version__)
        project.save(project_path)
    if not settings_path.exists():
        settings_path.write_text("sync:\n  mode: auto\n", encoding="utf-8")
    return project, project_path, settings_path


def _settings(path: Path, overrides: list[str] | None = None) -> dict[str, Any]:
    settings = effective_llm_settings(load_settings([path], overrides).to_dict())
    configure_from_settings(settings)
    return settings


def _run_discovery(
    source: Path,
    *,
    include_prepare: bool,
    overrides: list[str] | None = None,
    cancel_file: Path | None = None,
) -> Project:
    project, project_path, settings_path = _project(source)
    settings = _settings(settings_path, overrides)
    selected = [stage_registry()["scan"]]
    if include_prepare:
        selected.extend((stage_registry()["locate"], stage_registry()["prepare"]))
    with project_lock(project.work_dir):
        recover_publications(project.work_dir)
        for stage in selected:
            if cancel_file is not None and cancel_file.exists():
                raise InstallationCancelled("Discovery cancelled.")
            project = Project.load(project_path)
            fingerprint = stage.fingerprint(project, settings)
            try:
                result = run_stage_process(
                    stage.id,
                    project_path,
                    settings_path,
                    fingerprint,
                    effective_settings=settings,
                    fingerprint_parts=fingerprint_parts(stage, project, settings),
                    cancelled=lambda: cancel_file is not None and cancel_file.exists(),
                )
            except StageProcessError:
                if cancel_file is not None and cancel_file.exists():
                    raise InstallationCancelled("Discovery cancelled.") from None
                raise
            if not result.manifest.reusable(project.work_dir, fingerprint):
                raise RuntimeError(f"stage {stage.id} did not publish a reusable result")
    return Project.load(project_path)


def _run_pipeline(
    source: Path,
    overrides: list[str] | None = None,
    *,
    only: set[str] | None = None,
    skip: set[str] | None = None,
    stream: bool = False,
    cancel_file: Path | None = None,
    batch_session: BatchLlamaSession | None = None,
    auto_fallback: bool = False,
) -> Project:
    project, project_path, settings_path = _project(source)
    settings = _settings(settings_path, overrides)
    registry = stage_registry()
    unknown = ((only or set()) | (skip or set())) - registry.keys()
    if unknown:
        raise SettingsError(f"unknown stages: {sorted(unknown)}")

    interrupted = False

    def is_cancelled() -> bool:
        return interrupted or (cancel_file is not None and cancel_file.exists())

    def forward(event: StageEvent) -> None:
        nonlocal interrupted
        try:
            print(event.to_json(), flush=True)
        except BrokenPipeError:
            interrupted = True

    warnings: dict[str, list[str]] = {}

    def relay(event: StageEvent) -> None:
        if event.type is EventType.WARNING:
            warnings.setdefault(event.stage, []).append(str(event.payload.get("message", "")))
        if stream:
            forward(event)
        elif event.type is EventType.WARNING:
            with contextlib.suppress(BrokenPipeError):
                print(f"{event.stage}: {event.payload.get('message', '')}", file=sys.stderr)

    with project_lock(project.work_dir), ExitStack() as cleanup:
        if hasattr(signal, "SIGTERM"):
            def _handle_sigterm(_signum: int, _frame: Any) -> None:
                nonlocal interrupted
                interrupted = True

            with contextlib.suppress(ValueError):
                prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
                cleanup.callback(signal.signal, signal.SIGTERM, prev_sigterm)

        if is_cancelled():
            report = {
                "schema_version": 1,
                "status": "cancelled",
                "failures": {},
                "blocked": {},
                "review": {},
                "warnings": warnings,
                "stages": [],
                "stale_reasons": {},
            }
            (project.work_dir / "report.json").write_text(
                json.dumps(report, indent=2) + "\n",
                encoding="utf-8",
            )
            raise InstallationCancelled("cancelled")

        from studio.stages.scan import _extensions, _media_paths

        has_media = bool(project.assets) or bool(
            _media_paths(project.source_dir, _extensions(settings))
        )
        preflight_issues = (
            preflight_requirements(
                registry.values(), project, settings, only=only, skip=skip
            )
            if has_media
            else {}
        )
        if preflight_issues:
            preflight_failures = {
                stage_id: "missing requirements: "
                + "; ".join(f"{item.value} ({item.why}): {item.hint}" for item in items)
                for stage_id, items in preflight_issues.items()
            }
            for stage_id, message in preflight_failures.items():
                with contextlib.suppress(BrokenPipeError):
                    print(f"{stage_id}: {message}", file=sys.stderr)
                if stream:
                    forward(StageEvent(EventType.WARNING, stage_id, {
                        "message": message,
                        "missing": [item.to_dict() for item in preflight_issues[stage_id]],
                    }))
            report = {
                "schema_version": 1,
                "status": "failed",
                "failures": preflight_failures,
                "blocked": {},
                "review": {},
                "warnings": warnings,
                "stages": [],
                "stale_reasons": {},
            }
            (project.work_dir / "report.json").write_text(
                json.dumps(report, indent=2) + "\n",
                encoding="utf-8",
            )
            raise StageProcessError(
                f"preflight failed: {', '.join(preflight_failures)}; see report.json"
            )

        resource_issues = preflight_resources(
            registry.values(), project, settings, only=only, skip=skip
        )
        for res_issue in resource_issues:
            if res_issue.severity == "warning":
                warnings.setdefault(res_issue.stage_id, []).append(res_issue.message)
                with contextlib.suppress(BrokenPipeError):
                    print(f"{res_issue.stage_id}: {res_issue.message}", file=sys.stderr)
                if stream:
                    forward(StageEvent(EventType.WARNING, res_issue.stage_id, {
                        "message": res_issue.message,
                        "code": res_issue.code,
                    }))
        resource_errors = [item for item in resource_issues if item.severity == "error"]
        if resource_errors:
            if auto_fallback and all(item.fallback_patch for item in resource_errors):
                settings, notes = apply_resource_fallbacks(settings, resource_errors)
                for note in notes:
                    with contextlib.suppress(BrokenPipeError):
                        print(f"auto-fallback: {note}", file=sys.stderr)
                    if stream:
                        forward(StageEvent(EventType.WARNING, "preflight", {
                            "message": f"auto-fallback: {note}",
                        }))
            else:
                res_failures = {
                    item.stage_id: f"{item.message} {item.hint}".strip()
                    for item in resource_errors
                }
                for stage_id, message in res_failures.items():
                    with contextlib.suppress(BrokenPipeError):
                        print(f"{stage_id}: {message}", file=sys.stderr)
                    if stream:
                        forward(StageEvent(EventType.WARNING, stage_id, {
                            "message": message,
                            "resources": [item.to_dict() for item in resource_errors],
                        }))
                report = {
                    "schema_version": 1,
                    "status": "failed",
                    "failures": res_failures,
                    "blocked": {},
                    "review": {},
                    "warnings": warnings,
                    "stages": [],
                    "stale_reasons": {},
                }
                (project.work_dir / "report.json").write_text(
                    json.dumps(report, indent=2) + "\n",
                    encoding="utf-8",
                )
                raise StageProcessError(
                    f"resource preflight failed: {', '.join(res_failures)}; see report.json"
                )

        if batch_session is None:
            # A queue frees VM memory once for all its projects (_run_batch).
            cleanup.enter_context(held_host_memory(settings.get("compute", {})))
            session = ManagedLlamaSession(
                settings.get("llm", {}),
                project.work_dir,
                is_cancelled,
            )
            cleanup.callback(session.close)
        else:
            session = batch_session.select(settings, project.work_dir)
        recover_publications(project.work_dir)
        import time

        failures: dict[str, str] = {}
        stage_durations_s: dict[str, float] = {}
        run_started = time.monotonic()
        stale_reasons: dict[str, str] = {}
        cancelled_run = False
        while True:
            if is_cancelled():
                cancelled_run = True
                break
            project = Project.load(project_path)
            plan = build_plan(
                registry.values(),
                project,
                settings,
                only=only,
                skip=skip,
                failed=set(failures),
            )
            candidate = next(
                (
                    item
                    for item in plan.stages
                    if item.decision.kind.value == "run" and not item.will_reuse
                ),
                None,
            )
            if candidate is None:
                break
            if candidate.stale_reason:
                stale_reasons[candidate.stage_id] = candidate.stale_reason
            required = [item for item in candidate.missing if not item.optional]
            if required:
                failures[candidate.stage_id] = "missing requirements: " + "; ".join(
                    f"{item.value} ({item.why}): {item.hint}" for item in required
                )
                print(failures[candidate.stage_id], file=sys.stderr)
                if stream:
                    forward(StageEvent(EventType.WARNING, candidate.stage_id, {
                        "message": failures[candidate.stage_id],
                        "missing": [item.to_dict() for item in candidate.missing],
                    }))
                continue
            try:
                if stage_uses_llm(registry[candidate.stage_id], settings):
                    session.ensure()
                else:
                    session.close()
                stage_started = time.monotonic()
                try:
                    run_stage_process(
                        candidate.stage_id,
                        project_path,
                        settings_path,
                        candidate.fingerprint,
                        effective_settings=settings,
                        fingerprint_parts=fingerprint_parts(
                            registry[candidate.stage_id], project, settings
                        ),
                        on_event=relay,
                        cancelled=is_cancelled,
                    )
                finally:
                    stage_durations_s[candidate.stage_id] = round(
                        time.monotonic() - stage_started, 3
                    )
            except StageProcessError as exc:
                if is_cancelled():
                    cancelled_run = True
                    break
                failures[candidate.stage_id] = str(exc)
                print(str(exc), file=sys.stderr)
        review = _sync_review(project.work_dir)
        # A blocked stage did not run for a reason the user has to fix (no media
        # found, a missing input): the run is not "ok" even though nothing failed.
        blocked = {item.stage_id: item.decision.reason for item in plan.stages
                   if item.decision.kind.value == "blocked"} if not cancelled_run else {}
        report = {
            "schema_version": 1,
            "status": "cancelled" if cancelled_run else "failed" if failures
            else "blocked" if blocked else "needs_review" if review else "ok",
            "failures": failures,
            "blocked": blocked,
            # Clips whose rendered voice failed or could not pass the sync check.
            "review": review,
            "warnings": warnings,
            "stages": [
                {
                    "id": item.stage_id,
                    "decision": item.decision.kind.value,
                    "reason": item.decision.reason,
                    "reuse": item.will_reuse,
                    "missing": [entry.to_dict() for entry in item.missing],
                    **({"stale": item.stale_reason} if item.stale_reason else {}),
                }
                for item in (plan.stages if not cancelled_run else [])
            ],
            "stale_reasons": stale_reasons,
            "stage_durations_s": stage_durations_s,
            "total_duration_s": round(time.monotonic() - run_started, 3),
        }
        (project.work_dir / "report.json").write_text(
            json.dumps(report, indent=2) + "\n",
            encoding="utf-8",
        )
        if cancelled_run:
            raise InstallationCancelled("Processing cancelled; published results are retained.")
        if failures:
            raise StageProcessError(f"pipeline failed: {', '.join(failures)}; see report.json")
    return Project.load(project_path)


def _sync_review(work_dir: Path) -> dict[str, str]:
    """``{clip: "status: reason"}`` of every clip the sync check did not pass."""
    try:
        data = json.loads((work_dir / "stages" / "sync" / "verify.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(item.get("asset_id")): f"{item.get('status')}: {item.get('reason', '')}"
            for item in data.get("clips", []) if item.get("status") != "passed"}


def _doctor() -> int:
    from studio.core.arbiter import arbiter_active, read_arbiter_status
    from studio.core.budget import current_budget
    from studio.core.logging_setup import configure_file_logging
    from studio.modules.models import ModelManager

    log_path = configure_file_logging()
    checks = {
        "ffmpeg": shutil.which("ffmpeg"),
        "ffprobe": shutil.which("ffprobe"),
        "python": shutil.which("python3.12") or shutil.which("python3") or sys.executable,
    }
    for name, path in checks.items():
        print(f"{name}: {path or 'MISSING'}")
    if checks["ffmpeg"]:
        result = subprocess.run(
            [checks["ffmpeg"], "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
        )
        for name, codec in (("nvenc", "h264_nvenc"), ("videotoolbox", "h264_videotoolbox")):
            print(f"{name}: {'available' if codec in result.stdout else 'unavailable'}")
        filters = subprocess.run([checks["ffmpeg"], "-hide_banner", "-filters"],
                                 capture_output=True, text=True)
        print(f"libass: {'available' if ' subtitles ' in filters.stdout else 'unavailable'}")
    budget = current_budget()
    print(
        f"budget: cpu_cap={budget.cpu_cap}, "
        f"quota={budget.cpu_quota_fraction:.0%}, ram={budget.memory_max_mb}MB"
    )
    manager = ModuleManager()
    mod_status = ", ".join(
        f"{name}={'ok' if manager.installed(name) else 'missing'}"
        for name in module_names()
    )
    print(f"modules: {mod_status}")
    model_mgr = ModelManager()
    installed_models = [name for name in model_mgr.names() if model_mgr.installed(name)]
    print(f"models: {len(installed_models)}/{len(model_mgr.names())} installed")
    active = arbiter_active()
    status = read_arbiter_status() if active else None
    arb_label = "inactive" if not active else (
        f"active ({status.get('state', 'ok')})" if isinstance(status, dict) else "active"
    )
    print(f"arbiter: {arb_label}")
    print(f"log: {log_path}")
    return 0 if all(checks.values()) else 1


def _update_material(
    source: Path,
    asset_ids: str | list[str],
    *,
    role: str | None,
    group: str | None,
    device: str | None,
) -> Project:
    if role is None and group is None and device is None:
        raise ValueError("material requires --role, --group, or --device")
    project, project_path, _ = _project(source)
    with project_lock(project.work_dir):
        recover_publications(project.work_dir)
        ids = [asset_ids] if isinstance(asset_ids, str) else asset_ids
        by_id = {item.id: item for item in project.assets}
        unknown = [asset_id for asset_id in ids if asset_id not in by_id]
        if unknown:
            raise ValueError(f"unknown asset: {', '.join(unknown)}; run scan first")
        for asset_id in ids:
            asset = by_id[asset_id]
            overrides = asset.manual.setdefault("overrides", {})
            if role is not None:
                asset.role = AssetRole(role)
                overrides["role"] = role
            if group is not None:
                asset.group_id = group or None
                overrides["group_id"] = asset.group_id
            if device is not None:
                asset.device = device or None
                overrides["device"] = asset.device
        project.plan_revision += 1
        project.save(project_path)
    return project


def _update_tracks(source: Path, args: argparse.Namespace) -> dict[str, Any]:
    from studio.core.recorder_tracks import set_track

    project, project_path, _ = _project(source)
    if args.asset is None:
        return _tracks_document(project)
    if not args.channels:
        raise ValueError("tracks --asset requires --channels, for example --channels 0,1")
    try:
        channels = tuple(int(item) for item in args.channels.split(","))
    except ValueError as exc:
        raise ValueError("--channels must be comma-separated channel numbers") from exc
    with project_lock(project.work_dir):
        recover_publications(project.work_dir)
        project = Project.load(project_path)
        set_track(
            project, args.asset, channels, speaker=args.speaker, name=args.name,
            enabled=True if args.enable else False if args.disable else None,
        )
        project.plan_revision += 1
        project.save(project_path)
    return _tracks_document(project)


def _update_cameras(source: Path, args: argparse.Namespace) -> dict[str, Any]:
    project, project_path, settings_path = _project(source)
    if getattr(args, "suggest", False):
        return _suggest_cameras(project, project_path, settings_path, apply=args.apply)
    if args.speaker is None:
        return _tracks_document(project)
    speaker = args.speaker.strip()
    if not speaker:
        raise ValueError("cameras --speaker must not be empty")
    with project_lock(project.work_dir):
        recover_publications(project.work_dir)
        project = Project.load(project_path)
        if args.clear:
            project.speaker_cameras.pop(speaker, None)
        else:
            camera = (args.camera or "").strip()
            known = {
                value for asset in project.assets if asset.role is AssetRole.CAMERA
                for value in (asset.id, asset.group_id) if value
            }
            if camera not in known:
                raise ValueError(f"unknown camera: {camera or '(empty)'}; use a camera group or ID")
            project.speaker_cameras[speaker] = camera
        project.plan_revision += 1
        project.save(project_path)
    return _tracks_document(project)


def _tune(args: argparse.Namespace) -> dict[str, Any]:
    from studio.core.autotune import tune_project
    from studio.core.settings_store import save_settings

    project, _project_path, settings_path = _project(args.source)
    if args.sample_s <= 0:
        raise ValueError("tune --sample-s must be positive")
    both = not args.whisper and not args.llama
    # Recorders first: their speech is the cleanest sample.
    sources = [project.source_dir / asset.path
               for role in (AssetRole.RECORDER, AssetRole.CAMERA)
               for asset in project.assets if asset.role is role]
    report = tune_project(sources, _settings(settings_path), project.work_dir,
                          whisper=args.whisper or both, llama=args.llama or both,
                          sample_s=args.sample_s)
    path = project.work_dir / "tuning.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.apply and report["recommendations"]:
        save_settings(project.work_dir, report["recommendations"])
        report["applied"] = True
    return report


def _update_reel(source: Path, args: argparse.Namespace) -> dict[str, Any]:
    from studio.core.framing import load_reel_overrides, save_reel_override

    project, _project_path, _settings_path = _project(source)
    if args.reel is not None:
        current = load_reel_overrides(project.work_dir).get(args.reel, {})
        if args.clear:
            values: dict[str, object] = {}
        else:
            changes = {"framing": args.framing, "crop_x": args.crop_x,
                       "tracking": args.tracking, "title": args.title}
            values = {**current, **{k: v for k, v in changes.items() if v is not None}}
            if values.get("title") == "":
                values.pop("title")
        save_reel_override(project.work_dir, args.reel, values or None)
    return {"reels": load_reel_overrides(project.work_dir)}


def _suggest_cameras(
    project: Project, project_path: Path, settings_path: Path, *, apply: bool,
) -> dict[str, Any]:
    from studio.stages.camera_binding import collect_evidence, suggest_bindings

    speakers_paths = project.outputs.get("speakers", [])
    if not speakers_paths or not speakers_paths[0].is_file():
        raise ValueError("camera suggestions need speaker turns; run the speakers stage first")
    turns = json.loads(speakers_paths[0].read_text(encoding="utf-8"))
    names = sorted({str(turn["speaker"]) for turn in turns} - {"unknown", "overlap"})
    device = load_settings([settings_path]).reels.tracking_device
    suggestion = suggest_bindings(collect_evidence(project, turns, device=device), names)
    applied: dict[str, str] = {}
    if apply:
        with project_lock(project.work_dir):
            recover_publications(project.work_dir)
            project = Project.load(project_path)
            for speaker, camera in suggestion["speaker_cameras"].items():
                # Choices the user made stay; suggestions only fill gaps.
                if speaker not in project.speaker_cameras:
                    project.speaker_cameras[speaker] = camera
                    applied[speaker] = camera
            if applied:
                project.plan_revision += 1
                project.save(project_path)
    return {**_tracks_document(project), "suggestion": suggestion, "applied": applied}


def _tracks_document(project: Project) -> dict[str, Any]:
    from studio.core.channels import describe

    analyses = {asset.id: asset.manual.get("media_info", {}).get("channel_analysis")
                for asset in project.assets}
    return {
        "tracks": [
            {"id": track.id, "asset_id": track.asset_id, "channels": list(track.channels),
             "speaker": track.speaker, "name": track.name, "enabled": track.enabled,
             **({"channel_analysis": describe(analyses[track.asset_id])}
                if analyses.get(track.asset_id) else {})}
            for track in project.recorder_tracks
        ],
        "speaker_cameras": dict(project.speaker_cameras),
    }


def _host_memory(action: str, source: Path | None) -> dict[str, Any]:
    from studio.core import host_memory

    compute = (_settings(_project(source)[2]) if source else load_settings([]).to_dict())[
        "compute"]
    config = host_memory.config_from_compute({**compute, "host_memory": True})
    directory = host_memory.state_dir()
    pending = (directory / config.state_file).is_file()
    if action == "restore":
        return {"restored_mb": host_memory.restore_host_memory(config, state_dir=directory),
                "pending_before": pending}
    if not host_memory.virsh_available():
        return {"virsh": False, "pending_restore": pending}
    domains = []
    for name in host_memory.list_running_domains(connect=config.connect):
        memory = host_memory.domain_memory(name, connect=config.connect)
        domains.append({
            "domain": name,
            "actual_mb": memory.actual_kib // 1024 if memory else None,
            "locked_mb": host_memory.locked_memory_kib(name) // 1024,
            "stopped_for_runs": name in config.stop_domains,
        })
    return {"virsh": True, "pending_restore": pending, "running": domains,
            "enabled": bool(compute.get("host_memory"))}


def _run_batch(
    sources: list[Path],
    overrides: list[str],
    *,
    only: set[str] | None,
    skip: set[str] | None,
    stream: bool,
    cancel_file: Path | None = None,
    min_free_gb: float = 0.0,
    compute: dict[str, Any] | None = None,
) -> tuple[int, list[dict[str, str]]]:
    results: list[dict[str, str]] = []
    owner = BatchLlamaSession(lambda: cancel_file is not None and cancel_file.exists())
    with held_host_memory(compute or {}):
        return _run_queue(sources, overrides, owner, only=only, skip=skip, stream=stream,
                          cancel_file=cancel_file, min_free_gb=min_free_gb, results=results)


def _queue_result(source: Path) -> dict[str, str]:
    """A finished project's queue entry: blocked when its run report says so."""
    try:
        report = json.loads((source.resolve() / "_studio" / "report.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {"source": str(source), "status": "ok"}
    blocked = report.get("blocked") or {}
    if report.get("status") == "blocked" and isinstance(blocked, dict) and blocked:
        first = next(iter(blocked))
        return {"source": str(source), "status": "blocked",
                "error": f"{first}: {blocked[first]}"}
    return {"source": str(source), "status": "ok"}


def _run_queue(
    sources: list[Path],
    overrides: list[str],
    owner: BatchLlamaSession,
    *,
    only: set[str] | None,
    skip: set[str] | None,
    stream: bool,
    cancel_file: Path | None,
    min_free_gb: float,
    results: list[dict[str, str]],
) -> tuple[int, list[dict[str, str]]]:
    try:
        for index, source in enumerate(sources):
            if cancel_file is not None and cancel_file.exists():
                results.extend(
                    {"source": str(path), "status": "not_started"} for path in sources[index:]
                )
                return 130, results
            free_gb = shutil.disk_usage(source).free / 1e9 if source.exists() else None
            if min_free_gb and free_gb is not None and free_gb < min_free_gb:
                # Starting another project risks a half-written one on a full disk.
                error = f"{free_gb:.1f} GB free, batch.min_free_disk_gb is {min_free_gb:g}"
                results.append({"source": str(source), "status": "failed", "error": error})
                results.extend(
                    {"source": str(path), "status": "not_started"} for path in sources[index + 1 :]
                )
                return 1, results
            try:
                options: dict[str, Any] = {"batch_session": owner}
                if cancel_file is not None:
                    options["cancel_file"] = cancel_file
                _run_pipeline(source, overrides, only=only, skip=skip, stream=stream, **options)
            except InstallationCancelled as exc:
                results.append({"source": str(source), "status": "cancelled", "error": str(exc)})
                results.extend(
                    {"source": str(path), "status": "not_started"} for path in sources[index + 1 :]
                )
                return 130, results
            except (OSError, RuntimeError, StageProcessError) as exc:
                owner.close()
                results.append({"source": str(source), "status": "failed", "error": str(exc)})
            else:
                results.append(_queue_result(source))
        return (1 if any(result["status"] in {"failed", "blocked"} for result in results)
                else 0), results
    finally:
        owner.close()


def _seed_settings(sources: list[Path], template: Path) -> None:
    """Copy ``template`` into each project of ``sources`` that has no settings yet."""
    if not template.is_file():
        return
    for source in sources:
        target = source / "_studio" / "settings.yaml"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(template, target)


def _fetch_project(
    url: str, destination: Path, cancelled: Callable[[], bool] = lambda: False,
    conf: dict[str, Any] | None = None, template: Path | None = None,
) -> tuple[Project, dict[str, Any]]:
    """Download ``url`` into a new project; ``template`` seeds its settings.yaml
    (a channel's own settings) unless the project already has one."""
    from studio.stages.fetch import resumable_fetch, yt_dlp_options

    destination = destination.resolve()
    if (destination.exists() and any(destination.iterdir())
            and not resumable_fetch(destination, url)):
        raise ValueError(
            "fetch destination must be a new or empty directory, "
            "or an interrupted download of the same URL"
        )
    destination.mkdir(parents=True, exist_ok=True)
    media, info = fetch_to_directory(url, destination, cancelled,
                                     options=yt_dlp_options(conf or {}))
    if template is not None:
        _seed_settings([destination], template)
    project = _run_discovery(destination, include_prepare=False)
    report_path = project.work_dir / "stages" / "fetch" / "report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema_version": 1, "url": url, "media": str(media), "info": str(info)}
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    project.outputs["fetch"] = [media, info, report_path]
    project.save(project.work_dir / "project.json")
    return project, report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bstudio")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("scan", "plan", "run"):
        command = commands.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("--json", action="store_true")
        command.add_argument("--set", action="append", default=[])
        if name == "run":
            command.add_argument("--only", nargs="+", action="extend", metavar="STAGE")
            command.add_argument("--skip", nargs="+", action="extend", metavar="STAGE")
            command.add_argument("--events", action="store_true")
            command.add_argument(
                "--rehash", action="store_true",
                help="recompute source and artifact digests instead of using the cache",
            )
            command.add_argument(
                "--auto-fallback", action="store_true",
                help="automatically degrade GPU/enhance settings when free VRAM is insufficient",
            )
        command.add_argument("--cancel-file", type=Path)
    commands.add_parser("doctor")
    compute = commands.add_parser("compute")
    compute.add_argument("--probe-whisper", action="store_true", help=argparse.SUPPRESS)
    compute.add_argument("--bench-whisper", metavar="JSON", help=argparse.SUPPRESS)
    memory = commands.add_parser(
        "host-memory", help="VM memory freed for runs: status, restore after a crash")
    memory.add_argument("action", choices=("status", "restore"))
    memory.add_argument("source", type=Path, nargs="?",
                        help="material folder whose compute.vm_* settings apply")
    tune = commands.add_parser("tune", help="measure Whisper/llama settings on this machine")
    tune.add_argument("source", type=Path)
    tune.add_argument("--whisper", action="store_true", help="tune Whisper only")
    tune.add_argument("--llama", action="store_true", help="tune the owned llama-server only")
    tune.add_argument("--sample-s", type=float, default=60.0)
    tune.add_argument("--apply", action="store_true", help="save the recommendations")
    verify = commands.add_parser("verify")
    verify.add_argument("camera", type=Path)
    verify.add_argument("voice", type=Path)
    verify.add_argument("--grid-s", type=float, default=5.0)
    verify.add_argument("--window-s", type=float, default=4.0)
    verify.add_argument("--threshold-ms", type=float, default=None,
                        help="default: sync.max_drift_ms of the project")
    verify.add_argument("--project", type=Path,
                        help="material folder whose settings apply (default: the camera's)")
    verify.add_argument("--min-bad-windows", type=int, default=3)
    verify.add_argument("--max-bad-fraction", type=float, default=0.1)
    review = commands.add_parser("review")
    review.add_argument("source", type=Path)
    review.add_argument("--cut")
    action = review.add_mutually_exclusive_group()
    action.add_argument("--accept", action="store_true")
    action.add_argument("--reject", action="store_true")
    modules = commands.add_parser("modules")
    modules.add_argument("action", choices=("list", "install"), nargs="?", default="list")
    modules.add_argument("name", nargs="?")
    modules.add_argument("--events", action="store_true")
    modules.add_argument("--cancel-file", type=Path)
    models = commands.add_parser("models")
    models.add_argument("action", choices=("list", "install"), nargs="?", default="list")
    models.add_argument("name", nargs="?")
    models.add_argument("--events", action="store_true")
    models.add_argument("--cancel-file", type=Path)
    material = commands.add_parser("material")
    material.add_argument("source", type=Path)
    material.add_argument("--asset", required=True, action="append")
    material.add_argument("--role", choices=[role.value for role in AssetRole])
    material.add_argument("--group")
    material.add_argument("--device")
    material.add_argument("--json", action="store_true")
    tracks = commands.add_parser("tracks", help="list or edit recorder track lanes")
    tracks.add_argument("source", type=Path)
    tracks.add_argument("--asset")
    tracks.add_argument("--channels", help="comma-separated channels forming one lane")
    tracks.add_argument("--speaker")
    tracks.add_argument("--name")
    enabled = tracks.add_mutually_exclusive_group()
    enabled.add_argument("--enable", action="store_true")
    enabled.add_argument("--disable", action="store_true")
    tracks.add_argument("--json", action="store_true")
    cameras = commands.add_parser("cameras", help="list or edit speaker camera choices")
    cameras.add_argument("source", type=Path)
    cameras.add_argument("--speaker")
    target = cameras.add_mutually_exclusive_group()
    target.add_argument("--camera")
    target.add_argument("--clear", action="store_true")
    target.add_argument("--suggest", action="store_true",
                        help="suggest bindings from faces and active speakers (vision module)")
    cameras.add_argument("--apply", action="store_true",
                         help="with --suggest: save suggestions for speakers without a choice")
    cameras.add_argument("--json", action="store_true")
    preview = commands.add_parser("preview", help="render a low-resolution proxy of the edit")
    preview.add_argument("source", type=Path)
    preview.add_argument("--height", type=int, default=360)
    preview.add_argument("--set", action="append", default=[])
    reel = commands.add_parser("reel", help="list or edit per-reel framing and titles")
    reel.add_argument("source", type=Path)
    reel.add_argument("--reel", help="candidate_id or reel-NNN stem")
    reel.add_argument("--framing", choices=("source", "crop", "fit"))
    reel.add_argument("--crop-x", type=float)
    reel.add_argument("--tracking", action=argparse.BooleanOptionalAction, default=None)
    reel.add_argument("--title")
    reel.add_argument("--clear", action="store_true", help="return the reel to project settings")
    preset = commands.add_parser("preset", help="list or apply packaged settings presets")
    preset.add_argument("source", type=Path, nargs="?")
    preset.add_argument("--apply", metavar="NAME")
    batch = commands.add_parser("batch")
    batch.add_argument("sources", nargs="+", type=Path)
    batch.add_argument("--json", action="store_true")
    batch.add_argument("--set", action="append", default=[])
    batch.add_argument("--only", nargs="+", action="extend", metavar="STAGE")
    batch.add_argument("--skip", nargs="+", action="extend", metavar="STAGE")
    batch.add_argument("--events", action="store_true")
    batch.add_argument("--cancel-file", type=Path)
    batch.add_argument("--report", type=Path)
    batch.add_argument("--notify-when", choices=("always", "failure", "never"),
                        help="default: batch.notify_when")
    batch.add_argument("--notify-webhook", metavar="URL",
                        help="POST the JSON run summary here (Slack/Discord/ntfy compatible)")
    batch.add_argument("--notify-desktop", action="store_true", default=None,
                        help="show a desktop notification when the run ends")
    channel = commands.add_parser("channel")
    channel.add_argument("url")
    channel.add_argument("destination", type=Path)
    channel.add_argument("--limit", type=int, default=10)
    channel.add_argument("--set", action="append", default=[])
    channel.add_argument("--only", nargs="+", action="extend")
    channel.add_argument("--skip", nargs="+", action="extend")
    channel.add_argument("--events", action="store_true")
    channel.add_argument("--cancel-file", type=Path)
    channel.add_argument("--report", type=Path)
    channel.add_argument("--notify-when", choices=("always", "failure", "never"),
                        help="default: batch.notify_when")
    channel.add_argument("--notify-webhook", metavar="URL",
                        help="POST the JSON run summary here (Slack/Discord/ntfy compatible)")
    channel.add_argument("--notify-desktop", action="store_true", default=None,
                        help="show a desktop notification when the run ends")
    fetch = commands.add_parser("fetch")
    fetch.add_argument("url")
    fetch.add_argument("destination", type=Path)
    fetch.add_argument("--json", action="store_true")
    fetch.add_argument("--cancel-file", type=Path)
    fetch.add_argument("--set", action="append", default=[])
    auto = commands.add_parser(
        "auto", help="detect scenario and run full production pipeline to READY/"
    )
    auto.add_argument("source", type=Path)
    auto.add_argument(
        "--only-outputs",
        default="",
        help="comma-separated subset of: episode,nle,reels,publish",
    )
    auto.add_argument("--dry-run", action="store_true")
    auto.add_argument("--json", action="store_true")
    auto.add_argument("--cancel-file", type=Path)
    auto.add_argument("--set", action="append", default=[])
    profile = commands.add_parser("profile", help="manage show profiles and speaker voice memory")
    profile_cmds = profile.add_subparsers(dest="profile_command", required=True)
    p_list = profile_cmds.add_parser("list", help="list saved show profiles")
    p_list.add_argument("--json", action="store_true")
    p_create = profile_cmds.add_parser("create", help="create or update a show profile")
    p_create.add_argument("name")
    p_create.add_argument("--from", dest="from_project", type=Path, default=None)
    p_create.add_argument("--set", action="append", default=[])
    p_apply = profile_cmds.add_parser("apply", help="apply a show profile to a project")
    p_apply.add_argument("profile")
    p_apply.add_argument("project", type=Path)
    p_enroll = profile_cmds.add_parser(
        "enroll-voices", help="save speaker voice signatures from a project into a profile"
    )
    p_enroll.add_argument("project", type=Path)
    p_enroll.add_argument("profile")
    search = commands.add_parser("search", help="search transcript segments semantically")
    search.add_argument("project", type=Path)
    search.add_argument("query")
    search.add_argument("--top", type=int, default=10)
    search.add_argument("--embeddings", action="store_true")
    search.add_argument("--base-url", default="")
    search.add_argument("--json", action="store_true")
    mcp = commands.add_parser("mcp", help="run built-in stdio MCP JSON-RPC server")
    mcp.add_argument("--root", type=Path, default=Path.cwd())
    setup = commands.add_parser(
        "setup", help="inspect hardware and recommend local models/binaries"
    )
    setup.add_argument("--auto", action="store_true")
    setup.add_argument("--json", action="store_true")
    watch = commands.add_parser("watch", help="watch an inbox folder and run auto on new items")
    watch.add_argument("inbox_dir", type=Path)
    watch.add_argument("--profile", default="")
    watch.add_argument("--settle-s", type=float, default=15.0)
    watch.add_argument("--poll-s", type=float, default=5.0)
    watch.add_argument("--report", type=Path, default=None)
    watch.add_argument("--notify-webhook", default="")
    watch.add_argument("--notify-desktop", action="store_true")
    watch.add_argument("--once", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from studio.core.ffmpeg_select import choose_ffmpeg
    from studio.core.logging_setup import configure_file_logging

    configure_file_logging()
    choose_ffmpeg()
    try:
        return _main(argv)
    except InstallationCancelled as exc:
        print(json.dumps({"type": "installation_cancelled", "message": str(exc)}), flush=True)
        return 130
    except SettingsError as exc:
        print(f"settings error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    except (StageProcessError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"run error: {exc}", file=sys.stderr)
        return 1


def _main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "compute":
        from studio.core.capabilities import inspect_compute, whisper_probe

        if args.bench_whisper:
            from studio.core.autotune import whisper_benchmark

            print(json.dumps(whisper_benchmark(json.loads(args.bench_whisper))))
            return 0
        print(json.dumps(whisper_probe() if args.probe_whisper else inspect_compute(), indent=2))
        return 0
    if args.command == "tune":
        print(json.dumps(_tune(args), ensure_ascii=False, indent=2))
        return 0
    if args.command == "host-memory":
        print(json.dumps(_host_memory(args.action, args.source), ensure_ascii=False, indent=2))
        return 0
    install_options = {}
    if getattr(args, "cancel_file", None):
        install_options["cancelled"] = args.cancel_file.exists

    def installation_progress(event: dict) -> None:
        if args.events:
            print(json.dumps({"type": "installation_progress", **event}), flush=True)

    if args.command == "models":
        from studio.modules.models import ModelManager

        model_manager = ModelManager()
        if args.action == "install":
            if not args.name:
                raise ValueError("models install requires a model name")
            print(
                json.dumps(
                    {
                        "name": args.name,
                        "path": str(
                            model_manager.install(
                                args.name, progress=installation_progress, **install_options
                            )
                        ),
                    }
                )
            )
        else:
            if args.name:
                raise ValueError("models list does not accept a model name")
            print(
                json.dumps(
                    {
                        "models": [model_manager.describe(name) for name in model_manager.names()]
                    }
                )
            )
        return 0
    if args.command == "modules":
        if args.action == "list" and args.name:
            raise ValueError("modules list does not accept a module name")
        if args.action == "install" and not args.name:
            raise ValueError("modules install requires a module name")
        manager = ModuleManager()
        if args.action == "install":
            interpreter = manager.install(
                args.name, progress=installation_progress, **install_options
            )
            print(json.dumps({"name": args.name, "interpreter": str(interpreter)}))
            return 0
        print(
            json.dumps(
                {
                    "modules": [
                        {
                            "name": name,
                            "installed": manager.installed(name),
                            "interpreter": str(manager.interpreter(name)),
                        }
                        for name in module_names()
                    ],
                },
                indent=2,
            )
        )
        return 0
    if args.command == "material":
        project = _update_material(
            args.source, args.asset, role=args.role, group=args.group, device=args.device
        )
        documents = [
            {
                "id": asset.id,
                "role": asset.role.value,
                "group_id": asset.group_id,
                "device": asset.device,
            }
            for asset_id in args.asset
            for asset in project.assets
            if asset.id == asset_id
        ]
        material: object = documents[0] if len(documents) == 1 else {"assets": documents}
        print(json.dumps(material, ensure_ascii=False, indent=2) if args.json else material)
        return 0
    if args.command == "preview":
        from studio.stages.timeline_preview import render_timeline_preview

        if not 64 <= args.height <= 2160:
            raise ValueError("preview --height must be between 64 and 2160")
        project, _project_path, settings_path = _project(args.source)
        result = render_timeline_preview(project, _settings(settings_path, args.set),
                                         height=args.height)
        print(json.dumps({"video": str(result.video), "spans": list(result.spans),
                          "reused": result.reused}, indent=2))
        return 0
    if args.command == "reel":
        print(json.dumps(_update_reel(args.source, args), ensure_ascii=False, indent=2))
        return 0
    if args.command in {"tracks", "cameras"}:
        handler = _update_tracks if args.command == "tracks" else _update_cameras
        print(json.dumps(handler(args.source, args), ensure_ascii=False, indent=2))
        return 0
    if args.command == "preset":
        from studio.core.presets import apply_preset, list_presets

        if args.apply is None:
            print("\n".join(list_presets()))
            return 0
        if args.source is None:
            raise ValueError("preset --apply requires a project folder")
        _, _, settings_path = _project(args.source)
        applied = apply_preset(settings_path.parent, args.apply)
        print(json.dumps(applied, ensure_ascii=False, indent=2))
        return 0
    if args.command in {"batch", "channel"}:
        from studio.cli.channel import acquire_channel, write_report
        from studio.cli.notify import NotifyOptions, send

        queue_settings = load_settings(
            [args.destination / "settings.yaml"] if args.command == "channel" else [], args.set
        )
        defaults = queue_settings.batch
        notify = NotifyOptions(
            args.notify_when or defaults.notify_when,
            args.notify_webhook if args.notify_webhook is not None else defaults.notify_webhook,
            args.notify_desktop if args.notify_desktop is not None else defaults.notify_desktop,
        )
        fetch_conf = queue_settings.to_dict()["fetch"]
        acquisition: list[dict[str, Any]] = []
        sources = args.sources if args.command == "batch" else []
        status = 0
        results: list[dict[str, str]] = []
        if args.command == "channel":
            try:
                sources, acquisition = acquire_channel(
                    args.url,
                    args.destination,
                    args.limit,
                    lambda url, folder, cancelled: _fetch_project(
                        url, folder, cancelled, fetch_conf,
                        template=args.destination / "settings.yaml",
                    ),
                    lambda: args.cancel_file is not None and args.cancel_file.exists(),
                    fetch_conf,
                )
            except InstallationCancelled:
                status = 130
                report_path = args.destination / "channel-acquisition.json"
                if report_path.is_file():
                    acquisition = json.loads(report_path.read_text(encoding="utf-8"))["videos"]
            else:
                # Resumed downloads have no project yet: they start from the
                # channel's settings too.
                _seed_settings(sources, args.destination / "settings.yaml")
        if status != 130:
            status, results = _run_batch(
                sources,
                args.set,
                only=set(args.only or []),
                skip=set(args.skip or []),
                stream=args.events,
                cancel_file=args.cancel_file,
                min_free_gb=defaults.min_free_disk_gb,
                compute=queue_settings.to_dict()["compute"],
            )
        data = {
            "schema_version": 1,
            "status": "cancelled" if status == 130 else "failed" if status else "ok",
            "projects": results,
            "acquisition": acquisition,
        }
        if status != 130 and any(item["status"] == "failed" for item in acquisition):
            status = 1
            data["status"] = "failed"
        notifications = send(notify, data, str(args.report) if args.report else None)
        if notifications:
            data["notifications"] = notifications
        if args.report:
            write_report(args.report, data)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        if args.events:
            print(
                json.dumps(
                    {
                        "type": "queue_finished",
                        "status": data["status"],
                        "report": str(args.report) if args.report else None,
                    }
                ),
                flush=True,
            )
        return status
    if args.command == "profile":
        return _handle_profile(args)
    if args.command == "search":
        return _handle_search(args)
    if args.command == "mcp":
        from studio.mcp.server import serve_stdio

        return serve_stdio(args.root.resolve())
    if args.command == "watch":
        from studio.cli.notify import NotifyOptions
        from studio.cli.notify import send as notify_send
        from studio.cli.watch import watch_folder
        from studio.core.profiles import apply_profile_to_settings
        from studio.core.settings_store import save_settings

        def _process_item(item_path: Path) -> int:
            if args.profile:
                target_dir = item_path if item_path.is_dir() else item_path.parent
                proj_obj, _p_path, s_path = _project(target_dir)
                current = _settings(s_path, [])
                merged = apply_profile_to_settings(args.profile, current)
                save_settings(proj_obj.work_dir, merged)
            sub_argv = ["auto", str(item_path)]
            if args.profile:
                sub_argv.extend(["--set", f'speakers.profile="{args.profile}"'])
            rc = _main(sub_argv)
            if args.notify_webhook or args.notify_desktop:
                notify_send(
                    NotifyOptions(
                        when="always",
                        webhook=args.notify_webhook or "",
                        desktop=bool(args.notify_desktop),
                    ),
                    {
                        "status": "completed" if rc == 0 else "failed",
                        "projects": [{"name": item_path.name, "status": rc}],
                    },
                    str(args.report) if args.report else None,
                )
            return rc

        results = watch_folder(
            args.inbox_dir.resolve(),
            _process_item,
            settle_s=max(0.0, float(args.settle_s)),
            poll_s=max(0.2, float(args.poll_s)),
            once=bool(args.once),
        )
        if args.report is not None:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(
                json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        return 0
    if args.command == "setup":
        from studio.core.capabilities import inspect_compute
        from studio.llm.discovery import find_llama_server_binary
        from studio.modules.binaries import (
            current_platform_key,
            managed_bin_dir,
            recommend_gguf_for_hardware,
        )

        compute = inspect_compute()
        gpus = compute.get("gpus") if isinstance(compute, dict) else []
        vram_gb = 0.0
        if isinstance(gpus, list) and gpus:
            first_gpu = gpus[0]
            if isinstance(first_gpu, dict):
                vram_gb = float(first_gpu.get("memory_total_mb", 0.0)) / 1024.0
        report = {
            "platform": current_platform_key(),
            "managed_bin_dir": str(managed_bin_dir()),
            "llama_server": find_llama_server_binary(),
            "ffmpeg": shutil.which("ffmpeg"),
            "vram_gb": round(vram_gb, 2),
            "recommended_gguf": recommend_gguf_for_hardware(vram_gb),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "auto":
        from studio.core.recipes import (
            detect_recipe,
            parse_only_outputs,
            recipe_settings_overlay,
        )
        from studio.core.settings_store import save_settings

        source = args.source.resolve()
        if not source.exists():
            raise ValueError(f"source path does not exist: {source}")
        target_dir = source if source.is_dir() else source.parent
        recipe = detect_recipe([source])
        only = parse_only_outputs(args.only_outputs)
        overlay = recipe_settings_overlay(recipe, only_outputs=only)
        if args.dry_run:
            payload = {
                "recipe": recipe.to_dict(),
                "only_outputs": sorted(only),
                "settings_overlay": overlay,
            }
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
            else:
                print(f"{recipe.title_en} ({recipe.id}): {recipe.summary_en}")
            return 0
        _project_obj, _project_path, _settings_path = _project(target_dir)
        save_settings(_project_obj.work_dir, overlay)
        project = _run_pipeline(
            target_dir,
            args.set,
            stream=not args.json,
            cancel_file=args.cancel_file,
            auto_fallback=True,
        )
        if args.json:
            print(json.dumps({
                "recipe": recipe.to_dict(),
                "only_outputs": sorted(only),
                "outputs": {k: [str(p) for p in v] for k, v in project.outputs.items()},
            }, ensure_ascii=False, indent=2), flush=True)
        return 0
    if args.command == "fetch":
        _, report = _fetch_project(
            args.url, args.destination,
            lambda: args.cancel_file is not None and args.cancel_file.exists(),
            load_settings([], args.set).to_dict()["fetch"],
        )
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else report)
        return 0
    if args.command == "doctor":
        return _doctor()
    if args.command == "verify":
        from studio.stages.sync_verify import measure, validate_parameters

        threshold = args.threshold_ms
        if threshold is None:
            settings_path = (args.project or args.camera.resolve().parent) / "_studio" / (
                "settings.yaml")
            threshold = float(load_settings([settings_path]).sync.max_drift_ms)
        validate_parameters(args.grid_s, args.window_s, median_threshold_ms=threshold)
        if args.min_bad_windows < 1 or not 0 <= args.max_bad_fraction <= 1:
            raise ValueError("--min-bad-windows >= 1 and --max-bad-fraction in [0, 1]")
        verification = measure(args.camera, args.voice, grid_s=args.grid_s, window_s=args.window_s)
        verdict, reason = verification.verdict(
            threshold, min_bad_windows=args.min_bad_windows,
            max_bad_fraction=args.max_bad_fraction,
        )
        print(json.dumps({"status": verdict, "reason": reason,
                          **verification.summary(threshold, args.min_bad_windows)}, indent=2))
        return 0 if verdict == "passed" else 1
    if args.command == "review":
        from studio.stages.roughcut import review_cut

        project, _, _ = _project(args.source)
        with project_lock(project.work_dir):
            recover_publications(project.work_dir)
            if args.cut:
                if not (args.accept or args.reject):
                    raise ValueError("review --cut requires --accept or --reject")
                review_cut(project, args.cut, accepted=args.accept)
            elif args.accept or args.reject:
                raise ValueError("review --accept/--reject requires --cut")
            paths = project.outputs.get("roughcut", [])
            if not paths:
                raise ValueError("no roughcut decisions to review")
            print(paths[0].read_text(encoding="utf-8"), end="")
        return 0
    if getattr(args, "rehash", False):
        set_rehash(True)
    logging.getLogger(__name__).info("CLI command=%s source=%s", args.command, args.source)
    project = (
        _run_pipeline(
            args.source,
            args.set,
            only=set(args.only or []),
            skip=set(args.skip or []),
            stream=args.events,
            cancel_file=args.cancel_file,
            auto_fallback=bool(getattr(args, "auto_fallback", False)),
        )
        if args.command == "run"
        else _run_discovery(
            args.source,
            include_prepare=args.command == "plan",
            overrides=args.set,
            cancel_file=args.cancel_file,
        )
    )
    if args.command == "scan":
        data = project.to_dict()
    else:
        settings = _settings(project.work_dir / "settings.yaml", args.set)
        plan = build_plan(stage_registry().values(), project, settings)
        data = {
            "revision": plan.revision,
            "stages": [
                {
                    "id": item.stage_id,
                    "decision": item.decision.kind.value,
                    "reason": item.decision.reason,
                    "reuse": item.will_reuse,
                    "missing": [entry.to_dict() for entry in item.missing],
                    **({"stale": item.stale_reason} if item.stale_reason else {}),
                }
                for item in plan.stages
            ],
        }
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else data)
    return 0


def _handle_profile(args: argparse.Namespace) -> int:
    from studio.core.media import decode_audio_f32
    from studio.core.profiles import (
        apply_profile_to_settings,
        enroll_voice,
        list_profiles,
        save_profile,
    )
    from studio.core.settings_store import save_settings
    from studio.stages.speaker_identity import voice_signature
    from studio.stages.speakers import microphone_tracks, recorder_audio

    sub = args.profile_command
    if sub == "list":
        profiles = list_profiles()
        data = [
            {
                "slug": p.slug,
                "name": p.name,
                "updated_at": p.updated_at,
                "speaker_cameras": p.speaker_cameras,
            }
            for p in profiles
        ]
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            for item in data:
                print(f"{item['slug']}: {item['name']}")
        return 0

    if sub == "create":
        base_settings: dict[str, Any] = {}
        cams: dict[str, str] = {}
        if args.from_project is not None:
            proj_dir = args.from_project.resolve()
            settings_file = proj_dir / "_studio" / "settings.yaml"
            if not settings_file.is_file():
                settings_file = proj_dir / "settings.yaml"
            if settings_file.is_file():
                base_settings = _settings(settings_file, args.set)
            elif args.set:
                base_settings = _settings(proj_dir / "settings.yaml", args.set)
            prog = base_settings.get("program", {})
            if isinstance(prog, dict) and isinstance(prog.get("speaker_cameras"), dict):
                cams = {str(k): str(v) for k, v in prog["speaker_cameras"].items()}
        elif args.set:
            base_settings = _settings(Path("/nonexistent-profile-settings.yaml"), args.set)
        profile = save_profile(args.name, base_settings, speaker_cameras=cams)
        print(f"saved profile {profile.slug} ({profile.name})")
        return 0

    if sub == "apply":
        proj_dir = args.project.resolve()
        work_dir = proj_dir if (proj_dir / "project.json").is_file() else proj_dir / "_studio"
        settings_file = work_dir / "settings.yaml"
        current = _settings(settings_file, [])
        merged = apply_profile_to_settings(args.profile, current)
        save_settings(work_dir, merged)
        print(f"applied profile {args.profile} to {settings_file}")
        return 0

    if sub == "enroll-voices":
        proj_dir = args.project.resolve()
        work_dir = proj_dir if (proj_dir / "project.json").is_file() else proj_dir / "_studio"
        project = Project.load(work_dir / "project.json")
        settings = _settings(project.work_dir / "settings.yaml", [])
        sp_raw = settings.get("speakers", {})
        sp_conf = sp_raw if isinstance(sp_raw, dict) else {}
        tracks = microphone_tracks(project, sp_conf)
        assets = {a.id: a for a in project.assets}
        enrolled: list[str] = []
        for track_id, speaker in tracks.items():
            if not speaker or speaker.startswith(("SPEAKER_", "mic", "track")):
                continue
            asset_id, ch_text = track_id.rsplit(":", 1)
            asset = assets.get(asset_id)
            if asset is None:
                continue
            audio_path = recorder_audio(project, asset)
            n_ch = int(asset.manual.get("media_info", {}).get("audio_channels") or 1)
            pan = f"pan=mono|c0=c{int(ch_text)}" if n_ch > 1 else None
            samples = decode_audio_f32(audio_path, sample_rate=16000, channels=1, pan=pan,
                                       duration_s=120.0)
            sig = voice_signature(samples)
            if sig is not None:
                enroll_voice(args.profile, speaker, mfcc=sig)
                enrolled.append(speaker)
        print(f"enrolled {len(enrolled)} voice(s) into {args.profile}: {', '.join(enrolled)}")
        return 0

    raise ValueError(f"unknown profile command: {sub}")


def _handle_search(args: argparse.Namespace) -> int:
    from studio.core.semantic_search import search_transcript
    from studio.core.transcript import Transcript

    proj_dir = args.project.resolve()
    work_dir = proj_dir if (proj_dir / "project.json").is_file() else proj_dir / "_studio"
    project = Project.load(work_dir / "project.json")
    tl_path = project.transcripts.get("edited") or project.transcripts.get("timeline")
    if tl_path is None or not tl_path.is_file():
        raise ValueError("no transcript found in project; run transcribe/timeline first")
    transcript = Transcript.load(tl_path)
    base_url: str | None = None
    if args.embeddings:
        settings = _settings(project.work_dir / "settings.yaml", [])
        base_url = args.base_url or str(settings.get("text", {}).get("base_url", "")) or None
    hits = search_transcript(
        transcript,
        args.query,
        top_k=max(1, int(args.top)),
        base_url=base_url,
        cache_path=work_dir / "cache" / "embeddings.json",
    )
    data = [
        {
            "index": h.index,
            "start_s": h.start_s,
            "end_s": h.end_s,
            "speaker": h.speaker,
            "text": h.text,
            "score": h.score,
            "method": h.method,
        }
        for h in hits
    ]
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        for item in data:
            print(f"[{item['start_s']:.1f}-{item['end_s']:.1f}s] ({item['score']}) {item['text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
