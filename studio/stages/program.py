"""Render a review master and derive its edited-time transcript."""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from studio.core.audio_master import find_censor_spans, master_audio_file
from studio.core.av_calibration import calibration_view, picture_placement, picture_shifts
from studio.core.branding import (
    apply_watermark,
    build_lower_thirds_ass,
    burn_ass_overlay,
    compute_punch_in_scales,
    concat_intro_outro,
    escape_ffmpeg_filter_path,
    extract_lower_thirds,
    punch_in_crop_filter,
    resolve_optional_path,
)
from studio.core.media import BT709_TAG_ARGS, build_atempo_chain, seek_input, should_tonemap
from studio.core.project import AssetRole, Project, describe_artifact, stable_fingerprint
from studio.core.timeline import (
    EditMap,
    KeepRange,
    SourcePlacement,
    TimeDomain,
    timeline_to_edited,
    timeline_to_file,
)
from studio.core.transcript import Segment, Transcript, Word
from studio.core.voice_fill import PLAYBACK_PREFIX, playback_voice
from studio.stages.base import Decision, GpuUse, Requirement, StageContext, StageOutput
from studio.stages.program_encoder import select_encoder


class ProgramStage:
    id = "program"
    title = "Review master"
    after: tuple[str, ...] = ("timeline", "roughcut", "speakers")
    # Settings that can change this stage's result; they alone enter its fingerprint.
    settings_keys: tuple[str, ...] = ("program", "roughcut",
                                     "sync.camera_av_offset_ms",
                                     "sync.camera_av_offset_ms_by_camera")
    optional_after = ("roughcut", "speakers")
    gpu = GpuUse.NVENC

    def requirements(self, settings: dict[str, Any]) -> list[Requirement]:
        return [Requirement("binary", "ffmpeg", "render the review master")]

    def decide(self, project: Project, settings: dict[str, Any]) -> Decision:
        program = settings.get("program", {})
        enabled = program.get("enabled", False) if isinstance(program, dict) else False
        return Decision.run() if enabled else Decision.skip("program render is disabled")

    def fingerprint(self, project: Project, settings: dict[str, Any]) -> str:
        edit_path = _edit_path(project)
        edit = edit_path.read_text(encoding="utf-8") if edit_path.is_file() else ""
        conf = settings.get("program", {})
        conf = conf if isinstance(conf, dict) else {}
        branding_digests: list[tuple[str, Any]] = []
        for key in ("watermark_path", "intro_path", "outro_path"):
            resolved = resolve_optional_path(
                str(conf.get(key, "") or ""), project.work_dir, project.source_dir
            )
            if resolved is not None:
                branding_digests.append(
                    (key, describe_artifact(project.work_dir, resolved, project.work_dir))
                )
        cam_luts_cfg = conf.get("camera_luts")
        if isinstance(cam_luts_cfg, dict):
            for cam_id, lut_raw in sorted(cam_luts_cfg.items()):
                resolved = resolve_optional_path(
                    str(lut_raw or ""), project.work_dir, project.source_dir
                )
                if resolved is not None:
                    branding_digests.append((
                        f"camera_lut:{cam_id}",
                        describe_artifact(project.work_dir, resolved, project.work_dir),
                    ))
        return stable_fingerprint(
            "program-v9",
            edit,
            project.placements,
            project.outputs.get("sync"),
            [
                path.read_text(encoding="utf-8")
                for path in project.outputs.get("speakers", [])
                if path.is_file()
            ],
            [(asset.id, asset.group_id) for asset in project.assets],
            [
                describe_artifact(project.work_dir, path, project.work_dir)
                for key, paths in project.outputs.items()
                if key.startswith(("sync:", PLAYBACK_PREFIX))
                for path in paths
                if path.is_file()
            ],
            [
                describe_artifact(project.source_dir, project.source_dir / asset.path,
                                  project.work_dir)
                for asset in project.assets
                if asset.role is AssetRole.CAMERA
            ],
            branding_digests,
            {
                key: value
                for key, value in conf.items()
                if key != "burn_subtitles"
            },
            settings.get("roughcut", {}),
            project.speaker_cameras,
            *filter(None, [calibration_view(settings)]),
        )

    def run(self, context: StageContext) -> StageOutput:
        timeline = Transcript.load(context.project.transcripts["timeline"])
        output = context.work_dir / "program" / "program.mp4"
        output.parent.mkdir(parents=True, exist_ok=True)
        conf = context.settings.get("program", {})
        conf = conf if isinstance(conf, dict) else {}
        edit = program_edit(context.project, context.settings, timeline.duration)
        cold_open_ranges = (
            build_cold_open_ranges(context.project, context.settings)
            if conf.get("cold_open", False)
            else []
        )
        max_height_raw = int(conf.get("max_height", 0) or 0)
        pic_shifts = picture_shifts(context.project, context.settings)
        encoder_name = str(conf.get("encoder", "auto"))
        fps_name = str(conf.get("fps", "auto"))
        xfade_ms = float(conf.get("crossfade_ms", 10.0))
        hdr_mode = str(conf.get("hdr_to_sdr", "auto"))
        auto_punch_in = bool(conf.get("auto_punch_in", False))
        punch_in_scale = float(conf.get("punch_in_scale", 1.12))
        max_h = max_height_raw if max_height_raw > 0 else None
        ep_timeline_to_rendered: list[dict[str, Any]] | None = None

        if cold_open_ranges:
            co_edit = EditMap(
                "cold_open", tuple(sorted(cold_open_ranges, key=lambda r: r.start_s))
            )
            co_file = output.with_name(".cold_open_part.mp4")
            ep_file = output.with_name(".episode_part.mp4")
            co_report = render_project_program(
                context.project, co_edit, co_file,
                encoder=encoder_name, fps=fps_name, crossfade_ms=xfade_ms,
                max_height=max_h, picture_shift=pic_shifts, hdr_to_sdr=hdr_mode,
            )
            ep_report = render_project_program(
                context.project, edit, ep_file,
                encoder=encoder_name, fps=fps_name, crossfade_ms=xfade_ms,
                max_height=max_h, picture_shift=pic_shifts, hdr_to_sdr=hdr_mode,
                auto_punch_in=auto_punch_in, punch_in_scale=punch_in_scale,
                settings_program=conf,
                progress=context.progress,
            )
            bumper_raw = str(conf.get("cold_open_bumper") or "")
            bumper_src = resolve_optional_path(
                bumper_raw, context.work_dir, context.project.source_dir
            )
            bumper_norm: Path | None = None
            bumper_dur = 0.0
            if bumper_src is not None:
                from studio.core.media import probe as _probe_media

                ep_info = _probe_media(ep_file)
                b_info = _probe_media(bumper_src)
                bw = int(ep_info.width or 1280)
                bh = int(ep_info.height or 720)
                bfps = str(ep_info.fps or fps_name or "25")
                if bfps == "auto":
                    bfps = "25"
                bumper_dur = max(0.0, float(b_info.duration_s or 0.0))
                if bumper_dur > 0.0:
                    bumper_norm = output.with_name(".cold_open_bumper_norm.mp4")
                    vf = (
                        f"scale={bw}:{bh}:force_original_aspect_ratio=decrease,"
                        f"pad={bw}:{bh}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={bfps}"
                    )
                    b_cmd = [
                        "ffmpeg", "-nostdin", "-v", "error", "-y",
                        "-i", str(bumper_src),
                    ]
                    if b_info.audio_codec:
                        b_cmd.extend([
                            "-vf", vf,
                            "-af", "aresample=48000,aformat=channel_layouts=stereo",
                        ])
                    else:
                        b_cmd.extend([
                            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                            "-vf", vf, "-map", "0:v:0", "-map", "1:a:0", "-shortest",
                        ])
                    b_cmd.extend([
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
                        str(bumper_norm),
                    ])
                    b_res = subprocess.run(b_cmd, capture_output=True, text=True, check=False)
                    if b_res.returncode:
                        bumper_norm.unlink(missing_ok=True)
                        bumper_norm = None
                        bumper_dur = 0.0

            concat_list = output.with_name(".cold_open_concat.txt")
            q = "'"
            esc = q + "\\" + q + q
            concat_lines = [f"file '{co_file.resolve().as_posix().replace(q, esc)}'"]
            if bumper_norm is not None:
                concat_lines.append(f"file '{bumper_norm.resolve().as_posix().replace(q, esc)}'")
            concat_lines.append(f"file '{ep_file.resolve().as_posix().replace(q, esc)}'")
            concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            try:
                res = subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-v", "error", "-y",
                        "-f", "concat", "-safe", "0", "-i", str(concat_list),
                        "-c", "copy", "-movflags", "+faststart", str(output),
                    ],
                    capture_output=True, text=True, check=False,
                )
                if res.returncode:
                    raise RuntimeError(f"cold open concat failed: {res.stderr.strip()}")
            finally:
                co_file.unlink(missing_ok=True)
                if bumper_norm is not None:
                    bumper_norm.unlink(missing_ok=True)
                ep_file.unlink(missing_ok=True)
                concat_list.unlink(missing_ok=True)

            co_dur = float(co_report["duration_s"]) + bumper_dur  # type: ignore[arg-type]
            ep_dur = float(ep_report["duration_s"])  # type: ignore[arg-type]
            co_edited = align_transcript_to_frames(
                map_transcript_to_edited(timeline, co_edit), co_report
            )
            ep_ranges: list[KeepRange] = []
            for item in edit.keep:
                if ep_ranges and abs(ep_ranges[-1].end_s - item.start_s) < 1e-9:
                    ep_ranges[-1] = KeepRange(ep_ranges[-1].start_s, item.end_s)
                else:
                    ep_ranges.append(KeepRange(item.start_s, item.end_s))
            ep_edited = align_transcript_to_frames(
                map_transcript_to_edited(timeline, EditMap(edit.id, tuple(ep_ranges))), ep_report
            )
            shifted_segs = [
                Segment(
                    seg.start + co_dur,
                    seg.end + co_dur,
                    words=tuple(
                        Word(w.text, w.start + co_dur, w.end + co_dur, w.probability)
                        for w in seg.words
                    ),
                    text_override=seg.text_override,
                )
                for seg in ep_edited.segments
            ]
            edited = Transcript(
                source_audio=output,
                language=ep_edited.language,
                duration=co_dur + ep_dur,
                segments=[*co_edited.segments, *shifted_segs],
                time_domain=TimeDomain.EDITED,
                map_id=edit.id,
                metadata={**ep_edited.metadata, "cold_open_duration_s": round(co_dur, 4)},
            )
            render_report = dict(ep_report)
            render_report["duration_s"] = round(co_dur + ep_dur, 6)
            render_report["cold_open"] = {
                "enabled": True,
                "duration_s": round(co_dur, 4),
                "clips": [
                    {"start_s": r.start_s, "end_s": r.end_s}
                    for r in co_edit.keep
                ],
                "bumper": str(conf.get("cold_open_bumper") or ""),
                "marker": cold_open_marker_entry(co_dur),
            }
            co_map = rendered_timeline_map(co_edit, co_report)
            ep_map = rendered_timeline_map(edit, ep_report)
            ep_timeline_to_rendered = [
                *co_map,
                *[
                    {
                        **entry,
                        "edited_start": round(float(entry["edited_start"]) + co_dur, 6),
                        "edited_end": round(float(entry["edited_end"]) + co_dur, 6),
                    }
                    for entry in ep_map
                ],
            ]
        else:
            render_report = render_project_program(
                context.project,
                edit,
                output,
                encoder=encoder_name,
                fps=fps_name,
                crossfade_ms=xfade_ms,
                max_height=max_h,
                picture_shift=pic_shifts,
                hdr_to_sdr=hdr_mode,
                auto_punch_in=auto_punch_in,
                punch_in_scale=punch_in_scale,
                settings_program=conf,
                progress=context.progress,
            )
            transcript_ranges: list[KeepRange] = []
            for item in edit.keep:
                if transcript_ranges and abs(transcript_ranges[-1].end_s - item.start_s) < 1e-9:
                    transcript_ranges[-1] = KeepRange(transcript_ranges[-1].start_s, item.end_s)
                else:
                    transcript_ranges.append(KeepRange(item.start_s, item.end_s))
            edited = map_transcript_to_edited(timeline, EditMap(edit.id, tuple(transcript_ranges)))
            edited = align_transcript_to_frames(edited, render_report)
        master_profile = str(conf.get("audio_master", "off"))
        target_lufs = float(conf.get("loudness_lufs", 0.0) or 0.0)
        censor_mode = str(conf.get("censor_audio", "off"))
        music_raw = str(conf.get("music_path", "") or "").strip()
        music_file = Path(music_raw).expanduser() if music_raw else None
        if music_file is not None and not music_file.is_absolute():
            for base in (context.project.work_dir, context.project.source_dir):
                if (base / music_file).is_file():
                    music_file = base / music_file
                    break
        reels_cfg = context.settings.get("reels", {})
        censor_patterns = (
            list(reels_cfg.get("caption_censor", [])) if isinstance(reels_cfg, dict) else []
        )
        censor_spans = (
            find_censor_spans(edited.words, censor_patterns)
            if censor_mode != "off" and censor_patterns
            else []
        )
        if master_profile != "off" or target_lufs or censor_spans or (
            music_file is not None and music_file.is_file()
        ):
            render_report["audio_master"] = master_audio_file(
                output,
                output,
                profile=master_profile,
                target_lufs=target_lufs,
                censor_spans=censor_spans,
                censor_mode=censor_mode,
                music_path=(
                    music_file if (music_file is not None and music_file.is_file()) else None
                ),
                music_volume_db=float(conf.get("music_volume_db", -18.0)),
            )
        render_report["timeline_to_rendered"] = (
            ep_timeline_to_rendered
            if ep_timeline_to_rendered is not None
            else rendered_timeline_map(edit, render_report)
        )
        # Branding layer: lower thirds -> watermark -> intro/outro concat.
        if bool(conf.get("lower_thirds", False)):
            speaker_paths = context.project.outputs.get("speakers", [])
            if speaker_paths and speaker_paths[0].is_file():
                try:
                    speakers_payload = json.loads(speaker_paths[0].read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    speakers_payload = {}
                raw_titles = conf.get("speaker_titles", {})
                titles_map = raw_titles if isinstance(raw_titles, dict) else {}
                lt_entries = extract_lower_thirds(
                    speakers_payload,
                    edit,
                    render_report,
                    titles_map,
                    duration_s=float(conf.get("lower_third_duration_s", 4.0)),
                )
                if lt_entries:
                    lt_ass = output.with_name("lower_thirds.ass")
                    raw_w = render_report.get("width", 1920)
                    raw_h = render_report.get("height", 1080)
                    lt_w = int(raw_w) if isinstance(raw_w, (int, float)) else 1920
                    lt_h = int(raw_h) if isinstance(raw_h, (int, float)) else 1080
                    lt_ass.write_text(
                        build_lower_thirds_ass(lt_entries, lt_w, lt_h),
                        encoding="utf-8",
                    )
                    burn_ass_overlay(output, lt_ass, output, encoder=encoder_name)
                    render_report["lower_thirds"] = [
                        {
                            "speaker": e.speaker,
                            "title": e.title,
                            "start_s": e.start_s,
                            "end_s": e.end_s,
                        }
                        for e in lt_entries
                    ]
        wm_raw = str(conf.get("watermark_path", "") or "")
        wm_file = resolve_optional_path(
            wm_raw, context.project.work_dir, context.project.source_dir
        )
        if wm_file is not None:
            apply_watermark(
                output,
                wm_file,
                output,
                position=str(conf.get("watermark_position", "top_right")),
                opacity=float(conf.get("watermark_opacity", 0.85)),
                encoder=encoder_name,
            )
            render_report["watermark"] = {
                "path": str(wm_file),
                "position": str(conf.get("watermark_position", "top_right")),
                "opacity": float(conf.get("watermark_opacity", 0.85)),
            }
        intro_file = resolve_optional_path(
            str(conf.get("intro_path", "") or ""),
            context.project.work_dir,
            context.project.source_dir,
        )
        outro_file = resolve_optional_path(
            str(conf.get("outro_path", "") or ""),
            context.project.work_dir,
            context.project.source_dir,
        )
        if intro_file is not None or outro_file is not None:
            raw_bw = render_report.get("width", 1920)
            raw_bh = render_report.get("height", 1080)
            brand_info = concat_intro_outro(
                output,
                output,
                intro_path=intro_file,
                outro_path=outro_file,
                width=int(raw_bw) if isinstance(raw_bw, (int, float)) else 1920,
                height=int(raw_bh) if isinstance(raw_bh, (int, float)) else 1080,
                fps=str(render_report.get("fps", "25")),
                encoder=encoder_name,
            )
            intro_dur = brand_info["intro_duration_s"]
            outro_dur = brand_info["outro_duration_s"]
            if intro_dur > 0.0:
                shifted = [
                    Segment(
                        seg.start + intro_dur,
                        seg.end + intro_dur,
                        words=tuple(
                            Word(w.text, w.start + intro_dur, w.end + intro_dur, w.probability)
                            for w in seg.words
                        ),
                        text_override=seg.text_override,
                    )
                    for seg in edited.segments
                ]
                edited = Transcript(
                    source_audio=output,
                    language=edited.language,
                    duration=edited.duration + intro_dur + outro_dur,
                    segments=shifted,
                    time_domain=edited.time_domain,
                    map_id=edited.map_id,
                    metadata={**edited.metadata, "intro_duration_s": intro_dur},
                )
                t2r = render_report.get("timeline_to_rendered")
                if isinstance(t2r, list):
                    render_report["timeline_to_rendered"] = [
                        {
                            **entry,
                            "edited_start": round(float(entry["edited_start"]) + intro_dur, 6),
                            "edited_end": round(float(entry["edited_end"]) + intro_dur, 6),
                        }
                        for entry in t2r
                    ]
            elif outro_dur > 0.0:
                edited = Transcript(
                    source_audio=output,
                    language=edited.language,
                    duration=edited.duration + outro_dur,
                    segments=edited.segments,
                    time_domain=edited.time_domain,
                    map_id=edited.map_id,
                    metadata={**edited.metadata, "outro_duration_s": outro_dur},
                )
            render_report["duration_s"] = round(
                float(render_report.get("duration_s", 0.0) or 0.0)  # type: ignore[arg-type]
                + intro_dur
                + outro_dur,
                6,
            )
            render_report["branding"] = brand_info
        render_report["edited_timing_fingerprint"] = stable_fingerprint(
            edited.duration, [(word.start, word.end) for word in edited.words]
        )
        render_report["camera_plan"] = [
            {"start_s": item.start_s, "end_s": item.end_s, "camera_id": item.camera_id}
            for item in edit.keep
        ]
        edited_path = context.work_dir / "program" / "program.transcript.json"
        edited.save(edited_path)
        report_path = output.with_name("render.json")
        report_path.write_text(json.dumps(render_report, indent=2) + "\n", encoding="utf-8")
        transcripts = {**context.project.transcripts, "edited": edited_path}
        outputs = {**context.project.outputs, "program": [output], "program_report": [report_path]}
        return StageOutput(
            (output, edited_path, report_path), {"transcripts": transcripts, "outputs": outputs}
        )


def cold_open_marker_entry(cold_open_duration_s: float) -> dict[str, Any]:
    """Return the timeline marker marking the end of the Cold Open teaser."""
    return {
        "at": round(max(0.0, cold_open_duration_s), 4),
        "kind": "cold_open_end",
        "text": "Cold Open End / Episode Start",
    }


def build_cold_open_ranges(
    project: Project,
    settings: dict[str, Any],
    *,
    clip_min_s: float = 2.0,
    clip_target_s: float = 6.5,
) -> list[KeepRange]:
    """Select short high-hook timeline ranges to prepend as a Cold Open teaser."""
    conf = settings.get("program", {})
    conf = conf if isinstance(conf, dict) else {}
    if not conf.get("cold_open", False):
        return []
    max_clips = max(1, int(conf.get("cold_open_clips", 2)))
    max_total_s = max(1.0, float(conf.get("cold_open_max_s", 20.0)))

    tl_path = project.transcripts.get("timeline")
    if tl_path is None or not tl_path.is_file():
        return []
    transcript = Transcript.load(tl_path)
    duration = max(0.0, float(transcript.duration))
    if duration <= 1.0:
        return []

    raw_candidates: list[tuple[float, float, float]] = []
    # Prefer verified reel moments sorted by judge score.
    for path in project.outputs.get("reels", ()):
        if path.name == "moments.json" and path.is_file():
            try:
                moments = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                moments = []
            if isinstance(moments, list):
                for m in moments:
                    if not isinstance(m, dict):
                        continue
                    try:
                        s = max(0.0, float(m.get("start", 0.0)))
                        e = min(duration, float(m.get("end", 0.0)))
                        score = float(m.get("score", 0.0))
                    except (TypeError, ValueError):
                        continue
                    if e - s >= clip_min_s:
                        target_e = min(e, s + clip_target_s)
                        if e > s + clip_target_s:
                            # Snap truncated clip end to nearest word boundary within ±1.5s.
                            best_e = target_e
                            best_dist = 1.5
                            for seg in transcript.segments:
                                for w in seg.words:
                                    dist = abs(float(w.end) - target_e)
                                    if dist < best_dist and s + clip_min_s <= float(w.end) <= e:
                                        if w.text.rstrip().endswith((".", "!", "?", "…")):
                                            best_e = float(w.end)
                                            best_dist = dist * 0.5
                                        elif dist < best_dist:
                                            best_e = float(w.end)
                                            best_dist = dist
                            target_e = best_e
                        raw_candidates.append((score, s, target_e))
            break

    # Fallback: pick punchy transcript segments away from the very start.
    if not raw_candidates:
        for seg in transcript.segments:
            seg_len = seg.end - seg.start
            if seg_len < clip_min_s:
                continue
            text = seg.text.strip()
            if not text:
                continue
            punch = 1.0 + (2.0 if "!" in text else 0.0) + (1.5 if "?" in text else 0.0)
            punch += min(2.0, len(text.split()) / 15.0)
            if seg.start >= min(10.0, duration * 0.25):
                punch += 1.0
            raw_candidates.append((punch, max(0.0, seg.start), min(seg.end, seg.start + 8.0)))

    if not raw_candidates:
        return []

    raw_candidates.sort(key=lambda item: item[0], reverse=True)
    chosen: list[KeepRange] = []
    total = 0.0
    for _score, s, e in raw_candidates:
        if len(chosen) >= max_clips:
            break
        # Avoid overlapping with an already chosen teaser clip.
        if any(not (e <= c.start_s or s >= c.end_s) for c in chosen):
            continue
        remaining = max_total_s - total
        if remaining < clip_min_s:
            break
        clip_end = min(e, s + remaining)
        if clip_end - s < clip_min_s:
            continue
        chosen.append(KeepRange(round(s, 3), round(clip_end, 3)))
        total += clip_end - s

    return chosen


def program_edit(project: Project, settings: dict[str, Any], duration: float) -> EditMap:
    """The program's edit: kept rough-cut ranges, cut between speaker cameras."""
    edit_path = _edit_path(project)
    roughcut = settings.get("roughcut", {})
    use_edit = roughcut.get("enabled", True) if isinstance(roughcut, dict) else True
    edit = (
        load_edit_map(edit_path)
        if edit_path.is_file() and use_edit
        else EditMap("uncut", (KeepRange(0.0, duration),))
    )
    conf = settings.get("program", {})
    conf = conf if isinstance(conf, dict) else {}
    from studio.core.recorder_tracks import effective_speaker_cameras

    mapping = effective_speaker_cameras(project, conf.get("speaker_cameras", {}))
    if not mapping:
        return edit
    from studio.stages.camera_selection import CameraPolicy, speaker_camera_edit

    paths = project.outputs.get("speakers", [])
    if not paths or not paths[0].is_file():
        raise ValueError("speaker camera selection requires speakers output; run speakers")
    return speaker_camera_edit(
        project, edit, json.loads(paths[0].read_text(encoding="utf-8")), mapping,
        policy=CameraPolicy.from_settings(conf),
    )


def load_edit_map(path: Path) -> EditMap:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("mode") == "markers":
        ranges = data.get("keep", [])
        if ranges:
            return EditMap(
                "uncut",
                (
                    KeepRange(
                        min(float(item["start"]) for item in ranges),
                        max(float(item["end"]) for item in ranges),
                    ),
                ),
            )
    return EditMap(
        "roughcut",
        tuple(
            KeepRange(float(item["start"]), float(item["end"]), item.get("camera_id"))
            for item in data.get("keep", [])
        ),
    )


@dataclass(frozen=True)
class ProgramPiece:
    video: Path | None  # None: no camera covers it; black picture, recorder sound
    audio: Path | None
    video_in_s: float
    audio_in_s: float
    duration_s: float
    rate: float
    timeline_start_s: float = 0.0


def program_pieces(
    project: Project, edit: EditMap, picture_shift: Mapping[str, float] | None = None,
) -> list[ProgramPiece]:
    """``picture_shift``: lip-sync calibration, asset id → seconds the picture moves earlier."""
    cameras = {asset.id: asset for asset in project.assets if asset.role is AssetRole.CAMERA}
    placements = [item for item in project.placements if item.asset_id in cameras]
    recorders = [item for item in project.placements
                 if any(asset.id == item.asset_id and asset.role is AssetRole.RECORDER
                        for asset in project.assets)]
    shifts = picture_shift or {}
    pictures = {item.asset_id: picture_placement(item, shifts.get(item.asset_id, 0.0))
                for item in placements}

    def span(item: SourcePlacement) -> tuple[float, float]:
        # A calibrated camera covers the time both its picture and its sound cover.
        picture = pictures[item.asset_id]
        return (max(item.offset_s, picture.offset_s),
                min(item.offset_s + item.duration_s * item.k,
                    picture.offset_s + picture.duration_s * picture.k))

    result = []
    for keep in edit.keep:
        boundaries = sorted(
            {keep.start_s, keep.end_s}
            | {
                value
                for item in placements
                for value in span(item)
                if keep.start_s < value < keep.end_s
            }
            | {
                value
                for item in recorders
                for value in (item.offset_s, item.offset_s + item.duration_s * item.k)
                if keep.start_s < value < keep.end_s
            }
        )
        for start, end in zip(boundaries, boundaries[1:], strict=False):
            available = [
                item
                for item in placements
                if span(item)[0] <= start + 1e-6 and span(item)[1] >= end - 1e-6
            ]
            if keep.camera_id:
                group_ids = {
                    asset.id
                    for asset in cameras.values()
                    if asset.group_id == keep.camera_id or asset.id == keep.camera_id
                }
                available = [item for item in available if item.asset_id in group_ids]
            if not available and not any(span(item)[0] <= start + 1e-6
                                         and span(item)[1] >= end - 1e-6 for item in placements):
                # Only the recorder heard this (it started before the cameras):
                # what an NLE shows as a gap over the recorder track.
                result.append(_recorder_piece(project, recorders, start, end))
                continue
            if not available:
                raise ValueError(f"no camera covers retained range {start:.3f}-{end:.3f}")
            placement = available[0]
            asset = cameras[placement.asset_id]
            source = project.source_dir / asset.path
            voice = playback_voice(project, asset.id)
            has_audio = bool(asset.manual.get("media_info", {}).get("audio_codec"))
            audio = voice or (source if has_audio else None)
            result.append(ProgramPiece(
                source, audio, timeline_to_file(start, pictures[asset.id]),
                timeline_to_file(start, placement), end - start, placement.k, start,
            ))
    if not result:
        raise ValueError("cannot render empty retained ranges")
    return result


def _recorder_piece(
    project: Project, recorders: list[SourcePlacement], start: float, end: float,
) -> ProgramPiece:
    covering = [item for item in recorders if item.offset_s <= start + 1e-6
                and item.offset_s + item.duration_s * item.k >= end - 1e-6]
    if not covering:
        raise ValueError(f"no camera covers retained range {start:.3f}-{end:.3f}")
    placement = covering[0]
    asset = next(item for item in project.assets if item.id == placement.asset_id)
    # The repaired recorder is the clock its placement was measured on.
    audio = next((path for path in project.outputs.get(f"recorder:{asset.id}", [])
                  if path.is_file()), project.source_dir / asset.path)
    source_in = timeline_to_file(start, placement)
    return ProgramPiece(None, audio, source_in, source_in, end - start, placement.k, start)


def render_project_program(
    project: Project,
    edit: EditMap,
    output: Path,
    *,
    encoder: str = "auto",
    fps: str = "auto",
    crossfade_ms: float = 0.0,
    max_height: int | None = None,
    picture_shift: Mapping[str, float] | None = None,
    hdr_to_sdr: str = "auto",
    auto_punch_in: bool = False,
    punch_in_scale: float = 1.12,
    settings_program: dict[str, Any] | None = None,
    progress: Any = None,
) -> dict[str, object]:
    """Render ``edit``; ``max_height`` makes a fast low-resolution proxy;
    ``picture_shift`` is the cameras' lip-sync calibration (``picture_shifts``)."""
    pieces = program_pieces(project, edit, picture_shift)
    # The first camera shown sets the frame; a recorder-only edit takes any camera's.
    shown = next((piece.video for piece in pieces if piece.video is not None), None)
    first = next(
        (asset for asset in project.assets if project.source_dir / asset.path == shown),
        next(asset for asset in project.assets if asset.role is AssetRole.CAMERA),
    )
    info = first.manual.get("media_info", {})
    width, height = int(info.get("width") or 1920), int(info.get("height") or 1080)
    if max_height is not None and height > max_height:
        width, height = max(2, round(width * max_height / height / 2) * 2), max_height
    requested_fps = fps
    rate = Fraction(str(info.get("fps") or 25) if fps == "auto" else fps)
    if not 1 <= rate <= 240:
        raise ValueError("program fps must be between 1 and 240")
    fps = str(rate)
    # Quantize cumulative boundaries, not each duration independently. Many
    # sub-frame cuts must not accumulate a frame of error per edit.
    frame_counts = []
    cumulative = Fraction(0)
    previous_frame = 0
    for piece in pieces:
        cumulative += Fraction(str(piece.duration_s))
        end_frame = round(cumulative * rate)
        frame_counts.append(end_frame - previous_frame)
        previous_frame = end_frame
    if previous_frame == 0:
        raise ValueError("retained duration is shorter than one output frame")
    choice = select_encoder(encoder)
    codec = choice.codec
    fallback_reason = None
    punch_scales = compute_punch_in_scales(
        [str(piece.video) if piece.video is not None else None for piece in pieces],
        enabled=auto_punch_in,
        scale=punch_in_scale,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".render-", dir=output.parent) as temporary:
        directory = Path(temporary)
        total_pieces = max(1, len(pieces))
        drop_audio = crossfade_ms > 0 and len(pieces) >= 2
        tasks: list[tuple[int, list[str]]] = []
        prog_conf = settings_program if settings_program is not None else {}
        cam_luts = prog_conf.get("camera_luts")
        stab_cams = prog_conf.get("stabilize_cameras") or ()
        path_to_id = {
            (project.source_dir / a.path): a.id
            for a in project.assets
            if a.role is AssetRole.CAMERA
        }
        # Pre-generate CIELAB Reinhard .cube LUTs for secondary cameras when color_match is enabled.
        auto_luts: dict[str, Path] = {}
        if bool(prog_conf.get("color_match", False)):
            cam_samples: dict[str, tuple[Path, float]] = {}
            for p in pieces:
                if p.video is not None and p.video.is_file():
                    cid = path_to_id.get(p.video, "")
                    if cid and cid not in cam_samples:
                        cam_samples[cid] = (p.video, p.video_in_s + max(0.0, p.duration_s * 0.5))
            if len(cam_samples) >= 2:
                from studio.core.color_match import extract_rgb_frame, generate_reinhard_cube_lut

                ref_cid, (ref_path, ref_t) = next(iter(cam_samples.items()))
                lut_cache_dir = project.work_dir / "cache" / "luts"
                lut_cache_dir.mkdir(parents=True, exist_ok=True)
                try:
                    ref_rgb = extract_rgb_frame(ref_path, ref_t)
                except (OSError, RuntimeError, ValueError):
                    ref_rgb = None
                if ref_rgb is not None:
                    for cid, (c_path, c_t) in cam_samples.items():
                        if cid == ref_cid:
                            continue
                        lut_file: Path | None = lut_cache_dir / f"{cid}.cube"
                        if lut_file is not None and not lut_file.is_file():
                            try:
                                src_rgb = extract_rgb_frame(c_path, c_t)
                                generate_reinhard_cube_lut(
                                    ref_rgb, src_rgb, lut_file, strength=0.85
                                )
                            except (OSError, RuntimeError, ValueError):
                                continue
                        if lut_file is not None and lut_file.is_file():
                            auto_luts[cid] = lut_file

        for index, piece in enumerate(pieces):
            frames = frame_counts[index]
            if frames == 0:
                continue
            rendered_duration = float(Fraction(frames) / rate)
            duration = piece.duration_s / piece.rate
            video_seek, video_in = seek_input(piece.video_in_s if piece.video else 0.0)
            asset_id = path_to_id.get(piece.video, "") if piece.video is not None else ""
            video_src = piece.video
            if (
                video_src is not None
                and isinstance(stab_cams, (list, tuple))
                and asset_id in stab_cams
            ):
                from studio.core.color_match import stabilize_video

                stab_out = project.work_dir / "cache" / "stabilized" / f"{asset_id}.mp4"
                stab_res, _warn = stabilize_video(
                    video_src, stab_out, project.work_dir / "cache" / "vidstab"
                )
                video_src = stab_res
            command = ["ffmpeg", "-nostdin", "-v", "error", "-y", *choice.input_options, *(
                [*video_seek, "-i", str(video_src)] if video_src is not None else
                ["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r={fps}"])]
            tonemap = should_tonemap(video_src, hdr_to_sdr) if video_src is not None else None
            tonemap_part = f",{tonemap}" if tonemap else ""
            lut_part = ""
            if video_src is not None and isinstance(cam_luts, dict):
                lut_raw = str(cam_luts.get(asset_id, "") or "").strip()
                if lut_raw:
                    lut_file = resolve_optional_path(lut_raw, project.work_dir, project.source_dir)
                    if lut_file is not None:
                        safe_lut = directory / f"lut_{index}.cube"
                        safe_lut.write_bytes(lut_file.read_bytes())
                        esc_lut = escape_ffmpeg_filter_path(safe_lut)
                        lut_part = f",lut3d=file='{esc_lut}':interp=tetrahedral"
            if not lut_part and video_src is not None and asset_id in auto_luts:
                safe_lut = directory / f"auto_lut_{index}.cube"
                safe_lut.write_bytes(auto_luts[asset_id].read_bytes())
                esc_lut = escape_ffmpeg_filter_path(safe_lut)
                lut_part = f",lut3d=file='{esc_lut}':interp=tetrahedral"
            punch_filter = punch_in_crop_filter(punch_scales[index], width, height)
            punch_part = f",{punch_filter}" if punch_filter else ""
            vaapi_tail = f",{choice.vf_suffix}" if choice.vf_suffix else ""
            video = (
                f"[0:v]trim=start={video_in}:duration={duration},"
                f"setpts={piece.rate}*(PTS-STARTPTS){tonemap_part}{lut_part},"
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1{punch_part},"
                f"fps={fps},tpad=stop_mode=clone:stop_duration={rendered_duration},"
                f"trim=end_frame={frames},setpts=N/({fps}*TB){vaapi_tail}[v]"
            )
            if drop_audio:
                filter_complex = video
                map_args = ["-map", "[v]", "-an"]
            else:
                if piece.audio is not None:
                    audio_seek, audio_in = seek_input(piece.audio_in_s)
                    command.extend([*audio_seek, "-i", str(piece.audio)])
                    audio = (
                        f"[1:a]atrim=start={audio_in}:duration={duration},"
                        "asetpts=PTS-STARTPTS," + ",".join(build_atempo_chain(1 / piece.rate)) + ","
                        "aresample=48000,aformat=channel_layouts=stereo,"
                        f"apad,atrim=duration={rendered_duration}[a]"
                    )
                else:
                    audio = f"anullsrc=r=48000:cl=stereo,atrim=duration={rendered_duration}[a]"
                filter_complex = video + ";" + audio
                map_args = ["-map", "[v]", "-map", "[a]", "-c:a", "pcm_s16le"]
            command.extend(
                [
                    "-filter_complex",
                    filter_complex,
                    "-c:v",
                    codec,
                    *choice.options,
                    *(["-preset", "ultrafast", "-crf", "30"]
                      if max_height is not None and codec == "libx264" else []),
                    *([] if codec == "h264_vaapi" else ["-pix_fmt", "yuv420p"]),
                    *(BT709_TAG_ARGS if tonemap else ()),
                    *map_args,
                    "-t",
                    str(rendered_duration),
                    str(directory / f"part-{index}.mkv"),
                ]
            )
            tasks.append((index, command))

        from concurrent.futures import ThreadPoolExecutor, as_completed

        from studio.core.budget import current_budget

        max_w = max(1, current_budget().workers_for("ffmpeg_render"))
        workers = 1 if len(tasks) <= 1 else (
            min(2, max_w) if codec != "libx264" else min(len(tasks), max_w)
        )
        try:
            if workers == 1:
                for done, (_idx, command) in enumerate(tasks, 1):
                    if progress is not None:
                        progress(
                            0.05 + 0.85 * ((done - 1) / total_pieces),
                            f"rendering segment {done}/{len(tasks)}",
                        )
                    _run_ffmpeg(command)
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = {pool.submit(_run_ffmpeg, command): idx for idx, command in tasks}
                    done = 0
                    for future in as_completed(futures):
                        try:
                            future.result()
                        except Exception:
                            for pending in futures:
                                pending.cancel()
                            raise
                        done += 1
                        if progress is not None:
                            progress(
                                0.05 + 0.85 * (done / len(tasks)),
                                f"rendering segment {done}/{len(tasks)}",
                            )
        except RuntimeError as exc:
            if encoder != "auto" or codec == "libx264":
                raise
            # Regenerate every part to avoid joining different H.264
            # parameter sets when hardware fails halfway through a job.
            retry = render_project_program(
                project, edit, output, encoder="cpu", fps=requested_fps,
                crossfade_ms=crossfade_ms, max_height=max_height,
                picture_shift=picture_shift,
            )
            retry.update(
                {
                    "requested_encoder": encoder,
                    "initial_codec": choice.codec,
                    "selection_reason": choice.reason,
                    "runtime_fallback_reason": str(exc)[-2000:],
                }
            )
            return retry
        listing = directory / "parts.txt"
        listing.write_text(
            "".join(
                f"file 'part-{index}.mkv'\nduration {float(Fraction(frames) / rate):.12f}\n"
                for index, frames in enumerate(frame_counts)
                if frames
            ),
            encoding="utf-8",
        )
        if progress is not None:
            progress(0.92, "mixing program audio")
        audio_report = _mix_join_audio(pieces, frame_counts, rate, directory, crossfade_ms)
        mixed = ["-i", str(directory / "audio.wav"), "-map", "0:v", "-map", "1:a"]
        if progress is not None:
            progress(0.96, "muxing program.mp4")
        _run_ffmpeg(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(listing),
                *(mixed if audio_report["audio_crossfade_ms"] else []),
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(output),
            ]
        )
    return {
        **audio_report,
        "schema_version": 1,
        "requested_encoder": encoder,
        "initial_codec": choice.codec,
        "final_codec": codec,
        "selection_reason": choice.reason,
        "runtime_fallback_reason": fallback_reason,
        "width": width,
        "height": height,
        "fps": fps,
        "piece_count": len(pieces),
        "requested_fps": requested_fps,
        "frame_count": previous_frame,
        "frame_counts": frame_counts,
        "timing_policy": "CFR cumulative frame boundaries",
        "piece_durations_s": [piece.duration_s for piece in pieces],
        "punch_in_scales": punch_scales,
        "requested_duration_s": sum(piece.duration_s for piece in pieces),
        "duration_s": float(Fraction(previous_frame) / rate),
    }


