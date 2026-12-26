"""Tests for T19: Watch Folder stability gate, idempotent state, and failure isolation."""

from __future__ import annotations

import os
import time
from pathlib import Path

from studio.cli.watch import run_watch_once, scan_settled_items


def test_watch_waits_for_settle_then_runs_once_and_skips(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    ep1 = inbox / "ep1"
    ep1.mkdir(parents=True)
    f1 = ep1 / "cam1.mp4"
    f1.write_bytes(b"video-data")

    now = time.time()
    # Fresh file is still settling.
    assert scan_settled_items(inbox, settle_s=15.0, now_s=now) == []

    # Advance file mtime into the past so it is settled.
    old_t = now - 30.0
    os.utime(f1, (old_t, old_t))
    seen: list[str] = []

    def handler(p: Path) -> int:
        seen.append(p.name)
        return 0

    res1 = run_watch_once(inbox, handler, settle_s=15.0, now_s=now)
    assert len(res1) == 1 and res1[0]["status"] == "done" and seen == ["ep1"]

    # Second pass skips already processed item.
    res2 = run_watch_once(inbox, handler, settle_s=15.0, now_s=now + 60.0)
    assert res2 == [] and seen == ["ep1"]


def test_watch_isolates_item_failures(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    for name in ("bad_ep", "good_ep"):
        d = inbox / name
        d.mkdir(parents=True)
        f = d / "clip.wav"
        f.write_bytes(b"audio")
        old_t = time.time() - 60.0
        os.utime(f, (old_t, old_t))

    def handler(p: Path) -> int:
        if p.name == "bad_ep":
            raise RuntimeError("boom")
        return 0

    res = run_watch_once(inbox, handler, settle_s=15.0)
    by_name = {item["name"]: item["status"] for item in res}
    assert by_name == {"bad_ep": "failed", "good_ep": "done"}
