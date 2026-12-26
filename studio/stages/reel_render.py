"""Render verified moments in their declared transcript time domain."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from studio.core.audio_master import find_censor_spans, master_audio_file
from studio.core.av_calibration import calibration_view, picture_shifts
from studio.core.budget import current_budget
from studio.core.caption_styles import (
    CaptionOptions,
    TimedWord,
    build_cues,
    resolve_caption_ass_style,
    to_styled_ass,
)
from studio.core.digest import file_digest
from studio.core.framing import load_reel_overrides, overrides_path, reel_settings
from studio.core.launch import frozen_root
from studio.core.media import BT709_TAG_ARGS, probe, should_tonemap
from studio.core.names import models_dir
from studio.core.proc import run_logged
from studio.core.project import Project, stable_fingerprint
from studio.core.settings import fingerprint_view
from studio.core.subtitles import Cue, edit_path, load_edits, to_ass
from studio.core.timeline import EditMap, KeepRange, TimeDomain
from studio.core.transcript import Segment, Transcript, Word, to_srt
from studio.core.transcript_index import TranscriptIndex
from studio.core.voice_fill import PLAYBACK_PREFIX
from studio.reels.analysis.selection import quality_filters, quality_reasons
from studio.reels.analysis.speaker_context import speaker_at, speaker_turns
from studio.reels.clip_edges import ClipEdges, clip_intervals
from studio.reels.markdown import write_reel_instagram_txt, write_reel_markdown
from studio.reels.subtitle_sync import TimedWord as SyncWord
from studio.reels.subtitle_sync import heard_words, judge, load_model
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput
from studio.stages.program import ProgramPiece, program_pieces, render_project_program
from studio.stages.reel_codec import (
    codec_input_args,
    codec_vf_suffix,
    encoder_report,
    video_codec_args,
)
from studio.stages.reel_finish import (
    check_clip,
    concat_preview,
    export_format,
    normalize_loudness,
    render_cover,
)
from studio.stages.reel_layout import (
    packaged_fonts,
    reel_title,
    render_audiogram,
    title_band_height,
    title_filter,
)
from studio.stages.reels import _settings, _transcript_path


class ReelRenderStage:
    id = "reel_render"
    title = "Render reels"
    after: tuple[str, ...] = ("reels", "program")
    # Settings that can change this stage's result; they alone enter its fingerprint.
    settings_keys: tuple[str, ...] = ("reels", "program", "program.hdr_to_sdr",
                                     "sync.camera_av_offset_ms",
                                     "sync.camera_av_offset_ms_by_camera")
    optional_after = ("program",)
    gpu = GpuUse.NONE

    def effective_gpu(self, settings: dict[str, Any]) -> GpuUse:
        conf = _settings(settings)
        if conf.get("tracking", False) and str(conf.get("tracking_device", "cuda")).lower() not in {
            "cpu", "mps",
        }:
            return GpuUse.TORCH
        if str(conf.get("encoder", "auto")).lower() not in {"cpu", "libx264", "videotoolbox"}:
            return GpuUse.NVENC
        return GpuUse.NONE

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        conf = _settings(settings)
        if not conf.get("tracking", False):
            return [Requirement("binary", "ffmpeg", "render reels")]
        # Tracking falls back to a static crop, so vision pieces are optional.
        reqs = [
            Requirement("binary", "ffmpeg", "render reels"),
            Requirement("module", "vision", "face tracking", optional=True),
            Requirement("model", "yunet", "face detection for tracking", optional=True),
        ]
        if conf.get("active_speaker", True):
            reqs.append(
                Requirement("model", "light-asd", "active speaker for tracking", optional=True)
            )
        return reqs

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        if not _settings(settings).get("render", False):
            return Decision.skip("reels rendering is disabled")
        if not project.outputs.get("reels"):
            return Decision.blocked("no verified moments are available", "run reels")
        path = _transcript_path(project)
        if path is None:
            return Decision.blocked("no transcript is available", "run timeline")
        if Transcript.load(path).time_domain is TimeDomain.EDITED and not project.outputs.get(
            "program"
        ):
            return Decision.blocked("edited moments need the review program", "enable program")
        return Decision.run({})

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        inputs = [*project.outputs.get("reels", []), *project.outputs.get("program", []),
                  *project.outputs.get("speakers", [])]
        inputs.extend(project.source_dir / asset.path for asset in project.assets)
        inputs.extend(
            path
            for key, paths in project.outputs.items()
            if key.startswith(("sync:", PLAYBACK_PREFIX))
            for path in paths
        )
        transcript = _transcript_path(project)
        if transcript:
            inputs.append(transcript)
        overrides = overrides_path(project.work_dir)
        if overrides.is_file():
            inputs.append(overrides)
        saved = project.work_dir / "subtitles"
        if saved.is_dir():
            inputs.extend(sorted(saved.glob("*.json")))
        custom_ass_raw = str(_settings(settings).get("caption_ass_style") or "").strip()
        if custom_ass_raw:
            custom_ass = resolve_caption_ass_style(
                custom_ass_raw, project.work_dir, project.source_dir
            )
            if custom_ass is not None:
                inputs.append(custom_ass)
        model_dir = models_dir()
        if _settings(settings).get("tracking", False):
            inputs.extend(
                model_dir / name
                for name in ("face_detection_yunet_2023mar.onnx", "light_asd_talkset.model")
            )
        broll_raw = str(_settings(settings).get("broll_dir") or "").strip()
        if broll_raw:
            broll_dir = Path(broll_raw).expanduser()
            if not broll_dir.is_absolute():
                for base in (project.work_dir, project.source_dir):
                    if (base / broll_dir).is_dir():
                        broll_dir = base / broll_dir
                        break
            if broll_dir.is_dir():
                inputs.extend(sorted(p for p in broll_dir.iterdir() if p.is_file()))
        custom_moments = project.work_dir / "custom_moments.json"
        if custom_moments.is_file():
            inputs.append(custom_moments)
        return stable_fingerprint(
            "reel-render-v7",
            fingerprint_view("reels", _settings(settings)),
            (settings.get("program") or {}).get("hdr_to_sdr", "auto"),
            settings.get("program", {}), project.speaker_cameras,
            project.to_dict()["assets"],
            [str(placement) for placement in project.placements],
            {
                key: [str(path) for path in paths]
                for key, paths in project.outputs.items()
                if key.startswith(("sync:", PLAYBACK_PREFIX))
            },
            [(str(path), _digest(path, project.work_dir)) for path in inputs if path.is_file()],
            *filter(None, [calibration_view(settings)]),
        )

    def run(self, context: StageContext) -> StageOutput:
        settings = _settings(context.settings)
        transcript_path = _transcript_path(context.project)
        if transcript_path is None:
            raise ValueError("no transcript is available")
        transcript = Transcript.load(transcript_path)
        selection_report = next(
            (
                path
                for path in context.project.outputs.get("reels", [])
                if path.name == "report.json"
            ),
            None,
        )
        if selection_report:
            selection = json.loads(selection_report.read_text(encoding="utf-8"))
            if selection.get("time_domain") != transcript.time_domain.value or selection.get(
                "transcript_fingerprint"
            ) != stable_fingerprint(transcript.to_dict()):
                raise ValueError("moments belong to a different transcript; rerun reels selection")
        moments_path = next(
            path for path in context.project.outputs.get("reels", []) if path.name == "moments.json"
        )
        moments = json.loads(moments_path.read_text(encoding="utf-8"))
        directory = context.work_dir / "stages" / "reel_render"
        directory.mkdir(parents=True, exist_ok=True)
        artifacts: list[Path] = []
        entries = []
        rejected_rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        finished: list[Path] = []
        overrides = load_reel_overrides(context.project.work_dir)
        fps = str(settings.get("render_fps", "25"))
        bounds = [(float(moment["start"]), float(moment["end"])) for moment in moments]
        for start, end in bounds:
            if not 0 <= start < end <= transcript.duration:
                raise ValueError("moment is outside its transcript")
        # Edges follow the speech: a lead-in before the first word, a tail
        # after the last, never into a neighbouring word or reel.
        intervals = clip_intervals(bounds, TranscriptIndex.from_transcript(transcript),
                                   ClipEdges.from_settings(settings), duration=transcript.duration)
        filters = quality_filters(settings)
        sync_rows: list[dict[str, Any]] = []
        sync_model: Any = None
        sync_enabled = bool(settings.get("caption_whisper_sync", False))
        try:
            turns = speaker_turns(context.project, transcript)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            turns = []
            warnings.append(f"speaker turns unavailable for captions: {exc}")
        batch_tracking: dict[str, dict[str, Any]] = {}
        program_media = next(iter(context.project.outputs.get("program", ())), None)
        timeline_pieces: dict[str, ProgramPiece] = {}
        if transcript.time_domain is TimeDomain.TIMELINE:
            for number, moment in enumerate(moments, 1):
                stem = f"reel-{number:03d}"
                reasons = quality_reasons(moment, filters)
                if reasons and not settings.get("render_rejected", False):
                    continue
                b_start, b_end = intervals[number - 1]
                piece = _single_source_piece(
                    context.project, b_start, b_end, context.settings, stem=stem
                )
                if piece is not None:
                    timeline_pieces[stem] = piece
        if settings.get("tracking", False) and len(moments) > 1:
            batch_items: list[tuple[str, Path, float, float, int, int]] = []
            for number, moment in enumerate(moments, 1):
                stem = f"reel-{number:03d}"
                reasons = quality_reasons(moment, filters)
                if reasons and not settings.get("render_rejected", False):
                    continue
                b_start, b_end = intervals[number - 1]
                key = str(moment.get("candidate_id") or stem)
                override = overrides.get(key, overrides.get(stem))
                reel_cfg = reel_settings(settings, override)
                if not reel_cfg.get("tracking", False):
                    continue
                layout_cfg = str(reel_cfg.get("layout", "video"))
                tw = int(reel_cfg.get("width", 1080))
                th = int(reel_cfg.get("height", 1920))
                if layout_cfg == "title":
                    th -= title_band_height(reel_cfg)
                if transcript.time_domain is TimeDomain.EDITED and program_media is not None:
                    batch_items.append(
                        (stem, program_media, b_start, max(0.01, b_end - b_start), tw, th)
                    )
                elif transcript.time_domain is TimeDomain.TIMELINE:
                    span = _single_source_span(
                        context.project, b_start, b_end, context.settings, stem=stem
                    )
                    if span is not None:
                        src_path, f_start, f_end = span
                        batch_items.append(
                            (stem, src_path, f_start, max(0.01, f_end - f_start), tw, th)
                        )
            if len(batch_items) > 1:
                context.progress(0.05, f"tracking {len(batch_items)} reels")
                batch_tracking = tracking_filter_batch(batch_items, settings)
        hdr_mode = str(
            (context.settings.get("program") or {}).get("hdr_to_sdr", "auto")
            if isinstance(context.settings.get("program"), dict)
            else "auto"
        )
        total_moments = max(1, len(moments))
        sync_lock = threading.Lock()
        progress_lock = threading.Lock()
        completed_count = 0
        program_size: list[int | None] | None = None
        if transcript.time_domain is TimeDomain.EDITED and program_media is not None:
            try:
                p_info = probe(program_media)
                program_size = [p_info.width, p_info.height]
            except (OSError, RuntimeError, ValueError):
                program_size = None

        def _get_sync_model() -> Any:
            nonlocal sync_model, sync_enabled
            with sync_lock:
                if not sync_enabled:
                    return None
                if sync_model is None:
                    try:
                        sync_model = load_sync_model(context.settings)
                    except Exception as exc:  # noqa: BLE001 - an extra check, not a gate
                        sync_enabled = False
                        warnings.append(f"caption sync skipped: no Whisper model ({exc})")
                        return None
                return sync_model

        def _render_one_reel(number: int, moment: dict[str, Any]) -> dict[str, Any]:
            nonlocal completed_count
            stem = f"reel-{number:03d}"
            local_artifacts: list[Path] = []
            local_warnings: list[str] = []
            local_rejected: list[dict[str, Any]] = []
            local_sync: list[dict[str, Any]] = []
            reasons = quality_reasons(moment, filters)
            if reasons and not settings.get("render_rejected", False):
                local_rejected.append({"reel": stem, "candidate_id": moment.get("candidate_id"),
                                       "start": moment["start"], "end": moment["end"],
                                       "title": moment.get("title"), "score": moment.get("score"),
                                       "reasons": reasons, "encoded": False})
                return {"artifacts": local_artifacts, "warnings": local_warnings,
                        "rejected": local_rejected, "sync": local_sync,
                        "entry": None, "finished": None}
            folder = directory / "rejected" if reasons else directory
            folder.mkdir(parents=True, exist_ok=True)
            start, end = intervals[number - 1]
            duration = end - start
            key = str(moment.get("candidate_id") or stem)
            override = overrides.get(key, overrides.get(stem))
            reel = reel_settings(settings, override)
            if str(reel.get("aspect", "custom")) != "custom":
                from studio.stages.reel_layout import resolve_aspect_size

                asp_w, asp_h = resolve_aspect_size(reel)
                reel = {**reel, "width": asp_w, "height": asp_h}
            layout = str(reel.get("layout", "video"))
            title_override = (override or {}).get("title")
            title = reel_title(moment, reel, str(title_override) if title_override else None)
            video = folder / f"{stem}.mp4"
            frame: Path | None = None
            source_size: list[int | None] | None = None
            framing_report: dict[str, object] = {"tracking": "disabled"}
            precomputed = batch_tracking.get(stem)
            if layout != "audiogram" and isinstance(precomputed, dict):
                pre_face = precomputed.get("face_rate")
                minimum = float(settings.get("face_min_ratio", 0.3))
                if (isinstance(pre_face, (int, float)) and minimum > 0
                        and pre_face < minimum and not reasons
                        and not settings.get("render_rejected", False)):
                    reasons.append(f"face ratio {pre_face:.2f} < {minimum:.2f}")
                    local_rejected.append({
                        "reel": stem, "candidate_id": moment.get("candidate_id"),
                        "start": moment["start"], "end": moment["end"],
                        "title": moment.get("title"), "score": moment.get("score"),
                        "reasons": reasons, "encoded": False})
                    return {"artifacts": local_artifacts, "warnings": local_warnings,
                            "rejected": local_rejected, "sync": local_sync,
                            "entry": None, "finished": None}
            tl_piece = timeline_pieces.get(stem)
            if layout == "audiogram":
                with tempfile.TemporaryDirectory(prefix="bstudio-reel-audio-") as temporary:
                    audio = Path(temporary) / "audio.wav"
                    reel_audio(context.project, transcript, start, end, audio)
                    render_audiogram(audio, video, title, duration, reel)
                framing = "audiogram"
            elif transcript.time_domain is TimeDomain.EDITED and program_media is not None:
                # Single-pass fast path: extract unframed still directly from the
                # program source and encode trim + framing/tracking + title band in
                # ONE H.264 pass (zero intermediate *-framed.mp4 re-encodes).
                frame = folder / f"{stem}-frame.jpg"
                render_cover(program_media, frame, start + duration / 3)
                local_artifacts.append(frame)
                source_size = list(program_size) if program_size is not None else None
                framing = str(reel.get("framing", "source"))
                zoom_amt = float(reel.get("faceless_zoom", 0.0) or 0.0)
                if zoom_amt > 0.0 and framing == "fit" and layout == "video":
                    from studio.stages.reel_layout import faceless_zoom_filter

                    framing_report["faceless_zoom_filter"] = faceless_zoom_filter(
                        int(reel.get("width", 1080)),
                        int(reel.get("height", 1920)),
                        duration,
                        zoom=zoom_amt,
                        fps=str(fps),
                    )
                area = ({**reel, "height": int(reel.get("height", 1920))
                         - title_band_height(reel)} if layout == "title" else reel)
                if layout == "title" and framing == "source":
                    area["framing"] = "fit"
                framing_report = render_edited_reel_single_pass(
                    program_media,
                    video,
                    start,
                    duration,
                    fps,
                    area,
                    title=title if layout == "title" else "",
                    title_settings=reel if layout == "title" else None,
                    precomputed_tracking=precomputed,
                    hdr_to_sdr=hdr_mode,
                )
            elif (
                transcript.time_domain is TimeDomain.TIMELINE
                and tl_piece is not None
                and tl_piece.video is not None
            ):
                # Single-pass fast path for single-camera TIMELINE reels (Short Clips).
                frame = folder / f"{stem}-frame.jpg"
                render_cover(tl_piece.video, frame, tl_piece.video_in_s + tl_piece.duration_s / 3)
                local_artifacts.append(frame)
                try:
                    p_info = probe(tl_piece.video)
                    source_size = [p_info.width, p_info.height]
                except (OSError, RuntimeError, ValueError):
                    source_size = None
                framing = str(reel.get("framing", "source"))
                zoom_amt = float(reel.get("faceless_zoom", 0.0) or 0.0)
                if zoom_amt > 0.0 and framing == "fit" and layout == "video":
                    from studio.stages.reel_layout import faceless_zoom_filter

                    framing_report["faceless_zoom_filter"] = faceless_zoom_filter(
                        int(reel.get("width", 1080)),
                        int(reel.get("height", 1920)),
                        duration,
                        zoom=zoom_amt,
                        fps=str(fps),
                    )
                area = ({**reel, "height": int(reel.get("height", 1920))
                         - title_band_height(reel)} if layout == "title" else reel)
                if layout == "title" and framing == "source":
                    area["framing"] = "fit"
                separate_audio = (
                    tl_piece.audio is not None
                    and (
                        tl_piece.audio != tl_piece.video
                        or abs(tl_piece.video_in_s - tl_piece.audio_in_s) > 1e-4
                    )
                )
                framing_report = render_edited_reel_single_pass(
                    tl_piece.video,
                    video,
                    tl_piece.video_in_s,
                    tl_piece.duration_s,
                    fps,
                    area,
                    title=title if layout == "title" else "",
                    title_settings=reel if layout == "title" else None,
                    precomputed_tracking=precomputed,
                    audio_source=tl_piece.audio if separate_audio else None,
                    audio_start=tl_piece.audio_in_s if separate_audio else None,
                    hdr_to_sdr=hdr_mode,
                )
            else:
                render_reel_source(context.project, context.settings, transcript,
                                   start, end, stem, video, fps)
                # The unframed still lets the editor preview any crop instantly.
                frame = folder / f"{stem}-frame.jpg"
                render_cover(video, frame, duration / 3)
                local_artifacts.append(frame)
                info = probe(video)
                source_size = [info.width, info.height]
                framing = str(reel.get("framing", "source"))
                zoom_amt = float(reel.get("faceless_zoom", 0.0) or 0.0)
                if zoom_amt > 0.0 and framing == "fit" and layout == "video":
                    from studio.stages.reel_layout import faceless_zoom_filter

                    framing_report["faceless_zoom_filter"] = faceless_zoom_filter(
                        int(reel.get("width", 1080)),
                        int(reel.get("height", 1920)),
                        duration,
                        zoom=zoom_amt,
                        fps=str(fps),
                    )
                if layout == "screencast":
                    from studio.stages.reel_layout import compose_screencast

                    framed = folder / f"{stem}-framed.mp4"
                    compose_screencast(video, framed, duration, reel)
                    framed.replace(video)
                    framing_report = {"tracking": "screencast"}
                elif layout == "title" or framing != "source":
                    framed = folder / f"{stem}-framed.mp4"
                    area = ({**reel, "height": int(reel.get("height", 1920))
                             - title_band_height(reel)} if layout == "title" else reel)
                    if layout == "title" and framing == "source":
                        area["framing"] = "fit"
                    framing_report = reframe_video(
                        video,
                        framed,
                        area,
                        title=title if layout == "title" else "",
                        title_duration=duration,
                        title_settings=reel if layout == "title" else None,
                        precomputed_tracking=precomputed,
                        hdr_to_sdr=hdr_mode,
                    )
                    framed.replace(video)
            if layout != "audiogram":
                face_rate = framing_report.get("face_rate")
                minimum = float(settings.get("face_min_ratio", 0.3))
                if (isinstance(face_rate, (int, float)) and minimum > 0
                        and face_rate < minimum and not reasons):
                    reasons.append(f"face ratio {face_rate:.2f} < {minimum:.2f}")
                    if not settings.get("render_rejected", False):
                        # Too few faces to follow: nobody publishes it.
                        for path in (video, frame):
                            if path is not None:
                                path.unlink(missing_ok=True)
                        if frame is not None:
                            local_artifacts.remove(frame)
                        local_rejected.append({
                            "reel": stem, "candidate_id": moment.get("candidate_id"),
                            "start": moment["start"], "end": moment["end"],
                            "title": moment.get("title"), "score": moment.get("score"),
                            "reasons": reasons, "encoded": False})
                        return {"artifacts": local_artifacts, "warnings": local_warnings,
                                "rejected": local_rejected, "sync": local_sync,
                                "entry": None, "finished": None}
                    moved = directory / "rejected"
                    moved.mkdir(exist_ok=True)
                    for path in (video, frame):
                        if path is not None:
                            path.replace(moved / path.name)
                    if frame is not None:
                        local_artifacts[local_artifacts.index(frame)] = moved / frame.name
                        frame = moved / frame.name
                    folder, video = moved, moved / video.name
            lufs = float(settings.get("loudness_lufs", -14.0))
            published_video = context.project.work_dir / video.relative_to(context.work_dir)
            local = clip_transcript(transcript, start, end, published_video)
            censor_mode = str(settings.get("censor_audio", "off"))
            censor_patterns = [str(item) for item in settings.get("caption_censor", [])]
            censor_spans = (
                find_censor_spans(local.words, censor_patterns)
                if censor_mode != "off" and censor_patterns
                else []
            )
            music_raw = str(settings.get("music_path", "") or "").strip()
            music_file = Path(music_raw).expanduser() if music_raw else None
            if music_file is not None and not music_file.is_absolute():
                for base in (context.project.work_dir, context.project.source_dir):
                    if (base / music_file).is_file():
                        music_file = base / music_file
                        break
            valid_music = music_file if (music_file is not None and music_file.is_file()) else None
            if music_raw and valid_music is None:
                local_warnings.append(f"{stem}: background music file not found: {music_raw}")
            if censor_spans or valid_music is not None:
                master_res = master_audio_file(
                    video,
                    video,
                    profile="off",
                    target_lufs=lufs,
                    audio_bitrate=str(settings.get("audio_bitrate", "192k")),
                    censor_spans=censor_spans,
                    censor_mode=censor_mode,
                    music_path=valid_music,
                )
                loudness = (
                    master_res["loudness"]
                    if isinstance(master_res.get("loudness"), dict)
                    else {"status": str(master_res.get("status", "mastered"))}
                )
            else:
                loudness = (
                    normalize_loudness(video, lufs, str(settings.get("audio_bitrate", "192k")))
                    if lufs
                    else {"status": "source"}
                )
            cover = None
            if settings.get("covers", True):
                cover = folder / f"{stem}-cover.jpg"
                render_cover(video, cover, duration / 3, hdr_to_sdr=hdr_mode)
                local_artifacts.append(cover)
            wm_raw = str(settings.get("watermark_path", "") or "").strip()
            if wm_raw:
                from studio.core.branding import apply_watermark, resolve_optional_path

                wm_file = resolve_optional_path(
                    wm_raw, context.project.work_dir, context.project.source_dir
                )
                if wm_file is not None:
                    apply_watermark(
                        video,
                        wm_file,
                        video,
                        position=str(settings.get("watermark_position", "top_right")),
                        opacity=float(settings.get("watermark_opacity", 0.85)),
                        encoder=str(settings.get("encoder", "auto")),
                    )
                else:
                    local_warnings.append(f"{stem}: watermark file not found: {wm_raw}")
            hook_sfx = str(reel.get("hook_sfx", "off") or "off")
            if hook_sfx != "off" and not reasons:
                from studio.stages.reel_layout import mix_hook_sfx

                mix_hook_sfx(video, video, hook_sfx)
            # Auto B-roll overlays strictly BEFORE subtitle burning so captions stay on top.
            broll_raw = str(settings.get("broll_dir", "") or "").strip()
            broll_stock = str(settings.get("broll_stock", "off") or "off")
            if (broll_raw or broll_stock != "off") and not reasons:
                from studio.reels.broll import (
                    BrollAsset,
                    apply_broll_overlays,
                    fetch_stock_broll_clips,
                    index_local_broll,
                    select_broll_inserts,
                )

                broll_assets: list[BrollAsset] = []
                if broll_raw:
                    b_dir = Path(broll_raw).expanduser()
                    if not b_dir.is_absolute():
                        for base in (context.project.work_dir, context.project.source_dir):
                            if (base / b_dir).is_dir():
                                b_dir = base / b_dir
                                break
                    if b_dir.is_dir():
                        broll_assets.extend(index_local_broll(b_dir))
                from studio.core.semantic_search import SearchSegment

                broll_segs = [
                    SearchSegment(
                        index=idx,
                        start_s=float(s.start),
                        end_s=float(s.end),
                        text=s.text,
                    )
                    for idx, s in enumerate(local.segments)
                    if s.text.strip()
                ]
                if not broll_assets and broll_stock in {"pexels", "pixabay"}:
                    broll_assets.extend(
                        fetch_stock_broll_clips(
                            [(s.start_s, s.end_s, s.text) for s in broll_segs],
                            broll_stock,
                            context.project.work_dir / "cache" / "broll",
                        )
                    )
                if broll_assets and broll_segs:
                    inserts = select_broll_inserts(
                        broll_segs,
                        broll_assets,
                        max_inserts=int(settings.get("broll_max_inserts", 3)),
                        clip_s=float(settings.get("broll_clip_s", 3.0)),
                    )
                    if inserts:
                        broll_out = folder / f"{stem}-broll.mp4"
                        apply_broll_overlays(video, inserts, broll_out, settings=reel)
                        broll_out.replace(video)
            edited = edit_path(context.project.work_dir, stem).is_file()
            captions_from = local
            # A second Whisper pass over the reel's own sound fixes drifted
            # caption timings; saved edits from the editor win over it.
            if sync_enabled and not edited and local.words and not reasons:
                active_sync_model = _get_sync_model()
                if active_sync_model is not None:
                    with sync_lock:
                        captions_from, sync_report = sync_captions(
                            active_sync_model, video, local, transcript.language, settings)
                    local_sync.append({"reel": stem, **sync_report})
            cues, style = load_edits(context.project.work_dir, stem,
                                     local if edited else captions_from)
            portrait = ((framing != "source" or layout != "video")
                        and int(settings.get("height", 1920)) > int(settings.get("width", 1080)))
            # Priority: manual cue edits > custom .ass style > caption_preset > default.
            custom_ass_raw = str(settings.get("caption_ass_style") or "").strip()
            custom_ass_path: Path | None = None
            if custom_ass_raw:
                custom_ass_path = resolve_caption_ass_style(
                    custom_ass_raw, context.project.work_dir, context.project.source_dir
                )
                if custom_ass_path is None:
                    local_warnings.append(
                        f"{stem}: custom ASS style not found: {custom_ass_raw}"
                    )
            use_custom_ass = custom_ass_path is not None and not edited
            use_preset = bool(settings.get("caption_preset")) and not edited and not use_custom_ass
            styled = use_custom_ass or use_preset
            options: CaptionOptions | None = None
            caption_cues: list[Any] = []
            if styled:
                play_res = (1080, 1920) if portrait else (1920, 1080)
                if use_custom_ass and custom_ass_path is not None:
                    try:
                        options = CaptionOptions.from_ass_file(
                            custom_ass_path, settings, play_res=play_res
                        )
                    except (OSError, ValueError) as exc:
                        local_warnings.append(
                            f"{stem}: invalid custom ASS style ({custom_ass_path.name}): {exc}"
                        )
                        use_custom_ass = False
                        if settings.get("caption_preset"):
                            options = replace(
                                CaptionOptions.from_settings(settings), play_res=play_res
                            )
                        else:
                            styled = False
                            options = None
                else:
                    options = replace(
                        CaptionOptions.from_settings(settings), play_res=play_res
                    )
                if styled and options is not None:
                    caption_cues = build_cues(
                        [TimedWord(w.text, w.start, w.end,
                                   speaker_at(turns, start + (w.start + w.end) / 2))
                         for w in captions_from.words], options)
                    cues = [Cue(cue.start, cue.end, cue.text) for cue in caption_cues]
            subtitle_transcript = replace(
                local,
                segments=[Segment(cue.start, cue.end, text_override=cue.text) for cue in cues],
            )
            json_path, srt_path = folder / f"{stem}.json", folder / f"{stem}.srt"
            local.save(json_path)
            srt_path.write_text(to_srt(subtitle_transcript), encoding="utf-8")
            local_artifacts.extend((video, json_path, srt_path))
            ass_path = folder / f"{stem}.ass"
            translate_to = str(settings.get("subtitle_translate_to", "") or "").strip()
            bilingual = bool(settings.get("subtitle_bilingual", False))
            if translate_to and cues:
                from studio.core.translate import (
                    SourceCue,
                    build_bilingual_ass,
                    make_llm_translator,
                    translate_cues,
                )

                src_cues = [
                    SourceCue(idx, float(c.start), float(c.end), c.text)
                    for idx, c in enumerate(cues, 1)
                ]
                translated = translate_cues(
                    src_cues,
                    translate_to,
                    translator=make_llm_translator(context.settings, context.project.work_dir),
                    cache_path=context.project.work_dir / "cache" / "translations.json",
                )
                if bilingual:
                    ass_path.write_text(
                        build_bilingual_ass(
                            translated,
                            width=int(reel.get("width", 1080)),
                            height=int(reel.get("height", 1920)),
                        ),
                        encoding="utf-8",
                    )
                else:
                    tr_transcript = replace(
                        local,
                        segments=[
                            Segment(tc.start_s, tc.end_s, text_override=tc.translated)
                            for tc in translated
                        ],
                    )
                    srt_path.write_text(to_srt(tr_transcript), encoding="utf-8")
                    tr_cues = [Cue(tc.start_s, tc.end_s, tc.translated) for tc in translated]
                    ass_path.write_text(
                        to_ass(tr_cues, style, portrait=portrait), encoding="utf-8"
                    )
            else:
                ass_path.write_text(
                    to_styled_ass(caption_cues, options) if styled and options is not None
                    else to_ass(cues, style, portrait=portrait),
                    encoding="utf-8",
                )
            local_artifacts.append(ass_path)
            captioned = None
            # Rejected reels are kept for review only, so they skip captions.
            if settings.get("burn_subtitles", False) and not reasons:
                captioned = folder / f"{stem}-captioned.mp4"
                burn_subtitles(video, ass_path, captioned, settings)
                local_artifacts.append(captioned)
            problems: list[str] = []
            if settings.get("qa", True) and not reasons:
                for checked in (video, captioned):
                    if checked is not None:
                        problems += check_clip(checked, expected_s=duration,
                                               blackdetect=bool(settings.get("qa_blackdetect")))
                if problems:
                    # A broken reel is moved aside and named, never shipped.
                    local_warnings.append(f"{stem} failed QA: {'; '.join(problems)}")
                    moved = directory / "rejected"
                    moved.mkdir(exist_ok=True)
                    for broken in (video, captioned):
                        if broken is not None:
                            target = moved / broken.name
                            broken.replace(target)
                            local_artifacts[local_artifacts.index(broken)] = target
                    video = moved / video.name
                    captioned = moved / captioned.name if captioned is not None else None
            outcome = "rejected" if reasons else "failed" if problems else "ok"
            publish = captioned or video
            exports: dict[str, str] = {}
            if outcome == "ok":
                for kind, enabled in (("webm", "export_webm"), ("gif", "export_gif"),
                                      ("audio", "export_audio")):
                    if settings.get(enabled, False):
                        try:
                            exports[kind] = export_format(publish, kind).name
                            local_artifacts.append(publish.with_suffix(
                                {"webm": ".webm", "gif": ".gif", "audio": ".m4a"}[kind]))
                        except RuntimeError as exc:
                            local_warnings.append(f"{stem}: {kind} export failed: {exc}")
            # Ready-to-post description and caption beside every encoded reel.
            local_artifacts.append(write_reel_markdown(moment, video))
            local_artifacts.append(write_reel_instagram_txt(
                moment, video, rejection_reasons=[*reasons, *problems] or None))
            if outcome != "ok":
                local_rejected.append({"reel": stem, "candidate_id": moment.get("candidate_id"),
                                       "start": moment["start"], "end": moment["end"],
                                       "title": moment.get("title"), "score": moment.get("score"),
                                       "reasons": [*reasons, *problems], "encoded": True})
            entry = {
                "candidate_id": moment.get("candidate_id"),
                "outcome": outcome,
                "video": str(video.relative_to(directory)),
                "transcript": json_path.name,
                "subtitles": srt_path.name,
                "styled_subtitles": ass_path.name,
                "caption_preset": options.preset if styled and options is not None else None,
                "caption_ass_style": (
                    str(custom_ass_path)
                    if use_custom_ass and custom_ass_path is not None
                    else None
                ),
                "captioned": captioned.name if captioned is not None else None,
                "moment_start": float(moment["start"]),
                "moment_end": float(moment["end"]),
                "source_start": start,
                "source_end": end,
                "source_time_domain": transcript.time_domain.value,
                "reel_key": key,
                "layout": layout,
                "title": title if layout != "video" else None,
                "framing": framing,
                "framing_report": framing_report,
                "crop_x": reel.get("crop_x", 0.5) if framing == "crop" else None,
                "frame": frame.name if frame else None,
                "source_size": source_size,
                "override": bool(override),
                "loudness": loudness,
                "cover": cover.name if cover else None,
                "qa": problems,
                "exports": exports,
            }
            with progress_lock:
                completed_count += 1
                context.progress(
                    0.1 + 0.8 * (completed_count / total_moments),
                    f"rendered reel {completed_count}/{total_moments}",
                )
            return {"artifacts": local_artifacts, "warnings": local_warnings,
                    "rejected": local_rejected, "sync": local_sync,
                    "entry": entry, "finished": publish if outcome == "ok" else None}

        workers = _render_worker_count(settings, directory)
        indexed = list(enumerate(moments, 1))
        if workers > 1 and len(indexed) > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(indexed))) as executor:
                results = list(
                    executor.map(lambda pair: _render_one_reel(pair[0], pair[1]), indexed)
                )
        else:
            results = [_render_one_reel(number, moment) for number, moment in indexed]
        for res in results:
            artifacts.extend(res["artifacts"])
            warnings.extend(res["warnings"])
            rejected_rows.extend(res["rejected"])
            sync_rows.extend(res["sync"])
            if res["entry"] is not None:
                entries.append(res["entry"])
            if res["finished"] is not None:
                finished.append(res["finished"])
        if sync_rows:
            sync_path = directory / "subtitle_sync.json"
            sync_path.write_text(json.dumps({"clips": sync_rows}, ensure_ascii=False, indent=2)
                                 + "\n", encoding="utf-8")
            artifacts.append(sync_path)
        rejected_path = directory / "rejected.json"
        rejected_path.write_text(json.dumps(rejected_rows, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
        artifacts.append(rejected_path)
        preview = directory / "reels-preview.mp4"
        context.progress(0.95, "building preview reel")
        preview_ok = bool(settings.get("preview_reel", True)) and concat_preview(finished, preview)
        if preview_ok:
            artifacts.append(preview)
        report = directory / "render.json"
        report.write_text(json.dumps({
            "schema_version": 2,
            "encoder": encoder_report(settings),
            "reels": entries,
            "rejected": len(rejected_rows),
            "failed_qa": sum(1 for entry in entries if entry["outcome"] == "failed"),
            "preview": preview.name if preview_ok else None,
        }, ensure_ascii=False, indent=2) + "\n")
        artifacts.append(report)
        return StageOutput(
            tuple(artifacts),
            {
                "outputs": {**context.project.outputs, "reel_render": artifacts},
            },
            warnings=tuple(warnings),
        )


def load_sync_model(all_settings: dict[str, Any]) -> Any:
    """The caption check's Whisper: reels.caption_sync_model, else transcribe.model."""
    reels = _settings(all_settings)
    transcribe = all_settings.get("transcribe", {})
    transcribe = transcribe if isinstance(transcribe, dict) else {}
    name = str(reels.get("caption_sync_model") or transcribe.get("model") or "large-v3")
    return load_model(name, str(transcribe.get("device", "auto")),
                      str(transcribe.get("compute_type", "auto")))


