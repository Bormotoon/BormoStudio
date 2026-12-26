"""Tests for T17: built-in stdio MCP JSON-RPC 2.0 server and path-traversal guard."""

from __future__ import annotations

import io
import json
from pathlib import Path

from studio.core.project import Project
from studio.core.timeline import TimeDomain
from studio.core.transcript import Segment, Transcript, Word
from studio.mcp.server import McpServer, serve_stdio


def _make_project(root: Path) -> Path:
    proj_dir = root / "ep1"
    work = proj_dir / "_studio"
    tl_path = work / "transcripts" / "timeline.json"
    Transcript(
        source_audio=proj_dir / "audio.wav",
        language="ru",
        duration=20.0,
        segments=[
            Segment(0.0, 8.0, words=(Word("Привет", 0.5, 1.5, 0.99), Word("мир", 1.6, 2.4, 0.99))),
            Segment(9.0, 18.0, words=(Word("Локальный", 9.2, 10.0, 0.99),
                                      Word("подкаст", 10.1, 11.0, 0.99))),
        ],
        time_domain=TimeDomain.TIMELINE,
    ).save(tl_path)
    pub_dir = work / "publish"
    pub_dir.mkdir(parents=True, exist_ok=True)
    (pub_dir / "publish_pack.json").write_text(
        json.dumps({"titles": ["Тест выпуск"], "chapters": [{"start_s": 0.0, "title": "Старт"}]}),
        encoding="utf-8",
    )
    ready = proj_dir / "READY" / "01_Episode"
    ready.mkdir(parents=True, exist_ok=True)
    (ready / "ep1_Master.mp4").write_bytes(b"mp4")
    project = Project(
        source_dir=proj_dir,
        work_dir=work,
        assets=[],
        placements=[],
        transcripts={"timeline": tl_path},
    )
    project.save(work / "project.json")
    return proj_dir


def test_mcp_stdio_roundtrip_and_path_traversal_guard(tmp_path: Path) -> None:
    proj_dir = _make_project(tmp_path)
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "studio_scan", "arguments": {"path": "ep1"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "studio_get_transcript",
                    "arguments": {"project": "ep1", "start_s": 0, "end_s": 20}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "studio_search",
                    "arguments": {"project": "ep1", "query": "подкаст"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
         "params": {"name": "studio_review_cut",
                    "arguments": {"project": "ep1", "start_s": 2.0, "end_s": 4.0, "cut": True}}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": "studio_create_reel",
                    "arguments": {"project": "ep1", "start_s": 9.0, "end_s": 18.0,
                                  "title": "Хук"}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
         "params": {"name": "studio_get_publish_pack", "arguments": {"project": "ep1"}}},
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
         "params": {"name": "studio_scan", "arguments": {"path": "../../etc"}}},
    ]
    inp = io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n")
    out = io.StringIO()
    assert serve_stdio(tmp_path, inp=inp, out=out) == 0
    responses = [json.loads(ln) for ln in out.getvalue().splitlines()]
    assert len(responses) == 9
    assert responses[0]["result"]["serverInfo"]["name"] == "bormostudio-mcp"
    tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
    assert "studio_get_publish_pack" in tool_names and len(tool_names) == 10
    assert responses[2]["result"]["isError"] is False
    scan_payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert scan_payload["id"] in {"audio_podcast", "solo_video", "multicam_studio"}
    assert responses[3]["result"]["isError"] is False
    search_payload = json.loads(responses[4]["result"]["content"][0]["text"])
    assert search_payload[0]["index"] == 1
    pub_payload = json.loads(responses[7]["result"]["content"][0]["text"])
    assert "01_Episode/ep1_Master.mp4" in pub_payload["ready_files"]
    assert responses[8]["result"]["isError"] is True
    assert "escapes allowed root" in responses[8]["result"]["content"][0]["text"]

    # Direct server check for studio_set_cameras
    srv = McpServer(tmp_path)
    cam_res = srv.call_tool("studio_set_cameras", {"project": str(proj_dir),
                                                   "mapping": {"Иван": "camA"}})
    assert cam_res["speaker_cameras"] == {"Иван": "camA"}