def _mix_join_audio(
    pieces: list[ProgramPiece], frame_counts: list[int], rate: Fraction,
    directory: Path, crossfade_ms: float,
) -> dict[str, object]:
    """Replace hard audio joins with handled crossfades when requested."""
    from studio.stages.program_audio import SAMPLE_RATE, PartAudio, mix_parts

    parts: list[PartAudio] = []
    cumulative = 0
    previous: ProgramPiece | None = None
    for piece, frames in zip(pieces, frame_counts, strict=True):
        if not frames:
            continue
        start = round(Fraction(cumulative) / rate * SAMPLE_RATE)
        cumulative += frames
        samples = round(Fraction(cumulative) / rate * SAMPLE_RATE) - start
        continuous = previous is not None and abs(
            previous.timeline_start_s + previous.duration_s - piece.timeline_start_s
        ) < 1e-6
        parts.append(PartAudio(piece.audio, piece.audio_in_s, piece.rate, samples, continuous))
        previous = piece
    if crossfade_ms <= 0 or len(parts) < 2:
        return {"audio_crossfade_ms": 0.0, "audio_join_policy": "hard cut"}
    return mix_parts(parts, directory / "audio.wav", crossfade_ms)


def rendered_timeline_map(edit: EditMap, report: dict) -> list[dict]:
    """Intersect retained timeline spans with actual CFR trim/pad intervals."""
    rate = float(Fraction(str(report["fps"])))
    retained = []
    cursor = 0.0
    for keep in edit.keep:
        duration = keep.end_s - keep.start_s
        retained.append((cursor, cursor + duration, keep.start_s))
        cursor += duration
    result = []
    original = rendered = 0.0
    for duration, frames in zip(report["piece_durations_s"], report["frame_counts"], strict=True):
        output_duration = frames / rate
        for start, end, timeline in retained:
            left, right = (
                max(original, start),
                min(original + duration, end, original + output_duration),
            )
            if right > left:
                result.append(
                    {
                        "timeline_start": timeline + left - start,
                        "timeline_end": timeline + right - start,
                        "edited_start": rendered + left - original,
                        "edited_end": rendered + right - original,
                    }
                )
        original += duration
        rendered += output_duration
    return result


