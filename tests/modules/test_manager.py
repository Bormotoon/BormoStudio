import json
from pathlib import Path

import pytest

from studio.modules.manager import RECIPES, ModuleManager, module_names


def test_module_status_requires_interpreter_and_marker(tmp_path: Path) -> None:
    manager = ModuleManager(tmp_path)
    assert "vision" in module_names()
    assert not manager.installed("vision")
    interpreter = manager.interpreter("vision")
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    assert not manager.installed("vision")
    marker = tmp_path / "vision" / "module.json"
    marker.write_text(json.dumps({"requirements": list(RECIPES["vision"].requirements)}),
                      encoding="utf-8")
    assert manager.installed("vision")


def test_module_built_from_an_older_recipe_is_installed_again(tmp_path: Path) -> None:
    manager = ModuleManager(tmp_path)
    interpreter = manager.interpreter("diarization")
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    marker = tmp_path / "diarization" / "module.json"
    for stale in ("{}", "not json", json.dumps({"requirements": ["pyannote.audio>=3.1,<4"]})):
        marker.write_text(stale, encoding="utf-8")
        assert not manager.installed("diarization")


def test_unknown_module_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown"):
        ModuleManager(tmp_path).install("missing")


def test_separator_module_recipe_and_packages(tmp_path: Path) -> None:
    from studio.stages import sync_separation

    assert "separator" in module_names()
    cpu_pkgs = sync_separation.build_sep_install_packages(include_resemble=False, cuda=False)
    assert f"audio-separator=={sync_separation.AUDIO_SEPARATOR_PIN}" in cpu_pkgs
    assert "resemble-enhance" not in cpu_pkgs

    gpu_pkgs = sync_separation.build_sep_install_packages(include_resemble=True, cuda=True)
    assert f"audio-separator[gpu]=={sync_separation.AUDIO_SEPARATOR_PIN}" in gpu_pkgs
    assert "resemble-enhance" in gpu_pkgs

    manager = ModuleManager(tmp_path)
    interp = manager.interpreter("separator")
    interp.parent.mkdir(parents=True)
    interp.write_text("", encoding="utf-8")
    (tmp_path / "separator" / "module.json").write_text(
        json.dumps({"requirements": gpu_pkgs}),
        encoding="utf-8",
    )
    assert manager.installed("separator")


def test_sep_venv_candidates_include_unified_and_legacy(tmp_path: Path) -> None:
    from platformdirs import user_data_dir

    from studio.core.names import APP
    from studio.stages.sync_separation import sep_venv_candidates

    candidates = sep_venv_candidates(tmp_path)
    assert Path(user_data_dir(APP)) / "venvs" / "sep" in candidates
    assert Path(user_data_dir("studio")) / ".sep-venv" in candidates
    # Unified canonical directory comes before legacy fallback.
    idx_new = candidates.index(Path(user_data_dir(APP)) / "venvs" / "sep")
    idx_old = candidates.index(Path(user_data_dir("studio")) / ".sep-venv")
    assert idx_new < idx_old


def test_resolve_sep_python_rejects_python_313(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from studio.stages import sync_separation

    monkeypatch.setattr(sync_separation, "_python_version_tuple", lambda _exe: (3, 13))
    monkeypatch.setattr(sync_separation.shutil, "which", lambda _name: None)
    monkeypatch.delenv("BSTUDIO_SEP_PYTHON", raising=False)
    monkeypatch.delenv("UVF_SEP_PYTHON", raising=False)
    monkeypatch.setattr(sys, "version_info", (3, 13, 0, "final", 0))
    with pytest.raises(RuntimeError, match="3.10–3.12"):
        sync_separation.resolve_sep_python()


def test_module_manager_separator_path_first_for_separation_and_enhance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from studio.stages import sync_enhance, sync_separation

    monkeypatch.delenv("BSTUDIO_SEP_VENV", raising=False)
    monkeypatch.delenv("UVF_SEP_VENV", raising=False)
    mgr = ModuleManager(tmp_path / "modules")
    interp = mgr.interpreter("separator")
    interp.parent.mkdir(parents=True, exist_ok=True)
    interp.write_text("#!/bin/sh\n", encoding="utf-8")
    interp.chmod(0o755)
    sep_cli = interp.parent / "audio-separator"
    sep_cli.write_text("#!/bin/sh\n", encoding="utf-8")
    sep_cli.chmod(0o755)

    class _FakeMM:
        def __init__(self, root: Path | None = None) -> None:
            self.root = mgr.root

    monkeypatch.setattr("studio.modules.manager.ModuleManager", _FakeMM)
    candidates = sync_separation.sep_venv_candidates(tmp_path / "repo")
    assert candidates[0] == mgr.root / "separator"
    assert sync_separation.is_available(tmp_path / "repo") is True
    assert sync_enhance.is_available("denoise", tmp_path / "repo") is True
