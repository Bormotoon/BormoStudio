"""Tests for process helpers and systemd resource guards."""

from __future__ import annotations

import sys
from pathlib import Path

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


def test_run_logged_streams_stdout_lines_live(tmp_path: Path) -> None:
    lines: list[str] = []
    res = proc.run_logged(
        [sys.executable, "-c", "print('PROGRESS 1/2 1/3 a.wav'); print('OK a.wav')"],
        timeout=10.0,
        log_dir=tmp_path,
        on_stdout_line=lines.append,
    )
    assert res.returncode == 0
    assert lines == ["PROGRESS 1/2 1/3 a.wav", "OK a.wav"]
    assert "OK a.wav" in res.stdout


def test_whisper_model_source_uses_models_dir_and_sep_venv_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from studio.modules.models import whisper_model_source
    from studio.stages.sync_separation import managed_sep_venv_dir, sep_venv_candidates

    model_dir = tmp_path / "fast-ssd" / "large-v3"
    model_dir.mkdir(parents=True)
    (model_dir / "model.bin").write_bytes(b"weights")
    monkeypatch.delenv("BSTUDIO_WHISPER_DIR", raising=False)
    assert whisper_model_source("large-v3", models_dir=tmp_path / "fast-ssd") == str(model_dir)

    candidates = sep_venv_candidates(tmp_path / "BormoStudio")
    managed = managed_sep_venv_dir()
    legacy = tmp_path / "WhisperSync" / ".sep-venv"
    assert managed in candidates
    assert candidates.index(managed) < candidates.index(legacy)
