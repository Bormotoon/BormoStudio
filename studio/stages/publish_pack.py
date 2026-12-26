"""Unified publish pack stage: YouTube SEO, chapters, show notes, social posts, thumbnails."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from studio.core.project import AssetRole, Project, stable_fingerprint
from studio.core.settings import fingerprint_view
from studio.core.thumbnails import extract_thumbnails
from studio.core.transcript import Transcript
from studio.llm.schemas import PUBLISH_PACK_FALLBACK_SCHEMA, PUBLISH_PACK_SCHEMA
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput


def format_timestamp(seconds: float) -> str:
    """Format seconds as ``MM:SS`` or ``HH:MM:SS`` for YouTube chapters."""
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def normalize_chapters(
    raw_chapters: Sequence[dict[str, Any]],
    duration_s: float,
    *,
    min_gap_s: float = 10.0,
    default_intro: str = "Intro",
) -> list[dict[str, Any]]:
    """Keep valid, strictly increasing chapters within ``[0, duration_s]``, starting at 0."""
    dur = max(0.0, float(duration_s))
    cleaned: list[tuple[float, str]] = []
    for item in raw_chapters:
        if not isinstance(item, dict):
            continue
        raw_start = item.get("start_s")
        raw_title = str(item.get("title") or "").strip()
        if not raw_title or isinstance(raw_start, bool):
            continue
        try:
            start = float(raw_start)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if not math.isfinite(start) or start < 0.0 or (dur > 0 and start >= dur):
            continue
        cleaned.append((start, raw_title[:100]))

    cleaned.sort(key=lambda pair: pair[0])
    result: list[dict[str, Any]] = []
    for start, title in cleaned:
        if not result:
            result.append({"start_s": 0.0, "timestamp": "00:00", "title": title})
            continue
        if start - float(result[-1]["start_s"]) < min_gap_s:
            continue
        result.append({
            "start_s": round(start, 2),
            "timestamp": format_timestamp(start),
            "title": title,
        })
    if not result:
        result.append({"start_s": 0.0, "timestamp": "00:00", "title": default_intro})
    return result


def build_youtube_chapters_txt(chapters: Sequence[dict[str, Any]]) -> str:
    """Format chapters for direct pasting into a YouTube description."""
    return "\n".join(f"{item['timestamp']} {item['title']}" for item in chapters) + "\n"


def build_markdown(pack: dict[str, Any]) -> str:
    """Render a copy-paste friendly ``publish_pack.md`` summary."""
    lines: list[str] = ["# Publish Pack", ""]
    titles = pack.get("titles") or []
    if titles:
        lines.append("## Titles")
        for idx, title in enumerate(titles, 1):
            lines.append(f"{idx}. {title}")
        lines.append("")
    desc = str(pack.get("description") or "").strip()
    if desc:
        lines.extend(["## Description", "", desc, ""])
    chapters = pack.get("chapters") or []
    if chapters:
        lines.append("## YouTube Chapters")
        for ch in chapters:
            lines.append(f"- `{ch['timestamp']}` {ch['title']}")
        lines.append("")
    tags = pack.get("tags") or []
    if tags:
        lines.extend(["## Tags", "", ", ".join(str(t) for t in tags), ""])
    notes = pack.get("show_notes") or []
    if notes:
        lines.append("## Show Notes")
        for item in notes:
            lines.append(f"- {item}")
        lines.append("")
    mentions = pack.get("mentions") or []
    if mentions:
        lines.append("## Mentions & Resources")
        for item in mentions:
            lines.append(f"- {item}")
        lines.append("")
    posts = pack.get("posts") or {}
    if isinstance(posts, dict) and any(str(v).strip() for v in posts.values()):
        lines.append("## Social Posts")
        for channel, label in (
            ("telegram", "Telegram"),
            ("vk", "VK"),
            ("x_threads", "X / Threads"),
            ("newsletter", "Newsletter"),
        ):
            body = str(posts.get(channel) or "").strip()
            if body:
                lines.extend([f"### {label}", "", body, ""])
    thumbs = pack.get("thumbnails") or []
    if thumbs:
        lines.append("## Thumbnails")
        for th in thumbs:
            lines.append(
                f"- `thumbnails/{th['file']}` (t={th['at_s']}s, sharpness={th['sharpness']})"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _load_prompt(lang: str) -> str:
    code = "en" if lang.lower().startswith("en") else "ru"
    return (
        files("studio.resources") / "prompts" / code / "publish_pack_default.txt"
    ).read_text(encoding="utf-8")


def _select_transcript_path(project: Project) -> tuple[Path | None, str]:
    # Prefer edited transcript so YouTube chapters match the final rendered program.mp4.
    for key in ("edited", "proofread", "timeline"):
        path = project.transcripts.get(key)
        if path is not None and path.is_file():
            return path, key
    return None, ""


def _pick_thumbnail_video(project: Project) -> Path | None:
    prog = next(iter(project.outputs.get("program", ())), None)
    if prog is not None and prog.is_file():
        return prog
    for asset in project.assets:
        if asset.role is AssetRole.CAMERA:
            candidate = project.source_dir / asset.path
            if candidate.is_file():
                return candidate
    return None


def _load_moments(project: Project) -> list[dict[str, Any]]:
    for path in project.outputs.get("reels", ()):
        if path.name == "moments.json" and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [m for m in data if isinstance(m, dict)]
            except (OSError, ValueError):
                return []
    return []


def _fallback_pack(
    transcript: Transcript,
    moments: Sequence[dict[str, Any]],
    lang: str,
) -> dict[str, Any]:
    intro = "Вступление" if not lang.lower().startswith("en") else "Intro"
    raw_chapters: list[dict[str, Any]] = []
    if moments:
        for m in moments[:12]:
            raw_chapters.append({
                "start_s": float(m.get("start", 0.0)),
                "title": str(m.get("title") or m.get("hook") or "").strip(),
            })
    chapters = normalize_chapters(raw_chapters, transcript.duration, default_intro=intro)
    return {
        "titles": [str(m.get("title")) for m in moments[:5] if m.get("title")],
        "description": "",
        "chapters": chapters,
        "tags": [],
        "show_notes": [],
        "mentions": [],
        "posts": {"telegram": "", "vk": "", "x_threads": "", "newsletter": ""},
        "llm_status": "fallback",
    }


def _call_llm_publish_pack(
    context: StageContext,
    transcript: Transcript,
    moments: Sequence[dict[str, Any]],
    lang: str,
) -> dict[str, Any]:
    from studio.llm.providers import LlamaProvider, parse_json_response
    from studio.llm.roles import role_provider

    provider = role_provider(
        context.settings,
        "text",
        "article",
        context.project.work_dir / "cache" / "llm",
        LlamaProvider,
    )
    template = _load_prompt(lang)
    moments_summary = "\n".join(
        f"- {format_timestamp(float(m.get('start', 0.0)))} {m.get('title', '')}"
        for m in moments[:15]
    ) or "(none)"
    lines = [
        f"[{format_timestamp(seg.start)}] {seg.text}"
        for seg in transcript.segments
        if seg.text.strip()
    ]
    excerpt = "\n".join(lines)[:16000]
    prompt = template.format(
        duration_s=round(transcript.duration, 1),
        language=lang,
        moments_summary=moments_summary,
        transcript=excerpt,
    )
    raw = provider.complete(
        prompt, schemas=(PUBLISH_PACK_SCHEMA, PUBLISH_PACK_FALLBACK_SCHEMA)
    )
    parsed = parse_json_response(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, dict):
        raise RuntimeError("LLM returned no valid JSON object for publish_pack")
    return parsed


def _conf(settings: dict[str, Any]) -> dict[str, Any]:
    raw = settings.get("publish", {})
    return raw if isinstance(raw, dict) else {}


class PublishPackStage:
    id = "publish_pack"
    title = "Publish pack"
    after: tuple[str, ...] = ("timeline", "text", "program", "reels")
    optional_after: tuple[str, ...] = ("text", "program", "reels")
    settings_keys: tuple[str, ...] = (
        "publish",
        "llm.managed",
        "llm.model_path",
        "llm.roles",
        "text.base_url",
        "text.model",
        "program.hdr_to_sdr",
    )
    gpu = GpuUse.NONE

    def effective_gpu(self, settings: dict[str, Any]) -> GpuUse:
        conf = _conf(settings)
        if conf.get("enabled", False) and (
            conf.get("chapters", True) or conf.get("social_posts", True)
        ):
            return GpuUse.LLM
        return GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        conf = _conf(settings)
        reqs: list[Requirement] = []
        if conf.get("thumbnails", True):
            reqs.append(Requirement("binary", "ffmpeg", "extract episode thumbnails"))
        return reqs

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        if not _conf(settings).get("enabled", False):
            return Decision.skip("publish pack is disabled")
        path, _key = _select_transcript_path(project)
        if path is None:
            return Decision.blocked("no transcript is available", "run timeline")
        return Decision.run({})

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        t_path, t_key = _select_transcript_path(project)
        t_text = t_path.read_text(encoding="utf-8") if t_path is not None else ""
        video = _pick_thumbnail_video(project)
        return stable_fingerprint(
            "publish-pack-v1",
            fingerprint_view("publish", _conf(settings)),
            t_key,
            t_text,
            str(video) if video else "",
            [str(p) for p in project.outputs.get("reels", ()) if p.name == "moments.json"],
        )

    def run(self, context: StageContext) -> StageOutput:
        conf = _conf(context.settings)
        t_path, t_key = _select_transcript_path(context.project)
        if t_path is None:
            raise ValueError("no transcript is available for publish_pack")
        transcript = Transcript.load(t_path)
        moments = _load_moments(context.project)

        req_lang = str(conf.get("prompt_language", "auto"))
        lang = transcript.language if req_lang == "auto" else req_lang
        intro = "Вступление" if not lang.lower().startswith("en") else "Intro"

        warnings: list[str] = []
        context.progress(0.1, "building publish pack metadata")
        pack: dict[str, Any]
        if conf.get("chapters", True) or conf.get("social_posts", True):
            try:
                raw_pack = _call_llm_publish_pack(context, transcript, moments, lang)
                pack = {
                    "titles": [
                        str(t).strip() for t in raw_pack.get("titles", []) if str(t).strip()
                    ],
                    "description": str(raw_pack.get("description") or "").strip(),
                    "chapters": normalize_chapters(
                        raw_pack.get("chapters", []), transcript.duration, default_intro=intro
                    ),
                    "tags": [str(t).strip().lstrip("#") for t in raw_pack.get("tags", [])
                             if str(t).strip()],
                    "show_notes": [str(s).strip() for s in raw_pack.get("show_notes", [])
                                   if str(s).strip()],
                    "mentions": [str(m).strip() for m in raw_pack.get("mentions", [])
                                 if str(m).strip()],
                    "posts": raw_pack.get("posts") if isinstance(raw_pack.get("posts"), dict)
                    else {"telegram": "", "vk": "", "x_threads": "", "newsletter": ""},
                    "llm_status": "ok",
                }
            except Exception as exc:
                warnings.append(f"publish_pack LLM unavailable, used fallback: {exc}")
                pack = _fallback_pack(transcript, moments, lang)
        else:
            pack = _fallback_pack(transcript, moments, lang)

        pack["transcript_source"] = t_key
        pack["duration_s"] = round(transcript.duration, 2)
        prog_report_path = next(iter(context.project.outputs.get("program_report", ())), None)
        if prog_report_path is not None and prog_report_path.is_file():
            try:
                prog_report = json.loads(prog_report_path.read_text(encoding="utf-8"))
                cold_open_info = prog_report.get("cold_open")
                if isinstance(cold_open_info, dict) and float(
                    cold_open_info.get("duration_s", 0.0)
                ) > 0:
                    co_dur = float(cold_open_info["duration_s"])
                    teaser_label = "Cold Open" if lang.lower().startswith("en") else "Тизер"
                    shifted = [
                        {
                            "start_s": round(
                                (co_dur if float(ch["start_s"]) == 0.0 else float(ch["start_s"])),
                                2,
                            ),
                            "title": ch["title"],
                        }
                        for ch in pack.get("chapters", [])
                        if float(ch["start_s"]) == 0.0 or float(ch["start_s"]) >= co_dur
                    ]
                    pack["chapters"] = normalize_chapters(
                        [{"start_s": 0.0, "title": teaser_label}, *shifted],
                        transcript.duration,
                        min_gap_s=1.0,
                        default_intro=teaser_label,
                    )
            except (OSError, ValueError, TypeError):
                warnings.append("could not read program_report for Cold Open chapter shift")

        stage_dir = context.work_dir / "stages" / "publish_pack"
        stage_dir.mkdir(parents=True, exist_ok=True)
        artifacts: list[Path] = []

        thumbnails_meta: list[dict[str, Any]] = []
        if conf.get("thumbnails", True):
            video = _pick_thumbnail_video(context.project)
            if video is not None:
                context.progress(0.6, "scoring episode thumbnails")
                prog_cfg = context.settings.get("program", {})
                hdr_mode = (
                    str(prog_cfg.get("hdr_to_sdr", "auto"))
                    if isinstance(prog_cfg, dict)
                    else "auto"
                )
                candidates_s = [float(m.get("start", 0.0)) + 0.5 for m in moments] or None
                thumb_dir = stage_dir / "thumbnails"
                thumbnails_meta = extract_thumbnails(
                    video,
                    thumb_dir,
                    count=int(conf.get("thumbnail_count", 8)),
                    candidates_s=candidates_s,
                    hdr_to_sdr=hdr_mode,
                )
                artifacts.extend(thumb_dir / item["file"] for item in thumbnails_meta)
            else:
                warnings.append("no video source available for episode thumbnails")
        pack["thumbnails"] = thumbnails_meta

        json_path = stage_dir / "publish_pack.json"
        md_path = stage_dir / "publish_pack.md"
        chapters_path = stage_dir / "youtube_chapters.txt"
        json_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        md_path.write_text(build_markdown(pack), encoding="utf-8")
        chapters_path.write_text(build_youtube_chapters_txt(pack["chapters"]), encoding="utf-8")
        artifacts = [json_path, md_path, chapters_path, *artifacts]

        context.progress(1.0, "publish pack complete")
        return StageOutput(
            tuple(artifacts),
            {"outputs": {**context.project.outputs, "publish_pack": artifacts}},
            warnings=tuple(warnings),
        )
