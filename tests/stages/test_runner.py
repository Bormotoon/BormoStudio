import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from studio.core.project import Project
from studio.stages import runner
from studio.stages.runner import StageProcessError, run_stage_process


def _project(tmp_path: Path) -> tuple[Path, Path]:
    work = tmp_path / "_studio"
    project_path = work / "project.json"
    Project(tmp_path, work).save(project_path)
    settings_path = work / "settings.yaml"
    settings_path.write_text("{}", encoding="utf-8")
    return project_path, settings_path


def _worker_script(
    monkeypatch: pytest.MonkeyPatch, script: str,
) -> list[subprocess.Popen[str]]:
    real_popen = subprocess.Popen
    children: list[subprocess.Popen[str]] = []

    def launch(command: list[str], **kwargs: Any) -> subprocess.Popen[str]:
        setup = "import shutil, sys; shutil.copyfile(sys.argv[1], sys.argv[2]); "
        process = real_popen(
            [sys.executable, "-c", setup + script, command[4], command[-1]], **kwargs
        )
        children.append(process)
        return process

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    return children


def test_cancel_silent_worker_reaps_process_and_preserves_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, settings = _project(tmp_path)
    manifest = project.parent / "manifests" / "scan.json"
    manifest.parent.mkdir()
    manifest.write_bytes(b"previous result")
    children = _worker_script(monkeypatch, "import time; time.sleep(5)")
    start = time.monotonic()
    with pytest.raises(StageProcessError, match="cancelled"):
        run_stage_process(
            "scan", project, settings, "fp",
            cancelled=lambda: time.monotonic() - start > 0.3,
            terminate_after_s=0.2,
        )
    assert time.monotonic() - start < 2
    assert children[0].poll() is not None
    assert manifest.read_bytes() == b"previous result"
    assert not list(project.parent.glob(".settings-*"))


def test_large_stderr_does_not_deadlock_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, settings = _project(tmp_path)
    script = (
        "import sys; "
        "sys.stderr.write('diagnostic' * 200000); sys.stderr.flush(); "
        "print('{\"t\":\"start\",\"stage\":\"scan\"}'); "
        "print('{\"t\":\"done\",\"stage\":\"scan\",\"status\":\"ok\"}')"
    )
    children = _worker_script(monkeypatch, script)
    start = time.monotonic()
    result = run_stage_process(
        "scan", project, settings, "fp",
        cancelled=lambda: time.monotonic() - start > 5,
    )
    assert result.manifest.reusable(project.parent, "fp")
    assert children[0].returncode == 0


def test_events_are_forwarded_before_worker_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, settings = _project(tmp_path)
    children = _worker_script(
        monkeypatch,
        "import time; print('{\"t\":\"start\",\"stage\":\"scan\"}', flush=True); "
        "time.sleep(0.3); print('{\"t\":\"done\",\"stage\":\"scan\",\"status\":\"ok\"}')",
    )
    observed = []

    def receive(event):
        observed.append((event.type.value, children[0].poll()))

    run_stage_process("scan", project, settings, "fp", on_event=receive)
    assert observed[0] == ("start", None)
    assert [event for event, _ in observed] == ["start", "done"]


def test_buffered_events_are_validated_after_worker_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, settings = _project(tmp_path)
    cases = [
        ('{"t":"done","stage":"other","status":"ok"}', "unexpected stage"),
        ('{"t":"unknown","stage":"scan"}', "unknown"),
        ('{"t":"warning","stage":"scan","text":"late"}', "after done"),
    ]
    for last_event, message in cases:
        output = (
            '{"t":"start","stage":"scan"}\n'
            '{"t":"done","stage":"scan","status":"ok"}\n' + last_event
        )
        with monkeypatch.context() as patch:
            children = _worker_script(patch, f"print({output!r})")
            with pytest.raises(StageProcessError, match=message):
                run_stage_process("scan", project, settings, "fp")
            assert children[0].poll() is not None
        assert not (project.parent / "manifests" / "scan.json").exists()


