"""Round 2 audit verification tests (R01-R09)."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from studio.core.color_match import extract_rgb_frame, median_delta_e
from studio.core.media import probe
from studio.core.project import Asset, AssetKind, AssetRole, Project, SourcePlacement
from studio.core.settings import Settings
from studio.core.transcript import Segment, TimeDomain, Transcript, Word
from studio.mcp.server import McpServer
from studio.modules.binaries import auto_setup_plan_and_install
from studio.modules.catalog import CATALOG, recommend_gguf_for_hardware
from studio.stages.base import StageContext
from studio.stages.dub import DubStage
from studio.stages.export import build_sequence
from studio.stages.program import ProgramStage
from studio.stages.roughcut import RoughcutStage
from studio.vision.face_crop import build_split_filter


def _make_color_video(path: Path, color: str, *, duration_s: float = 2.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=25:d={duration_s}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration_s}",
            "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return path


def test_r01_program_color_match_generates_lut_and_reduces_delta_e(tmp_path: Path) -> None:
    src = tmp_path / "src"
    work = tmp_path / "work"
    cam_ref = _make_color_video(src / "cam_ref.mp4", "0x808080", duration_s=2.0)
    cam_b = _make_color_video(src / "cam_b.mp4", "0x3050a0", duration_s=2.0)
    info_r, info_b = probe(cam_ref), probe(cam_b)

    tl_path = work / "timeline.json"
    Transcript(
        source_audio=cam_ref,
        language="ru",
        duration=4.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[Segment(0.2, 3.8, words=(Word("Тест", 0.2, 3.8, 0.99),))],
    ).save(tl_path)

    edit_path = work / "edit.json"
    edit_path.write_text(
        json.dumps({
            "mode": "cut",
            "keep": [
                {"start": 0.0, "end": 2.0, "camera_id": "cam_ref"},
                {"start": 2.0, "end": 4.0, "camera_id": "cam_b"},
            ],
        }),
        encoding="utf-8",
    )

    project = Project(
        source_dir=src,
        work_dir=work,
        assets=[
            Asset("cam_ref", Path("cam_ref.mp4"), AssetKind.VIDEO, AssetRole.CAMERA,
                  manual={"media_info": info_r.to_dict()}),
            Asset("cam_b", Path("cam_b.mp4"), AssetKind.VIDEO, AssetRole.CAMERA,
                  manual={"media_info": info_b.to_dict()}),
        ],
        placements=[
            SourcePlacement("cam_ref", 0.0, 0.0, 2.0, 1.0),
            SourcePlacement("cam_b", 2.0, 0.0, 2.0, 1.0),
        ],
        transcripts={"timeline": tl_path},
        outputs={"roughcut": [edit_path]},
    )

    # Measure ΔE before matching
    de_before = median_delta_e(extract_rgb_frame(cam_ref, 1.0), extract_rgb_frame(cam_b, 1.0))

    settings = Settings().to_dict()
    settings["program"].update({
        "enabled": True,
        "encoder": "cpu",
        "fps": "25",
        "max_height": 0,
        "color_match": True,
    })
    out = ProgramStage().run(StageContext(project=project, settings=settings, work_dir=work))
    lut_path = work / "cache" / "luts" / "cam_b.cube"
    assert lut_path.is_file(), "color_match must actually generate cam_b.cube"

    prog_mp4 = next(p for p in out.artifacts if p.suffix == ".mp4")
    de_after = median_delta_e(extract_rgb_frame(prog_mp4, 1.0), extract_rgb_frame(prog_mp4, 3.0))
    assert de_after < de_before * 0.5, f"expected >=2x ΔE drop: {de_before:.2f} -> {de_after:.2f}"

    # camera_luts digest must affect ProgramStage.fingerprint()
    lut_a = work / "lut_a.cube"
    lut_a.write_text("LUT_3D_SIZE 2\n0 0 0\n", encoding="utf-8")
    settings["program"]["camera_luts"] = {"cam_b": str(lut_a)}
    fp1 = ProgramStage().fingerprint(project, settings)
    lut_a.write_text("LUT_3D_SIZE 2\n1 1 1\n", encoding="utf-8")
    fp2 = ProgramStage().fingerprint(project, settings)
    assert fp1 != fp2


def test_r02_active_split_screen_dims_inactive_panel() -> None:
    graph = build_split_filter(
        src_w=1920,
        src_h=1080,
        centers=[(0.3, 0.4), (0.7, 0.4)],
        active_speaker_spans=[(0.0, 2.0, 0), (2.0, 4.0, 1)],
        inactive_dim=-0.12,
    )
    assert "eq=brightness=-0.12:enable='between(t,2.000,4.000)'[t]" in graph
    assert "eq=brightness=-0.12:enable='between(t,0.000,2.000)'[u]" in graph


def test_r03_roughcut_manual_cuts_accepted_and_keep(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    wav = src / "ep.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=300:duration=10", str(wav)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    tx_path = work / "timeline.json"
    Transcript(
        source_audio=wav,
        language="ru",
        duration=10.0,
        time_domain=TimeDomain.TIMELINE,
        segments=[
            Segment(0.0, 4.0, words=(Word("Раз", 0.0, 2.0), Word("два", 2.0, 4.0))),
            Segment(6.0, 10.0, words=(Word("Три", 6.0, 8.0), Word("четыре", 8.0, 10.0))),
        ],
    ).save(tx_path)

    project = Project(source_dir=src, work_dir=work, transcripts={"timeline": tx_path})
    settings = Settings().to_dict()
    settings["roughcut"]["enabled"] = True

    # accepted=True cuts [2.0, 3.0]
    (work / "edit-overrides.json").write_text(
        json.dumps({"manual_cuts": [{"start_s": 2.0, "end_s": 3.0, "accepted": True}]}),
        encoding="utf-8",
    )
    RoughcutStage().run(StageContext(project=project, settings=settings, work_dir=work))
    edit_data = json.loads((work / "stages" / "roughcut" / "edit.json").read_text())
    manual_cut = [c for c in edit_data["cuts"] if c["reason"] == "manual"]
    assert manual_cut and manual_cut[0]["accepted"] is True

    # accepted=False keeps [2.0, 3.0]
    (work / "edit-overrides.json").write_text(
        json.dumps({"manual_cuts": [{"start_s": 2.0, "end_s": 3.0, "accepted": False}]}),
        encoding="utf-8",
    )
    RoughcutStage().run(StageContext(project=project, settings=settings, work_dir=work))
    edit_data2 = json.loads((work / "stages" / "roughcut" / "edit.json").read_text())
    manual_cut2 = [c for c in edit_data2["cuts"] if c["reason"] == "manual"]
    assert manual_cut2 and manual_cut2[0]["accepted"] is False


def test_r04_export_reads_cold_open_from_program_render_json(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    prog_dir = work / "program"
    prog_dir.mkdir(parents=True)
    cam = src / "cam.mp4"
    cam.write_bytes(b"mp4")
    (prog_dir / "render.json").write_text(
        json.dumps({"cold_open": {"enabled": True, "duration_s": 3.5}}),
        encoding="utf-8",
    )
    project = Project(
        source_dir=src,
        work_dir=work,
        assets=[
            Asset("cam1", Path("cam.mp4"), AssetKind.VIDEO, AssetRole.CAMERA,
                  manual={"media_info": {"duration_s": 10.0, "fps": "25/1",
                                         "width": 1920, "height": 1080, "audio_channels": 2}})
        ],
        placements=[SourcePlacement("cam1", 0.0, 0.0, 10.0, 1.0)],
    )
    seq = build_sequence(project)
    assert any(m.kind == "cold_open_end" and abs(m.at_s - 3.5) < 1e-6 for m in seq.markers)


def test_r05_dub_stage_runs_isolated_module_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    tx_path = work / "transcript.json"
    Transcript(
        source_audio=src / "ep.wav",
        language="ru",
        duration=2.0,
        segments=[Segment(0.2, 1.0, words=(Word("Привет", 0.2, 1.0),))],
    ).save(tx_path)

    # Fake module interpreter script that writes a real 440Hz WAV to payload['out_wav']
    fake_py = tmp_path / "fake_dub_python"
    fake_py.write_text(
        f"#!{sys.executable}\n"
        "import json, math, struct, sys, wave\n"
        "payload = json.loads(sys.stdin.read())\n"
        "sr = 48000\n"
        "n = int(sr * 0.5)\n"
        "data = b''.join(struct.pack('<h', int(12000 * math.sin(2*math.pi*440*i/sr))) "
        "for i in range(n))\n"
        "with wave.open(payload['out_wav'], 'wb') as wf:\n"
        "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(data)\n",
        encoding="utf-8",
    )
    fake_py.chmod(fake_py.stat().st_mode | stat.S_IXUSR)

    from studio.modules import manager as mod_mgr

    monkeypatch.setattr(mod_mgr.ModuleManager, "installed", lambda _self, name: name == "dub")
    monkeypatch.setattr(mod_mgr.ModuleManager, "interpreter", lambda _self, _name: fake_py)

    project = Project(source_dir=src, work_dir=work, transcripts={"edited": tx_path})
    settings = Settings().to_dict()
    settings["dub"]["enabled"] = True
    settings["dub"]["target_language"] = "en"

    DubStage().run(
        StageContext(project=project, settings=settings, work_dir=work),
        translator_fn=lambda batch, _lang: [{"id": i["id"], "text": "Hello"} for i in batch],
    )
    dub_wav = work / "dub" / "dub_en.wav"
    assert dub_wav.is_file()
    with wave.open(str(dub_wav), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32)
    assert float(np.sqrt(np.mean(pcm * pcm))) > 50.0


def test_r06_app_slint_uses_all_f15_f16_controls() -> None:
    slint_text = (
        Path(__file__).resolve().parents[2] / "studio" / "slint_gui" / "ui" / "app.slint"
    ).read_text(encoding="utf-8")
    for token in (
        "out-episode", "out-nle", "out-reels", "out-publish",
        "detected-recipe", "show-profiles", "apply-show-profile", "save-show-profile",
        "result-timeline-tracks", "transcript-segments",
        "search-transcript", "toggle-transcript-cut", "create-reel-from-segment",
    ):
        assert slint_text.count(token) >= 2, f"declared but unused in app.slint: {token}"


def test_r07_catalog_recommendation_and_auto_setup(tmp_path: Path) -> None:
    entry = recommend_gguf_for_hardware(12.0)
    assert entry is not None
    assert entry.name in CATALOG
    plan = auto_setup_plan_and_install(auto=False, dest_dir=tmp_path / "bin", vram_gb=12.0)
    assert "binaries" in plan
    assert "recommended_gguf" in plan


def test_r09_mcp_studio_run_real_scan(tmp_path: Path) -> None:
    proj = tmp_path / "show"
    work = proj / "_studio"
    work.mkdir(parents=True)
    _make_color_video(proj / "cam.mp4", "0x404040", duration_s=1.0)
    Project(source_dir=proj, work_dir=work).save(work / "project.json")
    (work / "settings.yaml").write_text("sync:\n  mode: auto\n", encoding="utf-8")

    server = McpServer(root=tmp_path)
    resp = server.handle_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "studio_run",
            "arguments": {"project": str(proj), "stages": ["scan"], "dry_run": False},
        },
    })
    assert resp is not None
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["dry_run"] is False
    assert payload["executed"][0]["stage"] == "scan"
    assert payload["executed"][0]["status"] == "ok"