def sync_captions(
    model: Any, video: Path, local: Transcript, language: str, reels: dict[str, Any]
) -> tuple[Transcript, dict[str, Any]]:
    """The reel transcript with second-pass word timings when they drifted."""
    reference = [SyncWord(word.start, word.end, word.text) for word in local.words]
    try:
        heard = heard_words(model, video, language)
    except Exception as exc:  # noqa: BLE001 - a failed check must not fail the reel
        return local, {"verdict": "error", "error": str(exc)[:300]}
    words, report = judge(
        reference, heard, min_match_ratio=float(reels.get("caption_sync_min_match", 0.5)),
        apply_threshold_s=float(reels.get("caption_sync_threshold_s", 0.2)))
    if not report.applied:
        return local, report.as_dict()
    timings = iter(words)
    segments = []
    for segment in local.segments:
        moved = tuple(replace(word, start=fixed.start, end=fixed.end)
                      for word, fixed in zip(segment.words, timings, strict=False))
        segments.append(replace(segment, start=moved[0].start if moved else segment.start,
                                end=moved[-1].end if moved else segment.end, words=moved))
    return replace(local, segments=segments), report.as_dict()


def render_reel_source(
    project: Project, all_settings: dict[str, Any], transcript: Transcript,
    start: float, end: float, stem: str, video: Path, fps: str,
) -> None:
    """The reel's unframed picture and sound from its transcript's time domain."""
    if transcript.time_domain is TimeDomain.TIMELINE:
        render_project_program(
            project,
            reel_camera_plan(project, all_settings,
                             EditMap(stem, (KeepRange(start, end),))),
            video,
            encoder="cpu",
            fps=fps,
            picture_shift=picture_shifts(project, all_settings),
        )
    elif transcript.time_domain is TimeDomain.EDITED:
        sources = project.outputs.get("program", [])
        if not sources:
            raise ValueError("edited moments require a rendered program")
        result = run_logged(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-ss",
                f"{start:.6f}",
                "-i",
                str(sources[0]),
                "-t",
                str(end - start),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-vf",
                f"fps={fps}",
                *video_codec_args(_settings(all_settings)),
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(video),
            ],
            timeout=max(120, (end - start) * 20),
        )
        if result.returncode:
            raise RuntimeError(result.stderr)
    else:
        raise ValueError("reels require timeline or edited transcript times")


