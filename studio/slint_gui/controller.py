"""Slint desktop controller wired to BormoStudio settings, batch queue, LLM discovery, and CLI."""

from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path
from typing import Any

import slint
import yaml

from studio.core.ffmpeg_select import choose_ffmpeg
from studio.core.launch import python_command
from studio.core.proc import (
    attach_windows_memory_limit,
    child_death_and_nice_preexec,
    cpu_quota_command,
    gpu_device_env,
    low_io_priority_command,
    stop_systemd_scope,
    terminate_process_tree,
)
from studio.core.project import Project
from studio.core.settings import Settings, load_settings
from studio.core.settings_schema import SECTIONS
from studio.core.settings_store import save_settings
from studio.llm.discovery import DiscoveryReport, discover_environment
from studio.slint_gui.i18n import get_strings, load_ui_prefs, save_ui_prefs
from studio.slint_gui.preview_timeline import (
    PreviewClip,
    add_track,
    analyze_source_folder,
    clear_preliminary_order,
    format_duration_short,
    format_timestamp_short,
    load_extra_tracks,
    move_clip_to_track,
    probe_clip_durations,
    recompute_layout,
    rename_track,
    save_preliminary_order,
)
from studio.stages import sync_enhance

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".m2ts"})
AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"})
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


@dataclass
class BatchEntry:
    name: str
    source_path: Path
    workspace: Path
    status: str = "pending"  # "pending" | "running" | "done" | "error"


def prepare_single_video_source(media_file: Path) -> Path:
    """Return a BormoStudio workspace folder for a single video/audio file."""
    media_file = media_file.resolve()
    parent = media_file.parent
    siblings = [
        item
        for item in parent.iterdir()
        if item.is_file() and item.suffix.lower() in MEDIA_EXTENSIONS
    ]
    if len(siblings) == 1 and siblings[0].resolve() == media_file:
        return parent
    workspace = parent / f"{media_file.stem}_bormostudio"
    workspace.mkdir(parents=True, exist_ok=True)
    target = workspace / media_file.name
    if not target.exists():
        try:
            os.symlink(media_file, target)
        except OSError:
            target.write_bytes(media_file.read_bytes())
    return workspace


def count_media(folder: Path) -> tuple[int, int]:
    """Quick count of (video_files, audio_files) up to depth 2."""
    videos = audios = 0
    if not folder.is_dir():
        return 0, 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "_studio"]
        rel = Path(root).relative_to(folder)
        if len(rel.parts) > 2:
            dirs.clear()
            continue
        for name in files:
            ext = Path(name).suffix.lower()
            if ext in VIDEO_EXTENSIONS:
                videos += 1
            elif ext in AUDIO_EXTENSIONS:
                audios += 1
    return videos, audios


