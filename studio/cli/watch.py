"""Watch Folder background runner: waits for stable uploads, tracks state, runs auto."""

from __future__ import annotations

import hashlib
import json
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATE_FILENAME = ".bormo-watch-state.json"


@dataclass(frozen=True, slots=True)
class WatchCandidate:
    name: str
    path: Path
    signature: str
    total_bytes: int
    latest_mtime: float


def _item_signature(path: Path) -> WatchCandidate | None:
    """Compute a stable size+mtime signature for a media file or folder."""
    if path.name.startswith(".") or path.name == "READY":
        return None
    if path.is_file():
        st = path.stat()
        sig = hashlib.sha256(f"f:{path.name}:{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()
        return WatchCandidate(path.name, path, sig[:24], st.st_size, st.st_mtime)
    if path.is_dir():
        files = sorted(
            p for p in path.rglob("*")
            if p.is_file() and "_studio" not in p.parts and "READY" not in p.parts
            and not p.name.startswith(".")
        )
        if not files:
            return None
        total = 0
        latest = 0.0
        h = hashlib.sha256()
        for f in files:
            st = f.stat()
            total += st.st_size
            latest = max(latest, st.st_mtime)
            rel = f.relative_to(path).as_posix()
            h.update(f"{rel}:{st.st_size}:{st.st_mtime_ns}\n".encode())
        return WatchCandidate(path.name, path, h.hexdigest()[:24], total, latest)
    return None


def load_watch_state(inbox_dir: Path) -> dict[str, dict[str, Any]]:
    path = inbox_dir / STATE_FILENAME
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_watch_state(inbox_dir: Path, state: dict[str, dict[str, Any]]) -> Path:
    path = inbox_dir / STATE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def scan_settled_items(
    inbox_dir: Path,
    *,
    settle_s: float = 15.0,
    now_s: float | None = None,
    state: dict[str, dict[str, Any]] | None = None,
) -> list[WatchCandidate]:
    """Return inbox items whose size/mtime have been stable for at least ``settle_s`` seconds."""
    if not inbox_dir.is_dir():
        return []
    now = time.time() if now_s is None else now_s
    seen = state if state is not None else load_watch_state(inbox_dir)
    ready: list[WatchCandidate] = []
    for child in sorted(inbox_dir.iterdir()):
        cand = _item_signature(child)
        if cand is None or cand.total_bytes <= 0:
            continue
        prev = seen.get(cand.name)
        if isinstance(prev, dict) and prev.get("signature") == cand.signature and (
            prev.get("status") in {"done", "failed"}
        ):
            continue
        if (now - cand.latest_mtime) < settle_s:
            continue
        ready.append(cand)
    return ready


def run_watch_once(
    inbox_dir: Path,
    handler: Callable[[Path], int],
    *,
    settle_s: float = 15.0,
    now_s: float | None = None,
) -> list[dict[str, Any]]:
    """Process all currently settled items once, isolating per-item failures."""
    state = load_watch_state(inbox_dir)
    candidates = scan_settled_items(inbox_dir, settle_s=settle_s, now_s=now_s, state=state)
    results: list[dict[str, Any]] = []
    for cand in candidates:
        status = "done"
        exit_code = 0
        error_msg = ""
        try:
            exit_code = int(handler(cand.path))
            if exit_code != 0:
                status = "failed"
                error_msg = f"exit code {exit_code}"
        except Exception as exc:
            status = "failed"
            exit_code = 1
            error_msg = str(exc)
        entry = {
            "signature": cand.signature,
            "status": status,
            "exit_code": exit_code,
            "error": error_msg,
            "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        state[cand.name] = entry
        save_watch_state(inbox_dir, state)
        results.append({"name": cand.name, "path": str(cand.path), **entry})
    return results


def watch_folder(
    inbox_dir: Path,
    handler: Callable[[Path], int],
    *,
    settle_s: float = 15.0,
    poll_s: float = 5.0,
    once: bool = False,
) -> list[dict[str, Any]]:
    """Poll ``inbox_dir`` until interrupted (or once if ``once=True``)."""
    stop = {"flag": False}

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop["flag"] = True

    old_int = signal.signal(signal.SIGINT, _on_signal)
    old_term = signal.signal(signal.SIGTERM, _on_signal)
    all_results: list[dict[str, Any]] = []
    try:
        while not stop["flag"]:
            all_results.extend(run_watch_once(inbox_dir, handler, settle_s=settle_s))
            if once or stop["flag"]:
                break
            time.sleep(max(0.2, float(poll_s)))
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
    return all_results
