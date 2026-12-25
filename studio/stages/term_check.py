"""Conservative optional spelling verification for recurring proper terms."""

from __future__ import annotations

import difflib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from studio.core.workspace import published

_PAIRS = (
    ("д", "т"),
    ("б", "п"),
    ("в", "ф"),
    ("г", "к"),
    ("ж", "ш"),
    ("з", "с"),
    ("е", "э"),
    ("и", "ы"),
    ("о", "а"),
    ("ш", "щ"),
    ("ъ", "ь"),
    ("о", "у"),
    ("е", "и"),
    ("е", "я"),
    ("и", "й"),
)
_DOUBLEABLE_CONSONANTS = frozenset("рнлстпмкфбздж")
_CAPITAL = re.compile(
    r"(?<![.!?…\n]\s)(?<!^)\b("
    r"[А-ЯЁA-Z][а-яёa-z]+(?:-[А-ЯЁA-Zа-яёa-z]+)+"
    r"|[A-Za-z]+[A-Z][A-Za-z0-9]*"
    r"|[А-ЯЁA-Z]{2,}"
    r"|[А-ЯЁA-Z][а-яёa-z]{3,}"
    r")\b",
    re.MULTILINE,
)


@dataclass(frozen=True, slots=True)
class TermFix:
    wrong: str
    right: str
    occurrences: int
    evidence: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "wrong": self.wrong,
            "right": self.right,
            "occurrences": self.occurrences,
            "evidence": self.evidence,
        }


@dataclass(frozen=True, slots=True)
class SuspectTerm:
    term: str
    occurrences: int
    context: str = ""


class TermVerifier(Protocol):
    def hits(self, term: str, context: str = "") -> int | None: ...


