"""Real CLI tests for ``bstudio auto`` (non-dry-run) and ``bstudio profile``."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from studio.cli import main as cli_main
from studio.cli.main import main
from studio.core import profiles
from studio.core.project import Asset, AssetKind, AssetRole, Project


def _make_wav(path: Path, *, duration_s: float = 1.5, freq: int = 240) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:duration={duration_s}",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_auto_non_dry_run_writes_settings_and_runs_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "show_src"
    source.mkdir()
    media = source / "episode.wav"
    _make_wav(media, duration_s=1.0)

    called: dict[str, object] = {}

    def _fake_run_pipeline(
        target_dir: Path,
        overrides: list[str],
        *,
        stream: bool,
        cancel_file: Path | None,
        auto_fallback: bool,
    ) -> Project:
        called["target_dir"] = target_dir
        called["overrides"] = overrides
        called["auto_fallback"] = auto_fallback
        work_dir = target_dir / "_studio"
        return Project.load(work_dir / "project.json")

    monkeypatch.setattr(cli_main, "_run_pipeline", _fake_run_pipeline)

    rc = main(["auto", str(source), "--only", "episode,nle", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["only_outputs"] == ["episode", "nle"]
    assert called["target_dir"] == source.resolve()
    assert called["auto_fallback"] is True

    settings_path = source / "_studio" / "settings.yaml"
    assert settings_path.is_file(), "save_settings must write _studio/settings.yaml"
    saved = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert isinstance(saved, dict)
    assert saved["export"]["targets"] != []
    assert saved["reels"]["enabled"] is False


def test_profile_cli_list_create_apply_enroll_voices(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profiles_dir = tmp_path / "profiles"
    monkeypatch.setattr(profiles, "profiles_dir", lambda _base=None: profiles_dir)

    src = tmp_path / "proj"
    src.mkdir()
    work = src / "_studio"
    work.mkdir()
    wav = src / "host.wav"
    _make_wav(wav, duration_s=2.0, freq=220)

    project = Project(
        source_dir=src,
        work_dir=work,
        assets=[
            Asset(
                id="mic-host",
                path=wav,
                kind=AssetKind.AUDIO,
                role=AssetRole.RECORDER,
                manual={"media_info": {"audio_channels": 1}},
            )
        ],
    )
    project.save(work / "project.json")
    (work / "settings.yaml").write_text(
        yaml.safe_dump(
            {
                "program": {"speaker_cameras": {"Host": "cam_a"}},
                "speakers": {"tracks": {"mic-host:0": "Host"}},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    assert main(["profile", "create", "My Podcast", "--from", str(src)]) == 0
    assert "saved profile my-podcast" in capsys.readouterr().out

    assert main(["profile", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
    assert listed[0]["slug"] == "my-podcast"
    assert listed[0]["speaker_cameras"] == {"Host": "cam_a"}

    # Apply to a second project without double settings.yaml/settings.yaml
    dst = tmp_path / "proj2"
    dst.mkdir()
    dst_work = dst / "_studio"
    dst_work.mkdir()
    Project(source_dir=dst, work_dir=dst_work).save(dst_work / "project.json")
    (dst_work / "settings.yaml").write_text("sync:\n  mode: auto\n", encoding="utf-8")

    assert main(["profile", "apply", "my-podcast", str(dst)]) == 0
    out_apply = capsys.readouterr().out
    assert "applied profile my-podcast" in out_apply
    assert (dst_work / "settings.yaml").is_file()
    assert not (dst_work / "settings.yaml" / "settings.yaml").exists()
    applied = yaml.safe_load((dst_work / "settings.yaml").read_text(encoding="utf-8"))
    assert applied["program"]["speaker_cameras"] == {"Host": "cam_a"}

    # Enroll voices from real audio file
    assert main(["profile", "enroll-voices", str(src), "my-podcast"]) == 0
    enroll_out = capsys.readouterr().out
    assert "enrolled 1 voice(s) into my-podcast: Host" in enroll_out
