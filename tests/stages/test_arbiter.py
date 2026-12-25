"""Tests for BormoFactory GPU Arbiter integration in stage runner and autotune."""

from __future__ import annotations

import contextlib
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from studio.core import arbiter, autotune
from studio.core.project import ArtifactStatus, Project, StageManifest
from studio.stages import runner
from studio.stages.worker import stage_registry


class _FakeLease:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self._events = events

    def __enter__(self) -> _FakeLease:
        self._events.append(("enter", None))
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._events.append(("exit", exc_type))
        return False


def _install_fake_arbiter(
    monkeypatch: pytest.MonkeyPatch,
    *,
    raise_on_acquire: Exception | None = None,
) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []

    def gpu5060_lease(*, project: str, profile: str, mode: str) -> _FakeLease:
        events.append(("acquire", (project, profile, mode)))
        if raise_on_acquire is not None:
            raise raise_on_acquire
        return _FakeLease(events)

    pkg = types.ModuleType("bormofactory")
    resources = types.ModuleType("bormofactory.resources")
    lease = types.ModuleType("bormofactory.resources.lease")
    lease.gpu5060_lease = gpu5060_lease  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bormofactory", pkg)
    monkeypatch.setitem(sys.modules, "bormofactory.resources", resources)
    monkeypatch.setitem(sys.modules, "bormofactory.resources.lease", lease)
    return events


