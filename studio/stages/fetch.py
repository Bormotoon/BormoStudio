"""Fetch one YouTube URL into a Studio project without shell execution."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from studio.core.project import Project, stable_fingerprint
from studio.modules.cancellation import InstallationCancelled, run_cancellable
from studio.modules.manager import ModuleManager
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput


class FetchStage:
    id = "fetch"
    title = "YouTube fetch"
    after: tuple[str, ...] = ()
    gpu = GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        return [Requirement("module", "youtube", "download YouTube source media")]

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        fetch = settings.get("fetch", {})
        url = fetch.get("url") if isinstance(fetch, dict) else None
        return Decision.run({"url": url}) if url else Decision.skip("input is a local folder")

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        return stable_fingerprint("fetch-v1", settings.get("fetch", {}))

    def run(self, context: StageContext) -> StageOutput:
        fetch = context.settings.get("fetch", {})
        if not isinstance(fetch, dict) or not fetch.get("url"):
            raise ValueError("fetch.url is required")
        media, info = fetch_to_directory(
            str(fetch["url"]), context.work_dir / "fetch", options=yt_dlp_options(fetch)
        )
        return StageOutput((media, info))


def yt_dlp_options(conf: object) -> list[str]:
    """yt-dlp arguments for the `fetch` settings section."""
    conf = conf if isinstance(conf, dict) else {}
    options: list[str] = []
    height = int(conf.get("max_height", 0) or 0)
    if conf.get("download", "video") == "audio":
        options += ["--format", "bestaudio/best"]
    elif height:
        options += ["--format", f"bv*[height<={height}]+ba/b[height<={height}]/b"]
    if conf.get("cookies_file"):
        options += ["--cookies", str(conf["cookies_file"])]
    if "retries" in conf:
        options += ["--retries", str(int(conf["retries"]))]
    if conf.get("rate_limit"):
        options += ["--limit-rate", str(conf["rate_limit"])]
    return options


INCOMPLETE = ".fetch-incomplete"
_FALLBACK_CLIENTS = ("web_safari", "tv", "android")
_UNAVAILABLE_MARKERS = (
    "video unavailable",
    "requested format is not available",
    "no video formats found",
    "sign in to confirm",
)


def maybe_self_update_yt_dlp(self_update_days: int, state_dir: Path | None = None) -> bool:
    """Optionally run ``yt-dlp -U`` when older than ``self_update_days``."""
    import time

    if self_update_days <= 0:
        return False
    from platformdirs import user_state_dir

    from studio.core.names import APP

    root = state_dir or Path(user_state_dir(APP))
    root.mkdir(parents=True, exist_ok=True)
    marker = root / "yt-dlp-update.ts"
    now = time.time()
    if marker.is_file():
        try:
            last = float(marker.read_text(encoding="utf-8").strip())
            if now - last < self_update_days * 86400:
                return False
        except (OSError, ValueError):
            pass
    try:
        res = run_cancellable([*_yt_dlp_command(), "-U"], lambda: False, timeout=120)
        if res.returncode == 0:
            marker.write_text(f"{now:.0f}\n", encoding="utf-8")
            return True
    except (OSError, RuntimeError):
        pass
    return False


def _is_retryable_client_error(stderr: str) -> bool:
    lower = stderr.lower()
    return any(marker in lower for marker in _UNAVAILABLE_MARKERS)


def fetch_to_directory(
    url: str, destination: Path, cancelled: Callable[[], bool] = lambda: False,
    *, options: list[str] | None = None,
) -> tuple[Path, Path]:
    """Download one URL without executing a shell or overwriting local media.

    Cancellation stops yt-dlp mid-download and keeps its partial file; the
    marker records the URL so a later call for the same URL resumes it.
    """
    destination.mkdir(parents=True, exist_ok=True)
    (destination / INCOMPLETE).write_text(url + "\n", encoding="utf-8")
    output = destination / "source.%(ext)s"
    base_opts = list(options or [])

    def _build_cmd(extra: list[str]) -> list[str]:
        return [
            *_yt_dlp_command(),
            "--no-playlist",
            "--no-overwrites",
            "--continue",
            "--write-info-json",
            *base_opts,
            *extra,
            "--output",
            str(output),
            "--",
            url,
        ]

    try:
        result = run_cancellable(_build_cmd([]), cancelled)
        if result.returncode and _is_retryable_client_error(result.stderr):
            for client in _FALLBACK_CLIENTS:
                extra = ["--extractor-args", f"youtube:player_client={client}"]
                result = run_cancellable(_build_cmd(extra), cancelled)
                if not result.returncode or not _is_retryable_client_error(result.stderr):
                    break
    except InstallationCancelled:
        raise InstallationCancelled(
            "Download cancelled; the partial file is kept and the same command resumes it."
        ) from None
    if result.returncode:
        raise RuntimeError(f"yt-dlp failed: {result.stderr.strip()}")
    media = [
        path for path in destination.iterdir()
        if path.is_file() and not path.name.endswith((".info.json", ".part", ".ytdl"))
        and path.name != INCOMPLETE
    ]
    info = list(destination.glob("*.info.json"))
    if len(media) != 1 or len(info) != 1:
        raise RuntimeError("yt-dlp did not publish exactly one media and info file")
    (destination / INCOMPLETE).unlink()
    return media[0], info[0]


def resumable_fetch(destination: Path, url: str) -> bool:
    """Whether ``destination`` only holds an interrupted fetch of ``url``."""
    marker = destination / INCOMPLETE
    try:
        if marker.read_text(encoding="utf-8").strip() != url:
            return False
    except OSError:
        return False
    return all(
        path.is_file() and (path.name == INCOMPLETE or path.name.startswith("source."))
        for path in destination.iterdir()
    )


def completed_fetch(destination: Path, video_id: str) -> bool:
    """Whether ``destination`` holds a finished download of ``video_id`` whose
    project was never created (stopped between the download and discovery)."""
    if not destination.is_dir() or (destination / INCOMPLETE).exists():
        return False
    media = [path for path in destination.iterdir() if path.is_file()
             and path.name.startswith("source.") and not path.name.endswith(
                 (".info.json", ".part", ".ytdl"))]
    info = destination / "source.info.json"
    if len(media) != 1 or not info.is_file():
        return False
    try:
        return str(read_fetch_metadata(info).get("id")) == video_id
    except (OSError, ValueError):
        return False


def _yt_dlp_command() -> list[str]:
    manager = ModuleManager()
    if manager.installed("youtube"):
        return [str(manager.interpreter("youtube")), "-m", "yt_dlp"]
    return ["yt-dlp"]


def read_fetch_metadata(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("YouTube info JSON root must be an object")
    return value
