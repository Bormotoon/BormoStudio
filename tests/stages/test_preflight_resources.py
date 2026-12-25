"""Tests for Preflight v2 resource checks, fallbacks, and ArbiterBlockedError."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from studio.core.arbiter import ArbiterBlockedError
from studio.core.budget import compute_budget
from studio.core.hardware import GpuDevice, GpuProcess, MachineProfile
from studio.core.project import Project
from studio.stages import runner
from studio.stages.planner import apply_resource_fallbacks, preflight_resources
from studio.stages.worker import stage_registry


def test_preflight_resources_reports_busy_gpu_process_and_applies_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "0")
    gpu = GpuDevice(
        index=0,
        name="NVIDIA GeForce RTX 5060 Ti",
        vendor="nvidia",
        total_vram_mb=16311,
        free_vram_mb=1600,
        compute_cap="12.0",
        processes=(GpuProcess(pid=44625, name="llama-server", used_vram_mb=14682),),
    )
    profile = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=16,
        total_ram_mb=32768,
        available_ram_mb=18000,
        swap_total_mb=0,
        gpus=(gpu,),
        disk_free_mb=50000,
        disk_path=str(tmp_path),
    )
    budget = compute_budget(profile, env={})
    project = Project(tmp_path, tmp_path / "_studio")
    settings = {
        "transcribe": {"device": "auto", "model": "large-v3"},
        "sync": {"voice_enhance": "resemble"},
    }

    issues = preflight_resources(
        stage_registry().values(),
        project,
        settings,
        budget=budget,
        only={"transcribe", "sync"},
    )
    errors = [i for i in issues if i.severity == "error"]
    assert len(errors) == 2
    assert all(i.code == "vram_busy" for i in errors)
    assert all("llama-server (14682 MiB)" in i.message for i in errors)

    updated, notes = apply_resource_fallbacks(settings, issues)
    assert updated["transcribe"]["device"] == "cpu"
    assert updated["sync"]["voice_enhance"] == "denoise_dereverb"
    assert len(notes) == 2


def test_preflight_resources_detects_blocked_arbiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock = tmp_path / "arbiter.sock"
    sock.write_text("", encoding="utf-8")
    (tmp_path / "status.json").write_text(
        json.dumps(
            {
                "phase": "ECO_BLOCKED",
                "blocked_reason": "rtx3070_model_not_loaded: gemma4-e4b-mtp=unloaded",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "1")
    monkeypatch.setenv("BORMOFACTORY_SOCKET_PATH", str(sock))

    profile = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=16,
        total_ram_mb=32768,
        available_ram_mb=18000,
        swap_total_mb=0,
        gpus=(GpuDevice(0, "RTX 5060 Ti", "nvidia", 16311, 1600),),
        disk_free_mb=50000,
    )
    project = Project(tmp_path, tmp_path / "_studio")
    issues = preflight_resources(
        stage_registry().values(),
        project,
        {"sync": {"voice_enhance": "resemble"}},
        budget=compute_budget(profile, env={}),
        only={"sync"},
    )
    assert any(
        i.code == "arbiter_blocked" and "rtx3070_model_not_loaded" in i.message
        for i in issues
    )


def test_preflight_resources_flags_critical_ram_and_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BORMOFACTORY_ARBITER_ENABLED", "0")
    profile = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=4,
        total_ram_mb=8192,
        available_ram_mb=1024,
        swap_total_mb=0,
        gpus=(),
        disk_free_mb=500,
        disk_path=str(tmp_path),
    )
    project = Project(tmp_path, tmp_path / "_studio")
    issues = preflight_resources(
        stage_registry().values(),
        project,
        {},
        budget=compute_budget(profile, env={}),
        only={"scan"},
    )
    codes = {i.code for i in issues if i.severity == "error"}
    assert {"ram_critical", "disk_low"} <= codes


def test_stage_lease_context_wraps_arbiter_refusal_in_arbiter_blocked_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    class _FakeLease:
        def __enter__(self):
            raise RuntimeError("rtx3070_model_not_loaded: gemma4-e4b-mtp=unloaded")

        def __exit__(self, *args):
            return False

    fake_lease_mod = types.ModuleType("bormofactory.resources.lease")
    fake_lease_mod.gpu5060_lease = lambda **kw: _FakeLease()  # type: ignore[attr-defined]
    fake_res = types.ModuleType("bormofactory.resources")
    fake_root = types.ModuleType("bormofactory")
    monkeypatch.setitem(sys.modules, "bormofactory", fake_root)
    monkeypatch.setitem(sys.modules, "bormofactory.resources", fake_res)
    monkeypatch.setitem(sys.modules, "bormofactory.resources.lease", fake_lease_mod)
    monkeypatch.setattr(runner, "arbiter_active", lambda: True)
    monkeypatch.delenv("BORMOFACTORY_LEASE_ID", raising=False)

    with pytest.raises(ArbiterBlockedError, match="rtx3070_model_not_loaded"):
        with runner._stage_lease_context("sync", {"sync": {"voice_enhance": "resemble"}}):
            pass


def test_disk_preflight_scales_with_project_media_duration(tmp_path: Path) -> None:
    from studio.core.project import Asset, AssetKind, AssetRole

    # 3 hours of media -> ~7560 MiB estimated need.
    long_asset = Asset(
        "rec1", Path("rec.wav"), AssetKind.AUDIO, AssetRole.RECORDER,
        manual={"media_info": {"duration_s": 10800.0}},
    )
    project = Project(tmp_path, tmp_path / "_studio", assets=[long_asset])
    profile = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=8,
        total_ram_mb=32768,
        available_ram_mb=16384,
        swap_total_mb=0,
        gpus=(),
        disk_free_mb=4096,
        disk_path=str(tmp_path),
    )
    budget = compute_budget(profile, env={})
    issues = preflight_resources([], project, {}, budget=budget)
    disk_issues = [i for i in issues if i.code == "disk_low"]
    assert disk_issues and disk_issues[0].severity == "error"
    assert "estimated need" in disk_issues[0].message
