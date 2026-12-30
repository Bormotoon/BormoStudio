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
import urllib.parse
import uuid
from collections import deque
from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path
from typing import Any

import slint
import yaml

from studio.core import caption_styles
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
from studio.core.settings import CHOICES, Settings, SettingsError, load_settings
from studio.core.settings_schema import LIST_CHOICES, RANGES, SECTIONS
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


def parse_dropped_paths(raw: str) -> list[Path]:
    """Parse OS drag-and-drop text (file:// URI list or absolute paths) into existing Paths."""
    paths: list[Path] = []
    seen: set[Path] = set()
    for raw_line in raw.splitlines():
        line = raw_line.strip().strip('"').strip("'")
        if not line or line.startswith("#"):
            continue
        candidate: Path | None = None
        if line.lower().startswith("file://"):
            parsed = urllib.parse.urlparse(line)
            decoded = urllib.parse.unquote(parsed.path)
            if os.name == "nt" and len(decoded) >= 3 and decoded[0] == "/" and decoded[2] == ":":
                decoded = decoded[1:]
            if decoded:
                candidate = Path(decoded)
        else:
            p = Path(line).expanduser()
            if p.is_absolute():
                candidate = p
        if candidate is not None and candidate.exists():
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                paths.append(resolved)
    return paths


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
    """Run a native file/folder dialog on Linux, macOS, or Windows (tkinter fallback)."""
    import sys

    if sys.platform == "darwin":
        osascript = shutil.which("osascript")
        if osascript:
            if select_folder:
                script = 'POSIX path of (choose folder with prompt "Select folder")'
            elif multiple:
                script = (
                    'set f to choose file with prompt "Select video / audio files" '
                    'with multiple selections allowed\n'
                    'set out to ""\n'
                    'repeat with p in f\n'
                    '  set out to out & POSIX path of p & linefeed\n'
                    'end repeat\n'
                    'return out'
                )
            else:
                script = 'POSIX path of (choose file with prompt "Select video / audio file")'
            res = subprocess.run(
                [osascript, "-e", script], capture_output=True, text=True, check=False
            )
            if res.returncode == 0 and res.stdout.strip():
                return [line.strip() for line in res.stdout.splitlines() if line.strip()]
            return []

    if sys.platform == "win32":
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if powershell:
            if select_folder:
                ps = (
                    "Add-Type -AssemblyName System.Windows.Forms;"
                    "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
                    "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
                )
            else:
                multi_flag = "$true" if multiple else "$false"
                ps = (
                    "Add-Type -AssemblyName System.Windows.Forms;"
                    "$d = New-Object System.Windows.Forms.OpenFileDialog;"
                    f"$d.Multiselect = {multi_flag};"
                    "$d.Filter = 'Media|*.mp4;*.mov;*.mkv;*.webm;*.m4v;*.avi;*.mts;"
                    "*.wav;*.mp3;*.m4a;*.flac|All|*.*';"
                    "if ($d.ShowDialog() -eq 'OK') "
                    "{ $d.FileNames | ForEach-Object { Write-Output $_ } }"
                )
            res = subprocess.run(
                [powershell, "-NoProfile", "-Command", ps],
                capture_output=True, text=True, check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return [line.strip() for line in res.stdout.splitlines() if line.strip()]
            return []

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

    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            if select_folder:
                picked = filedialog.askdirectory(title="Select folder")
                return [picked] if picked else []
            if multiple:
                picked_list = filedialog.askopenfilenames(title="Select video / audio files")
                return list(picked_list) if picked_list else []
            picked = filedialog.askopenfilename(title="Select video / audio file")
            return [picked] if picked else []
        finally:
            root.destroy()
    except Exception:
        return []


def _format_setting_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _parse_setting_value(raw: str, current: Any) -> Any:
    text = raw.strip()
    if current is None:
        if text == "" or text.lower() in {"none", "null"}:
            return None
        parsed = yaml.safe_load(text)
        return parsed
    if isinstance(current, bool):
        return text.lower() in {"1", "true", "yes", "on", "да"}
    if isinstance(current, int):
        return int(text) if text else 0
    if isinstance(current, float):
        return float(text) if text else 0.0
    if isinstance(current, (list, dict)):
        if not text:
            return [] if isinstance(current, list) else {}
        parsed = yaml.safe_load(text)
        expected = list if isinstance(current, list) else dict
        if not isinstance(parsed, expected):
            raise ValueError(f"expected {expected.__name__}")
        return parsed
    return text


class StudioController:
    """Bridges the Slint UI with BormoStudio settings, batch queue, LLM discovery, and CLI."""

    def __init__(
        self,
        ui_module: Any,
        window: Any,
        prefs_path: Path | None = None,
    ) -> None:
        from studio.core.logging_setup import configure_file_logging

        configure_file_logging()
        self.ui = ui_module
        self.window = window
        self._prefs_path = prefs_path
        self.prefs = load_ui_prefs(prefs_path)
        self._preview_clips: list[PreviewClip] = []
        self._preview_extra_tracks: list[tuple[str, str]] = []  # (role, track_name)
        self._repo_root = Path(__file__).resolve().parents[2]
        self._pending_jobs = 0
        self._stage_started_at: float | None = None
        self._log_buffer: deque[str] = deque(maxlen=500)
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
        self._setting_errors: dict[str, str] = {}
        self._busy_module: str | None = None
        self._fetch_dest: Path | None = None
        self._discovery: DiscoveryReport | None = None

        # Apply persisted UI preferences
        self.window.dark_mode = bool(self.prefs.get("dark_mode", False))
        self.window.ui_scale = float(self.prefs.get("scale", 1.0))
        self.window.advanced_mode = bool(self.prefs.get("advanced_mode", False))
        self.window.show_onboarding = not bool(self.prefs.get("onboarding_done", False))
        self.window.compute_gpu = str(self.prefs.get("compute_gpu", "auto") or "auto")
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
        self.window.fetch_youtube = self._fetch_youtube
        self.window.remove_queue_item = self._remove_queue_item
        self.window.clear_queue = self._clear_queue
        self.window.refresh_summary = self._update_summary
        self.window.start_processing = self._start_processing
        self.window.cancel_processing = self._cancel_processing
        self.window.toggle_log_newest_first = self._toggle_log_newest_first
        self.window.reset_to_wizard = self._reset_to_wizard
        self.window.open_export_folder = self._open_export_folder
        self.window.rescan_llm = self._rescan_llm_async
        self.window.select_endpoint = self._select_endpoint
        self.window.select_gguf = self._select_gguf
        self.window.save_custom_llm = self._save_custom_llm
        self.window.install_model = self._install_model
        self.window.install_module = self._install_module
        self.window.filter_settings = self._filter_settings
        self.window.update_setting_bool = self._update_setting_bool
        self.window.update_setting_choice = self._update_setting_choice
        self.window.update_setting_text = self._update_setting_text
        self.window.update_setting_text_live = (
            lambda key, raw: self._update_setting_text(key, raw, refresh_rows=False)
        )
        self.window.save_all_settings = self._save_all_settings
        self.window.reset_all_settings = self._reset_all_settings
        self.window.pack_drag_clip = self._pack_drag_clip
        self.window.unpack_drag_clip = self._unpack_drag_clip
        self.window.can_drop_external = self._can_drop_external
        self.window.drop_external_files = self._drop_external_files
        self.window.select_compute_gpu = self._select_compute_gpu
        self.window.refresh_compute_devices = self._refresh_compute_devices
        self.window.preview_drop_clip = self._preview_drop_clip
        self.window.preview_add_track = self._preview_add_track
        self.window.preview_rename_track = self._preview_rename_track
        self.window.preview_reset_order = self._preview_reset_order
        self.window.toggle_cut_accepted = self._toggle_cut_accepted
        self.window.preview_cut_audio = self._preview_cut_audio
        self.window.preview_cut_after_audio = (
            lambda cut_id: self._preview_cut_audio(cut_id, applied=True)
        )
        self.window.build_proxy_preview = self._build_proxy_preview
        self.window.update_track = self._update_track
        self.window.update_speaker_camera = self._update_speaker_camera
        self.window.auto_bind_cameras = self._auto_bind_cameras
        self.window.apply_show_profile = self._apply_show_profile
        self.window.save_show_profile = self._save_show_profile
        self.window.install_recommended_stack = self._install_recommended_stack
        self.window.search_transcript = self._search_transcript
        self.window.toggle_transcript_cut = self._toggle_transcript_cut
        self.window.create_reel_from_segment = self._create_reel_from_segment
        self.window.run_autotune = self._run_autotune
        self.window.apply_tuning = self._apply_tuning
        self.window.open_subtitle_editor = self._open_subtitle_editor
        self.window.run_doctor = self._run_doctor

        # Initial lightweight discovery in background so startup stays instant
        atexit.register(self.cleanup)
        self._custom_ass_style_value: str = ""
        self._result_transcript_cache: Any = None
        self._cut_segment_indices: set[int] = set()
        self.window.caption_presets = slint.ListModel(caption_styles.preset_names())
        self._refresh_show_profiles()
        self._refresh_compute_devices()
        self._refresh_enhance_availability()
        self._refresh_modules_panel()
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
        self._refresh_compute_devices()
        self._refresh_enhance_availability()
        self._refresh_modules_panel()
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
                for line in str(payload).splitlines():
                    self._log_buffer.append(line)
                self._sync_work_log()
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
        if str(self.window.mode) in {"all", "clips", "audio"}:
            self.window.has_source = len(self.batch_queue) > 0
            if self.batch_queue:
                is_en = self.prefs.get("lang") == "en"
                n = len(self.batch_queue)
                if str(self.window.mode) == "audio":
                    self.window.source_meta = (
                        f"{n} audio file(s) in queue" if is_en else f"В очереди аудио: {n}"
                    )
                elif str(self.window.mode) == "all":
                    self.window.source_meta = (
                        f"{n} item(s) selected" if is_en else f"Выбрано объектов: {n}"
                    )
                else:
                    self.window.source_meta = (
                        f"{n} video(s) in queue" if is_en else f"В очереди видео: {n}"
                    )
            else:
                self.window.source_meta = ""
        else:
            self.window.has_source = self.source is not None

    def _can_drop_external(self, dt: slint.DataTransfer | None) -> bool:
        if dt is None or not dt.has_plain_text:
            return False
        return bool(parse_dropped_paths(str(dt.plain_text or "")))

    def _drop_external_files(self, dt: slint.DataTransfer | None) -> None:
        if dt is None or not dt.has_plain_text:
            return
        paths = parse_dropped_paths(str(dt.plain_text or ""))
        if not paths:
            return
        for path in paths:
            self._apply_manual_path(str(path))
        if int(self.window.active_nav) == 0 and int(self.window.wizard_step) == 0:
            self.window.wizard_step = 1

    def _compute_device_label(self, device_id: str) -> str:
        is_en = self.prefs.get("lang") == "en"
        if device_id == "cpu":
            return "CPU only" if is_en else "CPU (без видеокарты)"
        if device_id == "auto" or not device_id:
            return "Auto (most free VRAM)" if is_en else "Авто (макс. свободной VRAM)"
        for row in self.window.compute_devices:
            if row.id == device_id:
                return str(row.label)
        return f"GPU {device_id}"

    def _refresh_compute_devices(self) -> None:
        from studio.core.hardware import probe_machine, select_best_gpu

        is_en = self.prefs.get("lang") == "en"
        try:
            profile = probe_machine()
        except Exception:
            profile = None

        rows = []
        valid_ids = {"auto", "cpu"}
        auto_detail = ""
        if profile is not None and profile.gpus:
            best = select_best_gpu(profile, env={})
            if best is not None:
                auto_detail = (
                    f"→ GPU {best.index}: {best.name} "
                    f"({best.free_vram_mb / 1024:.1f} GiB free)"
                    if is_en
                    else f"→ GPU {best.index}: {best.name} "
                    f"({best.free_vram_mb / 1024:.1f} ГБ свободно)"
                )
        rows.append(
            self.ui.ComputeDeviceRow(
                id="auto",
                label="Auto (most free VRAM)" if is_en else "Авто (макс. свободной VRAM)",
                detail=auto_detail,
            )
        )
        if profile is not None:
            for gpu in profile.gpus:
                gid = str(gpu.index)
                valid_ids.add(gid)
                free_gb = gpu.free_vram_mb / 1024
                tot_gb = gpu.total_vram_mb / 1024
                vram_detail = (
                    f"{free_gb:.1f} / {tot_gb:.1f} GiB free"
                    if is_en
                    else f"{free_gb:.1f} / {tot_gb:.1f} ГБ свободно"
                )
                rows.append(
                    self.ui.ComputeDeviceRow(
                        id=gid,
                        label=f"GPU {gpu.index}: {gpu.name}",
                        detail=vram_detail,
                    )
                )
        cpu_threads = profile.cpu_logical if profile is not None else (os.cpu_count() or 1)
        rows.append(
            self.ui.ComputeDeviceRow(
                id="cpu",
                label="CPU only (no GPU)" if is_en else "CPU (без видеокарты)",
                detail=f"{cpu_threads} threads" if is_en else f"{cpu_threads} потоков",
            )
        )
        self.window.compute_devices = slint.ListModel(rows)
        current = str(self.window.compute_gpu or "auto").strip().lower()
        if current not in valid_ids:
            self.window.compute_gpu = "auto"

    def _select_compute_gpu(self, device_id: str) -> None:
        cleaned = str(device_id or "auto").strip().lower()
        self.window.compute_gpu = cleaned
        self.prefs["compute_gpu"] = cleaned
        self._save_prefs()
        self._update_summary()

    def _apply_manual_path(self, raw: str) -> None:
        text = raw.strip().strip('"').strip("'")
        if not text:
            return
        if text.lower().startswith("file://"):
            dropped = parse_dropped_paths(text)
            if dropped:
                for p in dropped:
                    self._apply_manual_path(str(p))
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

        mode = str(self.window.mode)
        if mode == "all":
            if path.is_file():
                self._add_clip_file(path)
            elif path.is_dir():
                ws = path.resolve()
                if all(e.workspace != ws for e in self.batch_queue):
                    self.batch_queue.append(BatchEntry(ws.name, ws, ws))
            if self.batch_queue:
                self.source = self.batch_queue[0].workspace
                self._load_project_settings(self.source / "_studio")
            self._sync_queue_model()
        elif mode in {"clips", "audio"}:
            if path.is_file():
                self._add_clip_file(path)
            elif path.is_dir():
                allowed = AUDIO_EXTENSIONS if str(self.window.mode) == "audio" else MEDIA_EXTENSIONS
                media_files = sorted(
                    p
                    for p in path.iterdir()
                    if p.is_file() and p.suffix.lower() in allowed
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
        self._refresh_compute_devices()
        self._refresh_enhance_availability()
        self._refresh_modules_panel()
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
        self._refresh_modules_panel()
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

    def _refresh_modules_panel(self) -> None:
        from studio.modules.manager import ModuleManager, module_names
        from studio.stages import sync_separation

        manager = ModuleManager()
        i18n = self.window.I18n
        meta = {
            "vision": (str(i18n.mod_vision_title), str(i18n.mod_vision_desc)),
            "diarization": (str(i18n.mod_diarization_title), str(i18n.mod_diarization_desc)),
            "youtube": (str(i18n.mod_youtube_title), str(i18n.mod_youtube_desc)),
            "separator": (str(i18n.mod_separator_title), str(i18n.mod_separator_desc)),
            "denoise_fast": (str(i18n.mod_denoise_fast_title), str(i18n.mod_denoise_fast_desc)),
            "mossformer": (str(i18n.mod_mossformer_title), str(i18n.mod_mossformer_desc)),
            "dub": (str(i18n.mod_dub_title), str(i18n.mod_dub_desc)),
        }
        try:
            from studio.core.capabilities import inspect_compute
            from studio.modules.binaries import recommend_gguf_for_hardware

            comp = inspect_compute()
            gpus = comp.get("gpus") if isinstance(comp, dict) else []
            vram_gb = 0.0
            if isinstance(gpus, list) and gpus and isinstance(gpus[0], dict):
                vram_gb = float(gpus[0].get("memory_total_mb", 0.0)) / 1024.0
            rec = recommend_gguf_for_hardware(vram_gb)
            self.window.recommended_gguf_summary = (
                f"{rec['tier']} · {rec['params']} ({rec['quant']}, ~{rec['approx_size_gb']} GB)"
            )
        except Exception:
            self.window.recommended_gguf_summary = ""
        rows = []
        for name in module_names():
            title, desc = meta.get(name, (name, ""))
            is_inst = manager.installed(name)
            if name == "separator" and not is_inst:
                is_inst = sync_separation.is_available(self._repo_root)
            rows.append(
                self.ui.ModuleRow(
                    name=name,
                    title=title,
                    description=desc,
                    installed=is_inst,
                    busy=(self._busy_module == name),
                )
            )
        self.window.modules = slint.ListModel(rows)

    def _install_module(self, module_name: str) -> None:
        if self._proc is not None:
            return
        self._busy_module = module_name
        self._refresh_modules_panel()
        self._log_buffer.clear()
        self.window.work_log = ""
        self.window.progress = 0.0
        self.window.progress_label = f"Installing module {module_name}…"
        self.window.is_running = True
        self.window.active_nav = 1
        cmd = python_command("studio.cli.main", ["modules", "install", module_name, "--events"])
        self._launch_subprocess(cmd, kind="module")

    def _toggle_log_newest_first(self, newest_first: bool) -> None:
        self.window.log_newest_first = bool(newest_first)
        self._sync_work_log()

    def _sync_work_log(self) -> None:
        lines = (
            list(reversed(self._log_buffer))
            if bool(self.window.log_newest_first)
            else list(self._log_buffer)
        )
        self.window.work_log = "\n".join(lines)

    def _fetch_youtube(self, raw_url: str) -> None:
        url = raw_url.strip()
        is_en = self.prefs.get("lang") == "en"
        if not (url.startswith("http://") or url.startswith("https://")):
            self.window.status_hint = (
                "Enter a valid http(s) YouTube URL."
                if is_en
                else "Укажите корректный http(s) URL YouTube."
            )
            return
        if self._proc is not None:
            return
        self.window.status_hint = ""
        dest = (
            Path.home() / "Videos" / "BormoStudio" / f"yt-{uuid.uuid4().hex[:8]}"
        )
        dest.mkdir(parents=True, exist_ok=True)
        self._fetch_dest = dest
        self._log_buffer.clear()
        self._sync_work_log()
        self.window.progress = 0.0
        self.window.progress_label = f"Fetching {url}…"
        self.window.is_running = True
        self.window.active_nav = 1
        cmd = python_command("studio.cli.main", ["fetch", url, str(dest), "--json"])
        self._launch_subprocess(cmd, kind="fetch")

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
        self.window.caption_presets = slint.ListModel(caption_styles.preset_names())
        self.window.reels_caption_preset = str(s.reels.caption_preset or "")
        self._custom_ass_style_value = str(s.reels.caption_ass_style or "").strip()
        self.window.reels_use_custom_ass = bool(self._custom_ass_style_value)
        self.window.reels_proofread = bool(s.text.proofread)
        self.window.reels_article = bool(s.text.article)

        self.window.sync_mode = str(s.sync.mode or "auto")
        self._refresh_enhance_availability()
        enhance_mode = str(s.sync.voice_enhance or "off")
        if enhance_mode != "off" and not sync_enhance.is_available(enhance_mode, self._repo_root):
            enhance_mode = "off"
        self.window.sync_enhance = enhance_mode
        self.window.sync_pause_duck = bool(s.sync.pause_duck_enabled)
        self.window.sync_ambience = bool(s.sync.ambience)
        self.window.sync_roughcut = bool(s.roughcut.enabled)
        self.window.sync_roughcut_llm = bool(s.roughcut.llm)
        self.window.quick_cut_pauses = bool(s.roughcut.cut_pauses)
        self.window.quick_pause_min_ds = max(
            3, min(50, int(round(float(s.roughcut.pause_min_s) * 10)))
        )
        self.window.quick_cut_fillers = bool(s.roughcut.cut_fillers)
        self.window.quick_cut_retakes = bool(s.roughcut.detect_retakes)
        self.window.quick_cut_action = "disable" if s.roughcut.mode == "disable" else "cut"
        self.window.sync_speakers = str(s.speakers.method or "auto")
        targets = set(s.export.targets)
        self.window.exp_fcpxml = "multicam" in targets or "fcpxml" in targets
        self.window.exp_xmeml = "xmeml" in targets
        self.window.exp_otio = "otio" in targets
        self.window.sync_markers = s.export.markers != "none"
        self.window.sync_review = bool(s.program.enabled)
        height = int(s.program.max_height or 720)
        self.window.sync_review_height = height if height in {360, 540, 720, 1080} else 720
        self._load_review_cuts(work_dir)
        self._load_tracks_and_cameras(work_dir)
        self._load_tuning_summary(work_dir)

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
                    default_val = getattr(sec_obj, item.key)
                    val = self._get_setting_value(dotted)
                    choices: list[str] = []
                    range_hint = ""
                    if isinstance(default_val, bool):
                        kind = "bool"
                    elif dotted in CHOICES:
                        kind = "choice"
                        choices = list(CHOICES[dotted])
                    elif isinstance(default_val, (int, float)):
                        kind = "number"
                        if dotted in RANGES:
                            lo, hi = RANGES[dotted]
                            range_hint = f"[{lo} .. {hi}]"
                    else:
                        kind = "text"
                        if dotted in LIST_CHOICES:
                            range_hint = ", ".join(LIST_CHOICES[dotted])
                    rows.append(
                        self.ui.SettingRow(
                            key=dotted,
                            section=sec.title,
                            group=grp.title,
                            label=item.label,
                            help=item.help,
                            kind=kind,
                            bool_val=bool(val) if kind == "bool" else False,
                            text_val="" if kind == "bool" else _format_setting_value(val),
                            choices=slint.ListModel(choices),
                            range_hint=range_hint,
                            error_msg=self._setting_errors.get(dotted, ""),
                            dirty=(dotted in self._edited_settings),
                        )
                    )
        self.window.settings_rows = slint.ListModel(rows)

    def _update_setting_bool(self, key: str, value: bool) -> None:
        self._edited_settings[key] = bool(value)
        self._setting_errors.pop(key, None)
        self.window.settings_status = f"Modified: {len(self._edited_settings)}"

    def _update_setting_choice(self, key: str, value: str) -> None:
        self._edited_settings[key] = str(value)
        self._setting_errors.pop(key, None)
        self.window.settings_status = f"Modified: {len(self._edited_settings)}"
        self._filter_settings(
            str(self.window.active_settings_section), str(self.window.settings_filter)
        )

    def _update_setting_text(
        self, key: str, raw: str, *, refresh_rows: bool = True
    ) -> None:
        sec_name, field_name = key.split(".", 1)
        current = getattr(getattr(self._project_settings, sec_name), field_name)
        try:
            parsed = _parse_setting_value(raw, current)
            if key in RANGES and isinstance(parsed, (int, float)):
                lo, hi = RANGES[key]
                if not (lo <= float(parsed) <= hi):
                    raise ValueError(f"must be in [{lo}, {hi}]")
            self._edited_settings[key] = parsed
            self._setting_errors.pop(key, None)
            self.window.settings_status = f"Modified: {len(self._edited_settings)}"
        except (ValueError, yaml.YAMLError) as exc:
            msg = f"{key}: {exc}"
            self._setting_errors[key] = msg
            self.window.settings_status = msg
        # Skip full model rebuild while typing so the active LineEdit keeps focus & cursor.
        if refresh_rows:
            self._filter_settings(
                str(self.window.active_settings_section), str(self.window.settings_filter)
            )

    def _save_all_settings(self) -> None:
        if self._setting_errors:
            bad_keys = ", ".join(sorted(self._setting_errors))
            self.window.settings_status = f"Fix invalid settings before saving: {bad_keys}"
            return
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
        except (SettingsError, ValueError, OSError) as exc:
            msg = str(exc)
            for dotted in self._edited_settings:
                if dotted in msg:
                    self._setting_errors[dotted] = msg
            self.window.settings_status = msg
            self._filter_settings(
                str(self.window.active_settings_section), str(self.window.settings_filter)
            )
            return
        self._setting_errors.clear()
        self._load_project_settings(self.source / "_studio")
        self._filter_settings(
            str(self.window.active_settings_section), str(self.window.settings_filter)
        )
        self.window.settings_status = "✓ Saved to _studio/settings.yaml"

    def _reset_all_settings(self) -> None:
        self._edited_settings.clear()
        self._setting_errors.clear()
        self._filter_settings(
            str(self.window.active_settings_section), str(self.window.settings_filter)
        )
        self.window.settings_status = ""

    # ------------------------------------------------------------------
    # Build Wizard Settings & Summary
    # ------------------------------------------------------------------

    def _quick_roughcut_fields(self) -> tuple[bool, dict[str, object]]:
        cut_pauses = bool(self.window.quick_cut_pauses)
        pause_min_s = round(max(0.3, min(5.0, int(self.window.quick_pause_min_ds) / 10.0)), 2)
        pause_keep_s = min(0.4, round(pause_min_s * 0.4, 2))
        cut_fillers = bool(self.window.quick_cut_fillers)
        cut_retakes = bool(self.window.quick_cut_retakes)
        cut_action = str(self.window.quick_cut_action or "cut")
        if cut_action not in {"cut", "disable"}:
            cut_action = "cut"
        any_cut = cut_pauses or cut_fillers or cut_retakes
        return any_cut, {
            "mode": cut_action,
            "cut_pauses": cut_pauses,
            "pause_min_s": pause_min_s,
            "pause_keep_s": pause_keep_s,
            "cut_fillers": cut_fillers,
            "detect_retakes": cut_retakes,
        }

    def build_changes(self) -> dict[str, dict[str, object]]:
        overlay = self._llm_settings_overlay()
        mode = str(self.window.mode)
        any_quick_cut, quick_roughcut = self._quick_roughcut_fields()
        targets: list[str] = []
        changes: dict[str, dict[str, object]]
        if mode in {"all", "full"}:
            want_ep = bool(self.window.out_episode)
            want_nle = bool(self.window.out_nle)
            want_reels = bool(self.window.out_reels)
            want_pub = bool(self.window.out_publish)
            if want_nle:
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
                    "crossgate": "auto",
                },
                "roughcut": {
                    "enabled": (want_ep or want_nle) and any_quick_cut,
                    **quick_roughcut,
                },
                "program": {
                    "enabled": want_ep,
                    "audio_master": "broadcast",
                    "loudness_lufs": -14.0,
                    "hdr_to_sdr": "auto",
                },
                "export": {"targets": targets, "markers": "cuts"},
                "reels": {
                    "enabled": want_reels,
                    "render": want_reels,
                    "framing": "crop",
                    "burn_subtitles": bool(self.window.reels_burn_subs),
                    "caption_preset": str(self.window.reels_caption_preset or ""),
                    "caption_ass_style": (
                        (self._custom_ass_style_value or "custom_subtitles.ass")
                        if bool(self.window.reels_use_custom_ass)
                        else ""
                    ),
                },
                "text": {"proofread": want_pub, "article": want_pub},
                "publish": {"enabled": want_pub, "thumbnails": want_pub},
                "deliver": {"enabled": True},
            }
        elif mode == "audio":
            min_s = float(self.window.reel_min_s)
            max_s = float(max(int(self.window.reel_max_s), int(self.window.reel_min_s) + 5))
            want_reels = bool(self.window.audio_reels)
            want_audiograms = want_reels and bool(self.window.audio_audiograms)
            want_publish = bool(self.window.audio_publish)
            changes = {
                "transcribe": {"language": str(self.window.language)},
                "sync": {"mode": "auto"},
                "speakers": {
                    "method": "pyannote" if bool(self.window.audio_diarize) else "off",
                    "device": "auto",
                },
                "roughcut": {"enabled": False},
                "program": {"enabled": False},
                "text": {
                    "proofread": bool(self.window.audio_proofread),
                    "article": bool(self.window.audio_article),
                },
                "reels": {
                    "enabled": want_reels,
                    "render": want_audiograms,
                    "layout": "audiogram",
                    "framing": "crop",
                    "tracking": False,
                    "reel_count": int(self.window.reels_count),
                    "story_count": int(self.window.stories_count),
                    "target_min_s": min_s,
                    "reel_max_s": max_s,
                    "loudness_lufs": -16.0,
                    "burn_subtitles": (
                        bool(self.window.reels_burn_subs) if want_audiograms else False
                    ),
                },
                "publish": {
                    "enabled": want_publish,
                    "chapters": True,
                    "social_posts": True,
                    "thumbnails": False,
                },
                "deliver": {"enabled": True},
            }
        elif mode == "clips":
            min_s = float(self.window.reel_min_s)
            max_s = float(max(int(self.window.reel_max_s), int(self.window.reel_min_s) + 5))
            changes = {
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
                    "caption_preset": str(self.window.reels_caption_preset or ""),
                    "caption_ass_style": (
                        (self._custom_ass_style_value or "custom_subtitles.ass")
                        if bool(self.window.reels_use_custom_ass)
                        else ""
                    ),
                },
                "text": {
                    "proofread": bool(self.window.reels_proofread),
                    "article": bool(self.window.reels_article),
                },
            }
        else:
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
                    "ambience": bool(self.window.sync_ambience),
                },
                "roughcut": {
                    "enabled": bool(self.window.sync_roughcut) and any_quick_cut,
                    "llm": bool(self.window.sync_roughcut_llm),
                    **quick_roughcut,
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

        selected_gpu = str(self.window.compute_gpu or "auto").strip().lower()
        compute_patch: dict[str, object] = {"gpu": selected_gpu}
        if selected_gpu == "cpu":
            compute_patch["allow_cpu"] = True
            changes.setdefault("transcribe", {})["device"] = "cpu"
            changes.setdefault("speakers", {})["device"] = "cpu"
        changes.setdefault("compute", {}).update(compute_patch)

        for sec, values in overlay.items():
            changes.setdefault(sec, {}).update(values)
        return changes

    def _quick_cut_summary(self, is_en: bool) -> str:
        items: list[str] = []
        if bool(self.window.quick_cut_pauses):
            sec = int(self.window.quick_pause_min_ds) / 10.0
            items.append(
                f"pauses > {sec:.1f}s" if is_en else f"паузы > {sec:.1f} с"
            )
        if bool(self.window.quick_cut_fillers):
            items.append("ohs/ahs" if is_en else "ohs/ahs")
        if bool(self.window.quick_cut_retakes):
            items.append("retakes" if is_en else "дубли")
        if not items:
            return "off" if is_en else "выкл"
        action = str(self.window.quick_cut_action or "cut")
        action_lbl = (
            ("split & disable + marker" if is_en else "отключать + маркер")
            if action == "disable"
            else ("delete + marker" if is_en else "удалять + маркер")
        )
        return f"{', '.join(items)} ({action_lbl})"

    def _update_summary(self) -> None:
        is_en = self.prefs.get("lang") == "en"
        if self.source is not None:
            try:
                from studio.core.recipes import detect_recipe

                recipe = detect_recipe([self.source])
                self.window.detected_recipe = recipe.title_en if is_en else recipe.title_ru
            except Exception:
                self.window.detected_recipe = ""
        elif self.batch_queue:
            try:
                from studio.core.recipes import detect_recipe

                recipe = detect_recipe([e.source_path for e in self.batch_queue])
                self.window.detected_recipe = recipe.title_en if is_en else recipe.title_ru
            except Exception:
                self.window.detected_recipe = ""
        else:
            self.window.detected_recipe = ""
        device_label = self._compute_device_label(str(self.window.compute_gpu or "auto"))
        if str(self.window.mode) == "all":
            count = len(self.batch_queue)
            names = ", ".join(e.name for e in self.batch_queue[:4])
            if count > 4:
                names += f" (+{count - 4})"
            src_line = names or ("none" if is_en else "не выбрано")
            outputs = ["Transcript" if is_en else "Транскрипт"]
            if bool(self.window.out_episode):
                outputs.append("Video MP4" if is_en else "Выпуск MP4")
            if bool(self.window.out_nle):
                outputs.append("Editor timelines" if is_en else "Проекты для видеоредакторов")
            if bool(self.window.out_reels):
                outputs.append("Reels 9:16" if is_en else "Клипы 9:16")
            if bool(self.window.out_publish):
                outputs.append("Publish texts" if is_en else "Тексты и публикация")
            cut_line = self._quick_cut_summary(is_en)
            self.window.summary_text = (
                f"Material ({count}): {src_line}\n"
                f"Language: {self.window.language}\n"
                f"Device: {device_label}\n"
                f"Quick cut: {cut_line}\n"
                f"Outputs: {', '.join(outputs)}"
                if is_en
                else f"Материал ({count}): {src_line}\n"
                f"Язык речи: {self.window.language}\n"
                f"Устройство: {device_label}\n"
                f"Быстрая чистка: {cut_line}\n"
                f"Результат: {', '.join(outputs)}"
            )
        elif str(self.window.mode) == "audio":
            count = len(self.batch_queue)
            names = ", ".join(e.name for e in self.batch_queue[:4])
            if count > 4:
                names += f" (+{count - 4})"
            src_line = names or ("none" if is_en else "не выбрано")
            steps = ["Whisper"]
            if bool(self.window.audio_diarize):
                steps.append("Pyannote")
            if bool(self.window.audio_proofread):
                steps.append("Proofread" if is_en else "Вычитка")
            if bool(self.window.audio_article):
                steps.append("Article" if is_en else "Статья")
            if bool(self.window.audio_reels):
                steps.append(
                    ("Audiograms 9:16" if is_en else "Аудиограммы 9:16")
                    if bool(self.window.audio_audiograms)
                    else ("Moments" if is_en else "Моменты")
                )
            if bool(self.window.audio_publish):
                steps.append("Publish pack" if is_en else "Публикация")
            self.window.summary_text = (
                f"Audio ({count}): {src_line}\n"
                f"Language: {self.window.language}\n"
                f"Device: {device_label}\n"
                f"Pipeline: {' → '.join(steps)}"
                if is_en
                else f"Аудио ({count}): {src_line}\n"
                f"Язык речи: {self.window.language}\n"
                f"Устройство: {device_label}\n"
                f"Этапы: {' → '.join(steps)}"
            )
        elif str(self.window.mode) == "clips":
            count = len(self.batch_queue)
            names = ", ".join(e.name for e in self.batch_queue[:4])
            if count > 4:
                names += f" (+{count - 4})"
            src_line = names or ("none" if is_en else "не выбрано")
            self.window.summary_text = (
                f"Videos ({count}): {src_line}\n"
                f"Language: {self.window.language}\n"
                f"Device: {device_label}\n"
                f"Clips per video: {self.window.reels_count} "
                f"({self.window.reel_min_s}–{self.window.reel_max_s}s), "
                f"stories: {self.window.stories_count}\n"
                f"Layout: {self.window.reels_layout}"
                if is_en
                else f"Видео ({count}): {src_line}\n"
                f"Язык речи: {self.window.language}\n"
                f"Устройство: {device_label}\n"
                f"Клипов на видео: {self.window.reels_count} "
                f"({self.window.reel_min_s}–{self.window.reel_max_s} с), "
                f"сторис: {self.window.stories_count}\n"
                f"Раскладка: {self.window.reels_layout}"
            )
        else:
            src = str(self.source or ("none" if is_en else "не выбрана"))
            cut_line = self._quick_cut_summary(is_en)
            self.window.summary_text = (
                f"Folder: {src}\n"
                f"Language: {self.window.language}\n"
                f"Device: {device_label}\n"
                f"Quick cut: {cut_line}\n"
                f"Sync: {self.window.sync_mode} · Voice: {self.window.sync_enhance}"
                f"{' · Ambience' if bool(self.window.sync_ambience) else ''}\n"
                f"Speakers: {self.window.sync_speakers}"
                if is_en
                else f"Папка: {src}\n"
                f"Язык речи: {self.window.language}\n"
                f"Устройство: {device_label}\n"
                f"Быстрая чистка: {cut_line}\n"
                f"Синхронизация: {self.window.sync_mode} · Звук: {self.window.sync_enhance}"
                f"{' · Эмбиент' if bool(self.window.sync_ambience) else ''}\n"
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
        self._log_buffer.clear()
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
        self._log_buffer.clear()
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
        selected_gpu = str(self.window.compute_gpu or "auto").strip().lower()
        proc = subprocess.Popen(
            launch_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=gpu_device_env(device_spec=selected_gpu),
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
        self.window.enhance_deepfilter_ok = sync_enhance.is_available(
            "deepfilter", self._repo_root
        )
        self.window.enhance_denoise_ok = denoise_ok
        self.window.enhance_mossformer_ok = sync_enhance.is_available(
            "mossformer", self._repo_root
        )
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
        if kind == "module":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            self._busy_module = None
            self._refresh_modules_panel()
            self._refresh_enhance_availability()
            if code == 0:
                self.window.active_nav = 3
            return
        if kind == "fetch":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            dest = self._fetch_dest
            self._fetch_dest = None
            if code == 0 and dest is not None and dest.exists():
                self.window.youtube_url_input = ""
                self._apply_manual_path(str(dest))
                self.window.active_nav = 0
                self.window.wizard_step = 1
            elif code != 0:
                self.window.status_hint = f"YouTube download failed (exit {code})"
            return
        if kind == "preview":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            if code == 0 and self.source is not None:
                preview_dir = self.source / "_studio" / "preview"
                mp4s = sorted(preview_dir.glob("*.mp4")) if preview_dir.is_dir() else []
                if mp4s:
                    self._open_path_cross_platform(mp4s[-1])
            return
        if kind == "cameras":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            if code == 0 and self.source is not None:
                self._load_tracks_and_cameras(self.source / "_studio")
            return
        if kind == "tune":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            if code == 0 and self.source is not None:
                self._load_tuning_summary(self.source / "_studio")
            self.window.active_nav = 5
            return
        if kind == "doctor":
            self.window.is_running = False
            self.window.progress = 1.0 if code == 0 else 0.0
            self.window.doctor_summary = "\n".join(self._log_buffer)
            self.window.active_nav = 5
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
        if self.source is not None:
            self._load_review_cuts(self.source / "_studio")
            self._load_tracks_and_cameras(self.source / "_studio")
        self.window.active_nav = 2

    # ------------------------------------------------------------------
    # Rough-cut Review, Recorder Tracks, Speaker Cameras & Quick Tools
    # ------------------------------------------------------------------

    @staticmethod
    def _open_path_cross_platform(target: Path) -> None:
        import sys

        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return
        opener = shutil.which("open") if sys.platform == "darwin" else shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, str(target)])

    # ------------------------------------------------------------------
    # F15: Show Profiles & 1-click recommended install
    # ------------------------------------------------------------------

    def _refresh_show_profiles(self) -> None:
        from studio.core.profiles import list_profiles

        slugs = [p.slug for p in list_profiles()]
        self.window.show_profiles = slint.ListModel(slugs)

    def _apply_show_profile(self, slug: str) -> None:
        if not slug.strip():
            return
        from studio.core.profiles import apply_profile_to_settings
        from studio.core.settings_store import save_settings

        self.window.selected_profile = slug
        if self.source is None:
            return
        work_dir = self.source / "_studio"
        current = load_settings([work_dir / "settings.yaml"]).to_dict()
        merged = apply_profile_to_settings(slug, current)
        save_settings(work_dir, merged)
        self._load_project_settings(work_dir)
        self._update_summary()

    def _save_show_profile(self, name: str) -> None:
        clean = name.strip()
        if not clean:
            return
        from studio.core.profiles import save_profile

        changes = self.build_changes()
        save_profile(clean, changes)
        self._refresh_show_profiles()
        self.window.selected_profile = clean

    def _install_recommended_stack(self) -> None:
        from studio.core.capabilities import inspect_compute
        from studio.modules.binaries import auto_setup_plan_and_install

        comp = inspect_compute()
        gpus = comp.get("gpus") if isinstance(comp, dict) else []
        vram_gb = 0.0
        if isinstance(gpus, list) and gpus and isinstance(gpus[0], dict):
            vram_gb = float(gpus[0].get("memory_total_mb", 0.0)) / 1024.0
        report = auto_setup_plan_and_install(auto=False, vram_gb=vram_gb)
        rec = report["recommended_gguf"]
        self.window.llm_status_msg = (
            f"Recommended: {rec['params']} {rec['quant']} (~{rec['approx_size_gb']} GB, "
            f"VRAM {vram_gb:.1f} GB)."
        )
        # Kick off background installation of missing binaries when available in catalog/manifest.
        def _bg() -> None:
            try:
                res = auto_setup_plan_and_install(auto=True, vram_gb=vram_gb)
                states = ", ".join(
                    f"{k}:{v}" for k, v in (res.get("binaries") or {}).items()
                )
                self._events.put(("log", f"Setup: {states or 'done'} · {rec['params']}"))
            except Exception as exc:
                self._events.put(("log", str(exc)))

        threading.Thread(target=_bg, daemon=True).start()

    # ------------------------------------------------------------------
    # F16: Post-sync visual timeline, Semantic Search & Edit by Text
    # ------------------------------------------------------------------

    def _refresh_result_timeline_and_transcript(self, project: Project) -> None:
        from studio.core.transcript import Transcript
        from studio.slint_gui.result_timeline import build_result_timeline

        model = build_result_timeline(project)
        color_map = {
            "green": slint.Color("#22c55e"),
            "yellow": slint.Color("#eab308"),
            "red": slint.Color("#ef4444"),
            "neutral": slint.Color("#94a3b8"),
        }
        track_rows = []
        for track in model.tracks:
            worst_color = "neutral"
            drift_val: float | None = None
            start_s = 0.0
            end_s = 0.0
            if track.clips:
                start_s = min(c.start_s for c in track.clips)
                end_s = max(c.end_s for c in track.clips)
                drifts = [c.drift_ms for c in track.clips if c.drift_ms is not None]
                if drifts:
                    drift_val = max(drifts, key=abs)
                colors = [c.color for c in track.clips]
                if "red" in colors:
                    worst_color = "red"
                elif "yellow" in colors:
                    worst_color = "yellow"
                elif "green" in colors:
                    worst_color = "green"
            track_rows.append(
                self.ui.ResultTimelineRow(
                    track_id=track.track_id,
                    label=track.label,
                    role=track.role,
                    drift_label=(f"{drift_val:.1f} ms" if drift_val is not None else ""),
                    status_color=color_map[worst_color],
                    span_label=f"{start_s:.1f}s – {end_s:.1f}s",
                )
            )
        self.window.result_timeline_tracks = slint.ListModel(track_rows)
        counts: dict[str, int] = {}
        for m in model.markers:
            counts[m.kind] = counts.get(m.kind, 0) + 1
        self.window.result_timeline_markers_summary = (
            " · ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
        )

        tl_path = project.transcripts.get("edited") or project.transcripts.get("timeline")
        if tl_path is not None and tl_path.is_file():
            try:
                self._result_transcript_cache = Transcript.load(tl_path)
            except (OSError, ValueError):
                self._result_transcript_cache = None
        else:
            self._result_transcript_cache = None
        self._render_transcript_rows(str(self.window.transcript_search_query or ""))

    def _render_transcript_rows(self, query: str) -> None:
        tx = self._result_transcript_cache
        if tx is None:
            self.window.transcript_segments = slint.ListModel([])
            return
        rows = []
        cleaned = query.strip()
        if cleaned:
            from studio.core.semantic_search import search_transcript

            hits = search_transcript(tx, cleaned, top_k=50)
            for hit in hits:
                rows.append(
                    self.ui.TranscriptSegRow(
                        index=hit.index,
                        start_s=float(hit.start_s),
                        end_s=float(hit.end_s),
                        span_label=f"{hit.start_s:.1f}s – {hit.end_s:.1f}s",
                        speaker="",
                        text=hit.text,
                        is_cut=(hit.index in self._cut_segment_indices),
                        score_label=f"{hit.score:.2f}",
                    )
                )
        else:
            for idx, seg in enumerate(tx.segments[:200]):
                rows.append(
                    self.ui.TranscriptSegRow(
                        index=idx,
                        start_s=float(seg.start),
                        end_s=float(seg.end),
                        span_label=f"{seg.start:.1f}s – {seg.end:.1f}s",
                        speaker="",
                        text=seg.text,
                        is_cut=(idx in self._cut_segment_indices),
                        score_label="",
                    )
                )
        self.window.transcript_segments = slint.ListModel(rows)

    def _search_transcript(self, query: str) -> None:
        self.window.transcript_search_query = query
        self._render_transcript_rows(query)

    def _toggle_transcript_cut(self, seg_index: int, cut: bool) -> None:
        tx = self._result_transcript_cache
        if tx is None or self.source is None or not (0 <= seg_index < len(tx.segments)):
            return
        from studio.slint_gui.result_timeline import toggle_cut_override

        seg = tx.segments[seg_index]
        toggle_cut_override(
            self.source / "_studio",
            float(seg.start),
            float(seg.end),
            cut=cut,
            reason="edit_by_text",
        )
        if cut:
            self._cut_segment_indices.add(seg_index)
        else:
            self._cut_segment_indices.discard(seg_index)
        self._render_transcript_rows(str(self.window.transcript_search_query or ""))

    def _create_reel_from_segment(self, seg_index: int) -> None:
        tx = self._result_transcript_cache
        if tx is None or self.source is None or not (0 <= seg_index < len(tx.segments)):
            return
        from studio.slint_gui.result_timeline import add_custom_moment

        seg = tx.segments[seg_index]
        title = seg.text.strip()[:60] or f"Clip {seg_index + 1}"
        add_custom_moment(
            self.source / "_studio", float(seg.start), float(seg.end), title=title, hook=title
        )

    def _load_review_cuts(self, studio_dir: Path) -> None:
        proj_json = studio_dir / "project.json"
        if proj_json.is_file():
            try:
                self._refresh_result_timeline_and_transcript(Project.load(proj_json))
            except (OSError, ValueError):
                pass
        edit_file = studio_dir / "stages" / "roughcut" / "edit.json"
        if not edit_file.is_file():
            self.window.cuts = slint.ListModel([])
            return
        try:
            data = json.loads(edit_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.window.cuts = slint.ListModel([])
            return
        rows = []
        for item in data.get("cuts") or []:
            if not isinstance(item, dict):
                continue
            start = float(item.get("start", 0.0))
            end = float(item.get("end", 0.0))
            conf = item.get("confidence")
            conf_label = f"{float(conf):.2f}" if isinstance(conf, (int, float)) else ""
            rows.append(
                self.ui.CutRow(
                    cut_id=str(item.get("id", "")),
                    span_label=(
                        f"{format_duration_short(start) or '0:00'}–"
                        f"{format_duration_short(end) or '0:00'}"
                    ),
                    reason=str(item.get("reason", "")),
                    confidence_label=conf_label,
                    note=str(item.get("note") or ""),
                    accepted=bool(item.get("accepted", False)),
                )
            )
        self.window.cuts = slint.ListModel(rows)

    def _toggle_cut_accepted(self, cut_id: str, accepted: bool) -> None:
        from studio.stages.roughcut import review_cut

        if self.source is None:
            return
        project_path = self.source / "_studio" / "project.json"
        if not project_path.is_file():
            return
        project = Project.load(project_path)
        review_cut(project, str(cut_id), accepted=bool(accepted))
        self._load_review_cuts(self.source / "_studio")

    def _preview_cut_audio(self, cut_id: str, *, applied: bool = False) -> None:
        from studio.core.preview import audio_sources, preview_ranges, render_preview
        from studio.core.transcript import Transcript

        if self.source is None:
            return
        studio_dir = self.source / "_studio"
        project_path = studio_dir / "project.json"
        edit_file = studio_dir / "stages" / "roughcut" / "edit.json"
        if not project_path.is_file() or not edit_file.is_file():
            return
        data = json.loads(edit_file.read_text(encoding="utf-8"))
        cut = next((c for c in data.get("cuts", []) if str(c.get("id")) == str(cut_id)), None)
        if cut is None:
            return
        start, end = float(cut["start"]), float(cut["end"])
        project = Project.load(project_path)
        duration = end + 1.5
        tl_path = project.transcripts.get("timeline")
        if tl_path is not None and tl_path.is_file():
            try:
                duration = max(end, float(Transcript.load(tl_path).duration))
            except (OSError, ValueError):
                pass
        else:
            sources = audio_sources(project)
            ends = [
                s.placement.offset_s + s.placement.duration_s * s.placement.k
                for s in sources
                if s.placement is not None
            ]
            if ends:
                duration = max(end, max(ends))
        ranges = preview_ranges(start, end, context_s=1.5, applied=applied, duration=duration)
        if not ranges:
            ranges = [(start, end)]
        out_dir = studio_dir / "preview"
        out_dir.mkdir(parents=True, exist_ok=True)
        suffix = "after" if applied else "before"
        out_wav = out_dir / f"cut-{cut_id}-{suffix}.wav"
        wav_path, _kind = render_preview(project, ranges, out_wav)
        self._open_path_cross_platform(wav_path)

    def _build_proxy_preview(self) -> None:
        if self.source is None or self._proc is not None:
            return
        self._log_buffer.clear()
        self._sync_work_log()
        self.window.progress = 0.0
        self.window.progress_label = "Building proxy preview…"
        self.window.is_running = True
        self.window.active_nav = 1
        cmd = python_command("studio.cli.main", ["preview", str(self.source)])
        self._launch_subprocess(cmd, kind="preview")

    def _load_tracks_and_cameras(self, studio_dir: Path) -> None:
        project_path = studio_dir / "project.json"
        if not project_path.is_file():
            self.window.recorder_tracks = slint.ListModel([])
            self.window.speaker_cameras = slint.ListModel([])
            return
        try:
            project = Project.load(project_path)
        except (OSError, ValueError):
            self.window.recorder_tracks = slint.ListModel([])
            self.window.speaker_cameras = slint.ListModel([])
            return
        track_rows = [
            self.ui.TrackRow(
                asset_id=t.asset_id,
                channels_label=",".join(str(ch) for ch in t.channels),
                speaker=str(t.speaker or ""),
                enabled=bool(t.enabled),
            )
            for t in project.recorder_tracks
        ]
        from studio.core.recorder_tracks import project_speakers

        known_speakers: list[str] = list(project_speakers(project))
        known_speakers.extend(str(sp) for sp in project.speaker_cameras)
        diar_path = studio_dir / "stages" / "speakers" / "diarization.json"
        if diar_path.is_file():
            try:
                raw_diar = json.loads(diar_path.read_text(encoding="utf-8"))
                turns = (
                    raw_diar
                    if isinstance(raw_diar, list)
                    else raw_diar.get("turns") or raw_diar.get("segments") or []
                )
                for turn in turns:
                    if isinstance(turn, dict) and turn.get("speaker"):
                        known_speakers.append(str(turn["speaker"]))
            except (OSError, ValueError):
                pass
        unique_speakers = sorted({
            sp for sp in known_speakers
            if sp.strip() and sp.strip().lower() not in {"unknown", "overlap"}
        })
        cam_rows = [
            self.ui.SpeakerCamRow(
                speaker=sp, camera=str(project.speaker_cameras.get(sp, ""))
            )
            for sp in unique_speakers
        ]
        self.window.recorder_tracks = slint.ListModel(track_rows)
        self.window.speaker_cameras = slint.ListModel(cam_rows)

    def _update_track(
        self, asset_id: str, channels_label: str, speaker: str, enabled: bool
    ) -> None:
        from studio.core.recorder_tracks import set_track

        if self.source is None:
            return
        project_path = self.source / "_studio" / "project.json"
        if not project_path.is_file():
            return
        channels = tuple(int(part.strip()) for part in channels_label.split(",") if part.strip())
        project = Project.load(project_path)
        set_track(project, str(asset_id), channels, speaker=str(speaker), enabled=bool(enabled))
        project.save(project_path)
        self._load_tracks_and_cameras(self.source / "_studio")

    def _update_speaker_camera(self, speaker: str, camera: str) -> None:
        if self.source is None:
            return
        project_path = self.source / "_studio" / "project.json"
        if not project_path.is_file():
            return
        project = Project.load(project_path)
        cam = camera.strip()
        if cam:
            project.speaker_cameras[str(speaker)] = cam
        else:
            project.speaker_cameras.pop(str(speaker), None)
        project.save(project_path)
        self._load_tracks_and_cameras(self.source / "_studio")

    def _auto_bind_cameras(self) -> None:
        if self.source is None or self._proc is not None:
            return
        self._log_buffer.clear()
        self._sync_work_log()
        self.window.progress = 0.0
        self.window.progress_label = "Auto-binding speaker cameras…"
        self.window.is_running = True
        self.window.active_nav = 1
        cmd = python_command("studio.cli.main", ["cameras", str(self.source), "--auto"])
        self._launch_subprocess(cmd, kind="cameras")

    def _run_autotune(self) -> None:
        if self.source is None or self._proc is not None:
            return
        self._log_buffer.clear()
        self._sync_work_log()
        self.window.progress = 0.0
        self.window.progress_label = "Running auto-tune…"
        self.window.is_running = True
        self.window.active_nav = 1
        cmd = python_command("studio.cli.main", ["tune", str(self.source)])
        self._launch_subprocess(cmd, kind="tune")

    def _load_tuning_summary(self, studio_dir: Path) -> None:
        tuning_path = studio_dir / "tuning.json"
        if not tuning_path.is_file():
            self.window.has_tuning_result = False
            self.window.tuning_summary = ""
            return
        try:
            data = json.loads(tuning_path.read_text(encoding="utf-8"))
            recs = (
                data.get("recommendations")
                or data.get("settings")
                or data.get("recommended")
                or {}
            )
            self.window.tuning_summary = (
                json.dumps(recs, ensure_ascii=False, indent=2)
                if recs
                else json.dumps(data, ensure_ascii=False, indent=2)
            )
            self.window.has_tuning_result = True
        except (OSError, ValueError):
            self.window.has_tuning_result = False

    def _apply_tuning(self) -> None:
        if self.source is None:
            return
        studio_dir = self.source / "_studio"
        tuning_path = studio_dir / "tuning.json"
        if not tuning_path.is_file():
            return
        data = json.loads(tuning_path.read_text(encoding="utf-8"))
        overlay = (
            data.get("recommendations")
            or data.get("settings")
            or data.get("recommended")
            or {}
        )
        if isinstance(overlay, dict) and overlay:
            save_settings(studio_dir, overlay)
            self._load_project_settings(studio_dir)
            self.window.tuning_summary = "✓ Applied tuning to _studio/settings.yaml"

    def _open_subtitle_editor(self) -> None:
        import sys
        import webbrowser

        editor = self._repo_root / "studio" / "resources" / "subtitle_editor" / "subtitles.html"
        if not editor.is_file() and getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                editor = (
                    Path(meipass) / "studio" / "resources" / "subtitle_editor" / "subtitles.html"
                )
        if editor.is_file():
            from urllib.parse import urlencode

            query_params: dict[str, str] = {"target": "_studio/custom_subtitles.ass"}
            if self.batch_queue:
                query_params["project"] = self.batch_queue[0].source_path.name
            url = f"{editor.as_uri()}?{urlencode(query_params)}"
            webbrowser.open(url)
            self.window.status_hint = get_strings(str(self.prefs.get("language") or "ru")).get(
                "hint_custom_ass",
                "Save your style from the editor to _studio/custom_subtitles.ass",
            )

    def _run_doctor(self) -> None:
        if self._proc is not None:
            return
        self._log_buffer.clear()
        self._sync_work_log()
        self.window.progress = 0.0
        self.window.progress_label = "Running diagnostics…"
        self.window.is_running = True
        cmd = python_command("studio.cli.main", ["doctor"])
        self._launch_subprocess(cmd, kind="doctor")

    def _summarize_project(self, workspace: Path, code: int) -> str:
        if code != 0:
            lines = [f"✖ {workspace.name}: exited with code {code}"]
            if self._last_error_lines:
                lines.append("")
                lines.extend(self._last_error_lines[-8:])
            return "\n".join(lines)
        studio_dir = workspace / "_studio"
        path = studio_dir / "project.json"
        if not path.is_file():
            return f"✓ {workspace}"
        project = Project.load(path)
        issues: list[str] = []

        report_path = studio_dir / "report.json"
        if report_path.is_file():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
                if isinstance(report, dict):
                    for item in report.get("review") or []:
                        if isinstance(item, dict):
                            name = (
                                item.get("camera")
                                or item.get("asset")
                                or item.get("name")
                                or "?"
                            )
                            status = item.get("status") or item.get("reason") or "review"
                            issues.append(f"  • {name}: {status}")
                        elif item:
                            issues.append(f"  • {item}")
                    for key in ("blocked", "failures", "warnings"):
                        val = report.get(key)
                        if isinstance(val, list):
                            for item in val:
                                issues.append(f"  • [{key}] {item}")
                        elif val:
                            issues.append(f"  • [{key}] {val}")
            except (OSError, ValueError):
                pass

        verify_path = studio_dir / "stages" / "sync" / "verify.json"
        if verify_path.is_file():
            try:
                verify = json.loads(verify_path.read_text(encoding="utf-8"))
                clips = (
                    verify
                    if isinstance(verify, list)
                    else (verify.get("clips") or verify.get("cameras") or [])
                )
                if isinstance(clips, list):
                    for clip in clips:
                        if not isinstance(clip, dict):
                            continue
                        status = str(clip.get("status") or "").lower()
                        if status in {"fail", "failed", "inconclusive", "error", "warning", "warn"}:
                            name = (
                                clip.get("name")
                                or clip.get("camera")
                                or clip.get("asset_id")
                                or "?"
                            )
                            shift_ms = clip.get("shift_ms")
                            if shift_ms is None and clip.get("residual_s") is not None:
                                shift_ms = float(clip["residual_s"]) * 1000.0
                            shift_txt = (
                                f" ({shift_ms:+.1f} ms)"
                                if isinstance(shift_ms, (int, float))
                                else ""
                            )
                            issues.append(f"  • {name}: {status}{shift_txt}")
            except (OSError, ValueError):
                pass

        icon = "⚠" if issues else "✓"
        lines = [f"{icon} {project.source_dir}"]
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
        if issues:
            lines.append("  Review / Sync warnings:")
            lines.extend(issues)
        return "\n".join(lines)

    def _open_export_folder(self) -> None:
        import sys

        if self.source is None:
            return
        studio_dir = self.source / "_studio"
        deliver_cfg = getattr(getattr(self, "_project_settings", None), "deliver", None)
        ready_name = str(deliver_cfg.folder_name) if deliver_cfg is not None else "READY"
        ready_dir = self.source / ready_name
        if ready_dir.is_dir():
            target = ready_dir
        elif getattr(self, "workflow", "") == "clips":
            reels_dir = studio_dir / "stages" / "reel_render"
            fallback = studio_dir if studio_dir.exists() else self.source
            target = reels_dir if reels_dir.exists() else fallback
        else:
            export_dir = studio_dir / "export"
            target = export_dir if export_dir.exists() else self.source
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return
        if sys.platform == "darwin":
            opener = shutil.which("open")
        else:
            opener = shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, str(target)])


def load_slint_ui() -> tuple[Any, Any]:
    """Compile and instantiate the Slint StudioWindow without running the event loop."""
    import sys

    ui_path = Path(__file__).resolve().parent / "ui" / "app.slint"
    if not ui_path.is_file() and getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            ui_path = Path(meipass) / "studio" / "slint_gui" / "ui" / "app.slint"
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