def align_transcript_to_frames(transcript: Transcript, report: dict[str, Any]) -> Transcript:
    """Apply frame-boundary trim/pad decisions to edited-time word positions."""
    rate = float(Fraction(str(report["fps"])))
    intervals = []
    original_cursor = rendered_cursor = 0.0
    for duration, frames in zip(report["piece_durations_s"], report["frame_counts"], strict=True):
        rendered_duration = frames / rate
        intervals.append(
            (original_cursor, original_cursor + duration, rendered_cursor, rendered_duration)
        )
        original_cursor += duration
        rendered_cursor += rendered_duration
    segments = []
    for segment in transcript.segments:
        words = []
        for word in segment.words:
            mapped = []
            for start, end, target, duration in intervals:
                left, right = max(start, word.start), min(end, word.end, start + duration)
                if right > left:
                    mapped.append((target + left - start, target + right - start))
            if mapped:
                words.append(Word(word.text, mapped[0][0], mapped[-1][1], word.probability))
        if words:
            segments.append(
                Segment(
                    words[0].start,
                    words[-1].end,
                    tuple(words),
                    segment.confidence,
                    text_override=segment.text_override,
                )
            )
    from dataclasses import replace

    return replace(transcript, duration=rendered_cursor, segments=segments)


def _run_ffmpeg(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"program render failed: {result.stderr.strip()}")


