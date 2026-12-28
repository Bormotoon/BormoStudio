"""Deterministic scenario detector ('Drop Anything') and one-button production presets."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".m2ts"})
AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"})
ALL_OUTPUT_KINDS = frozenset({"episode", "nle", "reels", "publish"})


@dataclass(frozen=True, slots=True)
class DetectedRecipe:
    id: str  # "audio_podcast" | "solo_video" | "multicam_studio"
    title_ru: str
    title_en: str
    video_count: int
    audio_count: int
    is_url: bool
    summary_ru: str
    summary_en: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title_ru": self.title_ru,
            "title_en": self.title_en,
            "video_count": self.video_count,
            "audio_count": self.audio_count,
            "is_url": self.is_url,
            "summary_ru": self.summary_ru,
            "summary_en": self.summary_en,
        }


def _iter_media_files(source_paths: Sequence[str | Path]) -> tuple[int, int, bool]:
    """Count video files, audio files, and whether a URL was supplied."""
    videos = 0
    audios = 0
    is_url = False
    for raw in source_paths:
        text = str(raw).strip()
        if not text:
            continue
        if text.startswith(("http://", "https://")):
            is_url = True
            continue
        path = Path(text)
        if path.is_file():
            suf = path.suffix.lower()
            if suf in VIDEO_EXTENSIONS:
                videos += 1
            elif suf in AUDIO_EXTENSIONS:
                audios += 1
        elif path.is_dir():
            for child in path.rglob("*"):
                if not child.is_file():
                    continue
                # Skip internal workspace / delivery folders.
                parts = {p.lower() for p in child.relative_to(path).parts}
                if "_studio" in parts or "ready" in parts or ".staging" in parts:
                    continue
                suf = child.suffix.lower()
                if suf in VIDEO_EXTENSIONS:
                    videos += 1
                elif suf in AUDIO_EXTENSIONS:
                    audios += 1
    return videos, audios, is_url


def detect_recipe(source_paths: Sequence[str | Path]) -> DetectedRecipe:
    """Detect the best production recipe for the supplied files, folder, or URL."""
    videos, audios, is_url = _iter_media_files(source_paths)
    if videos >= 2 or (videos >= 1 and audios >= 1):
        return DetectedRecipe(
            id="multicam_studio",
            title_ru="Подкаст-студия (Мультикам)",
            title_en="Podcast Studio (Multicam)",
            video_count=videos,
            audio_count=audios,
            is_url=is_url,
            summary_ru=(
                f"Найдено: {videos} видео, {audios} аудио → синк, Crossgate, "
                "мастеринг, NLE, Reels, публикация и READY/"
            ),
            summary_en=(
                f"Detected: {videos} video(s), {audios} audio(s) → sync, Crossgate, "
                "mastering, NLE, Reels, publish pack & READY/"
            ),
        )
    if videos == 0 and audios >= 1:
        return DetectedRecipe(
            id="audio_podcast",
            title_ru="Аудио-подкаст",
            title_en="Audio Podcast",
            video_count=0,
            audio_count=audios,
            is_url=is_url,
            summary_ru=(
                f"Найдено: {audios} аудио → Broadcast Sound (-16 LUFS), монтаж, "
                "аудиограммы 9:16, статья, публикация и READY/"
            ),
            summary_en=(
                f"Detected: {audios} audio file(s) → Broadcast Sound (-16 LUFS), roughcut, "
                "9:16 audiograms, article, publish pack & READY/"
            ),
        )
    return DetectedRecipe(
        id="solo_video",
        title_ru="Соло-видео / Интервью" if not is_url else "Онлайн-видео по ссылке",
        title_en="Solo Video / Interview" if not is_url else "Online Video URL",
        video_count=videos,
        audio_count=audios,
        is_url=is_url,
        summary_ru=(
            "Найдено: 1 видео / URL → мастеринг (-14 LUFS), монтаж, NLE, "
            "Reels 9:16, публикация и READY/"
        ),
        summary_en=(
            "Detected: 1 video / URL → mastering (-14 LUFS), roughcut, NLE, "
            "9:16 Reels, publish pack & READY/"
        ),
    )


def parse_only_outputs(raw: str | None) -> frozenset[str]:
    """Parse ``--only-outputs episode,nle,reels,publish`` into a validated set."""
    if not raw or not raw.strip():
        return ALL_OUTPUT_KINDS
    selected = {part.strip().lower() for part in raw.split(",") if part.strip()}
    unknown = selected - ALL_OUTPUT_KINDS
    if unknown:
        raise ValueError(
            f"unknown output kinds: {sorted(unknown)}; expected {sorted(ALL_OUTPUT_KINDS)}"
        )
    return frozenset(selected)


def recipe_settings_overlay(
    recipe: DetectedRecipe,
    *,
    only_outputs: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build a complete, cohesive settings overlay for a one-button production run."""
    want = frozenset(only_outputs) if only_outputs is not None else ALL_OUTPUT_KINDS
    want_episode = "episode" in want
    want_nle = "nle" in want
    want_reels = "reels" in want
    want_publish = "publish" in want

    if recipe.id == "audio_podcast":
        from studio.stages import speaker_backend

        return {
            "sync": {"mode": "auto", "crossgate": "auto"},
            "speakers": {"method": "pyannote" if speaker_backend.is_available() else "off"},
            "roughcut": {"enabled": False},
            "program": {
                "enabled": False,
                "audio_master": "podcast",
                "loudness_lufs": -16.0,
            },
            "export": {"targets": ["fcpxml"] if want_nle else []},
            "reels": {
                "enabled": want_reels,
                "render": False,
                "layout": "audiogram",
                "framing": "crop",
                "tracking": False,
                "burn_subtitles": want_reels,
                "loudness_lufs": -16.0,
            },
            "text": {"proofread": want_publish, "article": want_publish},
            "publish": {"enabled": want_publish, "thumbnails": False},
            "deliver": {"enabled": True},
        }

    if recipe.id == "multicam_studio":
        return {
            "sync": {"mode": "auto", "crossgate": "auto", "master_wav": True},
            "speakers": {"method": "auto"},
            "roughcut": {"enabled": True},
            "program": {
                "enabled": want_episode,
                "audio_master": "broadcast",
                "loudness_lufs": -14.0,
                "hdr_to_sdr": "auto",
            },
            "export": {"targets": ["multicam", "xmeml", "otio"] if want_nle else []},
            "reels": {
                "enabled": want_reels,
                "render": want_reels,
                "framing": "crop",
                "burn_subtitles": want_reels,
                "loudness_lufs": -14.0,
            },
            "text": {"proofread": want_publish, "article": want_publish},
            "publish": {"enabled": want_publish, "thumbnails": True},
            "deliver": {"enabled": True},
        }

    # solo_video
    return {
        "sync": {"mode": "camera"},
        "roughcut": {"enabled": True},
        "program": {
            "enabled": want_episode,
            "audio_master": "broadcast",
            "loudness_lufs": -14.0,
            "hdr_to_sdr": "auto",
        },
        "export": {"targets": ["fcpxml", "xmeml"] if want_nle else []},
        "reels": {
            "enabled": want_reels,
            "render": want_reels,
            "framing": "crop",
            "burn_subtitles": want_reels,
            "loudness_lufs": -14.0,
        },
        "text": {"proofread": want_publish, "article": want_publish},
        "publish": {"enabled": want_publish, "thumbnails": True},
        "deliver": {"enabled": True},
    }