def reel_audio(
    project: Project, transcript: Transcript, start: float, end: float, output: Path
) -> None:
    """The reel's sound alone, for layouts that need no camera."""
    if transcript.time_domain is TimeDomain.TIMELINE:
        from studio.core.preview import render_preview

        render_preview(project, [(start, end)], output)
        return
    if transcript.time_domain is not TimeDomain.EDITED:
        raise ValueError("reels require timeline or edited transcript times")
    sources = project.outputs.get("program", [])
    if not sources:
        raise ValueError("edited moments require a rendered program")
    result = run_logged(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{start:.6f}", "-i", str(sources[0]),
         "-t", f"{end - start:.6f}", "-map", "0:a:0", "-ar", "48000", str(output)],
        timeout=max(120, (end - start) * 10),
    )
    if result.returncode:
        raise RuntimeError(result.stderr)


def clip_transcript(source: Transcript, start: float, end: float, video: Path) -> Transcript:
    segments = []
    for segment in source.segments:
        if segment.end <= start or segment.start >= end:
            continue
        words = tuple(
            Word(
                word.text,
                max(start, word.start) - start,
                min(end, word.end) - start,
                word.probability,
            )
            for word in segment.words
            if word.start < end and word.end > start
        )
        segments.append(
            Segment(
                max(start, segment.start) - start,
                min(end, segment.end) - start,
                words,
                text_override=None if words else segment.text,
            )
        )
    return replace(
        source,
        source_audio=video,
        duration=end - start,
        segments=segments,
        time_domain=TimeDomain.FILE,
        map_id=None,
        metadata={
            **source.metadata,
            "reel_source_start": start,
            "reel_source_time_domain": source.time_domain.value,
        },
    )