class WikiTermVerifier:
    """Keyless MediaWiki verifier; failed requests never become zero hits."""

    def __init__(self, *, pause: float = 1.0, timeout: float = 10.0) -> None:
        self.pause = pause
        self.timeout = timeout
        self._suggestions: dict[str, list[str]] = {}

    def suggestions(self, term: str, context: str = "") -> list[str]:
        del context
        return list(self._suggestions.get(term.lower(), ()))

    def hits(self, term: str, context: str = "") -> int | None:
        del context
        for site in ("ru.wiktionary.org", "ru.wikipedia.org"):
            query = urllib.parse.urlencode(
                {
                    "action": "query",
                    "list": "search",
                    "srsearch": term,
                    "srlimit": 1,
                    "srinfo": "totalhits|suggestion",
                    "format": "json",
                }
            )
            request = urllib.request.Request(
                f"https://{site}/w/api.php?{query}",
                headers={"User-Agent": "BormoStudio/0.1"},
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                    payload = json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                return None
            finally:
                if self.pause:
                    time.sleep(self.pause)
            info = payload.get("query", {}).get("searchinfo", {})
            suggestion = str(info.get("suggestion") or "").strip()
            if suggestion:
                items = self._suggestions.setdefault(term.lower(), [])
                if suggestion not in items:
                    items.append(suggestion)
            count = int(info.get("totalhits", 0))
            if count:
                return count
        return 0


def find_suspect_terms(text: str, *, min_occurrences: int = 2) -> list[SuspectTerm]:
    groups: dict[str, list[str]] = {}
    for word in _CAPITAL.findall(text or ""):
        key = word.lower() if (word.isupper() or "-" in word) else word.lower()[:6]
        groups.setdefault(key, []).append(word)
    suspects = [
        SuspectTerm(min(forms, key=len), len(forms))
        for forms in groups.values()
        if len(forms) >= min_occurrences
        and (
            min(map(len, forms)) >= 6
            or any(ch.isupper() for ch in forms[0][1:])
            or "-" in forms[0]
        )
    ]
    return sorted(suspects, key=lambda item: -item.occurrences)


def spelling_variants(term: str, *, max_variants: int = 36) -> list[str]:
    swaps: dict[str, list[str]] = {}
    for left, right in _PAIRS:
        swaps.setdefault(left, []).append(right)
        swaps.setdefault(right, []).append(left)
    value = term.lower()
    seen: set[str] = {value}
    variants: list[str] = []

    def add(candidate: str) -> bool:
        if not candidate or candidate in seen:
            return False
        seen.add(candidate)
        variants.append(
            candidate[:1].upper() + candidate[1:] if term[:1].isupper() else candidate
        )
        return len(variants) >= max_variants

    for index in range(len(value) - 1, 0, -1):
        ch = value[index]
        for replacement in swaps.get(ch, ()):
            if add(value[:index] + replacement + value[index + 1 :]):
                return variants
        if ch in _DOUBLEABLE_CONSONANTS:
            if index + 1 < len(value) and value[index + 1] == ch:
                if add(value[:index] + value[index + 1 :]):
                    return variants
            elif (
                (index == 0 or value[index - 1] != ch)
                and (index + 1 >= len(value) or value[index + 1] != ch)
            ):
                if add(value[:index] + ch + ch + value[index + 1 :]):
                    return variants
    return variants


def _is_close_spelling(wrong: str, candidate: str) -> bool:
    w = wrong.strip().lower()
    c = candidate.strip().lower()
    if not w or not c or " " in c or w[0] != c[0]:
        return False
    return difflib.SequenceMatcher(None, w, c).ratio() >= 0.72


def verify_terms(
    terms: Sequence[SuspectTerm],
    verifier: TermVerifier,
    *,
    cache: dict[str, int] | None = None,
    unknown_hits: int = 1,
    confident_hits: int = 5,
) -> list[TermFix]:
    values = cache if cache is not None else {}
    suggest_fn = getattr(verifier, "suggestions", None)
    fixes: list[TermFix] = []
    for term in terms:
        original = _hits(values, verifier, term.term, term.context)
        if original is None or original >= unknown_hits:
            continue
        candidates: list[str] = []
        if callable(suggest_fn):
            for s in suggest_fn(term.term, term.context) or ():
                if _is_close_spelling(term.term, s):
                    candidates.append(
                        s[:1].upper() + s[1:] if term.term[:1].isupper() else s
                    )
        for variant in spelling_variants(term.term):
            if variant not in candidates:
                candidates.append(variant)
        choices = [
            (variant, _hits(values, verifier, variant, term.context))
            for variant in candidates
        ]
        known = [
            (variant, hits)
            for variant, hits in choices
            if hits is not None and hits >= confident_hits
        ]
        if known:
            right, hits = max(known, key=lambda item: item[1])
            fixes.append(
                TermFix(
                    term.term, right, term.occurrences, f"{term.term}: 0 hits, {right}: {hits} hits"
                )
            )
    return fixes


def apply_term_fixes(text: str, fixes: Iterable[TermFix]) -> tuple[str, int]:
    result, count = text, 0
    for fix in fixes:
        start_boundary = r"\b" if fix.wrong[:1].isalnum() or fix.wrong[:1] == "_" else r"(?<!\w)"
        end_boundary = r"\b" if fix.wrong[-1:].isalnum() or fix.wrong[-1:] == "_" else r"(?!\w)"
        pattern = re.compile(
            start_boundary + r"(" + re.escape(fix.wrong) + r")([а-яёa-z]*)" + end_boundary,
            re.IGNORECASE,
        )

        # A capital the fix adds on purpose (стекловерфлею → Stack Overflow, .net → .NET) is
        # kept; otherwise the replacement follows the case of what was heard.
        wrong_alpha = next((ch for ch in fix.wrong if ch.isalpha()), "")
        right_alpha = next((ch for ch in fix.right if ch.isalpha()), "")
        deliberate = bool(wrong_alpha.islower() and right_alpha.isupper())

        def replace(match: re.Match[str], fix: TermFix = fix, deliberate: bool = deliberate) -> str:
            head, tail = match.group(1), match.group(2)
            head_alpha = next((ch for ch in head if ch.isalpha()), "")
            if deliberate or head_alpha.isupper():
                return fix.right + tail
            return fix.right.lower() + tail

        result, current = pattern.subn(replace, result)
        count += current
    return result, count


def load_cache(path: Path | None) -> dict[str, int]:
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return (
        {
            str(key): item
            for key, item in value.items()
            if isinstance(item, int) and not isinstance(item, bool) and item >= 0
        }
        if isinstance(value, Mapping)
        else {}
    )


def save_cache(path: Path | None, cache: Mapping[str, int]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with published(path) as temporary:
        temporary.write_text(
            json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _hits(cache: dict[str, int], verifier: TermVerifier, term: str, context: str) -> int | None:
    key = f"{context}|{term}".lower().strip("|")
    if key not in cache:
        found = verifier.hits(term, context)
        if found is None:
            return None
        cache[key] = found
    return cache[key]
