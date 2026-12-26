"""Wiring tests for Block B (F07-F14)."""

from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

import numpy as np

from studio.core.caption_styles import CaptionOptions, TimedWord, build_cues
from studio.core.color_match import stabilize_video
from studio.core.project import Project
from studio.core.settings import Settings
from studio.core.transcript import Segment, Transcript, Word
from studio.mcp.server import McpServer
from studio.modules.binaries import resolve_binary_spec
from studio.reels.broll import fetch_stock_broll_clips
from studio.stages.base import StageContext
from studio.stages.dub import DubStage


def _make_tone_wav(path: Path, *, duration_s: float = 0.5, freq: int = 330) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"sine=frequency={freq}:duration={duration_s}",
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return path


def test_f07_caption_emojis_option_appends_emoji() -> None:
    reels = Settings().to_dict()["reels"]
    reels["caption_emojis"] = True
    opts = CaptionOptions.from_settings(reels)
    assert opts.emojis is True
    cues = build_cues([TimedWord("деньги", 0.0, 0.5), TimedWord("важны", 0.5, 1.0)], opts)
    assert "💰" in cues[0].text


def test_f08_stabilize_video_graceful_fallback_on_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "nope.mp4"
    out = tmp_path / "stab.mp4"
    result, warning = stabilize_video(missing, out, tmp_path / "cache")
    assert result == missing
    assert warning is not None


def test_f09_fetch_stock_broll_disabled_by_default(tmp_path: Path) -> None:
    assert fetch_stock_broll_clips([(0.0, 2.0, "money growth")], "off", tmp_path) == []


def test_f10_dub_stage_with_injected_synth_produces_nonzero_rms_wav(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    tx_path = work / "transcript.json"
    tx = Transcript(
        source_audio=str(src / "ep.wav"),
        language="ru",
        duration=2.0,
        segments=[Segment(0.2, 1.0, words=[Word("Привет", 0.2, 1.0)])],
    )
    tx.save(tx_path)
    project = Project(source_dir=src, work_dir=work, transcripts={"edited": tx_path})
    settings = Settings().to_dict()
    settings["dub"]["enabled"] = True
    settings["dub"]["target_language"] = "en"

    def _fake_translate(batch: list[dict[str, object]], _lang: str) -> list[dict[str, object]]:
        return [{"id": item["id"], "text": "Hello"} for item in batch]

    def _fake_synth(_text: str, _lang: str, out_wav: Path) -> Path:
        return _make_tone_wav(out_wav, duration_s=0.6, freq=440)

    stage = DubStage()
    out = stage.run(
        StageContext(project=project, settings=settings, work_dir=work),
        synthesize_fn=_fake_synth,
        translator_fn=_fake_translate,
    )
    dub_wav = work / "dub" / "dub_en.wav"
    assert dub_wav.is_file()
    assert dub_wav in out.artifacts
    with wave.open(str(dub_wav), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32)
    # RMS in the synthesized window [0.2s..0.8s] must be clearly non-zero!
    seg = pcm[int(0.2 * 48000 * 2) : int(0.8 * 48000 * 2)]
    assert float(np.sqrt(np.mean(seg * seg))) > 100.0


def test_f12_mcp_resources_and_studio_run_dry_run(tmp_path: Path) -> None:
    proj = tmp_path / "show"
    work = proj / "_studio"
    work.mkdir(parents=True)
    Project(source_dir=proj, work_dir=work).save(work / "project.json")
    (work / "settings.yaml").write_text("sync:\n  mode: auto\n", encoding="utf-8")

    server = McpServer(root=tmp_path)
    res_list = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    assert res_list is not None
    uris = [r["uri"] for r in res_list["result"]["resources"]]
    assert any("project.json" in u for u in uris)

    res_read = server.handle_request({
        "jsonrpc": "2.0", "id": 2, "method": "resources/read",
        "params": {"uri": uris[0]},
    })
    assert res_read is not None
    assert "source_dir" in res_read["result"]["contents"][0]["text"]

    run_resp = server.handle_request({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {
            "name": "studio_run",
            "arguments": {"project": str(proj), "stages": ["scan"], "dry_run": True},
        },
    })
    assert run_resp is not None
    payload = json.loads(run_resp["result"]["content"][0]["text"])
    assert payload["dry_run"] is True
    assert "scan" in payload["runnable_stages"]


def test_f13_resolve_binary_spec_uses_catalog_and_manifest(tmp_path: Path) -> None:
    spec = resolve_binary_spec("ffmpeg", "linux-x86_64")
    assert spec is not None
    assert spec.executable_name == "ffmpeg"

    manifest = tmp_path / "bins.json"
    manifest.write_text(
        json.dumps({
            "ffmpeg:linux-x86_64": {
                "name": "ffmpeg",
                "platform_key": "linux-x86_64",
                "version": "9.9",
                "url": "https://example.invalid/ffmpeg.tar.gz",
                "sha256": "0" * 64,
                "executable_name": "ffmpeg",
            }
        }),
        encoding="utf-8",
    )
    override = resolve_binary_spec("ffmpeg", "linux-x86_64", manifest_path=manifest)
    assert override is not None
    assert override.version == "9.9"