def _digest(path: Path, cache_dir: Path | None = None) -> str:
    # Through the shared digest cache: these inputs include every camera
    # source, and rereading them on each planning pass took 20 min on 115 GB.
    return file_digest(path, cache_dir)


def burn_subtitles(
    video: Path, subtitles: Path, output: Path, settings: dict[str, Any] | None = None
) -> None:
    # Keep arbitrary project filenames out of ffmpeg's filtergraph parser.
    with tempfile.TemporaryDirectory(prefix="bstudio-subtitles-") as temporary:
        safe_path = Path(temporary) / f"captions{subtitles.suffix}"
        shutil.copyfile(subtitles, safe_path)
        escaped = str(safe_path).replace("\\", "/").replace(":", "\\:")
        fonts = packaged_fonts(Path(temporary))
        vf = f"subtitles=filename='{escaped}':fontsdir='{fonts}'"
        suffix = codec_vf_suffix(settings) if settings is not None else ""
        if suffix:
            vf = f"{vf},{suffix}"
        in_args = codec_input_args(settings) if settings is not None else []
        result = run_logged(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                *in_args,
                "-i",
                str(video),
                "-vf",
                vf,
                *(video_codec_args(settings) if settings is not None
                  else ["-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p"]),
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(output),
            ],
            timeout=3600,
        )
        if result.returncode:
            raise RuntimeError(result.stderr)


