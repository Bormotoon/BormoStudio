"""Per-window face and active-speaker evidence for camera ↔ speaker binding.

Runs inside the managed vision interpreter. Nearby and overlapping windows are
grouped into contiguous segments so each segment decodes audio (16 kHz mono)
and video (downscaled in ``ffmpeg`` to YuNet working size) exactly once
instead of spawning one 4K ``ffmpeg`` seek/decode per window.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from studio.vision import active_speaker
from studio.vision.face_track import (
    Face,
    GpuFaceDetector,
    Track,
    TrackingSettings,
    TrackLinker,
    _cuda_ready,
    _readinto_exact,
    crop_grid,
    merge_faces,
    probe_size,
)
from studio.vision.ffmpeg import ffmpeg_bin

LOG = logging.getLogger(__name__)

DEFAULT_MAX_GAP_S = 2.0
DEFAULT_WORK_MAX_HEIGHT = 720


@dataclass(frozen=True, slots=True)
class WindowSegment:
    start: float
    end: float
    # (original_index, window_start, window_end)
    members: tuple[tuple[int, float, float], ...]


def group_windows(
    windows: list[tuple[float, float]],
    *,
    max_gap_s: float = DEFAULT_MAX_GAP_S,
) -> list[WindowSegment]:
    """Sort windows by time and merge overlapping or close windows into segments.

    Original indices are preserved inside ``WindowSegment.members`` so callers
    can return results in the exact input order.
    """
    if not windows:
        return []
    indexed = sorted(
        ((idx, float(start), float(end)) for idx, (start, end) in enumerate(windows)),
        key=lambda item: (item[1], item[2], item[0]),
    )
    groups: list[WindowSegment] = []
    cur_start = indexed[0][1]
    cur_end = max(indexed[0][1], indexed[0][2])
    cur_members: list[tuple[int, float, float]] = [indexed[0]]
    for idx, start, end in indexed[1:]:
        end = max(start, end)
        if start <= cur_end + max_gap_s:
            cur_end = max(cur_end, end)
            cur_members.append((idx, start, end))
        else:
            groups.append(WindowSegment(cur_start, cur_end, tuple(cur_members)))
            cur_start, cur_end, cur_members = start, end, [(idx, start, end)]
    groups.append(WindowSegment(cur_start, cur_end, tuple(cur_members)))
    return groups


def working_size(
    src_w: int,
    src_h: int,
    *,
    max_height: int = DEFAULT_WORK_MAX_HEIGHT,
) -> tuple[int, int]:
    """Compute even ``(w, h)`` downscaled so ``h <= max_height`` for YuNet."""
    w = src_w - src_w % 2
    h = src_h - src_h % 2
    if w <= 0 or h <= 0:
        return src_w, src_h
    if max_height > 0 and h > max_height:
        scale = max_height / h
        w = max(2, int(round(w * scale)) // 2 * 2)
        h = max(2, int(round(max_height)) // 2 * 2)
    return w, h


def _decode_audio_pcm(video: Path, start: float, end: float) -> np.ndarray:
    """Decode ``[start, end]`` audio once at 16 kHz mono ``int16``."""
    raw = subprocess.run(
        [
            ffmpeg_bin(),
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{start:.3f}",
            "-to",
            f"{end:.3f}",
            "-i",
            str(video),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(active_speaker.SAMPLE_RATE),
            "-f",
            "s16le",
            "pipe:1",
        ],
        capture_output=True,
        check=False,
    ).stdout
    if not raw:
        return np.zeros(0, dtype=np.int16)
    usable = len(raw) - len(raw) % 2
    return np.frombuffer(raw[:usable], dtype=np.int16)


def _slice_audio_window(
    pcm: np.ndarray,
    seg_start: float,
    win_start: float,
    win_end: float,
) -> np.ndarray:
    sr = active_speaker.SAMPLE_RATE
    lo = max(0, int(round((win_start - seg_start) * sr)))
    hi = min(int(pcm.size), int(round((win_end - seg_start) * sr)))
    if hi <= lo:
        return np.zeros(0, dtype=np.int16)
    return pcm[lo:hi]


def _segment_ffmpeg_cmd(
    video: Path,
    seg: WindowSegment,
    *,
    src_w: int,
    src_h: int,
    work_w: int,
    work_h: int,
    vfps: float,
    device: str,
    hwaccel: bool = True,
) -> list[str]:
    """Build the single ffmpeg video decode command for one contiguous segment."""
    vf_parts = [f"fps={vfps}"]
    if (work_w, work_h) != (src_w, src_h):
        vf_parts.append(f"scale={work_w}:{work_h}")
    return [
        ffmpeg_bin(),
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-v",
        "error",
        *(["-hwaccel", "cuda"] if hwaccel and device.startswith("cuda") else []),
        "-ss",
        f"{seg.start:.3f}",
        "-to",
        f"{seg.end:.3f}",
        "-i",
        str(video),
        "-an",
        "-vf",
        ",".join(vf_parts),
        "-pix_fmt",
        "nv12",
        "-f",
        "rawvideo",
        "pipe:1",
    ]


def _scan_segment_video(
    video: Path,
    seg: WindowSegment,
    detector: GpuFaceDetector,
    settings: TrackingSettings,
    *,
    src_w: int,
    src_h: int,
    work_w: int,
    work_h: int,
    collect_crops: bool,
    hwaccel: bool = True,
) -> tuple[list[list[Face]], list[Track]]:
    """Decode one contiguous video segment once with ffmpeg-side downscale."""
    import torch
    import torch.nn.functional as F

    device = settings.device
    vfps = active_speaker.VIDEO_FPS
    step = max(1, int(round(vfps / settings.detect_fps)))
    min_face_px = settings.min_face_size * (work_h / src_h) if src_h > 0 else settings.min_face_size
    cmd = _segment_ffmpeg_cmd(
        video,
        seg,
        src_w=src_w,
        src_h=src_h,
        work_w=work_w,
        work_h=work_h,
        vfps=vfps,
        device=device,
        hwaccel=hwaccel,
    )
    linker = TrackLinker(src_w=work_w, src_h=work_h, fps=vfps / step)
    samples: list[list[Face]] = []
    frame_bytes = work_w * work_h * 3 // 2
    host = torch.empty(frame_bytes * step, dtype=torch.uint8)
    if device.startswith("cuda"):
        host = host.pin_memory()
    view = memoryview(host.numpy())  # type: ignore[arg-type]
    returncode = 0
    stderr_tail = ""
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
        assert proc.stdout is not None
        frame = 0
        try:
            with torch.no_grad():
                while True:
                    got = 0
                    while got < step and _readinto_exact(
                        proc.stdout,
                        view[got * frame_bytes : (got + 1) * frame_bytes],
                    ):
                        got += 1
                    if got == 0:
                        break
                    batch = host[: got * frame_bytes].to(device).view(got, work_h * 3 // 2, work_w)
                    luma = batch[:, :work_h]
                    found = [
                        face
                        for face in detector.detect_nv12(batch[0])
                        if face.height_px >= min_face_px
                    ]
                    faces = merge_faces(found, min_distance=0.02)
                    samples.append(faces)
                    linker.update(frame // step, faces)

                    if collect_crops and linker.active:
                        live = list(linker.active)
                        boxes = torch.tensor(
                            [
                                active_speaker.face_crop_box(
                                    t.faces[-1].cx * work_w,
                                    t.faces[-1].cy * work_h,
                                    max(t.faces[-1].width_px, t.faces[-1].height_px) / 2.0,
                                )
                                for t in live
                            ],
                            device=device,
                            dtype=torch.float32,
                        )
                        grid = crop_grid(boxes, work_w, work_h).expand(got, -1, -1, -1)
                        gray = luma[:, None].float().sub_(110.0)
                        sampled = F.grid_sample(
                            gray, grid, mode="bilinear", padding_mode="zeros", align_corners=False
                        )
                        # Keep stored crops on CPU so long segments do not accumulate VRAM;
                        # active_speaker.speaking_scores streams chunks back to GPU.
                        crops = sampled.add_(110.0).round_().clamp_(0, 255).to(torch.uint8)
                        crops = crops.view(got, len(live), 112, 112).cpu()
                        for k, track in enumerate(live):
                            if track.crop_first < 0:
                                track.crop_first = frame
                            track.crops.extend(crops[:, k].unbind(0))
                    frame += got
                    if got < step:
                        break
        finally:
            proc.stdout.close()
            returncode = proc.wait()
            if returncode != 0:
                err.seek(0)
                stderr_tail = err.read().decode("utf-8", errors="replace").strip()[-400:]
    if returncode != 0 and frame == 0:
        if hwaccel and device.startswith("cuda"):
            LOG.warning(
                "CUDA hwaccel decode failed for %s [%.2f..%.2f] (%s); retrying on CPU decode",
                video.name,
                seg.start,
                seg.end,
                stderr_tail or f"exit {returncode}",
            )
            return _scan_segment_video(
                video,
                seg,
                detector,
                settings,
                src_w=src_w,
                src_h=src_h,
                work_w=work_w,
                work_h=work_h,
                collect_crops=collect_crops,
                hwaccel=False,
            )
        LOG.warning(
            "ffmpeg decode failed for %s [%.2f..%.2f]: %s",
            video.name,
            seg.start,
            seg.end,
            stderr_tail or f"exit {returncode}",
        )
    return samples, linker.tracks


def _window_speaking_score(
    feats: np.ndarray,
    tracks: list[Track],
    *,
    win_f0: int,
    win_f1: int,
    step: int,
    device: str,
) -> float | None:
    """Compute max mean Light-ASD logit across tracks inside ``[win_f0, win_f1)``."""
    import torch

    if feats.size == 0 or win_f1 <= win_f0:
        return None
    means: list[float] = []
    min_crops = max(1, active_speaker.VIDEO_FPS // 2)
    for track in tracks:
        if not track.crops:
            continue
        t_start = track.crop_first
        t_end = t_start + len(track.crops)
        lo = max(win_f0, t_start)
        hi = min(win_f1, t_end)
        if hi - lo < min_crops:
            continue
        sub_crops = track.crops[lo - t_start : hi - t_start]
        scores = active_speaker.speaking_scores(
            feats,
            torch.stack(sub_crops),
            lo - win_f0,
            device=device,
        )
        if np.isfinite(scores).any():
            means.append(float(np.nanmean(scores)))
    del step
    return max(means) if means else None


def window_evidence(
    video: Path,
    windows: list[tuple[float, float]],
    settings: TrackingSettings,
    *,
    max_gap_s: float = DEFAULT_MAX_GAP_S,
    max_height: int = DEFAULT_WORK_MAX_HEIGHT,
) -> dict[str, Any]:
    """Extract face count, height ratio, and Light-ASD speaking score per window."""
    if not windows:
        return {"windows": [], "active_speaker": False}
    src_w, src_h = probe_size(video)
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"cannot read video size of {video}")
    if settings.device.startswith("cuda") and not _cuda_ready():
        raise RuntimeError("camera binding needs a usable CUDA GPU for face detection")
    use_asd = settings.active_speaker and active_speaker.asd_available(download=False)
    work_w, work_h = working_size(src_w, src_h, max_height=max_height)
    detector = GpuFaceDetector(work_w, work_h, device=settings.device)
    vfps = active_speaker.VIDEO_FPS
    step = max(1, int(round(vfps / settings.detect_fps)))
    sample_fps = vfps / step

    segments = group_windows(windows, max_gap_s=max_gap_s)
    ordered: list[dict[str, Any] | None] = [None] * len(windows)
    for seg in segments:
        samples, tracks = _scan_segment_video(
            video,
            seg,
            detector,
            settings,
            src_w=src_w,
            src_h=src_h,
            work_w=work_w,
            work_h=work_h,
            collect_crops=use_asd,
        )
        pcm = _decode_audio_pcm(video, seg.start, seg.end) if use_asd else np.zeros(0, np.int16)
        for orig_idx, w_start, w_end in seg.members:
            s0 = max(0, int(round((w_start - seg.start) * sample_fps)))
            s1 = min(len(samples), max(s0, int(round((w_end - seg.start) * sample_fps))))
            n = max(0, s1 - s0)
            strong: list[Track] = []
            heights: list[float] = []
            for track in tracks:
                in_win = [
                    (idx, face)
                    for idx, face in zip(track.idx, track.faces, strict=True)
                    if s0 <= idx < s1
                ]
                if n > 0 and len(in_win) >= 0.5 * n:
                    strong.append(track)
                    heights.append(
                        float(np.median([face.height_px for _i, face in in_win])) / work_h
                    )
            speaking: float | None = None
            if use_asd and strong and pcm.size > 0:
                win_pcm = _slice_audio_window(pcm, seg.start, w_start, w_end)
                if win_pcm.size > 0:
                    feats = active_speaker.mfcc(win_pcm)
                    win_f0 = max(0, int(round((w_start - seg.start) * vfps)))
                    win_f1 = max(win_f0, int(round((w_end - seg.start) * vfps)))
                    speaking = _window_speaking_score(
                        feats,
                        strong,
                        win_f0=win_f0,
                        win_f1=win_f1,
                        step=step,
                        device=settings.device,
                    )
            ordered[orig_idx] = {
                "start": w_start,
                "end": w_end,
                "faces": len(strong),
                "face_height": max(heights) if heights else 0.0,
                "speaking": speaking,
            }
        for track in tracks:
            track.crops.clear()
    results = [item for item in ordered if item is not None]
    return {"windows": results, "active_speaker": use_asd}
