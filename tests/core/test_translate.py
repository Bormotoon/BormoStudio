"""Tests for T21: subtitle translation caching and bilingual ASS generation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from studio.core.translate import SourceCue, build_bilingual_ass, translate_cues


def test_translate_cues_cache_and_bilingual_ass(tmp_path: Path) -> None:
    calls: list[int] = []

    def fake_translator(batch: list[dict[str, Any]], lang: str) -> list[dict[str, Any]]:
        calls.append(len(batch))
        return [{"id": item["id"], "text": f"[{lang}] {item['text']}"} for item in batch]

    cues = [
        SourceCue(1, 0.0, 2.5, "Привет, мир!"),
        SourceCue(2, 2.6, 5.0, "Тест {экранирования}"),
    ]
    cache = tmp_path / "translate_cache.json"
    out = translate_cues(cues, "en", translator=fake_translator, cache_path=cache)
    assert len(calls) == 1 and out[0].translated == "[en] Привет, мир!"

    # Second run hits cache without calling translator again.
    out2 = translate_cues(cues, "en", translator=fake_translator, cache_path=cache)
    assert len(calls) == 1 and out2[1].translated == "[en] Тест {экранирования}"

    ass = build_bilingual_ass(out2, width=1080, height=1920)
    assert "Style: Default," in ass
    assert "Style: Translation," in ass
    assert "Привет, мир!" in ass
    assert r"\{экранирования\}" in ass