def _render_worker_count(settings: dict[str, Any], work_dir: Path) -> int:
    max_w = max(1, current_budget(disk_path=work_dir).workers_for("ffmpeg_render"))
    codec = str(encoder_report(settings).get("codec", "libx264")).lower()
    if any(token in codec for token in ("nvenc", "videotoolbox", "qsv", "amf")):
        return min(2, max_w)
    return max_w


def _framing_filter_expr(
    video: Path,
    settings: dict[str, Any],
    *,
    precomputed_tracking: dict[str, Any] | None = None,
) -> tuple[str | None, str, dict[str, Any], int, int]:
    width, height = int(settings.get("width", 1080)), int(settings.get("height", 1920))
    framing = str(settings.get("framing", "source"))
    if framing == "source":
        return None, "disabled", {}, width, height
    if framing == "crop":
        x = float(settings.get("crop_x", 0.5))
        filters = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}:(iw-ow)*{x}:(ih-oh)/2,setsar=1"
        )
    else:
        filters = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
        )
    tracking = "disabled"
    found: dict[str, Any] = {}
    if settings.get("tracking", False):
        if precomputed_tracking is not None:
            found.update(
                face_rate=precomputed_tracking.get("face_rate"),
                plan=precomputed_tracking.get("plan"),
            )
            raw_filter = precomputed_tracking.get("filter")
            tracked = f"{raw_filter},setsar=1" if raw_filter else None
        else:
            tracked = tracking_filter(video, width, height, settings, found)
        tracking = "applied" if tracked else "unavailable-static-fallback"
        filters = tracked or filters
    return filters, tracking, found, width, height


