"""Integration test for F03: unified artifact discovery across stages, MCP, and GUI."""

from __future__ import annotations

import json
from pathlib import Path

from studio.core.project import Asset, AssetKind, AssetRole, Project, SourcePlacement
from studio.core.settings import Settings
from studio.core.transcript import Segment, Transcript, Word
from studio.mcp.server import McpServer
from studio.slint_gui.result_timeline import build_result_timeline
from studio.stages.base import StageContext
from studio.stages.export import build_sequence
from studio.stages.publish_pack import PublishPackStage


def test_f03_real_stage_paths_shared_across_export_mcp_and_timeline(tmp_path: Path) -> None:
    source = tmp_path / "show"
    source.mkdir()
    work = source / "_studio"
    work.mkdir()

    cam_file = source / "cam_a.mp4"
    cam_file.write_bytes(b"mp4")

    # Canonical stage directories produced by real workers
    tx_dir = work / "stages" / "timeline"
    tx_dir.mkdir(parents=True)
    tx_path = tx_dir / "transcript.json"
    tx = Transcript(
        source_audio=str(cam_file),
        language="ru",
        duration=20.0,
        segments=[
            Segment(
                start=0.0,
                end=10.0,
                words=[
                    Word(start=0.0, end=2.0, text="Первый"),
                    Word(start=2.0, end=5.0, text="важный"),
                    Word(start=5.0, end=10.0, text="блок"),
                ],
            ),
            Segment(
                start=10.0,
                end=20.0,
                words=[
                    Word(start=10.0, end=12.0, text="Второй"),
                    Word(start=12.0, end=16.0, text="блок"),
                    Word(start=16.0, end=20.0, text="результаты"),
                ],
            ),
        ],
    )
    tx.save(tx_path)

    reels_dir = work / "stages" / "reels"
    reels_dir.mkdir(parents=True)
    moments_path = reels_dir / "moments.json"
    moments_path.write_text(
        json.dumps([{"start": 2.0, "end": 12.0, "title": "Главный инсайт"}]),
        encoding="utf-8",
    )

    sync_dir = work / "stages" / "sync"
    sync_dir.mkdir(parents=True)
    verify_path = sync_dir / "verify.json"
    verify_path.write_text(
        json.dumps({"clips": {"cam-a": {"max_drift_ms": 4.2}}}),
        encoding="utf-8",
    )
    sync_out_path = sync_dir / "output.json"
    sync_out_path.write_text(
        json.dumps({"repairs": [{"start_s": 5.0, "end_s": 5.5}]}),
        encoding="utf-8",
    )

    roughcut_dir = work / "stages" / "roughcut"
    roughcut_dir.mkdir(parents=True)
    edit_path = roughcut_dir / "edit.json"
    edit_path.write_text(
        json.dumps(
            {
                "cuts": [
                    {
                        "start": 14.0,
                        "end": 15.0,
                        "reason": "pause",
                        "note": "long pause",
                        "accepted": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    project = Project(
        source_dir=source,
        work_dir=work,
        assets=[
            Asset(
                id="cam-a",
                path=Path("cam_a.mp4"),
                kind=AssetKind.VIDEO,
                role=AssetRole.CAMERA,
                manual={"media_info": {"duration_s": 20.0, "fps": "25/1", "width": 1920,
                                       "height": 1080, "audio_channels": 2}},
            )
        ],
        placements=[
            SourcePlacement(asset_id="cam-a", offset_s=0.0, in_s=0.0, duration_s=20.0, k=1.0)
        ],
        transcripts={"timeline": tx_path},
        outputs={
            "reels": [moments_path],
            "sync": [sync_out_path, verify_path],
            "roughcut": [edit_path],
        },
    )

    settings = Settings().to_dict()
    settings["publish"]["enabled"] = True
    settings["publish"]["use_llm"] = False
    settings["publish"]["thumbnail"] = False
    pub_stage = PublishPackStage()
    out = pub_stage.run(StageContext(project=project, settings=settings, work_dir=work))
    project.outputs["publish_pack"] = list(out.artifacts)
    project.save(work / "project.json")

    pub_json = work / "stages" / "publish_pack" / "publish_pack.json"
    assert pub_json.is_file()

    # Export reads chapters and reel markers from real stage outputs
    seq = build_sequence(project)
    marker_kinds = {m.kind for m in seq.markers}
    assert "reel" in marker_kinds
    assert "chapter" in marker_kinds

    # MCP reads publish_pack.json from real stage path
    server = McpServer(root=tmp_path)
    resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "studio_get_publish_pack", "arguments": {"project": str(source)}},
        }
    )
    assert resp is not None and "result" in resp
    content = json.loads(resp["result"]["content"][0]["text"])
    assert content["publish_pack"].get("chapters")

    # Result timeline reads verify.json, output.json, edit.json, moments.json from real stage dirs
    tl = build_result_timeline(project)
    assert tl.tracks[0].clips[0].drift_ms == 4.2
    assert tl.tracks[0].clips[0].color == "green"
    tl_marker_kinds = {m.kind for m in tl.markers}
    assert {"repair", "cut", "reel"}.issubset(tl_marker_kinds)