def _pick_native_paths(*, select_folder: bool, multiple: bool = False) -> list[str]:
    """Run a native Linux file/folder dialog via zenity or kdialog."""
    zenity = shutil.which("zenity")
    if zenity:
        cmd = [zenity, "--file-selection"]
        if select_folder:
            cmd.extend(["--directory", "--title=Select folder"])
        else:
            media_filter = (
                "--file-filter=Video & Audio | "
                "*.mp4 *.mov *.mkv *.webm *.m4v *.avi *.mts *.wav *.mp3 *.m4a *.flac"
            )
            cmd.extend([
                "--title=Select video / audio files",
                media_filter,
                "--file-filter=All | *",
            ])
            if multiple:
                cmd.extend(["--multiple", "--separator=\n"])
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode == 0 and res.stdout.strip():
            return [line.strip() for line in res.stdout.splitlines() if line.strip()]
        return []

    kdialog = shutil.which("kdialog")
    if kdialog:
        flag = "--getexistingdirectory" if select_folder else "--getopenfilename"
        cmd = [kdialog, flag, str(Path.home())]
        if multiple and not select_folder:
            cmd.append("--multiple")
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode == 0 and res.stdout.strip():
            return [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return []


def _format_setting_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _parse_setting_value(raw: str, current: Any) -> Any:
    text = raw.strip()
    if current is None and text == "":
        return None
    if isinstance(current, bool):
        return text.lower() in {"1", "true", "yes", "on", "да"}
    if isinstance(current, int):
        return int(text) if text else 0
    if isinstance(current, float):
        return float(text) if text else 0.0
    if isinstance(current, (list, dict)):
        if not text:
            return [] if isinstance(current, list) else {}
        return yaml.safe_load(text)
    if text == "" and current is None:
        return None
    return text


class StudioController:
    """Bridges the Slint UI with BormoStudio settings, batch queue, LLM discovery, and CLI."""

    def __init__(
        self,
        ui_module: Any,
        window: Any,
        prefs_path: Path | None = None,
    ) -> None:
        self.ui = ui_module
        self.window = window
        self._prefs_path = prefs_path
        self.prefs = load_ui_prefs(prefs_path)
        self._preview_clips: list[PreviewClip] = []
        self._preview_extra_tracks: list[tuple[str, str]] = []  # (role, track_name)
        self._repo_root = Path(__file__).resolve().parents[2]
        self._pending_jobs = 0
        self._stage_started_at: float | None = None
        self._last_error_lines: list[str] = []

        # Active project / batch queue state
        self.source: Path | None = None
        self.batch_queue: list[BatchEntry] = []
        self._active_batch_idx: int = -1
        self._batch_results: list[str] = []

        # Subprocess & async event pump (0 timers when idle)
        self._proc: subprocess.Popen[str] | None = None
        self._proc_unit: str | None = None
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._poll_timer = slint.Timer()
        self._stage_titles: dict[str, str] | None = None

        # Full settings cache
        self._all_settings_defaults = Settings()
        self._project_settings = Settings()
        self._edited_settings: dict[str, Any] = {}
        self._discovery: DiscoveryReport | None = None

        # Apply persisted UI preferences
        self.window.dark_mode = bool(self.prefs.get("dark_mode", False))
        self.window.ui_scale = float(self.prefs.get("scale", 1.0))
        self.window.advanced_mode = bool(self.prefs.get("advanced_mode", False))
        self.window.show_onboarding = not bool(self.prefs.get("onboarding_done", False))
        self._apply_language(str(self.prefs.get("lang", "ru")))

        # Populate section names for All Settings screen
        self.window.settings_sections = slint.ListModel([sec.title for sec in SECTIONS])

        # Wire UI callbacks
        self.window.language_changed = self._on_language_changed
        self.window.prefs_changed = self._save_prefs
        self.window.finish_onboarding = self._finish_onboarding
        self.window.start_onboarding = self._start_onboarding
        self.window.choose_video_files = lambda: self._open_dialog(
            select_folder=False, multiple=True
        )
        self.window.choose_folder = lambda: self._open_dialog(select_folder=True, multiple=False)
        self.window.apply_manual_path = self._apply_manual_path
        self.window.remove_queue_item = self._remove_queue_item
        self.window.clear_queue = self._clear_queue
        self.window.refresh_summary = self._update_summary
        self.window.start_processing = self._start_processing
        self.window.cancel_processing = self._cancel_processing
        self.window.reset_to_wizard = self._reset_to_wizard
        self.window.open_export_folder = self._open_export_folder
        self.window.rescan_llm = self._rescan_llm_async
        self.window.select_endpoint = self._select_endpoint
        self.window.select_gguf = self._select_gguf
        self.window.save_custom_llm = self._save_custom_llm
        self.window.install_model = self._install_model
        self.window.filter_settings = self._filter_settings
        self.window.update_setting_bool = self._update_setting_bool
        self.window.update_setting_text = self._update_setting_text
        self.window.save_all_settings = self._save_all_settings
        self.window.reset_all_settings = self._reset_all_settings
        self.window.pack_drag_clip = self._pack_drag_clip
        self.window.unpack_drag_clip = self._unpack_drag_clip
        self.window.preview_drop_clip = self._preview_drop_clip
        self.window.preview_add_track = self._preview_add_track
        self.window.preview_rename_track = self._preview_rename_track
        self.window.preview_reset_order = self._preview_reset_order

        # Initial lightweight discovery in background so startup stays instant
        atexit.register(self.cleanup)
        self._refresh_enhance_availability()
        self._refresh_llm_summary_label()
        self._update_summary()
        self._rescan_llm_async()

    # ------------------------------------------------------------------
    # Localization (RU / EN) & Preferences
    # ------------------------------------------------------------------

    def _apply_language(self, lang: str) -> None:
        code = "en" if lang == "en" else "ru"
        self.prefs["lang"] = code
        strings = get_strings(code)
        i18n = self.window.I18n
        i18n.lang = code
        for key, value in strings.items():
            if hasattr(i18n, key):
                setattr(i18n, key, value)
        self._sync_queue_model()
        self._refresh_enhance_availability()
        self._render_preview_timeline()
        self._update_summary()

    def _on_language_changed(self, lang: str) -> None:
        self._apply_language(lang)
        self._save_prefs()

    def _save_prefs(self) -> None:
        self.prefs["dark_mode"] = bool(self.window.dark_mode)
        self.prefs["scale"] = round(float(self.window.ui_scale), 2)
        self.prefs["advanced_mode"] = bool(self.window.advanced_mode)
        save_ui_prefs(self.prefs, self._prefs_path)

    def _finish_onboarding(self) -> None:
        self.window.show_onboarding = False
        self.prefs["onboarding_done"] = True
        self._save_prefs()

    def _start_onboarding(self) -> None:
        self.window.onboarding_step = 0
        self.window.show_onboarding = True
        self._rescan_llm_async()

    # ------------------------------------------------------------------
    # Event Pump (runs ONLY while a background thread/process is active)
    # ------------------------------------------------------------------

    def _start_polling(self) -> None:
        if not self._poll_timer.running:
            self._poll_timer.start(
                slint.TimerMode.Repeated,
                timedelta(milliseconds=60),
                self._drain_events,
            )

    def _maybe_stop_polling(self) -> None:
        if (
            self._proc is None
            and self._pending_jobs <= 0
            and self._events.empty()
            and self._poll_timer.running
        ):
            self._poll_timer.stop()

    def _drain_events(self) -> None:
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "job_done":
                self._pending_jobs = max(0, self._pending_jobs - 1)
            elif kind == "picked_paths":
                for p in payload:
                    self._apply_manual_path(p)
            elif kind == "preview_durations":
                folder, probed = payload
                if self.source == folder and isinstance(probed, dict):
                    updated = False
                    for clip in self._preview_clips:
                        hit = probed.get(clip.rel_path)
                        if hit is None:
                            continue
                        dur, rec_at = hit
                        if dur > 0 and dur != clip.duration_s:
                            clip.duration_s = dur
                            updated = True
                        if rec_at and rec_at != clip.recorded_at:
                            clip.recorded_at = rec_at
                            updated = True
                    if updated:
                        self._render_preview_timeline()
            elif kind == "discovery":
                self._apply_discovery_report(payload)
            elif kind == "log":
                cur = str(self.window.work_log)
                self.window.work_log = (cur + payload)[-16000:]
                for line in str(payload).splitlines():
                    stripped = line.strip()
                    if stripped:
                        self._last_error_lines.append(stripped)
                if len(self._last_error_lines) > 12:
                    self._last_error_lines = self._last_error_lines[-12:]
            elif kind == "stage_event":
                self._handle_stage_event(payload)
            elif kind == "model_progress":
                self._handle_model_event(payload)
            elif kind == "done":
                self._on_process_finished(int(payload["code"]), str(payload["kind"]))
        if self._proc is not None and self._stage_started_at is not None:
            self._update_eta_label()
        self._maybe_stop_polling()

    # ------------------------------------------------------------------
    # Media Selection & Batch Video Queue
    # ------------------------------------------------------------------

    def _open_dialog(self, *, select_folder: bool, multiple: bool) -> None:
        self._pending_jobs += 1
        self._start_polling()

        def worker() -> None:
            try:
                picked = _pick_native_paths(select_folder=select_folder, multiple=multiple)
                if picked:
                    self._events.put(("picked_paths", picked))
            finally:
                self._events.put(("job_done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _status_label(self, status: str) -> str:
        is_en = self.prefs.get("lang") == "en"
        mapping = {
            "pending": "Queued" if is_en else "В очереди",
            "running": "Processing…" if is_en else "В работе…",
            "done": "Done" if is_en else "Готово",
            "error": "Error" if is_en else "Ошибка",
        }
        return mapping.get(status, status)

    def _sync_queue_model(self) -> None:
        rows = [
            self.ui.QueueItem(
                name=entry.name,
                path=str(entry.source_path),
                status=entry.status,
                status_label=self._status_label(entry.status),
            )
            for entry in self.batch_queue
        ]
        self.window.queue_items = slint.ListModel(rows)
        if str(self.window.mode) == "clips":
            self.window.has_source = len(self.batch_queue) > 0
            if self.batch_queue:
                is_en = self.prefs.get("lang") == "en"
                n = len(self.batch_queue)
                self.window.source_meta = (
                    f"{n} video(s) in queue" if is_en else f"В очереди видео: {n}"
                )
            else:
                self.window.source_meta = ""
        else:
            self.window.has_source = self.source is not None

    def _apply_manual_path(self, raw: str) -> None:
        text = raw.strip().strip('"').strip("'")
        if not text:
            return
        path = Path(text).expanduser()
        if not path.exists():
            is_en = self.prefs.get("lang") == "en"
            self.window.status_hint = (
                f"Path not found: {path}" if is_en else f"Путь не найден: {path}"
            )
            return
        self.window.status_hint = ""
        self.window.manual_path_input = ""

        if str(self.window.mode) == "clips":
            if path.is_file():
                self._add_clip_file(path)
            elif path.is_dir():
                media_files = sorted(
                    p
                    for p in path.iterdir()
                    if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS
                )
                if len(media_files) > 1:
                    for item in media_files:
                        self._add_clip_file(item)
                else:
                    ws = path.resolve()
                    if all(e.workspace != ws for e in self.batch_queue):
                        self.batch_queue.append(BatchEntry(ws.name, ws, ws))
            if self.batch_queue:
                self.source = self.batch_queue[0].workspace
                self._load_project_settings(self.source / "_studio")
            self._sync_queue_model()
        else:
            folder = path.parent.resolve() if path.is_file() else path.resolve()
            self.source = folder
            self.batch_queue = [BatchEntry(folder.name, folder, folder)]
            self.window.source_display = str(folder)
            videos, audios = count_media(folder)
            is_en = self.prefs.get("lang") == "en"
            self.window.source_meta = (
                f"Found: {videos} video, {audios} audio"
                if is_en
                else f"Найдено: видео {videos}, аудио {audios}"
            )
            self._load_project_settings(folder / "_studio")
            self._load_preview_timeline(folder)
            self._sync_queue_model()

        self._update_summary()

    def _add_clip_file(self, media_file: Path) -> None:
        resolved = media_file.resolve()
        if any(e.source_path == resolved for e in self.batch_queue):
            return
        workspace = prepare_single_video_source(resolved)
        self.batch_queue.append(BatchEntry(resolved.name, resolved, workspace))

    def _remove_queue_item(self, idx: int) -> None:
        if 0 <= idx < len(self.batch_queue):
            self.batch_queue.pop(idx)
            self.source = self.batch_queue[0].workspace if self.batch_queue else None
            self._sync_queue_model()
            self._update_summary()

    def _clear_queue(self) -> None:
        self.batch_queue.clear()
        self.source = None
        self._sync_queue_model()
        self._refresh_enhance_availability()
        self._render_preview_timeline()
        self._update_summary()

    # ------------------------------------------------------------------
    # LLM Auto-Discovery & Selection
    # ------------------------------------------------------------------

    def _rescan_llm_async(self) -> None:
        self._pending_jobs += 1
        self._start_polling()
        extra_url = str(self.prefs.get("llm_base_url", "") or "")
        extra_urls = (extra_url,) if extra_url else ()

        def worker() -> None:
            try:
                report = discover_environment(extra_urls=extra_urls)
                self._events.put(("discovery", report))
            finally:
                self._events.put(("job_done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_discovery_report(self, report: DiscoveryReport) -> None:
        self._discovery = report
        self.window.llama_bin_path = report.llama_server_bin or ""

        # Auto-select best discovered LLM on first run if user hasn't picked one yet
        if self.prefs.get("llm_mode") == "auto":
            if report.endpoints:
                ep = report.endpoints[0]
                self.prefs["llm_mode"] = "endpoint"
                self.prefs["llm_base_url"] = ep.base_url
                self.prefs["llm_model_name"] = ep.models[0] if ep.models else ""
            elif report.gguf_models:
                # Prefer Gemma 4 if present, else first GGUF
                preferred = next(
                    (g for g in report.gguf_models if "gemma4" in g.name.lower()),
                    report.gguf_models[0],
                )
                self.prefs["llm_mode"] = "gguf"
                self.prefs["llm_model_path"] = str(preferred.path)
                if report.llama_server_bin:
                    self.prefs["llm_executable"] = report.llama_server_bin
            self._save_prefs()

        active_url = str(self.prefs.get("llm_base_url", "") or "")
        active_gguf = str(self.prefs.get("llm_model_path", "") or "")
        active_mode = str(self.prefs.get("llm_mode", "auto"))

        ep_rows = [
            self.ui.EndpointRow(
                label=ep.label,
                base_url=ep.base_url,
                model_name=ep.models[0] if ep.models else "default",
                active=(active_mode == "endpoint" and active_url == ep.base_url),
            )
            for ep in report.endpoints
        ]
        self.window.discovered_endpoints = slint.ListModel(ep_rows)

        gguf_rows = [
            self.ui.GgufRow(
                name=g.name,
                path=str(g.path),
                size_label=f"{g.size_gb:.1f} GB",
                active=(active_mode == "gguf" and active_gguf == str(g.path)),
            )
            for g in report.gguf_models
        ]
        self.window.discovered_ggufs = slint.ListModel(gguf_rows)

        self.window.custom_llm_url = active_url
        self.window.custom_llm_model = str(self.prefs.get("llm_model_name", "") or "")
        self.window.custom_gguf_path = active_gguf

        # Update onboarding system check rows
        llm_detail = (
            f"llama-server + {len(report.gguf_models)} GGUF"
            if report.llama_server_bin and report.gguf_models
            else f"{len(report.endpoints)} API server(s)"
            if report.endpoints
            else "Configure in Models & LLM"
        )
        checks = [
            self.ui.CheckRow(
                label="FFmpeg / FFprobe",
                detail="Installed & ready" if report.has_ffmpeg else "Not found in PATH",
                ok=report.has_ffmpeg and report.has_ffprobe,
            ),
            self.ui.CheckRow(
                label="GPU Acceleration",
                detail=report.gpu_name,
                ok="NVIDIA" in report.gpu_name or "Apple" in report.gpu_name,
            ),
            self.ui.CheckRow(
                label="Local LLM (llama.cpp / GGUF / API)",
                detail=llm_detail,
                ok=bool(report.endpoints or (report.llama_server_bin and report.gguf_models)),
            ),
        ]
        self.window.system_checks = slint.ListModel(checks)
        self._refresh_llm_summary_label()
        self._refresh_models_catalog()

    def _select_endpoint(self, base_url: str, model_name: str) -> None:
        self.prefs["llm_mode"] = "endpoint"
        self.prefs["llm_base_url"] = base_url
        self.prefs["llm_model_name"] = model_name
        self._save_prefs()
        self.window.llm_status_msg = f"✓ {base_url} ({model_name})"
        if self._discovery is not None:
            self._apply_discovery_report(self._discovery)

    def _select_gguf(self, gguf_path: str) -> None:
        self.prefs["llm_mode"] = "gguf"
        self.prefs["llm_model_path"] = gguf_path
        if self._discovery and self._discovery.llama_server_bin:
            self.prefs["llm_executable"] = self._discovery.llama_server_bin
        self._save_prefs()
        self.window.llm_status_msg = f"✓ GGUF: {Path(gguf_path).name}"
        if self._discovery is not None:
            self._apply_discovery_report(self._discovery)

    def _save_custom_llm(self) -> None:
        url = str(self.window.custom_llm_url).strip()
        model = str(self.window.custom_llm_model).strip()
        gguf = str(self.window.custom_gguf_path).strip()
        if url:
            self.prefs["llm_mode"] = "endpoint"
            self.prefs["llm_base_url"] = url
            self.prefs["llm_model_name"] = model
            self.window.llm_status_msg = f"✓ API: {url}"
        elif gguf:
            self.prefs["llm_mode"] = "gguf"
            self.prefs["llm_model_path"] = gguf
            self.window.llm_status_msg = f"✓ GGUF: {Path(gguf).name}"
        self._save_prefs()
        self._refresh_llm_summary_label()

    def _refresh_llm_summary_label(self) -> None:
        mode = str(self.prefs.get("llm_mode", "auto"))
        if mode == "endpoint" and self.prefs.get("llm_base_url"):
            m = self.prefs.get("llm_model_name") or "default"
            self.window.llm_active_summary = f"{m} @ {self.prefs['llm_base_url']}"
        elif mode == "gguf" and self.prefs.get("llm_model_path"):
            self.window.llm_active_summary = Path(str(self.prefs["llm_model_path"])).stem
        else:
            self.window.llm_active_summary = "Auto"

    def _llm_settings_overlay(self) -> dict[str, dict[str, object]]:
        """Translate the user's selected LLM choice into validated Settings sections."""
        mode = str(self.prefs.get("llm_mode", "auto"))
        if mode == "endpoint" and self.prefs.get("llm_base_url"):
            url = str(self.prefs["llm_base_url"])
            model = str(self.prefs.get("llm_model_name") or "")
            patch: dict[str, object] = {"base_url": url}
            if model:
                patch["model"] = model
            return {
                "text": dict(patch),
                "roughcut": dict(patch),
                "reels": dict(patch),
            }
        if mode == "gguf" and self.prefs.get("llm_model_path"):
            llm_patch: dict[str, object] = {
                "managed": True,
                "model_path": str(self.prefs["llm_model_path"]),
            }
            if self.prefs.get("llm_executable"):
                llm_patch["executable"] = str(self.prefs["llm_executable"])
            return {"llm": llm_patch}
        return {}

    def _refresh_models_catalog(self) -> None:
        from studio.modules.catalog import CATALOG
        from studio.modules.models import ModelManager

        manager = ModelManager()
        rows = [
            self.ui.ModelRow(
                name=entry.name,
                title=entry.title,
                kind=entry.kind,
                installed=manager.installed(entry.name),
            )
            for entry in CATALOG.values()
            if entry.name != "whisper-tiny"
        ]
        self.window.models = slint.ListModel(rows)

    # ------------------------------------------------------------------
    # Full Advanced Settings Editor (every field of studio.core.settings.Settings)
    # ------------------------------------------------------------------

    def _load_project_settings(self, work_dir: Path) -> None:
        try:
            self._project_settings = load_settings([work_dir / "settings.yaml"])
        except (ValueError, OSError):
            self._project_settings = Settings()
        self._edited_settings.clear()

        s = self._project_settings
        lang = str(s.transcribe.language or "ru")
        self.window.language = lang if lang in {"ru", "en", "auto"} else "ru"
        self.window.reels_count = max(1, int(s.reels.reel_count or 5))
        self.window.stories_count = int(s.reels.story_count)
        self.window.reel_min_s = int(round(s.reels.target_min_s))
        self.window.reel_max_s = int(round(s.reels.reel_max_s))
        self.window.reels_layout = str(s.reels.layout or "video")
        self.window.reels_tracking = bool(s.reels.tracking)
        self.window.reels_faceless_fit = s.reels.faceless_shots == "fit"
        self.window.reels_loudnorm = float(s.reels.loudness_lufs) < 0
        self.window.reels_burn_subs = bool(s.reels.burn_subtitles)
        self.window.reels_proofread = bool(s.text.proofread)
        self.window.reels_article = bool(s.text.article)

        self.window.sync_mode = str(s.sync.mode or "auto")
        self._refresh_enhance_availability()
        enhance_mode = str(s.sync.voice_enhance or "off")
        if enhance_mode != "off" and not sync_enhance.is_available(enhance_mode, self._repo_root):
            enhance_mode = "off"
        self.window.sync_enhance = enhance_mode
        self.window.sync_pause_duck = bool(s.sync.pause_duck_enabled)
        self.window.sync_roughcut = bool(s.roughcut.enabled)
        self.window.sync_roughcut_llm = bool(s.roughcut.llm)
        self.window.sync_speakers = str(s.speakers.method or "auto")
        targets = set(s.export.targets)
        self.window.exp_fcpxml = "multicam" in targets or "fcpxml" in targets
        self.window.exp_xmeml = "xmeml" in targets
        self.window.exp_otio = "otio" in targets
        self.window.sync_markers = s.export.markers != "none"
        self.window.sync_review = bool(s.program.enabled)
        height = int(s.program.max_height or 720)
        self.window.sync_review_height = height if height in {360, 540, 720, 1080} else 720

    def _get_setting_value(self, dotted_key: str) -> Any:
        if dotted_key in self._edited_settings:
            return self._edited_settings[dotted_key]
        sec_name, field_name = dotted_key.split(".", 1)
        sec_obj = getattr(self._project_settings, sec_name)
        return getattr(sec_obj, field_name)

    def _filter_settings(self, section_title: str, query: str) -> None:
        q = query.strip().lower()
        rows = []
        for sec in SECTIONS:
            if section_title not in {"all", ""} and sec.title != section_title:
                continue
            sec_obj = getattr(self._project_settings, sec.name, None)
            if sec_obj is None:
                continue
            valid_fields = {f.name for f in fields(sec_obj)}
            for grp in sec.groups:
                for item in grp.items:
                    if item.key not in valid_fields:
                        continue
                    dotted = f"{sec.name}.{item.key}"
                    if q and not (
                        q in dotted.lower()
                        or q in item.label.lower()
                        or q in item.help.lower()
                        or q in sec.title.lower()
                    ):
                        continue
                    val = self._get_setting_value(dotted)
                    is_bool = isinstance(getattr(sec_obj, item.key), bool)
                    rows.append(
                        self.ui.SettingRow(
                            key=dotted,
                            section=sec.title,
                            group=grp.title,
                            label=item.label,
                            help=item.help,
                            kind="bool" if is_bool else "text",
                            bool_val=bool(val) if is_bool else False,
                            text_val="" if is_bool else _format_setting_value(val),
                            dirty=(dotted in self._edited_settings),
                        )
                    )
        self.window.settings_rows = slint.ListModel(rows)

    def _update_setting_bool(self, key: str, value: bool) -> None:
        self._edited_settings[key] = bool(value)
        self.window.settings_status = f"Modified: {len(self._edited_settings)}"

    def _update_setting_text(self, key: str, raw: str) -> None:
        sec_name, field_name = key.split(".", 1)
        current = getattr(getattr(self._project_settings, sec_name), field_name)
        try:
            self._edited_settings[key] = _parse_setting_value(raw, current)
            self.window.settings_status = f"Modified: {len(self._edited_settings)}"
        except (ValueError, yaml.YAMLError) as exc:
            self.window.settings_status = f"{key}: {exc}"

    def _save_all_settings(self) -> None:
        if not self._edited_settings:
            self.window.settings_status = "No changes to save."
            return
        if self.source is None:
            self.window.settings_status = "Choose a project folder in Wizard first."
            return
        overlay: dict[str, dict[str, object]] = {}
        for dotted, value in self._edited_settings.items():
            sec_name, field_name = dotted.split(".", 1)
            overlay.setdefault(sec_name, {})[field_name] = value
        try:
            save_settings(self.source / "_studio", overlay)
        except (ValueError, OSError) as exc:
            self.window.settings_status = str(exc)
            return
        self._load_project_settings(self.source / "_studio")
        self._filter_settings(
            str(self.window.active_settings_section), str(self.window.settings_filter)
        )
        self.window.settings_status = "✓ Saved to _studio/settings.yaml"

    def _reset_all_settings(self) -> None:
        self._edited_settings.clear()
        self._filter_settings(
            str(self.window.active_settings_section), str(self.window.settings_filter)
        )
        self.window.settings_status = ""

    # ------------------------------------------------------------------
    # Build Wizard Settings & Summary
    # ------------------------------------------------------------------

    def build_changes(self) -> dict[str, dict[str, object]]:
        overlay = self._llm_settings_overlay()
        if str(self.window.mode) == "clips":
            min_s = float(self.window.reel_min_s)
            max_s = float(max(int(self.window.reel_max_s), int(self.window.reel_min_s) + 5))
            changes: dict[str, dict[str, object]] = {
                "transcribe": {"language": str(self.window.language)},
                "sync": {"mode": "camera"},
                "roughcut": {"enabled": False},
                "program": {"enabled": False},
                "reels": {
                    "enabled": True,
                    "render": True,
                    "framing": "crop",
                    "reel_count": int(self.window.reels_count),
                    "story_count": int(self.window.stories_count),
                    "target_min_s": min_s,
                    "reel_max_s": max_s,
                    "layout": str(self.window.reels_layout),
                    "tracking": bool(self.window.reels_tracking),
                    "faceless_shots": "fit" if bool(self.window.reels_faceless_fit) else "crop",
                    "loudness_lufs": -14.0 if bool(self.window.reels_loudnorm) else 0.0,
                    "covers": bool(self.window.reels_loudnorm),
                    "burn_subtitles": bool(self.window.reels_burn_subs),
                },
                "text": {
                    "proofread": bool(self.window.reels_proofread),
                    "article": bool(self.window.reels_article),
                },
            }
        else:
            targets: list[str] = []
            if bool(self.window.exp_fcpxml):
                targets.append("multicam")
            if bool(self.window.exp_xmeml):
                targets.append("xmeml")
            if bool(self.window.exp_otio):
                targets.append("otio")
            if not targets:
                targets = ["multicam", "xmeml"]
            changes = {
                "transcribe": {"language": str(self.window.language)},
                "sync": {
                    "mode": str(self.window.sync_mode),
                    "voice_enhance": str(self.window.sync_enhance),
                    "pause_duck_enabled": bool(self.window.sync_pause_duck),
                },
                "roughcut": {
                    "enabled": bool(self.window.sync_roughcut),
                    "llm": bool(self.window.sync_roughcut_llm),
                },
                "speakers": {"method": str(self.window.sync_speakers)},
                "export": {
                    "targets": targets,
                    "markers": "cuts" if bool(self.window.sync_markers) else "none",
                },
                "program": {
                    "enabled": bool(self.window.sync_review),
                    "max_height": int(self.window.sync_review_height),
                },
            }

        for sec, values in overlay.items():
            changes.setdefault(sec, {}).update(values)
        return changes

    def _update_summary(self) -> None:
        is_en = self.prefs.get("lang") == "en"
        if str(self.window.mode) == "clips":
            count = len(self.batch_queue)
            names = ", ".join(e.name for e in self.batch_queue[:4])
            if count > 4:
                names += f" (+{count - 4})"
            src_line = names or ("none" if is_en else "не выбрано")
            self.window.summary_text = (
                f"Videos ({count}): {src_line}\n"
                f"Language: {self.window.language}\n"
                f"Clips per video: {self.window.reels_count} "
                f"({self.window.reel_min_s}–{self.window.reel_max_s}s), "
                f"stories: {self.window.stories_count}\n"
                f"Layout: {self.window.reels_layout}"
                if is_en
                else f"Видео ({count}): {src_line}\n"
                f"Язык речи: {self.window.language}\n"
                f"Клипов на видео: {self.window.reels_count} "
                f"({self.window.reel_min_s}–{self.window.reel_max_s} с), "
                f"сторис: {self.window.stories_count}\n"
                f"Раскладка: {self.window.reels_layout}"
            )
        else:
            src = str(self.source or ("none" if is_en else "не выбрана"))
            self.window.summary_text = (
                f"Folder: {src}\n"
                f"Language: {self.window.language}\n"
                f"Sync: {self.window.sync_mode} · Voice: {self.window.sync_enhance}\n"
                f"Speakers: {self.window.sync_speakers}"
                if is_en
                else f"Папка: {src}\n"
                f"Язык речи: {self.window.language}\n"
                f"Синхронизация: {self.window.sync_mode} · Звук: {self.window.sync_enhance}\n"
                f"Спикеры: {self.window.sync_speakers}"
            )

    # ------------------------------------------------------------------
    # Batch Queue & Background CLI Runner
    # ------------------------------------------------------------------

    def _start_processing(self) -> None:
        if not self.batch_queue or self._proc is not None:
            return
        changes = self.build_changes()
        for entry in self.batch_queue:
            entry.status = "pending"
            try:
                save_settings(entry.workspace / "_studio", changes)
            except (ValueError, OSError, RuntimeError) as exc:
                self.window.status_hint = str(exc)
                return

        preflight_err = self._run_preflight_check(self.batch_queue[0].workspace)
        if preflight_err:
            self.window.status_hint = preflight_err
            return

        self._batch_results.clear()
        self._active_batch_idx = 0
        self.window.status_hint = ""
        self.window.work_log = ""
        self.window.progress = 0.0
        try:
            from studio.core.budget import current_budget

            self.window.hardware_profile_line = current_budget(
                disk_path=self.batch_queue[0].workspace
            ).summary_line()
        except Exception:
            self.window.hardware_profile_line = ""
        self.window.is_running = True
        self.window.active_nav = 1
        self._run_next_batch_item()

    def _run_preflight_check(self, workspace: Path) -> str | None:
        """Fast (<1s) check that all required tools/packages for enabled stages are installed."""
        from studio.llm.session import effective_llm_settings
        from studio.stages.planner import preflight_requirements, preflight_resources
        from studio.stages.worker import stage_registry

        work_dir = workspace / "_studio"
        settings_path = work_dir / "settings.yaml"
        project_path = work_dir / "project.json"
        try:
            settings = effective_llm_settings(load_settings([settings_path]).to_dict())
            project = (
                Project.load(project_path)
                if project_path.is_file()
                else Project(workspace, work_dir)
            )
            stages = list(stage_registry().values())
            issues = preflight_requirements(stages, project, settings)
            res_issues = [
                item
                for item in preflight_resources(stages, project, settings)
                if item.severity == "error"
            ]
        except Exception:
            return None
        is_en = self.prefs.get("lang") == "en"
        if issues:
            parts = [
                f"{stage_id}: "
                + ", ".join(f"{item.value} ({item.hint})" for item in items)
                for stage_id, items in issues.items()
            ]
            prefix = "Missing dependencies — " if is_en else "Не хватает компонентов — "
            return prefix + "; ".join(parts)
        if res_issues:
            parts = [f"{item.message} {item.hint}".strip() for item in res_issues]
            prefix = "Resource check failed — " if is_en else "Недостаточно ресурсов — "
            return prefix + " | ".join(parts)
        return None

    def _run_next_batch_item(self) -> None:
        if self._active_batch_idx >= len(self.batch_queue):
            self._finish_all_batch()
            return
        entry = self.batch_queue[self._active_batch_idx]
        entry.status = "running"
        self.source = entry.workspace
        self._sync_queue_model()
        total = len(self.batch_queue)
        idx_human = self._active_batch_idx + 1
        batch_lbl = f"{idx_human} / {total}: {entry.name}" if total > 1 else ""
        self.window.batch_progress_label = batch_lbl
        self.window.progress = 0.0
        self.window.progress_label = f"{entry.name}…"
        self.window.progress_eta = ""
        self._stage_started_at = time.monotonic()
        self._last_error_lines.clear()
        header = f"\n=== [{idx_human}/{total}] {entry.name} ===\n"
        self.window.work_log = str(self.window.work_log) + header
        cmd = python_command("studio.cli.main", ["run", str(entry.workspace), "--events"])
        self._launch_subprocess(cmd, kind="run")

    def _install_model(self, model_name: str) -> None:
        if self._proc is not None:
            return
        self.window.work_log = ""
        self.window.progress = 0.0
        self.window.progress_label = f"Downloading {model_name}…"
        self.window.is_running = True
        self.window.active_nav = 1
        cmd = python_command("studio.cli.main", ["models", "install", model_name, "--events"])
        self._launch_subprocess(cmd, kind="model")

    def _launch_subprocess(self, cmd: list[str], *, kind: str) -> None:
        self._start_polling()
        unit_name = (
            f"bormostudio-run-{os.getpid()}-{uuid.uuid4().hex[:8]}.scope"
            if kind == "run"
            else None
        )
        launch_cmd = (
            cpu_quota_command(
                low_io_priority_command(cmd),
                unit_name=unit_name,
            )
            if kind == "run"
            else cmd
        )
        self._proc_unit = unit_name if (unit_name and f"--unit={unit_name}" in launch_cmd) else None
        proc = subprocess.Popen(
            launch_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=gpu_device_env(),
            start_new_session=os.name != "nt",
            preexec_fn=child_death_and_nice_preexec(),
        )
        self._proc = proc
        if os.name == "nt" and kind == "run":
            from studio.core.budget import current_budget

            attach_windows_memory_limit(proc, current_budget().memory_max_mb)

        def reader() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    data = json.loads(line)
                except ValueError:
                    self._events.put(("log", line))
                    continue
                if isinstance(data, dict):
                    if data.get("type") == "installation_progress":
                        self._events.put(("model_progress", data))
                    elif "t" in data:
                        self._events.put(("stage_event", data))
                    else:
                        self._events.put(("log", line))
            code = proc.wait()
            if self._proc is proc:
                self._proc_unit = None
            self._events.put(("done", {"code": code, "kind": kind}))

        threading.Thread(target=reader, daemon=True).start()

    @staticmethod
    def _terminate_with_scope(
        proc: subprocess.Popen[str],
        unit_name: str | None,
        grace_s: float = 3.0,
    ) -> None:
        terminate_process_tree(proc, grace_s=grace_s)
        stop_systemd_scope(unit_name)

    def _cancel_processing(self) -> None:
        proc = self._proc
        unit_name = self._proc_unit
        self._proc_unit = None
        if proc is not None:
            self._active_batch_idx = len(self.batch_queue)  # stop remaining items
            threading.Thread(
                target=self._terminate_with_scope,
                args=(proc, unit_name, 3.0),
                daemon=True,
            ).start()
        elif unit_name:
            threading.Thread(
                target=stop_systemd_scope,
                args=(unit_name,),
                daemon=True,
            ).start()

    def cleanup(self) -> None:
        """Terminate any running CLI subprocess tree when the GUI exits."""
        proc = self._proc
        unit_name = self._proc_unit
        self._proc = None
        self._proc_unit = None
        if proc is not None:
            self._terminate_with_scope(proc, unit_name, grace_s=3.0)
        elif unit_name:
            stop_systemd_scope(unit_name)

    def _reset_to_wizard(self) -> None:
        self.window.wizard_step = 0
        self.window.active_nav = 0

    def _refresh_enhance_availability(self) -> None:
        denoise_ok = sync_enhance.is_available("denoise", self._repo_root)
        dereverb_ok = sync_enhance.is_available("denoise_dereverb", self._repo_root)
        resemble_ok = sync_enhance.is_available("resemble", self._repo_root)
        self.window.enhance_denoise_ok = denoise_ok
        self.window.enhance_dereverb_ok = dereverb_ok
        self.window.enhance_resemble_ok = resemble_ok

        current = str(self.window.sync_enhance or "off")
        if current != "off" and not sync_enhance.is_available(current, self._repo_root):
            self.window.sync_enhance = "off"

        is_en = self.prefs.get("lang") == "en"
        if not denoise_ok:
            self.window.enhance_status_msg = (
                "Unavailable until .sep-venv (audio-separator) is installed; "
                "SGMSE+ and RE-USE are not yet wired up in this build."
                if is_en
                else "Для Mel-Roformer нужен модуль .sep-venv (audio-separator); "
                "SGMSE+ и RE-USE пока недоступны в этой сборке."
            )
        elif not resemble_ok:
            self.window.enhance_status_msg = (
                "Mel-Roformer ready. For Resemble Enhance install resemble-enhance "
                "into .sep-venv. SGMSE+ and RE-USE are not yet wired up."
                if is_en
                else "Mel-Roformer готов. Для Resemble Enhance установите resemble-enhance "
                "в .sep-venv. SGMSE+ и RE-USE пока недоступны."
            )
        else:
            self.window.enhance_status_msg = (
                "Mel-Roformer and Resemble Enhance ready. "
                "SGMSE+ and RE-USE are not yet wired up in this build."
                if is_en
                else "Mel-Roformer и Resemble Enhance готовы. "
                "SGMSE+ и RE-USE пока недоступны в этой сборке."
            )

    def _hex_to_color(self, hex_str: str, alpha: int = 255) -> slint.Color:
        color = slint.Color(hex_str)
        return color if alpha >= 255 else color.with_alpha(alpha / 255.0)

    def _pack_drag_clip(self, rel_path: str) -> slint.DataTransfer:
        dt = slint.DataTransfer()
        dt.plain_text = str(rel_path)
        return dt

    def _unpack_drag_clip(self, dt: slint.DataTransfer | None) -> str:
        if dt is None or not dt.has_plain_text:
            return ""
        return str(dt.plain_text or "")

    def _load_preview_timeline(self, folder: Path) -> None:
        self._preview_clips = analyze_source_folder(folder)
        self._preview_extra_tracks = load_extra_tracks(folder / "_studio")
        self._render_preview_timeline()
        missing = [c for c in self._preview_clips if c.duration_s <= 0]
        if missing:
            self._probe_preview_durations_async(folder, list(self._preview_clips))

    def _probe_preview_durations_async(
        self, folder: Path, clips: list[PreviewClip]
    ) -> None:
        self._pending_jobs += 1
        self._start_polling()

        def worker() -> None:
            try:
                probed = probe_clip_durations(folder, clips)
                if probed:
                    self._events.put(("preview_durations", (folder, probed)))
            finally:
                self._events.put(("job_done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _render_preview_timeline(self) -> None:
        if not self._preview_clips and not self._preview_extra_tracks:
            self.window.preview_camera_tracks = slint.ListModel([])
            self.window.preview_recorder_tracks = slint.ListModel([])
            self.window.preview_has_manual = False
            self.window.preview_duration_mid = ""
            self.window.preview_duration_end = ""
            return

        is_en = self.prefs.get("lang") == "en"
        is_dark = bool(self.window.dark_mode)
        tracks = recompute_layout(self._preview_clips, self._preview_extra_tracks)
        max_dur = max((t.total_duration_s for t in tracks), default=0.0)
        if max_dur > 0:
            self.window.preview_duration_mid = format_duration_short(max_dur / 2.0)
            self.window.preview_duration_end = format_duration_short(max_dur)
        else:
            self.window.preview_duration_mid = ""
            self.window.preview_duration_end = ""
        cam_rows = []
        rec_rows = []
        has_manual = bool(self._preview_extra_tracks) or any(
            c.sort_basis == "manual" for c in self._preview_clips
        )

        for track in tracks:
            accent = self._hex_to_color(track.color_hex, 255)
            tint = self._hex_to_color(track.color_hex, 48 if is_dark else 28)
            clip_rows = []
            for clip in track.clips:
                dur = format_duration_short(clip.duration_s)
                ts = format_timestamp_short(clip.mtime_epoch, clip.recorded_at)
                if clip.sort_basis == "manual":
                    basis = "manual" if is_en else "вручную"
                elif clip.sort_basis == "timestamp":
                    basis = "by time" if is_en else "по дате"
                else:
                    basis = "by name" if is_en else "по имени"
                parts = [p for p in (ts, basis) if p]
                clip_rows.append(
                    self.ui.PreviewClipRow(
                        rel_path=clip.rel_path,
                        name=clip.name,
                        role=clip.role,
                        duration_label=dur,
                        meta_label=" · ".join(parts),
                        width_frac=float(clip.width_frac),
                        accent=accent,
                        tint=tint,
                        is_manual=clip.sort_basis == "manual",
                    )
                )
            row = self.ui.PreviewTrackRow(
                track_id=track.track_id,
                label=track.label,
                role=track.role,
                duration_label=format_duration_short(track.total_duration_s),
                trailing_frac=float(track.trailing_frac),
                accent=accent,
                tint=tint,
                clips=slint.ListModel(clip_rows),
            )
            if track.role == "camera":
                cam_rows.append(row)
            else:
                rec_rows.append(row)

        self.window.preview_camera_tracks = slint.ListModel(cam_rows)
        self.window.preview_recorder_tracks = slint.ListModel(rec_rows)
        self.window.preview_has_manual = has_manual

    def _preview_drop_clip(
        self, rel_path: str, target_role: str, target_track: str, insert_before: str
    ) -> None:
        if self.source is None or not rel_path:
            return
        before = insert_before.strip() or None
        if move_clip_to_track(
            self._preview_clips,
            str(rel_path),
            str(target_role),
            str(target_track),
            insert_before=before,
            extra_tracks=self._preview_extra_tracks,
        ):
            save_preliminary_order(
                self.source / "_studio", self._preview_clips, self._preview_extra_tracks
            )
            self._render_preview_timeline()

    def _preview_add_track(self, role: str) -> None:
        if self.source is None or role not in {"camera", "recorder"}:
            return
        is_en = self.prefs.get("lang") == "en"
        prefix = (
            ("Camera" if is_en else "Камера")
            if role == "camera"
            else ("Recorder" if is_en else "Рекордер")
        )
        add_track(self._preview_clips, self._preview_extra_tracks, role, prefix)
        save_preliminary_order(
            self.source / "_studio", self._preview_clips, self._preview_extra_tracks
        )
        self._render_preview_timeline()

    def _preview_rename_track(self, role: str, old_name: str, new_name: str) -> None:
        if self.source is None:
            return
        if rename_track(
            self._preview_clips,
            self._preview_extra_tracks,
            str(role),
            str(old_name),
            str(new_name),
        ):
            save_preliminary_order(
                self.source / "_studio", self._preview_clips, self._preview_extra_tracks
            )
            self._render_preview_timeline()

    def _preview_reset_order(self) -> None:
        if self.source is None:
            return
        clear_preliminary_order(self.source / "_studio")
        self._preview_extra_tracks.clear()
        self._load_preview_timeline(self.source)

    def _update_eta_label(self) -> None:
        if self._stage_started_at is None:
            self.window.progress_eta = ""
            return
        elapsed = max(0.0, time.monotonic() - self._stage_started_at)
        is_en = self.prefs.get("lang") == "en"
        elapsed_txt = format_duration_short(elapsed) or "0:00"
        pct = float(self.window.progress)
        if pct >= 0.02 and elapsed >= 2.0:
            eta_s = max(0.0, elapsed * (1.0 - pct) / pct)
            eta_txt = format_duration_short(eta_s) or "0:01"
            self.window.progress_eta = (
                f"Elapsed {elapsed_txt} · ETA ~{eta_txt}"
                if is_en
                else f"Прошло {elapsed_txt} · осталось ~{eta_txt}"
            )
        else:
            self.window.progress_eta = (
                f"Elapsed {elapsed_txt}" if is_en else f"Прошло {elapsed_txt}"
            )

    def _handle_stage_event(self, event: dict[str, Any]) -> None:
        stage = str(event.get("stage", ""))
        if self._stage_titles is None:
            from studio.stages.worker import stage_registry

            self._stage_titles = {key: item.title for key, item in stage_registry().items()}
        title = self._stage_titles.get(stage) or stage
        kind = event.get("t")
        if kind == "start":
            self._stage_started_at = time.monotonic()
            self.window.progress = 0.0
            self.window.progress_label = f"{title}…"
            self._update_eta_label()
            self.window.work_log = str(self.window.work_log) + f"▶ {title}\n"
        elif kind == "progress":
            val = event.get("value", 0)
            if isinstance(val, (int, float)):
                self.window.progress = max(0.0, min(1.0, float(val)))
            msg = str(event.get("message") or "")
            self.window.progress_label = f"{title}: {msg}" if msg else f"{title}…"
            self._update_eta_label()
        elif kind == "warning":
            msg = f"⚠ {stage}: {event.get('message', '')}\n"
            self.window.work_log = str(self.window.work_log) + msg
        elif kind == "done":
            status = event.get("status", "ok")
            elapsed = (
                format_duration_short(time.monotonic() - self._stage_started_at)
                if self._stage_started_at is not None
                else ""
            )
            suffix = f" ({elapsed})" if elapsed else ""
            self.window.work_log = str(self.window.work_log) + f"✓ {title}: {status}{suffix}\n"
            self._stage_started_at = time.monotonic()
            self.window.progress_eta = ""

    def _handle_model_event(self, event: dict[str, Any]) -> None:
        percent = event.get("percent")
        if isinstance(percent, (int, float)):
            self.window.progress = max(0.0, min(1.0, float(percent) / 100.0))
        self.window.progress_label = f"{event.get('name', '')}: {event.get('phase', '')}"

    def _on_process_finished(self, code: int, kind: str) -> None:
        self._proc = None
        if kind == "model":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            self._refresh_models_catalog()
            if code == 0:
                self.window.active_nav = 3
            return

        if 0 <= self._active_batch_idx < len(self.batch_queue):
            entry = self.batch_queue[self._active_batch_idx]
            entry.status = "done" if code == 0 else "error"
            self._batch_results.append(self._summarize_project(entry.workspace, code))
            self._sync_queue_model()
            self._active_batch_idx += 1
            if code not in {130, -15} and self._active_batch_idx < len(self.batch_queue):
                self._run_next_batch_item()
                return

        self._finish_all_batch()

    def _finish_all_batch(self) -> None:
        self.window.is_running = False
        self.window.progress = 1.0
        self.window.result_text = "\n\n".join(self._batch_results) or "Done."
        self.window.has_result = True
        self.window.active_nav = 2

    def _summarize_project(self, workspace: Path, code: int) -> str:
        if code != 0:
            lines = [f"✖ {workspace.name}: exited with code {code}"]
            if self._last_error_lines:
                lines.append("")
                lines.extend(self._last_error_lines[-8:])
            return "\n".join(lines)
        path = workspace / "_studio" / "project.json"
        if not path.is_file():
            return f"✓ {workspace}"
        project = Project.load(path)
        lines = [f"✓ {project.source_dir}"]
        names = {
            ".fcpxml": "Final Cut Pro",
            ".xml": "Premiere Pro / DaVinci Resolve",
            ".otio": "DaVinci Resolve (OTIO)",
        }
        for out in project.outputs.get("export", []):
            if out.suffix in names:
                lines.append(f"  {names[out.suffix]}: {out}")
        reels = [p for p in project.outputs.get("reel_render", []) if p.suffix == ".mp4"]
        if reels:
            lines.append(f"  Clips: {len(reels)} in {reels[0].parent}")
        return "\n".join(lines)

    def _open_export_folder(self) -> None:
        if self.source is None:
            return
        folder = self.source / "_studio" / "export"
        target = folder if folder.exists() else self.source
        opener = shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, str(target)])


def load_slint_ui() -> tuple[Any, Any]:
    """Compile and instantiate the Slint StudioWindow without running the event loop."""
    ui_path = Path(__file__).resolve().parent / "ui" / "app.slint"
    ui_module = slint.load_file(ui_path)
    window = ui_module.StudioWindow()
    return ui_module, window


def launch_slint_gui() -> int:
    choose_ffmpeg()
    ui_module, window = load_slint_ui()
    controller = StudioController(ui_module, window)
    window.show()
    try:
        slint.run_event_loop()
    finally:
        controller.cleanup()
    return 0