def map_transcript_to_edited(transcript: Transcript, edit: EditMap) -> Transcript:
    segments: list[Segment] = []
    for segment in transcript.segments:
        words: list[Word] = []
        for word in segment.words:
            if not any(item.start_s <= word.start and word.end <= item.end_s for item in edit.keep):
                continue
            start = timeline_to_edited(word.start, edit)
            end = timeline_to_edited(word.end, edit)
            if start is not None and end is not None:
                words.append(Word(word.text, start, end, word.probability))
        if words:
            segments.append(
                Segment(
                    words[0].start,
                    words[-1].end,
                    tuple(words),
                    segment.confidence,
                    text_override=segment.text_override,
                )
            )
    duration = sum(item.end_s - item.start_s for item in edit.keep)
    return Transcript(
        transcript.source_audio,
        transcript.language,
        duration,
        segments,
        transcript.model,
        transcript.device,
        transcript.compute_type,
        transcript.mode,
        TimeDomain.EDITED,
        edit.id,
    )


def render_program(source: Path, edit: EditMap, output: Path) -> None:
    if not edit.keep:
        raise ValueError("cannot render a program with no retained ranges")
    filters: list[str] = []
    inputs: list[str] = []
    for index, item in enumerate(edit.keep):
        filters.extend(
            [
                f"[0:v]trim=start={item.start_s}:end={item.end_s},setpts=PTS-STARTPTS[v{index}]",
                f"[0:a]atrim=start={item.start_s}:end={item.end_s},asetpts=PTS-STARTPTS[a{index}]",
            ]
        )
        inputs.append(f"[v{index}][a{index}]")
    filters.append(f"{''.join(inputs)}concat=n={len(edit.keep)}:v=1:a=1[v][a]")
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-c:a",
        "aac",
        str(output),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"program render failed: {result.stderr.strip()}")


def _edit_path(project: Project) -> Path:
    outputs = project.outputs.get("roughcut", [])
    return outputs[0] if outputs else project.work_dir / "stages" / "roughcut" / "edit.json"