def _single_source_piece(
    project: Project,
    start: float,
    end: float,
    settings: dict[str, Any],
    *,
    stem: str = "reel",
) -> ProgramPiece | None:
    """Return the sole ``ProgramPiece`` when ``[start, end]`` maps to one camera at k≈1."""
    if not project.placements:
        return None
    try:
        edit = reel_camera_plan(project, settings, EditMap(stem, (KeepRange(start, end),)))
        pieces = program_pieces(project, edit, picture_shifts(project, settings))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if len(pieces) != 1:
        return None
    piece = pieces[0]
    if piece.video is None or not piece.video.is_file():
        return None
    if abs(piece.rate - 1.0) > 1e-4:
        return None
    if piece.audio is not None and not piece.audio.is_file():
        return None
    return piece


def _single_source_span(
    project: Project,
    start: float,
    end: float,
    settings: dict[str, Any],
    *,
    stem: str = "reel",
) -> tuple[Path, float, float] | None:
    """When a TIMELINE interval is covered by one camera at k≈1, return (file, start, end)."""
    piece = _single_source_piece(project, start, end, settings, stem=stem)
    if piece is None or piece.video is None:
        return None
    return piece.video, piece.video_in_s, piece.video_in_s + piece.duration_s


def render_edited_reel_single_pass(
    source: Path,
    output: Path,
    start: float,
    duration: float,
    fps: str,
    area_settings: dict[str, Any],
    *,
    title: str = "",
    title_settings: dict[str, Any] | None = None,
    precomputed_tracking: dict[str, Any] | None = None,
    audio_source: Path | None = None,
    audio_start: float | None = None,
    hdr_to_sdr: str = "auto",
) -> dict[str, object]:
    """Encode trim + fps + framing/tracking + optional title band in ONE ffmpeg pass."""
    frame_filter, tracking, found, width, height = _framing_filter_expr(
        source, area_settings, precomputed_tracking=precomputed_tracking
    )
    tonemap = should_tonemap(source, hdr_to_sdr)
    chain = [f"fps={fps}"]
    if tonemap:
        chain.append(tonemap)
    if frame_filter:
        chain.append(frame_filter)
    codec_settings = title_settings if title_settings is not None else area_settings
    with tempfile.TemporaryDirectory(prefix="bstudio-reel-pass-") as temporary:
        if title_settings is not None:
            tw = int(title_settings.get("width", 1080))
            th = int(title_settings.get("height", 1920))
            band = title_band_height(title_settings)
            background = str(title_settings.get("background_color", "#111114")).replace("#", "0x")
            chain.append(f"pad={tw}:{th}:0:{band}:color={background},setsar=1")
            if title:
                chain.append(title_filter(Path(temporary), title, duration, title_settings))
        codec_suffix = codec_vf_suffix(codec_settings)
        if codec_suffix:
            chain.append(codec_suffix)
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            *codec_input_args(codec_settings),
            "-ss",
            f"{start:.6f}",
            "-i",
            str(source),
        ]
        if audio_source is not None:
            a_start = start if audio_start is None else audio_start
            cmd.extend(["-ss", f"{a_start:.6f}", "-i", str(audio_source)])
            maps = ["-map", "0:v:0", "-map", "1:a:0?"]
        else:
            maps = ["-map", "0:v:0", "-map", "0:a:0?"]
        cmd.extend([
            "-t",
            f"{duration:.6f}",
            *maps,
            "-vf",
            ",".join(chain),
            *video_codec_args(codec_settings),
            *(BT709_TAG_ARGS if tonemap else ()),
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(output),
        ])
        result = run_logged(cmd, timeout=max(600, duration * 20))
        if result.returncode:
            raise RuntimeError(result.stderr)
    return {"tracking": tracking, "width": width, "height": height, **found}


