#!/usr/bin/env python3
"""Capture real Slint desktop GUI screenshots for BormoStudio README.

Run under xvfb-run:
    xvfb-run -a -s "-screen 0 1360x880x24" .venv/bin/python tools/generate_readme_screenshots.py
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import tempfile
from pathlib import Path

os.environ["SLINT_BACKEND"] = "winit-software"

import slint  # noqa: E402

from studio.core.project import Asset, AssetKind, AssetRole, Project, SourcePlacement  # noqa: E402
from studio.core.transcript import Segment, Transcript, Word  # noqa: E402
from studio.slint_gui.controller import StudioController, load_slint_ui  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCREENSHOTS_DIR = ROOT / "docs" / "screenshots"


def _grab_screen(out_path: Path, display: str) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "x11grab",
        "-video_size",
        "1240x820",
        "-i",
        display,
        "-frames:v",
        "1",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)
    print(f"Captured {out_path.relative_to(ROOT)}")


def _build_demo_project(tmp_root: Path, lang: str) -> Project:
    src = tmp_root / "Episode_42_Local_AI_Production"
    work = src / "_studio"
    tx_dir = work / "stages" / "timeline"
    sync_dir = work / "stages" / "sync"
    tx_dir.mkdir(parents=True)
    sync_dir.mkdir(parents=True)

    tx_path = tx_dir / "transcript.json"
    if lang == "en":
        segments = [
            Segment(
                0.0,
                11.4,
                words=(
                    Word("Welcome!", 0.0, 1.1),
                    Word("Today", 1.2, 2.1),
                    Word("we", 2.2, 2.7),
                    Word("show", 2.8, 3.6),
                    Word("how", 3.7, 4.3),
                    Word("to", 4.4, 4.8),
                    Word("produce", 4.9, 6.1),
                    Word("a", 6.2, 6.5),
                    Word("multicam", 6.6, 8.1),
                    Word("podcast", 8.2, 9.5),
                    Word("locally.", 9.6, 11.4),
                ),
            ),
            Segment(
                11.8,
                24.5,
                words=(
                    Word("Clock", 11.8, 13.0),
                    Word("drift", 13.1, 14.2),
                    Word("correction,", 14.3, 16.0),
                    Word("speaker", 16.1, 17.5),
                    Word("diarization,", 17.6, 19.6),
                    Word("and", 19.7, 20.3),
                    Word("vertical", 20.4, 21.8),
                    Word("reels", 21.9, 23.0),
                    Word("run", 23.1, 23.7),
                    Word("automatically.", 23.8, 24.5),
                ),
            ),
            Segment(
                25.0,
                36.2,
                words=(
                    Word("You", 25.0, 25.6),
                    Word("get", 25.7, 26.3),
                    Word("Final", 26.4, 27.4),
                    Word("Cut,", 27.5, 28.4),
                    Word("Premiere,", 28.5, 30.0),
                    Word("OTIO", 30.1, 31.2),
                    Word("timelines", 31.3, 33.1),
                    Word("and", 33.2, 33.8),
                    Word("a", 33.9, 34.2),
                    Word("clean", 34.3, 35.1),
                    Word("READY/", 35.2, 36.2),
                ),
            ),
            Segment(
                36.8,
                48.0,
                words=(
                    Word("Zero", 36.8, 37.9),
                    Word("cloud", 38.0, 39.2),
                    Word("uploads", 39.3, 40.9),
                    Word("—", 41.0, 41.4),
                    Word("every", 41.5, 42.6),
                    Word("stage", 42.7, 44.0),
                    Word("runs", 44.1, 45.2),
                    Word("on", 45.3, 46.0),
                    Word("your", 46.1, 47.0),
                    Word("GPU.", 47.1, 48.0),
                ),
            ),
        ]
    else:
        segments = [
            Segment(
                0.0,
                11.4,
                words=(
                    Word("Привет!", 0.0, 1.1),
                    Word("Сегодня", 1.2, 2.3),
                    Word("разбираем,", 2.4, 3.8),
                    Word("как", 3.9, 4.4),
                    Word("собрать", 4.5, 5.7),
                    Word("мультикамерный", 5.8, 7.6),
                    Word("подкаст", 7.7, 8.9),
                    Word("полностью", 9.0, 10.2),
                    Word("локально.", 10.3, 11.4),
                ),
            ),
            Segment(
                11.8,
                24.5,
                words=(
                    Word("Главный", 11.8, 12.9),
                    Word("плюс", 13.0, 13.8),
                    Word("в", 13.9, 14.1),
                    Word("том,", 14.2, 14.8),
                    Word("что", 14.9, 15.4),
                    Word("синхронизация", 15.5, 17.5),
                    Word("дрейфа", 17.6, 18.7),
                    Word("часов", 18.8, 19.7),
                    Word("и", 19.8, 20.0),
                    Word("нарезка", 20.1, 21.4),
                    Word("рилсов", 21.5, 22.8),
                    Word("идут", 22.9, 23.5),
                    Word("автоматически.", 23.6, 24.5),
                ),
            ),
            Segment(
                25.0,
                36.2,
                words=(
                    Word("А", 25.0, 25.4),
                    Word("на", 25.5, 25.9),
                    Word("выходе", 26.0, 27.1),
                    Word("сразу", 27.2, 28.1),
                    Word("получаем", 28.2, 29.6),
                    Word("проект", 29.7, 30.8),
                    Word("для", 30.9, 31.4),
                    Word("Final", 31.5, 32.3),
                    Word("Cut,", 32.4, 33.1),
                    Word("Premiere", 33.2, 34.4),
                    Word("и", 34.5, 34.8),
                    Word("папку", 34.9, 35.5),
                    Word("READY.", 35.6, 36.2),
                ),
            ),
            Segment(
                36.8,
                48.0,
                words=(
                    Word("И", 36.8, 37.1),
                    Word("никакие", 37.2, 38.4),
                    Word("исходники", 38.5, 40.2),
                    Word("не", 40.3, 40.7),
                    Word("улетают", 40.8, 42.1),
                    Word("в", 42.2, 42.5),
                    Word("облако", 42.6, 44.0),
                    Word("—", 44.1, 44.4),
                    Word("всё", 44.5, 45.2),
                    Word("считается", 45.3, 46.7),
                    Word("на", 46.8, 47.2),
                    Word("GPU.", 47.3, 48.0),
                ),
            ),
        ]

    tx = Transcript(
        source_audio=src / "Zoom_H6_Master.wav",
        language=lang,
        duration=2740.0,
        segments=segments,
    )
    tx.save(tx_path)

    (sync_dir / "verify.json").write_text(
        json.dumps(
            {
                "clips": {
                    "cam-host": {"max_drift_ms": 1.4},
                    "cam-guest": {"max_drift_ms": 2.1},
                    "cam-wide": {"max_drift_ms": 2.8},
                }
            }
        ),
        encoding="utf-8",
    )

    project = Project(
        source_dir=src,
        work_dir=work,
        assets=[
            Asset("cam-host", Path("CamA_Host_SonyFX3.mp4"), AssetKind.VIDEO, AssetRole.CAMERA),
            Asset("cam-guest", Path("CamB_Guest_SonyA7S3.mp4"), AssetKind.VIDEO, AssetRole.CAMERA),
            Asset("cam-wide", Path("CamC_Wide_DJIPocket3.mp4"), AssetKind.VIDEO, AssetRole.CAMERA),
            Asset("rec-main", Path("Zoom_H6_Master.wav"), AssetKind.AUDIO, AssetRole.RECORDER),
        ],
        placements=[
            SourcePlacement("cam-host", 0.0, 0.0, 2740.0, 1.0),
            SourcePlacement("cam-guest", 0.0, 0.0, 2740.0, 1.0),
            SourcePlacement("cam-wide", 0.0, 0.0, 2740.0, 1.0),
            SourcePlacement("rec-main", 0.0, 0.0, 2740.0, 1.0),
        ],
        transcripts={"timeline": tx_path},
    )
    project.save(work / "project.json")
    return project


def main() -> None:
    import sys

    lang = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in ("en", "ru") else "ru"
    out_dir = SCREENSHOTS_DIR / "en" if lang == "en" else SCREENSHOTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    display = os.environ.get("DISPLAY", ":99")

    with tempfile.TemporaryDirectory(prefix="bormostudio_shots_") as tmp:
        tmp_root = Path(tmp)
        project = _build_demo_project(tmp_root, lang)

        ui_module, window = load_slint_ui()
        ctrl = StudioController(ui_module, window)
        try:
            window.show_onboarding = False
            window.ui_lang = lang
            window.mode = "all"
            window.has_source = True
            window.source_display = "Episode_42_Local_AI_Production"
            window.source_meta = (
                "3 cameras (4K) · 1 recorder (24-bit WAV) · 45m 40s"
                if lang == "en"
                else "3 камеры (4K) · 1 рекордер (24-bit WAV) · 45 мин 40 сек"
            )
            window.hardware_profile_line = (
                "GPU: NVIDIA GeForce RTX 3090 (24 GB VRAM) · NVENC · RAM 64 GB"
            )
            window.out_episode = True
            window.out_nle = True
            window.out_reels = True
            window.out_publish = True
            window.show_profiles = slint.ListModel(
                ["podcast-weekly", "interview-2cam", "solo-screencast"]
            )
            window.selected_profile = "podcast-weekly"
            ctrl.source = project.source_dir
            ctrl._refresh_result_timeline_and_transcript(project)

            window.show()

            shots = [
                ("gui_start_dark.png", {"dark_mode": True, "active_nav": 0, "wizard_step": 0}),
                ("gui_start_light.png", {"dark_mode": False, "active_nav": 0, "wizard_step": 0}),
                ("gui_result_timeline.png", {"dark_mode": True, "active_nav": 2}),
                ("gui_modules_llm.png", {"dark_mode": True, "active_nav": 3}),
                ("gui_settings.png", {"dark_mode": True, "active_nav": 4}),
            ]

            state: dict[str, int] = {"idx": 0, "phase": 0}
            timer = slint.Timer()

            def _tick() -> None:
                idx = state["idx"]
                if idx >= len(shots):
                    timer.stop()
                    slint.quit_event_loop()
                    return
                filename, props = shots[idx]
                if state["phase"] == 0:
                    for k, v in props.items():
                        setattr(window, k, v)
                    state["phase"] = 1
                else:
                    _grab_screen(out_dir / filename, display)
                    state["idx"] += 1
                    state["phase"] = 0

            timer.start(slint.TimerMode.Repeated, datetime.timedelta(milliseconds=700), _tick)
            slint.run_event_loop()
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    main()