def test_real_worker_failure_has_stderr_diagnostic_and_failed_event(tmp_path: Path) -> None:
    project, settings = _project(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "studio.stages.worker", "unknown", str(project), str(settings),
         "--output-dir", str(tmp_path / "output"),
         "--result-project", str(tmp_path / "result.json")],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 1
    assert "unknown stage" in result.stderr
    assert json.loads(result.stdout) == {"t": "done", "stage": "unknown", "status": "failed"}
    with pytest.raises(StageProcessError, match="unknown stage"):
        run_stage_process("unknown", project, settings, "fp")


def test_worker_partial_output_never_overwrites_published_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, settings = _project(tmp_path)
    original_project = project.read_bytes()
    artifact = project.parent / "stages" / "scan" / "report.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"old report")
    script = (
        "from pathlib import Path; "
        "root = Path(sys.argv[2]).parent / 'output' / 'stages' / 'scan'; "
        "root.mkdir(parents=True); (root / 'report.json').write_bytes(b'partial'); "
        "sys.exit(7)"
    )
    _worker_script(monkeypatch, script)
    with pytest.raises(StageProcessError, match="exited 7"):
        run_stage_process("scan", project, settings, "fp")
    assert artifact.read_bytes() == b"old report"
    assert project.read_bytes() == original_project
    assert not list(project.parent.glob(".settings-*"))


def test_staging_uses_work_dir_and_rewrites_json_staging_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, settings = _project(tmp_path)
    script = (
        "import json; from pathlib import Path; "
        "from studio.core.project import Project; "
        "out = Path(sys.argv[2]).parent / 'output'; "
        "assert '.staging' in str(out); "
        "report = out / 'stages' / 'sync' / 'verify.json'; "
        "report.parent.mkdir(parents=True, exist_ok=True); "
        "audio = out / 'stages' / 'sync' / 'rendered.wav'; "
        "audio.write_bytes(b'wav'); "
        "report.write_text(json.dumps({'source_audio': str(audio)}), encoding='utf-8'); "
        "proj = Project.load(Path(sys.argv[1])); "
        "proj.save(Path(sys.argv[2])); "
        "print(json.dumps({'t': 'start', 'stage': 'sync'})); "
        "print(json.dumps({'t': 'artifact', 'stage': 'sync', 'path': str(audio)})); "
        "print(json.dumps({'t': 'artifact', 'stage': 'sync', 'path': str(report)})); "
        "print(json.dumps({'t': 'done', 'stage': 'sync', 'status': 'ok'}))"
    )
    _worker_script(monkeypatch, script)
    run_stage_process("sync", project, settings, "fp")
    published_report = project.parent / "stages" / "sync" / "verify.json"
    data = json.loads(published_report.read_text(encoding="utf-8"))
    assert ".staging" not in data["source_audio"]
    expected_audio = (project.parent / "stages" / "sync" / "rendered.wav").resolve()
    assert data["source_audio"] == str(expected_audio)

    # Manifest must remain reusable right after staging path rewrite.
    from studio.core.project import StageManifest

    result_manifest = StageManifest.load(project.parent / "manifests" / "sync.json")
    assert result_manifest.reusable(project.parent, "fp") is True


def test_stage_arbiter_profile_covers_speakers_and_program_subtitles() -> None:
    from studio.stages.runner import _stage_arbiter_profile

    # roughcut uses the shared LLM session lease, not a per-stage arbiter lease.
    assert _stage_arbiter_profile("roughcut", {"roughcut": {"llm": True}}) is None
    assert (
        _stage_arbiter_profile(
            "speakers", {"speakers": {"method": "cascade", "cascade_llm": True}}
        )
        == "forge-diarize"
    )
    assert _stage_arbiter_profile(
        "program_subtitles",
        {"program": {"burn_subtitles": True, "encoder": "nvenc"}},
    ) == "studio-render"
    assert _stage_arbiter_profile(
        "program_subtitles",
        {"program": {"burn_subtitles": True, "encoder": "libx264"}},
    ) is None
