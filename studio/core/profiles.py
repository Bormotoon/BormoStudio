"""Show Profiles: reusable per-show settings and cross-project speaker voice memory."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from platformdirs import user_config_dir

from studio.core.names import APP
from studio.stages.speaker_identity import cosine


def profiles_dir(base_dir: Path | None = None) -> Path:
    """Return the directory storing show profiles and voice libraries."""
    return base_dir if base_dir is not None else Path(user_config_dir(APP)) / "profiles"


def slugify_profile(name: str) -> str:
    """Convert a show name into a safe filesystem slug (preserving Cyrillic/ASCII)."""
    cleaned = re.sub(r"[^\w\-]+", "-", name.strip(), flags=re.UNICODE).strip("-_").lower()
    if not cleaned or ".." in cleaned:
        raise ValueError(f"invalid profile name: {name!r}")
    return cleaned[:80]


def profile_path(slug: str, base_dir: Path | None = None) -> Path:
    safe = slugify_profile(slug)
    return profiles_dir(base_dir) / f"{safe}.yaml"


def voices_path(slug: str, base_dir: Path | None = None) -> Path:
    safe = slugify_profile(slug)
    return profiles_dir(base_dir) / f"{safe}.voices.json"


@dataclass(slots=True)
class ShowProfile:
    slug: str
    name: str
    settings: dict[str, Any] = field(default_factory=dict)
    speaker_cameras: dict[str, str] = field(default_factory=dict)
    updated_at: str = ""


@dataclass(slots=True)
class VoiceEntry:
    name: str
    embedding: list[float] = field(default_factory=list)
    mfcc: list[float] = field(default_factory=list)
    updated_at: str = ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def list_profiles(base_dir: Path | None = None) -> list[ShowProfile]:
    root = profiles_dir(base_dir)
    if not root.is_dir():
        return []
    result: list[ShowProfile] = []
    for item in sorted(root.glob("*.yaml")):
        try:
            result.append(load_profile(item.stem, base_dir=root))
        except (OSError, ValueError, yaml.YAMLError):
            continue
    return result


def load_profile(slug: str, base_dir: Path | None = None) -> ShowProfile:
    path = profile_path(slug, base_dir=base_dir)
    if not path.is_file():
        raise FileNotFoundError(f"show profile not found: {slug}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"invalid show profile YAML: {path}")
    settings = data.get("settings")
    cameras = data.get("speaker_cameras")
    return ShowProfile(
        slug=str(data.get("slug") or path.stem),
        name=str(data.get("name") or path.stem),
        settings=dict(settings) if isinstance(settings, dict) else {},
        speaker_cameras={
            str(k): str(v)
            for k, v in (cameras.items() if isinstance(cameras, dict) else ())
        },
        updated_at=str(data.get("updated_at") or ""),
    )


def save_profile(
    name: str,
    settings: Mapping[str, Any],
    *,
    speaker_cameras: Mapping[str, str] | None = None,
    slug: str | None = None,
    base_dir: Path | None = None,
) -> ShowProfile:
    safe_slug = slugify_profile(slug or name)
    target = profile_path(safe_slug, base_dir=base_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    profile = ShowProfile(
        slug=safe_slug,
        name=name.strip() or safe_slug,
        settings=dict(settings),
        speaker_cameras=dict(speaker_cameras or {}),
        updated_at=_now_iso(),
    )
    payload = {
        "slug": profile.slug,
        "name": profile.name,
        "updated_at": profile.updated_at,
        "speaker_cameras": profile.speaker_cameras,
        "settings": profile.settings,
    }
    tmp = target.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(target)
    return profile


def delete_profile(slug: str, base_dir: Path | None = None) -> bool:
    deleted = False
    for path in (profile_path(slug, base_dir=base_dir), voices_path(slug, base_dir=base_dir)):
        if path.is_file():
            path.unlink()
            deleted = True
    return deleted


def load_voices(slug: str, base_dir: Path | None = None) -> dict[str, VoiceEntry]:
    path = voices_path(slug, base_dir=base_dir)
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    voices: dict[str, VoiceEntry] = {}
    for name, payload in raw.items():
        if not isinstance(name, str) or not isinstance(payload, dict):
            continue
        emb = payload.get("embedding")
        mfcc = payload.get("mfcc")
        voices[name] = VoiceEntry(
            name=name,
            embedding=[float(x) for x in emb] if isinstance(emb, list) else [],
            mfcc=[float(x) for x in mfcc] if isinstance(mfcc, list) else [],
            updated_at=str(payload.get("updated_at") or ""),
        )
    return voices


def save_voices(
    slug: str, voices: Mapping[str, VoiceEntry], base_dir: Path | None = None
) -> Path:
    path = voices_path(slug, base_dir=base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        name: {
            "embedding": entry.embedding,
            "mfcc": entry.mfcc,
            "updated_at": entry.updated_at or _now_iso(),
        }
        for name, entry in voices.items()
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def enroll_voice(
    slug: str,
    name: str,
    *,
    embedding: np.ndarray | list[float] | None = None,
    mfcc: np.ndarray | list[float] | None = None,
    base_dir: Path | None = None,
) -> VoiceEntry:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("speaker name must not be empty")
    voices = load_voices(slug, base_dir=base_dir)
    existing = voices.get(clean_name)
    emb_list = (
        [float(x) for x in np.asarray(embedding, dtype=np.float64).ravel()]
        if embedding is not None
        else (existing.embedding if existing else [])
    )
    mfcc_list = (
        [float(x) for x in np.asarray(mfcc, dtype=np.float64).ravel()]
        if mfcc is not None
        else (existing.mfcc if existing else [])
    )
    entry = VoiceEntry(
        name=clean_name,
        embedding=emb_list,
        mfcc=mfcc_list,
        updated_at=_now_iso(),
    )
    voices[clean_name] = entry
    save_voices(slug, voices, base_dir=base_dir)
    return entry


def match_voice_to_profile(
    slug: str,
    *,
    embedding: np.ndarray | list[float] | None = None,
    mfcc: np.ndarray | list[float] | None = None,
    embedding_threshold: float = 0.5,
    mfcc_threshold: float = 0.9,
    base_dir: Path | None = None,
) -> tuple[str | None, float]:
    """Match a single voice vector against saved profile voices."""
    voices = load_voices(slug, base_dir=base_dir)
    if not voices:
        return None, 0.0
    best_name: str | None = None
    best_score = -1.0
    emb_arr = np.asarray(embedding, dtype=np.float64) if embedding is not None else None
    mfcc_arr = np.asarray(mfcc, dtype=np.float64) if mfcc is not None else None
    for name, entry in voices.items():
        if emb_arr is not None and entry.embedding and len(entry.embedding) == len(emb_arr):
            score = cosine(emb_arr, np.asarray(entry.embedding, dtype=np.float64))
            if score >= embedding_threshold and score > best_score:
                best_score = score
                best_name = name
        elif mfcc_arr is not None and entry.mfcc and len(entry.mfcc) == len(mfcc_arr):
            score = cosine(mfcc_arr, np.asarray(entry.mfcc, dtype=np.float64))
            if score >= mfcc_threshold and score > best_score:
                best_score = score
                best_name = name
    return best_name, max(0.0, best_score) if best_name is None else best_score


def match_tracks_to_profile(
    slug: str,
    signatures: Mapping[str, np.ndarray | None],
    *,
    threshold: float = 0.9,
    base_dir: Path | None = None,
) -> dict[str, tuple[str, float]]:
    """Assign unique saved speaker names to track IDs using greedy best-first cosine match."""
    voices = load_voices(slug, base_dir=base_dir)
    if not voices or not signatures:
        return {}
    candidates: list[tuple[float, str, str]] = []
    for track_id, sig in signatures.items():
        if sig is None:
            continue
        sig_arr = np.asarray(sig, dtype=np.float64).ravel()
        for name, entry in voices.items():
            if not entry.mfcc or len(entry.mfcc) != len(sig_arr):
                continue
            score = cosine(sig_arr, np.asarray(entry.mfcc, dtype=np.float64))
            if score >= threshold:
                candidates.append((score, track_id, name))
    candidates.sort(key=lambda item: item[0], reverse=True)
    assigned: dict[str, tuple[str, float]] = {}
    used_names: set[str] = set()
    for score, track_id, name in candidates:
        if track_id in assigned or name in used_names:
            continue
        assigned[track_id] = (name, round(score, 4))
        used_names.add(name)
    return assigned


def _deep_merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def apply_profile_to_settings(
    slug: str,
    base_settings: Mapping[str, Any],
    *,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Overlay a show profile's settings and speaker cameras onto ``base_settings``."""
    profile = load_profile(slug, base_dir=base_dir)
    merged = _deep_merge(dict(base_settings), profile.settings)
    if profile.speaker_cameras:
        prog = dict(merged.get("program", {})) if isinstance(merged.get("program"), dict) else {}
        cams = dict(prog.get("speaker_cameras", {}))
        cams.update(profile.speaker_cameras)
        prog["speaker_cameras"] = cams
        merged["program"] = prog
    speakers = dict(merged.get("speakers", {})) if isinstance(merged.get("speakers"), dict) else {}
    speakers["profile"] = profile.slug
    merged["speakers"] = speakers
    return merged
