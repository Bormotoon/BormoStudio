"""Tests for BormoFactory GPU Arbiter integration in stage runner and autotune."""

from __future__ import annotations

import contextlib
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from studio.core import autotune
from studio.core.project import Project
from studio.stages import runner


class _FakeLease:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self._events = events

    def __enter__(self) -> _FakeLease:
        self._events.append(("enter", None))
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._events.append(("exit", exc_type))
        return False


def _install_fake_arbiter(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []

    def gpu5060_lease(*, project: str, profile: str, mode: str) -> _FakeLease:
        events.append(("acquire", (project, profile, mode)))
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


def _clear_arbiter_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    missing_sock = tmp_path / "no-arbiter.sock"
    monkeypatch.delenv("BORMOFACTORY_ARBITER_ENABLED", raising=False)
    monkeypatch.delenv("BORMOFACTORY_LEASE_ID", raising=False)
    monkeypatch.setenv("BORMOFACTORY_SOCKET_PATH", str(missing_sock))
    return missing_sock


@pytest.mark.parametrize(
    ("stage_id", "expected_profile"),
    [
        ("transcribe", "whisper-large-v3"),
        ("diarize", "forge-diarize"),
        ("cut", "studio-render"),
        ("render", "studio-render"),
    ],
)
def test_gpu_stage_acquires_lease_and_disables_managed_llm_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage_id: str,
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
    ) -> str:
        captured["snapshot"] = yaml.safe_load(snapshot.read_text(encoding="utf-8"))
        captured["settings"] = settings
        captured["events_inside"] = list(events)
        return "ok"

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    result = runner.run_stage_process(
        stage_id,
        project_path,
        settings_path,
        "fp",
        effective_settings={"llm": {"managed": True, "port": 11440}},
    )
    assert result == "ok"  # type: ignore[comparison-overlap]
    assert captured["settings"]["llm"]["managed"] is False
    assert captured["settings"]["llm"]["port"] == 11440
    assert captured["snapshot"]["llm"]["managed"] is False
    assert captured["events_inside"] == [
        ("acquire", ("bormostudio", expected_profile, "exclusive")),
        ("enter", None),
    ]
    assert events[-1] == ("exit", None)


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
    ) -> str:
        captured["managed"] = settings["llm"]["managed"]
        return "ok"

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
    ) -> str:
        captured["managed"] = settings["llm"]["managed"]
        return "ok"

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
    ) -> str:
        captured["managed"] = settings["llm"]["managed"]
        return "ok"

    monkeypatch.setattr(runner, "_run_stage_process", fake_run)
    runner.run_stage_process(
        "render",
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

    def boom(*args: Any, **kwargs: Any) -> Any:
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
    ) -> str:
        captured["managed"] = settings["llm"]["managed"]
        return "ok"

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
    monkeypatch.setattr(runner, "_run_stage_process", lambda *args, **kwargs: "ok")
    runner.run_stage_process("scan", project_path, settings_path, "fp", effective_settings=original)
    assert original["llm"]["managed"] is True
    assert isinstance(runner._stage_lease_context("scan", original), contextlib.nullcontext)