def reframe_video(
    video: Path,
    output: Path,
    settings: dict[str, Any],
    *,
    title: str = "",
    title_duration: float = 0.0,
    title_settings: dict[str, Any] | None = None,
    precomputed_tracking: dict[str, Any] | None = None,
    hdr_to_sdr: str = "auto",
) -> dict[str, object]:
    frame_filter, tracking, found, width, height = _framing_filter_expr(
        video, settings, precomputed_tracking=precomputed_tracking
    )
    tonemap = should_tonemap(video, hdr_to_sdr)
    chain: list[str] = []
    if tonemap:
        chain.append(tonemap)
    if frame_filter:
        chain.append(frame_filter)
    codec_settings = title_settings if title_settings is not None else settings
    with tempfile.TemporaryDirectory(prefix="bstudio-reframe-") as temporary:
        if title_settings is not None:
            tw = int(title_settings.get("width", 1080))
            th = int(title_settings.get("height", 1920))
            band = title_band_height(title_settings)
            background = str(title_settings.get("background_color", "#111114")).replace("#", "0x")
            chain.append(f"pad={tw}:{th}:0:{band}:color={background},setsar=1")
            if title:
                chain.append(title_filter(Path(temporary), title, title_duration, title_settings))
        codec_suffix = codec_vf_suffix(codec_settings)
        if codec_suffix:
            chain.append(codec_suffix)
        result = run_logged(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                *codec_input_args(codec_settings),
                "-i",
                str(video),
                "-vf",
                ",".join(chain) if chain else "null",
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                *video_codec_args(codec_settings),
                *(BT709_TAG_ARGS if tonemap else ()),
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(output),
            ],
            timeout=3600,
        )
        if result.returncode:
            raise RuntimeError(result.stderr)
    return {"tracking": tracking, "width": width, "height": height, **found}


