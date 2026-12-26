"""Semantic search over transcripts: optional /v1/embeddings with BM25+stemming fallback."""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from studio.core.transcript import Transcript

_TOKEN_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)
_RU_ENDINGS = (
    "иями", "ями", "ами", "ого", "ему", "ому", "ыми", "ими",
    "ая", "яя", "ое", "ее", "ые", "ие", "ов", "ев", "ей", "ам", "ям", "ах", "ях",
    "ом", "ем", "ой", "ий", "ый", "ую", "юю", "ить", "ать", "ять", "еть",
    "а", "я", "о", "е", "и", "ы", "у", "ю", "ь",
)
_EN_ENDINGS = ("ingly", "edly", "tion", "ment", "ness", "ing", "ies", "ied", "ers", "ed", "es", "s")


@dataclass(frozen=True, slots=True)
class SearchSegment:
    index: int
    start_s: float
    end_s: float
    text: str
    speaker: str = ""


@dataclass(frozen=True, slots=True)
class SearchHit:
    index: int
    start_s: float
    end_s: float
    text: str
    speaker: str
    score: float
    method: str


def stem_token(token: str) -> str:
    """Apply lightweight deterministic suffix stripping for Cyrillic and Latin tokens."""
    word = token.lower().replace("ё", "е")
    if len(word) <= 3:
        return word
    is_cyr = any("\u0400" <= ch <= "\u04ff" for ch in word)
    endings = _RU_ENDINGS if is_cyr else _EN_ENDINGS
    for suffix in endings:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def tokenize(text: str) -> list[str]:
    """Tokenize and stem text into lowercase word stems."""
    return [stem_token(match.group(0)) for match in _TOKEN_RE.finditer(text)]


def bm25_search(
    segments: Sequence[SearchSegment],
    query: str,
    *,
    top_k: int = 10,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[SearchHit]:
    """Rank transcript segments against ``query`` using BM25 over stemmed tokens."""
    if not segments or not query.strip():
        return []
    q_tokens = tokenize(query)
    if not q_tokens:
        return []

    docs = [tokenize(seg.text) for seg in segments]
    doc_lens = [len(doc) for doc in docs]
    avg_dl = sum(doc_lens) / max(1, len(doc_lens))
    if avg_dl <= 0.0:
        return []

    n_docs = len(docs)
    df: Counter[str] = Counter()
    tfs: list[Counter[str]] = []
    for doc in docs:
        tf = Counter(doc)
        tfs.append(tf)
        for term in tf:
            df[term] += 1

    hits: list[SearchHit] = []
    for seg, tf, dl in zip(segments, tfs, doc_lens, strict=True):
        score = 0.0
        for term in q_tokens:
            freq = tf.get(term, 0)
            if freq <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            denom = freq + k1 * (1.0 - b + b * dl / avg_dl)
            score += idf * (freq * (k1 + 1.0) / denom)
        if score > 0.0:
            hits.append(
                SearchHit(
                    index=seg.index,
                    start_s=seg.start_s,
                    end_s=seg.end_s,
                    text=seg.text,
                    speaker=seg.speaker,
                    score=round(score, 4),
                    method="bm25",
                )
            )
    hits.sort(key=lambda item: (-item.score, item.start_s))
    return hits[: max(1, int(top_k))]


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fetch_embeddings(
    texts: Sequence[str],
    base_url: str,
    *,
    model: str = "local",
    timeout_s: float = 10.0,
    cache_path: Path | None = None,
) -> list[list[float]]:
    """Fetch embeddings from an OpenAI-compatible ``/v1/embeddings`` endpoint with JSON cache."""
    if not texts:
        return []
    cache: dict[str, list[float]] = {}
    if cache_path is not None and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = {str(k): [float(x) for x in v] for k, v in loaded.items()
                         if isinstance(v, list)}
        except (OSError, ValueError, TypeError):
            cache = {}

    missing_texts: list[str] = []
    missing_hashes: list[str] = []
    seen: set[str] = set()
    for text in texts:
        h = _text_hash(text)
        if h not in cache and h not in seen:
            seen.add(h)
            missing_texts.append(text)
            missing_hashes.append(h)

    if missing_texts:
        url = base_url.rstrip("/")
        if not url.endswith("/v1/embeddings"):
            url = f"{url}/v1/embeddings"
        body = json.dumps({"model": model, "input": missing_texts}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != len(missing_texts):
            raise ValueError("invalid /v1/embeddings response payload")
        for h, item in zip(missing_hashes, data, strict=True):
            vec = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vec, list):
                raise ValueError("missing embedding vector in response")
            cache[h] = [float(x) for x in vec]
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cache), encoding="utf-8")
            tmp.replace(cache_path)

    return [cache[_text_hash(t)] for t in texts]


def _segments_from_source(
    source: Transcript | Sequence[SearchSegment] | Sequence[dict[str, Any]],
) -> list[SearchSegment]:
    if isinstance(source, Transcript):
        return [
            SearchSegment(
                index=idx,
                start_s=float(seg.start),
                end_s=float(seg.end),
                text=seg.text,
            )
            for idx, seg in enumerate(source.segments)
        ]
    result: list[SearchSegment] = []
    for idx, item in enumerate(source):
        if isinstance(item, SearchSegment):
            result.append(item)
        elif isinstance(item, dict):
            result.append(
                SearchSegment(
                    index=int(item.get("index", idx)),
                    start_s=float(item.get("start_s") or item.get("start") or 0.0),
                    end_s=float(item.get("end_s") or item.get("end") or 0.0),
                    text=str(item.get("text", "")),
                    speaker=str(item.get("speaker", "")),
                )
            )
    return result


def search_transcript(
    source: Transcript | Sequence[SearchSegment] | Sequence[dict[str, Any]],
    query: str,
    *,
    top_k: int = 10,
    base_url: str | None = None,
    model: str = "local",
    cache_path: Path | None = None,
    timeout_s: float = 10.0,
) -> list[SearchHit]:
    """Search transcript segments using embeddings if configured, else BM25 fallback."""
    segments = _segments_from_source(source)
    if not segments or not query.strip():
        return []
    if base_url and base_url.strip():
        try:
            vectors = fetch_embeddings(
                [query, *[seg.text for seg in segments]],
                base_url,
                model=model,
                timeout_s=timeout_s,
                cache_path=cache_path,
            )
            q_vec = np.asarray(vectors[0], dtype=np.float64)
            q_norm = float(np.linalg.norm(q_vec))
            if q_norm > 0.0:
                hits: list[SearchHit] = []
                for seg, vec_raw in zip(segments, vectors[1:], strict=True):
                    d_vec = np.asarray(vec_raw, dtype=np.float64)
                    d_norm = float(np.linalg.norm(d_vec))
                    score = float(np.dot(q_vec, d_vec) / (q_norm * d_norm)) if d_norm > 0 else 0.0
                    hits.append(
                        SearchHit(
                            index=seg.index,
                            start_s=seg.start_s,
                            end_s=seg.end_s,
                            text=seg.text,
                            speaker=seg.speaker,
                            score=round(score, 4),
                            method="embeddings",
                        )
                    )
                hits.sort(key=lambda item: (-item.score, item.start_s))
                return hits[: max(1, int(top_k))]
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError):
            pass
    return bm25_search(segments, query, top_k=top_k)
