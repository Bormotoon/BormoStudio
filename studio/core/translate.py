"""Subtitle translation with JSON caching and bilingual ASS generation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from studio.core.branding import escape_ass_text, format_ass_time


@dataclass(frozen=True, slots=True)
class SourceCue:
    id: int
    start_s: float
    end_s: float
    text: str


@dataclass(frozen=True, slots=True)
class TranslatedCue:
    id: int
    start_s: float
    end_s: float
    original: str
    translated: str


def _cache_key(target_language: str, text: str) -> str:
    return hashlib.sha256(f"{target_language}\0{text}".encode()).hexdigest()[:20]


TRANSLATE_CUES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "text": {"type": "string"},
                },
                "required": ["id", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["cues"],
    "additionalProperties": False,
}


def make_llm_translator(
    settings: dict[str, Any],
    work_dir: Path | None = None,
) -> Callable[[list[dict[str, Any]], str], list[dict[str, Any]]]:
    """Build a batch subtitle translator backed by the configured LLM provider."""
    def _translate(batch: list[dict[str, Any]], target_language: str) -> list[dict[str, Any]]:
        if not batch:
            return []
        try:
            from studio.llm.roles import role_provider

            provider = role_provider(
                settings,
                "text",
                "text",
                (work_dir / "cache" / "llm") if work_dir is not None else None,
            )
            prompt = (
                f"Translate each subtitle cue into {target_language}. "
                "Keep timing ids unchanged and preserve concise spoken style. "
                "Return JSON matching the schema.\n"
                f"Input: {json.dumps(batch, ensure_ascii=False)}"
            )
            result = provider.complete(prompt, schemas=(TRANSLATE_CUES_SCHEMA,))
            if isinstance(result, str):
                data = json.loads(result)
            elif isinstance(result, dict):
                data = result
            else:
                return batch
            cues_out = data.get("cues") if isinstance(data, dict) else None
            if isinstance(cues_out, list):
                return [item for item in cues_out if isinstance(item, dict)]
        except Exception:
            return batch
        return batch

    return _translate


def translate_cues(
    cues: Sequence[SourceCue],
    target_language: str,
    *,
    translator: Callable[[list[dict[str, Any]], str], list[dict[str, Any]]],
    cache_path: Path | None = None,
    batch_size: int = 20,
) -> list[TranslatedCue]:
    """Translate cues in batches with deterministic SHA-256 caching."""
    lang = target_language.strip().lower()
    if not lang or not cues:
        return [
            TranslatedCue(c.id, c.start_s, c.end_s, c.text, c.text)
            for c in cues
        ]

    cache: dict[str, str] = {}
    if cache_path is not None and cache_path.is_file():
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = {str(k): str(v) for k, v in loaded.items()}
        except (OSError, ValueError):
            cache = {}

    missing = [c for c in cues if _cache_key(lang, c.text) not in cache]
    step = max(1, int(batch_size))
    dirty = False
    for idx in range(0, len(missing), step):
        batch = missing[idx : idx + step]
        payload = [{"id": c.id, "text": c.text} for c in batch]
        response = translator(payload, lang)
        by_id: dict[int, str] = {}
        for item in response:
            if isinstance(item, dict) and "id" in item and "text" in item:
                by_id[int(item["id"])] = str(item["text"]).strip()
        for cue in batch:
            translated = by_id.get(cue.id, cue.text).strip() or cue.text
            cache[_cache_key(lang, cue.text)] = translated
            dirty = True

    if dirty and cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(cache_path)

    return [
        TranslatedCue(
            id=c.id,
            start_s=c.start_s,
            end_s=c.end_s,
            original=c.text,
            translated=cache.get(_cache_key(lang, c.text), c.text),
        )
        for c in cues
    ]


def build_bilingual_ass(
    cues: Sequence[TranslatedCue],
    width: int = 1080,
    height: int = 1920,
    *,
    font_name: str = "DejaVu Sans",
) -> str:
    """Build an ASS script with ``Default`` (original) and ``Translation`` (secondary) styles."""
    w = max(64, int(width))
    h = max(64, int(height))
    orig_size = max(20, int(round(h * 0.036)))
    trans_size = max(16, int(round(orig_size * 0.78)))
    margin_x = max(24, int(round(w * 0.06)))
    orig_margin_v = max(60, int(round(h * 0.14)))
    trans_margin_v = max(24, int(round(h * 0.08)))
    safe_font = escape_ass_text(font_name) or "DejaVu Sans"

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        (
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
            "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding"
        ),
        (
            f"Style: Default,{safe_font},{orig_size},&H00FFFFFF,&H00FFFFFF,"
            f"&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,3,1,2,"
            f"{margin_x},{margin_x},{orig_margin_v},1"
        ),
        (
            f"Style: Translation,{safe_font},{trans_size},&H0080E5FF,&H0080E5FF,"
            f"&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,"
            f"{margin_x},{margin_x},{trans_margin_v},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for cue in cues:
        if cue.end_s <= cue.start_s:
            continue
        t0 = format_ass_time(cue.start_s)
        t1 = format_ass_time(cue.end_s)
        orig = escape_ass_text(cue.original)
        trans = escape_ass_text(cue.translated)
        if orig:
            lines.append(f"Dialogue: 1,{t0},{t1},Default,,0,0,0,,{orig}")
        if trans:
            lines.append(f"Dialogue: 0,{t0},{t1},Translation,,0,0,0,,{trans}")
    return "\n".join(lines) + "\n"