def reel_camera_plan(project: Project, settings: dict[str, Any], edit: EditMap) -> EditMap:
    """Switch reel angles by speaker with the program's camera policy, when configured."""
    from studio.core.recorder_tracks import effective_speaker_cameras
    from studio.stages.camera_selection import CameraPolicy, speaker_camera_edit

    conf = settings.get("program", {})
    conf = conf if isinstance(conf, dict) else {}
    if not _settings(settings).get("speaker_angles", True):
        return edit
    mapping = effective_speaker_cameras(project, conf.get("speaker_cameras", {}))
    paths = project.outputs.get("speakers", [])
    if not mapping or not paths or not paths[0].is_file():
        return edit
    turns = json.loads(paths[0].read_text(encoding="utf-8"))
    return speaker_camera_edit(project, edit, turns, mapping,
                               policy=CameraPolicy.from_settings(conf))


def run_vision_worker(request: dict[str, Any], timeout: float = 3600) -> dict[str, Any]:
    """Run one request through the managed vision interpreter."""
    from studio.modules.manager import ModuleManager

    manager = ModuleManager()
    if not manager.installed("vision"):
        raise ValueError("managed vision module is missing; install it through modules install")
    with tempfile.TemporaryDirectory(prefix="bstudio-vision-") as folder:
        request_path, output = Path(folder) / "request.json", Path(folder) / "result.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        environment = os.environ.copy()
        environment["PYTHONPATH"] = (
            str(
                frozen_root() / "managed"
                if getattr(sys, "frozen", False)
                else Path(__file__).resolve().parents[2]
            )
            + os.pathsep
            + environment.get("PYTHONPATH", "")
        )
        result = run_logged(
            [str(manager.interpreter("vision")), "-m", "studio.vision.worker",
             str(request_path), str(output)],
            env=environment,
            timeout=timeout,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[-4096:])
        value: dict[str, Any] = json.loads(output.read_text(encoding="utf-8"))
        return value


def tracking_filter_batch(
    items: list[tuple[str, Path, float, float, int, int]],
    settings: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Run ``track_batch`` once for all reels so YuNet/Light-ASD load only once."""
    import logging

    if not items:
        return {}
    payload_items = [
        {
            "id": item_id,
            "video": str(video.resolve()),
            "start": float(start),
            "duration": float(duration),
            "width": int(w),
            "height": int(h),
        }
        for item_id, video, start, duration, w, h in items
    ]
    try:
        value = run_vision_worker({
            "mode": "track_batch",
            "device": str(settings.get("tracking_device", "auto")),
            "active_speaker": bool(settings.get("active_speaker", True)),
            "min_face_size": int(settings.get("face_min_size", 40)),
            "follow": bool(settings.get("face_follow", True)),
            "layout": str(settings.get("two_speaker_layout", "speaker")),
            "switch": str(settings.get("speaker_switch", "cut")),
            "faceless": str(settings.get("faceless_shots", "fit")),
            "items": payload_items,
        })
        raw = value.get("items")
        if isinstance(raw, dict):
            return raw
    except Exception as exc:
        logging.getLogger(__name__).warning("batch tracking unavailable: %s", exc)
    return {}


def tracking_filter(
    video: Path, width: int, height: int, settings: dict[str, Any],
    info: dict[str, Any] | None = None,
) -> str | None:
    """The face-following crop; ``info`` receives the face rate and the plan."""
    import logging

    try:
        from studio.core.media import probe

        value = run_vision_worker({
            "video": str(video.resolve()),
            "duration": probe(video).duration_s,
            "width": width,
            "height": height,
            "device": str(settings.get("tracking_device", "cuda")),
            "active_speaker": bool(settings.get("active_speaker", True)),
            "min_face_size": int(settings.get("face_min_size", 40)),
            "follow": bool(settings.get("face_follow", True)),
            "layout": str(settings.get("two_speaker_layout", "speaker")),
            "switch": str(settings.get("speaker_switch", "cut")),
            "faceless": str(settings.get("faceless_shots", "fit")),
        })
        if info is not None:
            info.update(face_rate=value.get("face_rate"), plan=value.get("plan"))
        if value["filter"]:
            filter_expression: str = value["filter"]
            return filter_expression + ",setsar=1"
    except Exception as exc:
        logging.getLogger(__name__).warning("tracking unavailable: %s", exc)
    logging.getLogger(__name__).warning("tracking unavailable; using configured static crop")
    return None