def _make_project(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "src"
    source.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    project_path = work / "project.json"
    Project(source_dir=source, work_dir=work).save(project_path)
    settings_path = work / "settings.yaml"
    settings_path.write_text("llm:\n  managed: true\n", encoding="utf-8")
    return project_path, settings_path


def _fake_result(stage_id: str) -> runner.RunResult:
    manifest = StageManifest(
        stage=stage_id,
        fingerprint="fp",
        inputs={},
        artifacts=[],
        status=ArtifactStatus.OK,
        producer_version="test",
    )
    return runner.RunResult((), manifest)


def _clear_arbiter_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    missing_sock = tmp_path / "no-arbiter.sock"
    monkeypatch.delenv("BORMOFACTORY_ARBITER_ENABLED", raising=False)
    monkeypatch.delenv("BORMOFACTORY_LEASE_ID", raising=False)
    monkeypatch.setenv("BORMOFACTORY_SOCKET_PATH", str(missing_sock))
    return missing_sock


def test_stage_arbiter_profiles_match_real_stage_registry() -> None:
    registered = set(stage_registry().keys())
    unknown = set(runner._STAGE_ARBITER_PROFILES) - registered
    assert unknown == set(), f"unknown stage IDs in _STAGE_ARBITER_PROFILES: {unknown}"


def test_stage_gpu_and_runner_arbiter_profile() -> None:
    from studio.stages.base import GpuUse, stage_gpu

    stages = stage_registry()
    assert stage_gpu(stages["sync"], {"sync": {"voice_enhance": "off", "self_check": "off"}}) is (
        GpuUse.NONE
    )
    assert stage_gpu(stages["sync"], {"sync": {"voice_enhance": "denoise"}}) is GpuUse.TORCH
    assert (
        stage_gpu(stages["speakers"], {"speakers": {"method": "cascade", "device": "cpu",
                                                    "cascade_vision": False, "cascade_llm": False}})
        is GpuUse.NONE
    )
    assert (
        stage_gpu(stages["speakers"], {"speakers": {"method": "cascade", "device": "cpu",
                                                    "cascade_vision": True}})
        is GpuUse.TORCH
    )
    assert (
        stage_gpu(stages["reel_render"], {"reels": {"encoder": "cpu", "tracking": False}})
        is GpuUse.NONE
    )
    assert (
        stage_gpu(stages["reel_render"], {"reels": {"encoder": "nvenc"}}) is GpuUse.NVENC
    )
    assert stage_gpu(stages["roughcut"], {"roughcut": {"llm": False}}) is GpuUse.NONE
    assert stage_gpu(stages["roughcut"], {"roughcut": {"llm": True}}) is GpuUse.LLM
    assert (
        stage_gpu(stages["program_subtitles"], {"program": {"burn_subtitles": True,
                                                            "encoder": "nvenc"}})
        is GpuUse.NVENC
    )
    assert (
        runner._stage_arbiter_profile(
            "reel_render", {"reels": {"encoder": "cpu", "tracking": False}}
        )
        is None
    )
    assert (
        runner._stage_arbiter_profile("reel_render", {"reels": {"encoder": "nvenc"}})
        == "studio-render"
    )


@pytest.mark.parametrize(
    ("stage_id", "stage_settings", "expected_profile"),
    [
        ("transcribe", {"transcribe": {"device": "cuda"}}, "whisper-large-v3"),
        ("sync", {"sync": {"self_check": "warn"}, "transcribe": {"device": "cuda"}},
         "whisper-large-v3"),
        ("sync", {"sync": {"voice_enhance": "denoise"}}, "whisper-large-v3"),
        ("speakers", {"speakers": {"method": "pyannote", "device": "cuda"}}, "forge-diarize"),
        ("speakers", {"speakers": {"method": "cascade", "device": "cpu", "cascade_vision": True}},
         "forge-diarize"),
        ("program", {"program": {"encoder": "auto"}}, "studio-render"),
        ("reel_render", {"reels": {"encoder": "nvenc"}}, "studio-render"),
        ("reel_render", {"reels": {"encoder": "cpu", "tracking": True, "tracking_device": "cuda"}},
         "studio-render"),
    ],
)
def test_gpu_stage_acquires_lease_and_disables_managed_llm_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage_id: str,
    stage_settings: dict[str, Any],
    expected_profile: str,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run(
        sid: str,
        pp: Path,
        snapshot: Path,
        sp: Path,
        fp: str,
        settings: dict[str, Any],
        *args: Any,
    ) -> runner.RunResult:
        captured["snapshot"] = yaml.safe_load(snapshot.read_text(encoding="utf-8"))
        captured["settings"] = settings
        captured["events_inside"] = list(events)
        return _fake_result(sid)

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    result = runner.run_stage_process(
        stage_id,
        project_path,
        settings_path,
        "fp",
        effective_settings={**stage_settings, "llm": {"managed": True, "port": 11440}},
    )
    assert result.manifest.stage == stage_id
    assert result.manifest.status is ArtifactStatus.OK
    assert captured["settings"]["llm"]["managed"] is False
    assert captured["settings"]["llm"]["port"] == 11440
    assert captured["snapshot"]["llm"]["managed"] is False
    assert captured["events_inside"] == [
        ("acquire", ("bormostudio", expected_profile, "exclusive")),
        ("enter", None),
    ]
    assert events[-1] == ("exit", None)


@pytest.mark.parametrize(
    ("stage_id", "stage_settings"),
    [
        ("transcribe", {"transcribe": {"device": "cpu"}}),
        ("transcribe", {"transcribe": {"device": "mlx"}}),
        ("sync", {"sync": {"self_check": "off", "voice_enhance": "off", "camera_ambience": False}}),
        ("speakers", {"speakers": {"method": "mics"}}),
        ("speakers", {"speakers": {"method": "pyannote", "device": "cpu"}}),
        ("speakers", {"speakers": {"method": "cascade", "device": "cpu", "cascade_vision": False}}),
        ("roughcut", {"roughcut": {"llm": True}}),
        ("program", {"program": {"encoder": "libx264"}}),
        ("reel_render", {"reels": {"encoder": "cpu", "tracking": False}}),
    ],
)
def test_cpu_only_stage_configurations_skip_gpu_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage_id: str,
    stage_settings: dict[str, Any],
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    monkeypatch.setattr(
        runner, "_run_stage_process", lambda sid, *args, **kwargs: _fake_result(sid),
    )
    runner.run_stage_process(
        stage_id,
        project_path,
        settings_path,
        "fp",
        effective_settings={**stage_settings, "llm": {"managed": True}},
    )
    assert events == []


def test_socket_existence_activates_arbiter(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sock = _clear_arbiter_env(monkeypatch, tmp_path)
    sock.touch()
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run(
        sid: str,
        pp: Path,
        snapshot: Path,
        sp: Path,
        fp: str,
        settings: dict[str, Any],
        *args: Any,
    ) -> runner.RunResult:
        captured["managed"] = settings["llm"]["managed"]
        return _fake_result(sid)

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    runner.run_stage_process(
        "transcribe",
        project_path,
        settings_path,
        "fp",
        effective_settings={"llm": {"managed": True}},
    )
    assert captured["managed"] is False
    assert [e[0] for e in events] == ["acquire", "enter", "exit"]


def test_enabled_zero_overrides_socket_presence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sock = _clear_arbiter_env(monkeypatch, tmp_path)
    sock.touch()
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "0")
    assert arbiter.arbiter_active() is False


def test_empty_socket_path_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    default_sock = tmp_path / "default-arbiter.sock"
    default_sock.touch()
    monkeypatch.delenv("BORMOFACTORY_ARBITER_ENABLED", raising=False)
    monkeypatch.setenv("BORMOFACTORY_SOCKET_PATH", "")
    monkeypatch.setattr(arbiter, "DEFAULT_SOCKET_PATH", str(default_sock))
    assert arbiter.arbiter_active() is True


def test_acquire_failure_prevents_worker_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    events = _install_fake_arbiter(
        monkeypatch, raise_on_acquire=RuntimeError("arbiter busy")
    )
    project_path, settings_path = _make_project(tmp_path)
    called = False

    def fake_run(*args: Any, **kwargs: Any) -> runner.RunResult:
        nonlocal called
        called = True
        return _fake_result("transcribe")

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    with pytest.raises(RuntimeError, match="arbiter busy"):
        runner.run_stage_process(
            "transcribe",
            project_path,
            settings_path,
            "fp",
            effective_settings={"llm": {"managed": True}},
        )
    assert called is False
    assert [e[0] for e in events] == ["acquire"]


def test_non_gpu_stage_skips_lease_but_disables_managed_llm(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run(
        sid: str,
        pp: Path,
        snapshot: Path,
        sp: Path,
        fp: str,
        settings: dict[str, Any],
        *args: Any,
    ) -> runner.RunResult:
        captured["managed"] = settings["llm"]["managed"]
        return _fake_result(sid)

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    runner.run_stage_process(
        "scan",
        project_path,
        settings_path,
        "fp",
        effective_settings={"llm": {"managed": True}},
    )
    assert captured["managed"] is False
    assert events == []


def test_existing_lease_id_skips_nested_lease_acquisition(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    monkeypatch.setenv("BORMOFACTORY_LEASE_ID", "lease-12345")
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run(
        sid: str,
        pp: Path,
        snapshot: Path,
        sp: Path,
        fp: str,
        settings: dict[str, Any],
        *args: Any,
    ) -> runner.RunResult:
        captured["managed"] = settings["llm"]["managed"]
        return _fake_result(sid)

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    runner.run_stage_process(
        "program",
        project_path,
        settings_path,
        "fp",
        effective_settings={"llm": {"managed": True}},
    )
    assert captured["managed"] is False
    assert events == []


def test_lease_released_when_worker_raises_or_cancels(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)

    def boom(*args: Any, **kwargs: Any) -> runner.RunResult:
        raise runner.StageProcessError("stage transcribe was cancelled")

    monkeypatch.setattr(runner, "_run_stage_process", boom)
    with pytest.raises(runner.StageProcessError, match="cancelled"):
        runner.run_stage_process(
            "transcribe",
            project_path,
            settings_path,
            "fp",
            effective_settings={"llm": {"managed": True}},
        )
    assert [e[0] for e in events] == ["acquire", "enter", "exit"]
    assert events[-1][1] is runner.StageProcessError


def test_arbiter_inactive_keeps_managed_llm_and_skips_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    events = _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run(
        sid: str,
        pp: Path,
        snapshot: Path,
        sp: Path,
        fp: str,
        settings: dict[str, Any],
        *args: Any,
    ) -> runner.RunResult:
        captured["managed"] = settings["llm"]["managed"]
        return _fake_result(sid)

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    runner.run_stage_process(
        "transcribe",
        project_path,
        settings_path,
        "fp",
        effective_settings={"llm": {"managed": True}},
    )
    assert captured["managed"] is True
    assert events == []


def test_llama_trial_raises_under_arbiter_without_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    with pytest.raises(RuntimeError, match="exclusive GPU lease"):
        autotune.llama_trial(
            {},
            "llama-server",
            tmp_path / "model.gguf",
            {},
            tmp_path,
            prompt="hello",
            timeout_s=5.0,
        )


def test_llama_trial_raises_when_socket_exists_without_lease(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sock = _clear_arbiter_env(monkeypatch, tmp_path)
    sock.touch()
    with pytest.raises(RuntimeError, match="exclusive GPU lease"):
        autotune.llama_trial(
            {},
            "llama-server",
            tmp_path / "model.gguf",
            {},
            tmp_path,
            prompt="hello",
            timeout_s=5.0,
        )


def test_llama_trial_allowed_under_arbiter_with_lease_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    monkeypatch.setenv("BORMOFACTORY_LEASE_ID", "lease-xyz")

    class _FakeServer:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.process: Any = None

        def start(self) -> None:
            raise OSError("expected test stop after arbiter check")

        def stop(self) -> None:
            pass

    monkeypatch.setattr("studio.llm.server.LlamaServer", _FakeServer)
    monkeypatch.setattr("studio.llm.server.server_arguments", lambda s, e: [])
    with pytest.raises(OSError, match="expected test stop after arbiter check"):
        autotune.llama_trial(
            {},
            "llama-server",
            tmp_path / "model.gguf",
            {},
            tmp_path,
            prompt="hello",
            timeout_s=5.0,
        )


def test_stage_lease_context_does_not_mutate_caller_settings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _clear_arbiter_env(monkeypatch, tmp_path)
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    _install_fake_arbiter(monkeypatch)
    project_path, settings_path = _make_project(tmp_path)
    original_llm = {"managed": True}
    original = {"llm": original_llm}
    monkeypatch.setattr(runner, "_run_stage_process", lambda *args, **kwargs: _fake_result("scan"))
    runner.run_stage_process("scan", project_path, settings_path, "fp", effective_settings=original)
    assert original["llm"]["managed"] is True
    assert isinstance(runner._stage_lease_context("scan"), contextlib.nullcontext)


def test_custom_lease_func_and_missing_bormofactory_degrades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib

    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    monkeypatch.delenv("BORMOFACTORY_LEASE_ID", raising=False)
    monkeypatch.setenv("BORMOFACTORY_LEASE_FUNC", "custom_lease_fn")
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda _name: (_ for _ in ()).throw(ImportError("no bormofactory")),
    )
    ctx = runner._stage_lease_context("transcribe", {"transcribe": {"device": "cuda"}})
    assert isinstance(ctx, contextlib.nullcontext)
