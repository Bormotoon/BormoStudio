"""Tests for process helpers and systemd resource guards."""

from __future__ import annotations

import sys

import pytest

from studio.core import proc


def test_cpu_quota_command_includes_hard_memory_limits_and_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(proc, "_systemd_user_scope_available", lambda: True)
    monkeypatch.setattr(proc.shutil, "which", lambda name: f"/usr/bin/{name}")

    cmd = proc.cpu_quota_command(
        ["python", "-m", "studio.cli.main"],
        fraction=0.5,
        memory_high="6G",
        memory_max="8G",
        memory_swap_max="0",
        unit_name="bormostudio-test.scope",
    )

    assert cmd[:4] == ["/usr/bin/systemd-run", "--user", "--scope", "--quiet"]
    assert "--unit=bormostudio-test.scope" in cmd
    assert "MemoryHigh=6G" in cmd
    assert "MemoryMax=8G" in cmd
    assert "MemorySwapMax=0" in cmd
    assert cmd[-3:] == ["python", "-m", "studio.cli.main"]


def test_stop_systemd_scope_invokes_systemctl(monkeypatch: pytest.MonkeyPatch) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-only systemd user scope test")

    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(list(cmd))

    monkeypatch.setattr(proc.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(proc.subprocess, "run", fake_run)

    proc.stop_systemd_scope(None)
    assert seen == []

    proc.stop_systemd_scope("bormostudio-test.scope")
    assert seen == [["/usr/bin/systemctl", "--user", "stop", "bormostudio-test.scope"]]
