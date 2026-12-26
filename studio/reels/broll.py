"""Contextual Auto B-roll indexing, selection, opt-in stock lookup, and ffmpeg overlay."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from studio.core.media import probe
from studio.core.semantic_search import SearchSegment, bm25_search
from studio.stages.reel_codec import video_codec_args

VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"})


@dataclass(frozen=True, slots=True)
class BrollAsset:
    path: Path
    tags_text: str


@dataclass(frozen=True, slots=True)
class BrollInsert:
    path: Path
    start_s: float
    duration_s: float


def index_local_broll(broll_dir: Path) -> list[BrollAsset]:
    """Index video files in ``broll_dir`` using filename, parent folder, and sidecar .txt tags."""
    if not broll_dir.is_dir():
        return []
    assets: list[BrollAsset] = []
    for item in sorted(broll_dir.rglob("*")):
        if not item.is_file() or item.suffix.lower() not in VIDEO_EXTS:
            continue
        rel = item.relative_to(broll_dir)
        parts = [p.replace("_", " ").replace("-", " ") for p in rel.parent.parts]
        stem_words = item.stem.replace("_", " ").replace("-", " ")
        sidecar_text = ""
        sidecar = item.with_suffix(".txt")
        if sidecar.is_file():
            try:
                sidecar_text = sidecar.read_text(encoding="utf-8", errors="ignore").strip()
            except OSError:
                sidecar_text = ""
        tags = " ".join(x for x in (*parts, stem_words, sidecar_text) if x)
        assets.append(BrollAsset(path=item, tags_text=tags))
    return assets


def select_broll_inserts(
    transcript_segments: Sequence[SearchSegment],
    assets: Sequence[BrollAsset],
    *,
    max_inserts: int = 3,
    clip_s: float = 2.5,
    total_duration_s: float = 0.0,
) -> list[BrollInsert]:
    """Match local B-roll assets to transcript segments using BM25+stemming."""
    if not assets or not transcript_segments or max_inserts <= 0 or clip_s <= 0.1:
        return []
    asset_docs = [
        SearchSegment(idx, 0.0, 1.0, asset.tags_text)
        for idx, asset in enumerate(assets)
    ]
    inserts: list[BrollInsert] = []
    used_assets: set[int] = set()
    for seg in transcript_segments:
        if len(inserts) >= max_inserts:
            break
        if inserts and seg.start_s < inserts[-1].start_s + inserts[-1].duration_s + 1.0:
            continue
        hits = bm25_search(asset_docs, seg.text, top_k=3)
        chosen_idx = next((h.index for h in hits if h.index not in used_assets), None)
        if chosen_idx is None:
            continue
        start = max(0.0, float(seg.start_s))
        dur = float(clip_s)
        if total_duration_s > 0.0:
            if start >= total_duration_s - 0.2:
                continue
            dur = min(dur, total_duration_s - start)
        if dur < 0.2:
            continue
        used_assets.add(chosen_idx)
        inserts.append(BrollInsert(path=assets[chosen_idx].path, start_s=round(start, 3),
                                   duration_s=round(dur, 3)))
    return inserts


def search_stock_broll(
    query: str,
    provider: str,
    *,
    timeout_s: float = 8.0,
) -> list[dict[str, Any]]:
    """Opt-in stock video search (Pexels or Pixabay). Returns [] when disabled or missing key."""
    if provider == "off" or not query.strip():
        return []
    try:
        if provider == "pexels":
            api_key = os.environ.get("PEXELS_API_KEY", "").strip()
            if not api_key:
                return []
            url = (
                "https://api.pexels.com/videos/search?"
                + urllib.parse.urlencode({"query": query, "per_page": 3})
            )
            req = urllib.request.Request(url, headers={"Authorization": api_key})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            videos = data.get("videos") if isinstance(data, dict) else []
            return [v for v in videos if isinstance(v, dict)] if isinstance(videos, list) else []
        if provider == "pixabay":
            api_key = os.environ.get("PIXABAY_API_KEY", "").strip()
            if not api_key:
                return []
            url = (
                "https://pixabay.com/api/videos/?"
                + urllib.parse.urlencode({"key": api_key, "q": query, "per_page": 3})
            )
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            hits = data.get("hits") if isinstance(data, dict) else []
            return [h for h in hits if isinstance(h, dict)] if isinstance(hits, list) else []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return []
    return []


def fetch_stock_broll_clips(
    segments: Sequence[tuple[float, float, str]],
    provider: str,
    cache_dir: Path,
    *,
    max_clips: int = 3,
    timeout_s: float = 10.0,
) -> list[BrollAsset]:
    """Opt-in downloader for Pexels/Pixabay B-roll clips cached under ``cache_dir``.

    Never logs API keys. Returns an empty list when ``provider == 'off'`` or no key is set.
    """
    if provider not in {"pexels", "pixabay"} or not segments:
        return []
    cache_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[BrollAsset] = []
    seen_ids: set[str] = set()
    for _start, _end, text in segments:
        if len(downloaded) >= max_clips:
            break
        words = [w for w in re.findall(r"[^\W\d_]+", text.lower(), flags=re.UNICODE) if len(w) >= 4]
        if not words:
            continue
        query = " ".join(words[:3])
        hits = search_stock_broll(query, provider, timeout_s=timeout_s)
        for hit in hits:
            if len(downloaded) >= max_clips:
                break
            hit_id = str(hit.get("id") or "").strip()
            if not hit_id or hit_id in seen_ids:
                continue
            dl_url = ""
            if provider == "pexels":
                raw_files = hit.get("video_files")
                files = raw_files if isinstance(raw_files, list) else []
                mp4s = [
                    f for f in files
                    if isinstance(f, dict) and str(f.get("file_type", "")).startswith("video/mp4")
                    and f.get("link")
                ]
                if mp4s:
                    mp4s.sort(key=lambda f: int(f.get("width") or 0))
                    dl_url = str(mp4s[0]["link"])
            else:
                raw_vids = hit.get("videos")
                vids = raw_vids if isinstance(raw_vids, dict) else {}
                for tier in ("medium", "small", "tiny"):
                    info = vids.get(tier)
                    if isinstance(info, dict) and info.get("url"):
                        dl_url = str(info["url"])
                        break
            if not dl_url:
                continue
            safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", hit_id)
            dest = cache_dir / f"{provider}_{safe_id}.mp4"
            if not dest.is_file():
                try:
                    with urllib.request.urlopen(dl_url, timeout=timeout_s) as resp:
                        tmp = dest.with_suffix(".mp4.tmp")
                        tmp.write_bytes(resp.read())
                        tmp.replace(dest)
                except (urllib.error.URLError, TimeoutError, OSError):
                    continue
            seen_ids.add(hit_id)
            downloaded.append(BrollAsset(path=dest, tags_text=" ".join(words[:3])))
    return downloaded


def apply_broll_overlays(
    video_path: Path,
    inserts: Sequence[BrollInsert],
    output_path: Path,
    *,
    settings: dict[str, Any] | None = None,
    fade_s: float = 0.15,
) -> None:
    """Composite muted B-roll clips over ``video_path`` with fades, preserving speech audio."""
    if not inserts:
        if video_path != output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(video_path.read_bytes())
        return

    info = probe(video_path)
    width = max(64, int(info.width or 1080))
    height = max(64, int(info.height or 1920))
    fps = str(info.fps or "25")
    fade = max(0.0, min(0.5, float(fade_s)))
    enc_args = video_codec_args(settings or {"encoder": "cpu"})

    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video_path)]
    filter_parts: list[str] = []
    current_label = "0:v"
    for idx, ins in enumerate(inserts, 1):
        cmd.extend(["-stream_loop", "-1", "-i", str(ins.path)])
        start = max(0.0, float(ins.start_s))
        dur = max(0.2, float(ins.duration_s))
        end = start + dur
        b_label = f"b{idx}"
        out_label = f"v{idx}"
        fade_tail = ""
        if fade > 0.0 and dur > fade * 2.5:
            fade_tail = (
                f",fade=t=in:st=0:d={fade:.2f}:alpha=1,"
                f"fade=t=out:st={dur - fade:.2f}:d={fade:.2f}:alpha=1"
            )
        filter_parts.append(
            f"[{idx}:v]trim=0:{dur:.3f},setpts=PTS-STARTPTS+{start:.3f}/TB,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},format=yuva420p{fade_tail}[{b_label}]"
        )
        filter_parts.append(
            f"[{current_label}][{b_label}]overlay=0:0:enable='between(t,{start:.3f},{end:.3f})':"
            f"eof_action=pass[{out_label}]"
        )
        current_label = out_label

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".broll-", suffix=output_path.suffix or ".mp4", dir=output_path.parent, delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
    try:
        cmd.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", f"[{current_label}]",
            "-map", "0:a?",
            *enc_args,
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(tmp_path),
        ])
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode:
            raise RuntimeError(f"B-roll overlay failed: {res.stderr.strip()}")
        tmp_path.replace(output_path)
    finally:
        tmp_path.unlink(missing_ok=True)
