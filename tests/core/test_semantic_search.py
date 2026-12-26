"""Tests for T13: semantic search (BM25 + embeddings) and post-sync result timeline."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from studio.core.project import Asset, AssetRole, Project
from studio.core.semantic_search import SearchSegment, search_transcript, stem_token
from studio.core.timeline import SourcePlacement
from studio.slint_gui.result_timeline import (
    add_custom_moment,
    build_result_timeline,
    drift_color,
    toggle_cut_override,
)


def test_stem_and_bm25_cyrillic_and_latin() -> None:
    assert stem_token("нейросетями") == stem_token("нейросеть") or stem_token("нейросети") == (
        stem_token("нейросетями")
    )
    segments = [
        SearchSegment(0, 0.0, 5.0, "Сегодня обсуждаем архитектуру локальных моделей."),
        SearchSegment(1, 5.0, 10.0, "Как быстро настроить микрофон для подкаста дома?"),
        SearchSegment(2, 10.0, 15.0, "Running local transcription pipelines on Linux GPU."),
    ]
    ru_hits = search_transcript(segments, "настройка микрофонов", top_k=2)
    assert ru_hits and ru_hits[0].index == 1 and ru_hits[0].method == "bm25"

    en_hits = search_transcript(segments, "transcription pipeline", top_k=2)
    assert en_hits and en_hits[0].index == 2


def test_embeddings_server_and_cache_and_fallback(tmp_path: Path) -> None:
    calls: list[int] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            calls.append(len(body["input"]))
            data = []
            for idx, text in enumerate(body["input"]):
                vec = [1.0, 0.0] if "аудио" in text or "звук" in text else [0.0, 1.0]
                data.append({"index": idx, "embedding": vec})
            resp = json.dumps({"data": data}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cache = tmp_path / "cache" / "embeddings.json"
        segments = [
            SearchSegment(0, 0.0, 4.0, "Говорим про картинку и свет"),
            SearchSegment(1, 4.0, 8.0, "Чистый звук в студии"),
        ]
        hits = search_transcript(
            segments,
            "качество аудио",
            top_k=2,
            base_url=f"http://127.0.0.1:{port}",
            cache_path=cache,
        )
        assert hits[0].index == 1 and hits[0].method == "embeddings"
        assert cache.is_file()
        assert len(calls) == 1

        # Second identical call hits cache with zero extra HTTP requests.
        hits2 = search_transcript(
            segments,
            "качество аудио",
            top_k=2,
            base_url=f"http://127.0.0.1:{port}",
            cache_path=cache,
        )
        assert hits2[0].index == 1 and len(calls) == 1
    finally:
        server.shutdown()
        server.server_close()

    # Unreachable server falls back cleanly to BM25.
    fallback = search_transcript(
        segments, "картинку", base_url=f"http://127.0.0.1:{port}", timeout_s=0.5
    )
    assert fallback and fallback[0].index == 0 and fallback[0].method == "bm25"


def test_result_timeline_colors_and_edit_by_text(tmp_path: Path) -> None:
    assert drift_color(5.0) == "green"
    assert drift_color(10.0) == "green"
    assert drift_color(15.0) == "yellow"
    assert drift_color(25.0) == "red"
    assert drift_color(None) == "neutral"

    work = tmp_path / "_studio"
    (work / "sync").mkdir(parents=True)
    (work / "roughcut").mkdir(parents=True)
    (work / "reels").mkdir(parents=True)
    (work / "sync" / "verify.json").write_text(
        json.dumps({"clips": {"cam1": {"max_drift_ms": 4.2}, "cam2": {"max_drift_ms": 28.5}}}),
        encoding="utf-8",
    )
    (work / "sync" / "output.json").write_text(
        json.dumps({"repairs": [{"start_s": 12.0, "end_s": 12.5}]}),
        encoding="utf-8",
    )
    (work / "roughcut" / "edit.json").write_text(
        json.dumps({"cuts": [{"start": 3.0, "end": 4.5, "accepted": True, "reason": "pause"}]}),
        encoding="utf-8",
    )
    (work / "reels" / "moments.json").write_text(
        json.dumps([{"start": 20.0, "end": 45.0, "title": "Главный инсайт"}]),
        encoding="utf-8",
    )

    project = Project(
        source_dir=tmp_path,
        work_dir=work,
        assets=[
            Asset(id="cam1", path=Path("cam1.mp4"), kind="video", role=AssetRole.CAMERA,
                  group_id="A"),
            Asset(id="cam2", path=Path("cam2.mp4"), kind="video", role=AssetRole.CAMERA,
                  group_id="B"),
        ],
        placements=[
            SourcePlacement(asset_id="cam1", in_s=0.0, offset_s=0.0, duration_s=60.0, k=1.0),
            SourcePlacement(asset_id="cam2", in_s=0.0, offset_s=0.0, duration_s=60.0, k=1.0),
        ],
    )
    model = build_result_timeline(project)
    assert model.duration_s == 60.0
    assert {t.clips[0].color for t in model.tracks} == {"green", "red"}
    assert {m.kind for m in model.markers} == {"cut", "repair", "reel"}

    ov = toggle_cut_override(work, 5.0, 7.5, cut=True, reason="filler")
    data = json.loads(ov.read_text(encoding="utf-8"))
    assert data["manual_cuts"][0]["accepted"] is True

    # Toggle same span back to keep.
    toggle_cut_override(work, 5.0, 7.5, cut=False, reason="keep")
    data2 = json.loads(ov.read_text(encoding="utf-8"))
    assert len(data2["manual_cuts"]) == 1 and data2["manual_cuts"][0]["accepted"] is False

    cm = add_custom_moment(work, 10.0, 35.0, "Мой рилс")
    cm_data = json.loads(cm.read_text(encoding="utf-8"))
    assert cm_data[0]["title"] == "Мой рилс"

    with pytest.raises(ValueError):
        toggle_cut_override(work, 10.0, 5.0, cut=True)
    with pytest.raises(ValueError):
        add_custom_moment(work, 10.0, 10.0)
