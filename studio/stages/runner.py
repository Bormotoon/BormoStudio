"""Run one stage worker in an isolated process and validate its publication."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import yaml

from studio.core.arbiter import ArbiterBlockedError, arbiter_active
from studio.core.digest import remember_digest
from studio.core.launch import python_command
from studio.core.proc import (
    attach_windows_memory_limit,
    child_death_and_nice_preexec,
    gpu_device_env,
    terminate_process_tree,
)
from studio.core.project import Artifact, ArtifactStatus, Project, StageManifest, describe_artifact
from studio.core.publication import publish_files, recover_publications
from studio.core.settings import load_settings
from studio.stages.events import EventType, StageEvent


class StageProcessError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RunResult:
    events: tuple[StageEvent, ...]
    manifest: StageManifest


def run_stage_process(
    stage_id: str,
    project_path: Path,
    settings_path: Path,
    fingerprint: str,
    *,
    effective_settings: dict[str, Any] | None = None,
    fingerprint_parts: dict[str, Any] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    terminate_after_s: float = 5.0,
    on_event: Callable[[StageEvent], None] | None = None,
) -> RunResult:
    settings = (
        effective_settings
        if effective_settings is not None
        else load_settings([settings_path]).to_dict()
    )
    project = Project.load(project_path)
    recover_publications(project.work_dir)
    project = Project.load(project_path)
    # A private snapshot keeps the worker's inputs identical to the planner's,
    # even if the project YAML changes while the worker is running.
    if arbiter_active():
        settings = dict(settings)
        llm_cfg = dict(settings.get("llm") or {})
        llm_cfg["managed"] = False
        settings["llm"] = llm_cfg
    staging_root = project.work_dir / ".staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    for stale in staging_root.iterdir():
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale, ignore_errors=True)
        else:
            stale.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="stage-", dir=staging_root) as temporary:
        snapshot = Path(temporary) / "settings.yaml"
        snapshot.write_text(yaml.safe_dump(settings), encoding="utf-8")
        with _stage_lease_context(stage_id, settings):
            return _run_stage_process(
                stage_id,
                project_path,
                snapshot,
                settings_path,
                fingerprint,
                settings,
                cancelled,
                terminate_after_s,
                on_event,
                fingerprint_parts,
            )


_STAGE_ARBITER_PROFILES = {
    "transcribe": "whisper-large-v3",
    "sync": "whisper-large-v3",
    "speakers": "forge-diarize",
    "program": "studio-render",
    "program_subtitles": "studio-render",
    "reel_render": "studio-render",
    "publish_pack": "studio-render",
    "deliver": "studio-render",
    "dub": "studio-render",
}

_NON_CUDA_DEVICES = frozenset({"cpu", "mlx"})
_NON_CUDA_ENCODERS = frozenset({"cpu", "libx264", "videotoolbox"})


def _stage_arbiter_profile(stage_id: str, settings: dict[str, Any]) -> str | None:
    """Return the GPU arbiter profile needed by ``stage_id`` under ``settings``."""
    from studio.stages.base import GpuUse, stage_gpu
    from studio.stages.worker import stage_registry

    profile = _STAGE_ARBITER_PROFILES.get(stage_id)
    if profile is None:
        return None
    stage = stage_registry().get(stage_id)
    if stage is not None:
        gpu = stage_gpu(stage, settings)
        if gpu is GpuUse.NONE:
            return None
        if gpu is GpuUse.LLM and not bool((settings.get("llm") or {}).get("managed", False)):
            return None
        if stage_id in {"sync", "speakers", "program_subtitles", "reel_render"}:
            return profile
    if stage_id == "transcribe":
        tr = settings.get("transcribe") or {}
        device = str(tr.get("device", "auto")).lower()
        return None if device in _NON_CUDA_DEVICES else profile
    if stage_id == "program":
        prog = settings.get("program") or {}
        encoder = str(prog.get("encoder", "auto")).lower()
        return None if encoder in _NON_CUDA_ENCODERS else profile
    return profile


class _ArbiterLeaseWrapper:
    """Wrap ``gpu5060_lease`` to surface blocked arbiter refusals as ``ArbiterBlockedError``."""

    def __init__(self, cm: Any) -> None:
        self._cm = cm

    def __enter__(self) -> Any:
        try:
            return self._cm.__enter__()
        except Exception as exc:
            msg = str(exc)
            low = msg.lower()
            if any(
                token in low
                for token in (
                    "eco_blocked",
                    "model_not_loaded",
                    "insufficient_ram",
                    "blocked",
                    "denied",
                )
            ):
                raise ArbiterBlockedError(
                    msg,
                    hint=(
                        "Free the conflicting host resource or run with "
                        "BORMOFACTORY_ARBITER_ENABLED=0 after stopping the service using the GPU."
                    ),
                ) from exc
            raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._cm.__exit__(exc_type, exc, tb)


def _stage_lease_context(
    stage_id: str,
    settings: dict[str, Any] | None = None,
) -> contextlib.AbstractContextManager[Any]:
    import importlib
    import logging

    profile = _stage_arbiter_profile(stage_id, settings or {})
    if not arbiter_active() or profile is None or os.environ.get("BORMOFACTORY_LEASE_ID"):
        return contextlib.nullcontext()
    lease_func_name = os.environ.get("BORMOFACTORY_LEASE_FUNC") or "gpu5060_lease"
    try:
        lease_mod = importlib.import_module("bormofactory.resources.lease")
        lease_fn = getattr(lease_mod, lease_func_name)
    except (ImportError, AttributeError) as exc:
        logging.getLogger(__name__).warning(
            "GPU arbiter active but bormofactory.resources.lease.%s is unavailable (%s); "
            "continuing without arbiter lease",
            lease_func_name, exc,
        )
        return contextlib.nullcontext()

    return _ArbiterLeaseWrapper(
        lease_fn(project="bormostudio", profile=profile, mode="exclusive")
    )


def _run_stage_process(
    stage_id: str,
    project_path: Path,
    snapshot: Path,
    settings_path: Path,
    fingerprint: str,
    settings: dict[str, Any],
    cancelled: Callable[[], bool],
    terminate_after_s: float,
    on_event: Callable[[StageEvent], None] | None,
    fingerprint_parts: dict[str, Any] | None = None,
) -> RunResult:
    project = Project.load(project_path)
    initial_project = project_path.read_bytes()
    private_project = snapshot.parent / "input-project.json"
    private_project.write_bytes(initial_project)
    output_dir = snapshot.parent / "output"
    output_dir.mkdir()
    result_project = snapshot.parent / "result-project.json"
    command = python_command(
        "studio.stages.worker",
        [
            stage_id,
            str(private_project),
            str(snapshot),
            "--output-dir",
            str(output_dir),
            "--result-project",
            str(result_project),
        ],
    )
    compute_cfg = settings.get("compute") if isinstance(settings, dict) else None
    gpu_spec = (
        str(compute_cfg.get("gpu", "auto")).strip()
        if isinstance(compute_cfg, dict)
        else "auto"
    )
    stage_env = gpu_device_env(device_spec=gpu_spec)
    models_override = (
        str(compute_cfg.get("models_dir", "")).strip()
        if isinstance(compute_cfg, dict)
        else ""
    )
    if models_override:
        stage_env["BSTUDIO_WHISPER_DIR"] = str(Path(models_override).expanduser())
    logging.getLogger(__name__).info("Starting stage %s (project=%s)", stage_id, project.source_dir)
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=stage_env,
        start_new_session=os.name != "nt",
        preexec_fn=child_death_and_nice_preexec(),
    )
    if os.name == "nt":
        from studio.core.budget import current_budget

        attach_windows_memory_limit(process, current_budget().memory_max_mb)
    messages: Queue[str | None] = Queue()
    diagnostics: list[str] = []

    def read_stdout() -> None:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                messages.put(line)
        finally:
            messages.put(None)

    def read_stderr() -> None:
        stream = process.stderr
        assert stream is not None
        for chunk in iter(lambda: stream.read(8192), ""):
            diagnostics.append(chunk)
            # Keep a bounded diagnostic tail even for noisy native libraries.
            if len(diagnostics) > 32:
                del diagnostics[0]

    readers = [threading.Thread(target=read_stdout), threading.Thread(target=read_stderr)]
    for reader in readers:
        reader.start()
    events: list[StageEvent] = []
    try:
        while True:
            if cancelled():
                raise StageProcessError(f"stage {stage_id} was cancelled")
            try:
                line = messages.get(timeout=0.1)
            except Empty:
                continue
            if line is None:
                break
            if not line.strip():
                continue
            event = _parse_event(line, stage_id, events)
            events.append(event)
            if on_event is not None:
                on_event(event)
        while process.poll() is None:
            if cancelled():
                raise StageProcessError(f"stage {stage_id} was cancelled")
            try:
                process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                continue
        readers[1].join()
        if process.returncode != 0:
            diag = "".join(diagnostics).strip()
            logging.getLogger(__name__).error(
                "Stage %s failed with exit code %s: %s", stage_id, process.returncode, diag
            )
            raise StageProcessError(
                f"stage {stage_id} exited {process.returncode}: {diag}"
            )
        _parse_events("\n".join(event.to_json() for event in events), stage_id)
    except BaseException:
        _stop_process_tree(process, terminate_after_s)
        raise
    finally:
        if process.poll() is None:
            _stop_process_tree(process, terminate_after_s)
        for reader in readers:
            reader.join()
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
    artifact_paths = [
        Path(event.payload["path"]) for event in events if event.type is EventType.ARTIFACT
    ]
    path_mapping: dict[str, str] = {}
    output_root = output_dir.resolve()
    for path in artifact_paths:
        try:
            relative = path.resolve().relative_to(output_root)
        except ValueError as exc:
            raise StageProcessError(f"artifact outside worker output directory: {path}") from exc
        if not relative.parts or relative.parts[0] not in {"stages", "export", "program", "reels"}:
            raise StageProcessError(f"invalid artifact target: {relative}")
        destination = project.work_dir / relative
        path_mapping[str(path)] = str(destination)
        path_mapping[str(path.resolve())] = str(destination)
    _rewrite_json_staging_paths(artifact_paths, output_dir, project.work_dir)
    artifacts: list[Artifact] = []
    replacements: list[tuple[Path, Path]] = []
    for path in artifact_paths:
        relative = path.resolve().relative_to(output_root)
        destination = project.work_dir / relative
        artifact = describe_artifact(output_dir, output_dir / relative)
        artifacts.append(Artifact(str(relative), artifact.sha256, artifact.size))
        replacements.append((path, destination))
    if not result_project.is_file():
        raise StageProcessError("worker did not return a project result")
    candidate = Project.load(result_project)
    if candidate.source_dir != project.source_dir or candidate.work_dir != project.work_dir:
        raise StageProcessError("worker changed project root directories")
    candidate.transcripts = {
        key: Path(path_mapping.get(str(value), str(value)))
        for key, value in candidate.transcripts.items()
    }
    candidate.outputs = {
        key: [Path(path_mapping.get(str(value), str(value))) for value in values]
        for key, values in candidate.outputs.items()
    }
    candidate.save(result_project)
    manifest = StageManifest(
        stage=stage_id,
        fingerprint=fingerprint,
        inputs={
            "project": str(project_path),
            "settings": str(settings_path),
            "effective_settings": settings,
            **({"fingerprint_parts": fingerprint_parts} if fingerprint_parts else {}),
        },
        artifacts=artifacts,
        status=ArtifactStatus.OK,
        producer_version=project.producer_version,
    )
    private_manifest = snapshot.parent / "manifest.json"
    manifest.save(private_manifest)
    replacements.extend(
        [
            (result_project, project_path),
            (private_manifest, project.work_dir / "manifests" / f"{stage_id}.json"),
        ]
    )
    if cancelled():
        raise StageProcessError(f"stage {stage_id} was cancelled")
    if project_path.read_bytes() != initial_project:
        raise StageProcessError("project changed while the worker was running")
    try:
        publish_files(project.work_dir, replacements, cancelled=cancelled)
    except InterruptedError as exc:
        raise StageProcessError(f"stage {stage_id} was cancelled") from exc
    # The digests were just computed from the published bytes: record them so
    # the next manifest check of these artifacts is a stat call.
    for artifact in artifacts:
        with contextlib.suppress(OSError):
            remember_digest(project.work_dir / artifact.path, artifact.sha256, project.work_dir)
    logging.getLogger(__name__).info(
        "Completed stage %s (%d artifacts)", stage_id, len(artifacts)
    )
    return RunResult(tuple(events), manifest)


def _parse_events(stdout: str, stage_id: str) -> list[StageEvent]:
    events: list[StageEvent] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        event = _parse_event(line, stage_id, events)
        events.append(event)
    if not events or events[0].type is not EventType.START:
        raise StageProcessError(f"stage {stage_id} exited without a start event")
    if events[-1].type is not EventType.DONE or events[-1].payload.get("status") != "ok":
        raise StageProcessError(f"stage {stage_id} exited without a successful done event")
    return events


def _parse_event(line: str, stage_id: str, events: list[StageEvent]) -> StageEvent:
    try:
        event = StageEvent.from_json(line)
    except (ValueError, TypeError) as exc:
        raise StageProcessError(f"stage {stage_id}: {exc}") from exc
    if event.stage != stage_id:
        raise StageProcessError(f"worker emitted event for unexpected stage {event.stage}")
    if events and events[-1].type is EventType.DONE:
        raise StageProcessError(f"stage {stage_id} emitted an event after done")
    return event


def _rewrite_json_staging_paths(
    artifact_paths: list[Path],
    output_dir: Path,
    work_dir: Path,
) -> None:
    """Replace temporary staging prefixes inside published JSON reports."""
    prefixes = sorted(
        {str(output_dir.resolve()), str(output_dir)},
        key=len,
        reverse=True,
    )
    target_root = str(work_dir.resolve())

    def _rewrite(value: Any) -> tuple[Any, bool]:
        if isinstance(value, str):
            for prefix in prefixes:
                if value == prefix:
                    return target_root, True
                if value.startswith(prefix + os.sep) or value.startswith(prefix + "/"):
                    return target_root + value[len(prefix):], True
            return value, False
        if isinstance(value, list):
            changed = False
            new_list = []
            for item in value:
                new_item, item_changed = _rewrite(item)
                new_list.append(new_item)
                changed = changed or item_changed
            return new_list, changed
        if isinstance(value, dict):
            changed = False
            new_dict = {}
            for key, item in value.items():
                new_key, key_changed = _rewrite(key) if isinstance(key, str) else (key, False)
                new_item, item_changed = _rewrite(item)
                new_dict[new_key] = new_item
                changed = changed or key_changed or item_changed
            return new_dict, changed
        return value, False

    for path in artifact_paths:
        if path.suffix.lower() != ".json" or not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        updated, changed = _rewrite(data)
        if changed:
            path.write_text(
                json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )


def _stop_process_tree(process: subprocess.Popen[str], grace_s: float) -> None:
    terminate_process_tree(process, grace_s)
