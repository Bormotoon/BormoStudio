"""Local LLM text outputs with conservative transcript and article guardrails."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any, TypedDict

from studio.core.project import Project, stable_fingerprint
from studio.core.transcript import Segment, Transcript, to_srt
from studio.core.transcript_align import realign_transcript_words
from studio.llm.providers import LlamaProvider, parse_json_response
from studio.llm.retries import JsonRequestBudget
from studio.llm.roles import role_provider
from studio.llm.schemas import ANY_OBJECT_SCHEMA, PROOFREAD_SEGMENTS_SCHEMA, SPEAKER_NAMES_SCHEMA
from studio.llm.session import model_identity
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput

_WORD_RE = re.compile(r"[^\W\d_]+", flags=re.UNICODE)
_DEGENERATION_RE = re.compile(r"(.)\1{12,}|(.{2,12}?)\2{8,}", flags=re.DOTALL)
_LEAKED_CONTROL_RE = re.compile(r"<\|channel|<channel\|>|<\|turn>|<turn\|>")


@dataclass(frozen=True, slots=True)
class ArticleSection:
    title: str
    paragraphs: tuple[str, ...]
    start: float
    end: float

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "paragraphs": list(self.paragraphs),
            "start": round(self.start, 3),
            "end": round(self.end, 3),
        }


class TextStage:
    id = "text"
    title = "Proofread and article"
    after: tuple[str, ...] = ("timeline",)
    optional_after: tuple[str, ...] = ("speakers",)
    # Settings that can change this stage's result; they alone enter its fingerprint.
    settings_keys: tuple[str, ...] = (
        "text", "transcribe.glossary", "llm.managed", "llm.model_path", "llm.roles",
    )
    gpu = GpuUse.LLM

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        text = _text_settings(settings)
        if not _enabled(text):
            return []
        return [Requirement("llama", str(text["model"]), "generate local text outputs")]

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        text = _text_settings(settings)
        if not _enabled(text):
            return Decision.skip("text outputs are disabled")
        if "timeline" not in project.transcripts:
            return Decision.blocked("timeline transcript is missing", "run timeline")
        return Decision.run(
            {"proofread": bool(text["proofread"]), "article": bool(text["article"])}
        )

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        source = project.transcripts.get("timeline")
        content = source.read_text(encoding="utf-8") if source and source.is_file() else ""
        text = _text_settings(settings)
        speaker_digest = ""
        if text["article"]:
            sp_path = _speaker_file(project)
            if sp_path is not None and sp_path.is_file():
                speaker_digest = sp_path.read_text(encoding="utf-8")
        return stable_fingerprint(
            "text-v3",
            content,
            text,
            model_identity(settings),
            settings.get("llm", {}).get("roles", {}),
            speaker_digest,
            settings.get("transcribe", {}).get("glossary", ()),
            [
                _prompt(name, language)
                for name in (
                    "proofread_default",
                    "article_default",
                    "article_speakers",
                    "speaker_names_default",
                )
                for language in ("ru", "en")
            ],
        )

    def run(self, context: StageContext) -> StageOutput:
        settings = _text_settings(context.settings)
        source = Transcript.load(context.project.transcripts["timeline"])
        provider = LlamaProvider(
            str(settings["base_url"]),
            str(settings["model"]),
            context.project.work_dir / "cache" / "llm",
        )
        if context.settings.get("llm", {}).get("managed", False):
            provider = LlamaProvider(
                provider.base_url,
                provider.model,
                provider.cache_dir,
                model_identity(context.settings),
            )
        artifacts: list[Path] = []
        outputs = {**context.project.outputs}
        transcripts = {**context.project.transcripts}
        text_dir = context.work_dir / "stages" / "text"
        text_dir.mkdir(parents=True, exist_ok=True)
        active = source
        if settings["proofread"]:
            context.progress(0.1, "proofreading transcript")
            provider = role_provider(
                context.settings,
                "text",
                "proofread",
                context.project.work_dir / "cache" / "llm",
                LlamaProvider,
            )
            glossary = _collect_glossary(context.project, context.settings)
            parallel = max(1, int(context.settings.get("llm", {}).get("parallel", 1) or 1))
            active, report = proofread_transcript(
                active, provider, settings, glossary=glossary, parallel=parallel,
            )
            if settings["term_check"]:
                context.progress(0.5, "checking terms")
                active, term_report = check_transcript_terms(
                    active, settings, context.project.work_dir / "cache" / "terms.json"
                )
                report["term_check"] = term_report
            proofread_path = text_dir / "proofread.json"
            active.save(proofread_path)
            srt_path = proofread_path.with_suffix(".srt")
            srt_path.write_text(to_srt(active), encoding="utf-8")
            report_path = text_dir / "proofread-report.json"
            _write_json(report_path, report)
            artifacts.extend((proofread_path, srt_path, report_path))
            transcripts["proofread"] = proofread_path
        if settings["article"]:
            context.progress(0.65, "generating article")
            provider = role_provider(
                context.settings,
                "text",
                "article",
                context.project.work_dir / "cache" / "llm",
                LlamaProvider,
            )
            speaker_turns = _load_speaker_turns(context.project, active)
            parallel = max(1, int(context.settings.get("llm", {}).get("parallel", 1) or 1))
            sections, report = build_article(
                active, provider, settings, speaker_turns=speaker_turns, parallel=parallel,
            )
            markdown_path = text_dir / "article.md"
            markdown_path.write_text(render_article_markdown("Episode", sections), encoding="utf-8")
            report_path = text_dir / "article.json"
            _write_json(report_path, report)
            artifacts.extend((markdown_path, report_path))
        if artifacts:
            outputs["text"] = artifacts
        context.progress(1.0, "text outputs ready")
        return StageOutput(tuple(artifacts), {"outputs": outputs, "transcripts": transcripts})


def _text_settings(settings: dict[str, Any]) -> dict[str, object]:
    defaults: dict[str, object] = {
        "proofread": False,
        "article": False,
        "base_url": "http://127.0.0.1:8080",
        "model": "local",
        "prompt_language": "auto",
        "max_chars_chunk": 4000,
        "article_max_chars_chunk": 6000,
        "min_similarity": 0.8,
        "term_check": False,
        "term_check_network": False,
        "term_fixes": {},
        "term_max_candidates": 10,
        "term_min_occurrences": 2,
        "term_pause_s": 1.0,
        "article_chunk_seconds": 600.0,
        "article_max_novel_word_ratio": 0.15,
        "article_max_length_ratio": 1.15,
        "article_min_length_ratio": 0.25,
        "article_min_source_coverage": 0.45,
    }
    configured = settings.get("text", {})
    if isinstance(configured, dict):
        defaults.update(configured)
    return defaults


def _enabled(settings: dict[str, Any]) -> bool:
    return bool(settings["proofread"]) or bool(settings["article"])


def proofread_transcript(
    transcript: Transcript,
    provider: LlamaProvider,
    settings: dict[str, Any],
    *,
    glossary: str = "",
    parallel: int = 1,
) -> tuple[Transcript, dict[str, object]]:
    from concurrent.futures import ThreadPoolExecutor

    language = _prompt_language(transcript.language, str(settings["prompt_language"]))
    template = _prompt("proofread_default", language)
    segments = list(transcript.segments)
    applied = rejected = failed_batches = 0
    budget = JsonRequestBudget()
    schemas = (PROOFREAD_SEGMENTS_SCHEMA, ANY_OBJECT_SCHEMA)
    batches = _batches(segments, int(settings["max_chars_chunk"]))

    def _run_batch(indices: list[int]) -> tuple[list[int], dict[int, str] | None]:
        payload = [{"id": index, "text": segments[index].text} for index in indices]
        prompt = template.replace("{glossary}", glossary).replace(
            "{segments_json}", json.dumps(payload, ensure_ascii=False)
        )
        try:
            try:
                parsed = budget.request(provider, prompt, schemas=schemas)
            except TypeError:
                parsed = parse_json_response(provider.complete(prompt))
            return indices, _corrections(parsed)
        except Exception:
            return indices, None

    if parallel > 1 and len(batches) > 1:
        with ThreadPoolExecutor(max_workers=min(parallel, len(batches))) as pool:
            batch_results = list(pool.map(_run_batch, batches))
    else:
        batch_results = [_run_batch(indices) for indices in batches]

    for indices, corrections in batch_results:
        if corrections is None:
            failed_batches += 1
            continue
        for index in indices:
            correction = corrections.get(index)
            if correction is None or correction == segments[index].text:
                continue
            if is_correction_safe(
                segments[index].text, correction, float(settings["min_similarity"])
            ):
                segments[index] = replace(segments[index], text_override=correction)
                applied += 1
            else:
                rejected += 1
    corrected = replace(transcript, segments=segments)
    corrected, words_realigned = realign_transcript_words(corrected)
    report: dict[str, object] = {
        "schema_version": 1,
        "model": settings["model"],
        "prompt_language": language,
        "segments_total": len(segments),
        "applied": applied,
        "rejected": rejected,
        "failed_batches": failed_batches,
        "words_realigned": words_realigned,
        "word_timing_text": "corrected",
    }
    corrected = replace(corrected, metadata={**transcript.metadata, "proofread": report})
    return corrected, report


def check_transcript_terms(
    transcript: Transcript, settings: dict[str, Any], cache_path: Path
) -> tuple[Transcript, dict[str, Any]]:
    from studio.stages.term_check import (
        TermFix,
        WikiTermVerifier,
        apply_term_fixes,
        find_suspect_terms,
        load_cache,
        save_cache,
        verify_terms,
    )

    fixes = [TermFix(wrong, right, 0, "manual") for wrong, right in settings["term_fixes"].items()]
    errors = []
    if settings["term_check_network"]:
        try:
            cache = load_cache(cache_path)
            terms = find_suspect_terms(
                "\n".join(segment.text for segment in transcript.segments),
                min_occurrences=int(settings["term_min_occurrences"]),
            )[: int(settings["term_max_candidates"])]
            fixes += verify_terms(terms, WikiTermVerifier(pause=float(settings["term_pause_s"])),
                                  cache=cache)
            save_cache(cache_path, cache)
        except (OSError, ValueError, TypeError) as exc:
            errors.append(str(exc))
    segments, count = [], 0
    for segment in transcript.segments:
        corrected, changes = apply_term_fixes(segment.text, fixes)
        count += changes
        segments.append(replace(segment, text_override=corrected) if changes else segment)
    result, _ = realign_transcript_words(replace(transcript, segments=segments))
    return result, {
        "network_enabled": settings["term_check_network"],
        "fixes": [fix.to_dict() for fix in fixes],
        "applied": count,
        "errors": errors,
    }


def is_correction_safe(original: str, corrected: str, min_similarity: float = 0.8) -> bool:
    original_words = _normalized_words(original)
    corrected_words = _normalized_words(corrected)
    if not corrected_words:
        return not original_words
    if original_words == corrected_words:
        return True
    ratio = difflib.SequenceMatcher(None, original_words, corrected_words).ratio()
    max_drift = max(2, int(len(original_words.split()) * 0.2))
    return (
        ratio >= min_similarity
        and abs(len(original_words.split()) - len(corrected_words.split())) <= max_drift
    )


def _normalized_words(text: str) -> str:
    return " ".join(_WORD_RE.findall(text.lower().replace("ё", "е")))


def _batches(segments: list[Segment], maximum: int) -> list[list[int]]:
    budget = max(500, maximum)
    batches: list[list[int]] = []
    current: list[int] = []
    size = 0
    for index, segment in enumerate(segments):
        text = segment.text.strip()
        if not text:
            continue
        if current and size + len(text) > budget:
            batches.append(current)
            current, size = [], 0
        current.append(index)
        size += len(text)
    if current:
        batches.append(current)
    return batches


def _corrections(payload: object) -> dict[int, str]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("segments", [])
    else:
        items = []
    result: dict[int, str] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        try:
            identifier = int(item["id"])
        except (KeyError, TypeError, ValueError):
            continue
        text = item["text"].strip()
        if text:
            result[identifier] = text
    return result


def _collect_glossary(project: Project, settings: dict[str, Any]) -> str:
    """Gather glossary terms from transcribe.glossary and YouTube .info.json metadata."""
    terms: list[str] = []
    tr = settings.get("transcribe")
    raw_glossary = tr.get("glossary") if isinstance(tr, dict) else None
    if isinstance(raw_glossary, str):
        terms.extend(t.strip() for t in raw_glossary.split(",") if t.strip())
    elif isinstance(raw_glossary, (list, tuple)):
        terms.extend(str(t).strip() for t in raw_glossary if str(t).strip())
    if project.source_dir.is_dir():
        for info_path in sorted(project.source_dir.glob("*.info.json"))[:3]:
            try:
                info = json.loads(info_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(info, dict):
                title = str(info.get("title") or "").strip()
                if title:
                    terms.append(title)
                tags = info.get("tags")
                if isinstance(tags, list):
                    terms.extend(str(tag).strip() for tag in tags[:15] if str(tag).strip())
    deduped = list(dict.fromkeys(terms))
    if not deduped:
        return ""
    return "Terms / glossary: " + ", ".join(deduped[:40])


def _speaker_file(project: Project) -> Path | None:
    outputs = project.outputs.get("speakers", [])
    for item in outputs:
        if item.suffix.lower() == ".json" and item.is_file():
            return item
    candidate = project.work_dir / "stages" / "speakers" / "diarization.json"
    return candidate if candidate.is_file() else None


def _load_speaker_turns(project: Project, transcript: Transcript) -> list[dict[str, Any]]:
    """Build speaker-labeled turns aligned to ``transcript`` segments if available."""
    sp_path = _speaker_file(project)
    if sp_path is None:
        return []
    try:
        data = json.loads(sp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, list):
        raw_turns = data
    elif isinstance(data, dict):
        raw_turns = data.get("segments") or data.get("turns") or []
    else:
        return []
    if not isinstance(raw_turns, list) or not raw_turns:
        return []

    def _speaker_at(start: float, end: float) -> str:
        best_label = ""
        best_overlap = 0.0
        for turn in raw_turns:
            if not isinstance(turn, dict):
                continue
            t_start = float(turn.get("start") or 0.0)
            t_end = float(turn.get("end") or t_start)
            overlap = min(end, t_end) - max(start, t_start)
            if overlap > best_overlap:
                best_overlap = overlap
                best_label = str(turn.get("speaker") or turn.get("label") or "").strip()
        return best_label

    turns: list[dict[str, Any]] = []
    for seg in transcript.segments:
        label = _speaker_at(seg.start, seg.end)
        if not label:
            continue
        if turns and turns[-1]["speaker"] == label:
            turns[-1]["text"] += " " + seg.text
            turns[-1]["end"] = seg.end
        else:
            turns.append({"speaker": label, "start": seg.start, "end": seg.end, "text": seg.text})
    return turns


def _identify_speaker_names(
    turns: list[dict[str, Any]], provider: LlamaProvider, language: str
) -> dict[str, str]:
    labels = sorted({
        str(t["speaker"])
        for t in turns
        if t.get("speaker") and str(t["speaker"]).strip().lower() not in {"unknown", "overlap"}
    })
    if not labels:
        return {}
    sample = "\n".join(f"{t['speaker']}: {t['text']}" for t in turns[:40])
    template = _prompt("speaker_names_default", language)
    prompt = template.replace("{speakers}", ", ".join(labels)).replace("{transcript}", sample)
    budget = JsonRequestBudget()
    try:
        try:
            payload = budget.request(
                provider, prompt, schemas=(SPEAKER_NAMES_SCHEMA, ANY_OBJECT_SCHEMA)
            )
        except TypeError:
            payload = parse_json_response(provider.complete(prompt))
        if isinstance(payload, dict) and isinstance(payload.get("speakers"), list):
            result: dict[str, str] = {}
            for item in payload["speakers"]:
                if not isinstance(item, dict):
                    continue
                sid = str(item.get("id") or "").strip()
                name = item.get("name")
                if sid in labels and isinstance(name, str) and name.strip():
                    result[sid] = name.strip()
            return result
        raw_names = payload.get("names", payload) if isinstance(payload, dict) else {}
        if isinstance(raw_names, dict):
            return {
                str(k): str(v).strip()
                for k, v in raw_names.items()
                if str(k) in labels and isinstance(v, str) and v.strip()
            }
    except Exception:
        pass
    return {}


def build_article(
    transcript: Transcript,
    provider: LlamaProvider,
    settings: dict[str, Any],
    *,
    speaker_turns: list[dict[str, Any]] | None = None,
    parallel: int = 1,
) -> tuple[list[ArticleSection], dict[str, object]]:
    from concurrent.futures import ThreadPoolExecutor

    language = _prompt_language(transcript.language, str(settings["prompt_language"]))
    use_speakers = bool(speaker_turns)
    speaker_names: dict[str, str] = {}
    if use_speakers and speaker_turns:
        speaker_names = _identify_speaker_names(speaker_turns, provider, language)
    template = _prompt("article_speakers" if use_speakers else "article_default", language)
    chunks = _article_chunks(transcript.segments, int(settings["article_max_chars_chunk"]),
                             float(settings["article_chunk_seconds"]))

    def _process_chunk(
        chunk: list[Segment],
    ) -> tuple[list[ArticleSection], list[dict[str, object]]]:
        c_start, c_end = chunk[0].start, chunk[-1].end
        if use_speakers and speaker_turns:
            chunk_turns = [
                t for t in speaker_turns if t["end"] > c_start and t["start"] < c_end
            ]
            source = "\n".join(
                f"{speaker_names.get(t['speaker'], t['speaker'])}: {t['text']}"
                for t in chunk_turns
            ) or " ".join(segment.text for segment in chunk)
        else:
            source = " ".join(segment.text for segment in chunk)
        local_sections: list[ArticleSection] = []
        local_reports: list[dict[str, object]] = []
        for attempt in range(2):
            try:
                raw = provider.complete(template.replace("{transcript}", source))
            except Exception as exc:
                local_reports.append({"ok": False, "reasons": [str(exc)]})
                break
            parsed = parse_markdown_sections(raw)
            body = " ".join(paragraph for item in parsed for paragraph in item["paragraphs"])
            item_report = faithfulness_report(source, body, settings)
            if item_report["ok"] or attempt:
                local_reports.append(item_report)
                for item in parsed:
                    local_sections.append(
                        ArticleSection(
                            item["title"], tuple(item["paragraphs"]), c_start, c_end
                        )
                    )
                break
        return local_sections, local_reports

    if parallel > 1 and len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=min(parallel, len(chunks))) as pool:
            chunk_results = list(pool.map(_process_chunk, chunks))
    else:
        chunk_results = [_process_chunk(chunk) for chunk in chunks]

    sections: list[ArticleSection] = []
    reports: list[dict[str, object]] = []
    for local_sections, local_reports in chunk_results:
        sections.extend(local_sections)
        reports.extend(local_reports)
    report = {
        "schema_version": 1,
        "model": settings["model"],
        "used_speakers": use_speakers,
        "speaker_names": speaker_names,
        "chunks_total": len(chunks),
        "chunks_flagged": sum(not bool(item["ok"]) for item in reports),
        "sections": [section.to_dict() for section in sections],
        "faithfulness": reports,
    }
    return _merge_sections(sections), report


def _stem_words(text: str) -> set[str]:
    """Normalize and lightly stem significant words (Russian/English case tolerance)."""
    tokens = _normalized_words(text).split()
    significant = [word for word in tokens if len(word) >= 6]
    pool = significant if significant else tokens
    return {word[:5] if len(word) >= 6 else word for word in pool}


def faithfulness_report(
    source: str, edited: str, limits: dict[str, object] | None = None
) -> dict[str, object]:
    """Whether an article chunk was edited rather than rewritten (Forge's thresholds)."""
    limits = limits or {}

    def limit(name: str, default: float) -> float:
        return float(str(limits.get(f"article_{name}", default)))

    source_words = _stem_words(source)
    edited_words = _stem_words(edited)
    novel = len(edited_words - source_words) / len(edited_words) if edited_words else 0.0
    length = len(edited.strip()) / len(source.strip()) if source.strip() else 0.0
    coverage = len(source_words & edited_words) / len(source_words) if source_words else 1.0
    reasons: list[str] = []
    if novel > limit("max_novel_word_ratio", 0.15):
        reasons.append(f"new vocabulary exceeds {limit('max_novel_word_ratio', 0.15):.0%}")
    if length > limit("max_length_ratio", 1.15):
        reasons.append("text is longer than source")
    if (length < limit("min_length_ratio", 0.25)
            or coverage < limit("min_source_coverage", 0.45)):
        reasons.append("text is too abbreviated")
    if _DEGENERATION_RE.search(edited):
        reasons.append("repetition/degeneration loop detected")
    if _LEAKED_CONTROL_RE.search(edited):
        reasons.append("leaked model control tokens detected")
    return {
        "novel_word_ratio": round(novel, 4),
        "length_ratio": round(length, 4),
        "source_coverage": round(coverage, 4),
        "ok": not reasons,
        "reasons": reasons,
    }


class MarkdownSection(TypedDict):
    title: str
    paragraphs: list[str]


def parse_markdown_sections(text: str) -> list[MarkdownSection]:
    sections: list[MarkdownSection] = []
    title = ""
    paragraphs: list[str] = []
    current: list[str] = []
    for line in text.replace("```markdown", "").replace("```", "").splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            if paragraphs:
                sections.append({"title": title, "paragraphs": paragraphs})
            title, paragraphs = stripped[3:].strip(), []
        elif stripped:
            current.append(stripped)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    if paragraphs:
        sections.append({"title": title, "paragraphs": paragraphs})
    return sections


def render_article_markdown(title: str, sections: list[ArticleSection]) -> str:
    lines = [f"# {title}", ""]
    for section in sections:
        if section.title:
            lines.extend((f"## {section.title}", ""))
        for paragraph in section.paragraphs:
            lines.extend((paragraph, ""))
    return "\n".join(lines).rstrip() + "\n"


def _article_chunks(
    segments: list[Segment], maximum: int, seconds: float = 0.0
) -> list[list[Segment]]:
    """Article requests by characters and, with ``seconds``, by transcript time."""
    batches: list[list[Segment]] = []
    current: list[Segment] = []
    size = 0
    for segment in segments:
        if current and (size + len(segment.text) > max(500, maximum)
                        or 0 < seconds < segment.end - current[0].start):
            batches.append(current)
            current, size = [], 0
        current.append(segment)
        size += len(segment.text)
    if current:
        batches.append(current)
    return batches


def _merge_sections(sections: list[ArticleSection]) -> list[ArticleSection]:
    merged: list[ArticleSection] = []
    for section in sections:
        same_title = merged and merged[-1].title.casefold().strip(
            " ."
        ) == section.title.casefold().strip(" .")
        if same_title:
            previous = merged[-1]
            merged[-1] = ArticleSection(
                previous.title,
                previous.paragraphs + section.paragraphs,
                previous.start,
                section.end,
            )
        else:
            merged.append(section)
    return merged


def _prompt(name: str, language: str) -> str:
    root = files("studio.resources").joinpath("prompts")
    candidate = root.joinpath(language, f"{name}.txt")
    if not candidate.is_file():
        candidate = root.joinpath("ru", f"{name}.txt")
    return candidate.read_text(encoding="utf-8")


def _prompt_language(transcript_language: str, configured: str) -> str:
    if configured in {"ru", "en"}:
        return configured
    return "en" if transcript_language.lower().startswith("en") else "ru"


def _write_json(path: Path, data: dict[str, object]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
