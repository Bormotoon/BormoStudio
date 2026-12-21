"""Tests for grouped, downscaled Light-ASD window evidence extraction."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from studio.vision import active_speaker, camera_evidence
from studio.vision.face_track import Face, Track, TrackingSettings
from studio.vision.ffmpeg import ffmpeg_bin


def test_group_windows_merges_overlapping_and_close_preserves_order() -> None:
    windows = [
        (20.0, 22.0),  # idx 0 — separate late segment
        (1.0, 3.0),    # idx 1 — first segment
        (4.5, 6.0),    # idx 2 — gap 1.5s <= 2.0s, merges with 1
        (2.0, 4.0),    # idx 3 — overlaps 1
        (12.0, 14.0),  # idx 4 — separate middle segment
    ]
    groups = camera_evidence.group_windows(windows, max_gap_s=2.0)
    assert [(g.start, g.end) for g in groups] == [
        (1.0, 6.0),
        (12.0, 14.0),
        (20.0, 22.0),
    ]
    seen_indices = [idx for g in groups for idx, _s, _e in g.members]
    assert sorted(seen_indices) == [0, 1, 2, 3, 4]
    assert [idx for idx, _s, _e in groups[0].members] == [1, 3, 2]


def test_group_windows_handles_empty_duplicate_and_zero_length() -> None:
    assert camera_evidence.group_windows([]) == []
    groups = camera_evidence.group_windows([(5.0, 5.0), (5.0, 6.0), (5.0, 6.0)])
    assert len(groups) == 1
    assert groups[0].start == 5.0 and groups[0].end == 6.0
    assert [idx for idx, _s, _e in groups[0].members] == [0, 1, 2]


def test_segment_ffmpeg_cmd_applies_scale_for_4k_and_omits_for_720p(tmp_path: Path) -> None:
    seg = camera_evidence.WindowSegment(1.0, 5.5, ((0, 1.0, 5.5),))
    cmd_4k = camera_evidence._segment_ffmpeg_cmd(
        tmp_path / "clip.mp4", seg, src_w=3840, src_h=2160, work_w=1280, work_h=720,
        vfps=25, device="cpu",
    )
    vf_4k = cmd_4k[cmd_4k.index("-vf") + 1]
    assert "scale=1280:720" in vf_4k
    cmd_720 = camera_evidence._segment_ffmpeg_cmd(
        tmp_path / "clip.mp4", seg, src_w=1280, src_h=720, work_w=1280, work_h=720,
        vfps=25, device="cpu",
    )
    vf_720 = cmd_720[cmd_720.index("-vf") + 1]
    assert "scale=" not in vf_720


def test_window_speaking_score_slices_crops_and_aligns_offset() -> None:
    import sys
    import types

    seen: list[tuple[int, int]] = []

    class _FakeTensor:
        def __init__(self, values: list[Any]) -> None:
            self.values = values

    fake_torch = types.ModuleType("torch")
    fake_torch.stack = lambda items: _FakeTensor(list(items))  # type: ignore[attr-defined]

    def fake_scores(feats: np.ndarray, crops: Any, first_frame: int, device: str) -> np.ndarray:
        seen.append((len(crops.values), first_frame))
        return np.array([1.0, 3.0], dtype=np.float32)

    track = Track(id=0, shot=0)
    track.crop_first = 10
    track.crops = list(range(100))  # frames 10..109
    empty_track = Track(id=1, shot=0)
    feats = np.zeros((200, 13), dtype=np.float32)
    with (
        patch.dict(sys.modules, {"torch": fake_torch}),
        patch.object(active_speaker, "speaking_scores", side_effect=fake_scores),
    ):
        score = camera_evidence._window_speaking_score(
            feats, [empty_track, track], win_f0=25, win_f1=50, step=5, device="cpu"
        )
    assert score == pytest.approx(2.0)
    # Overlap [25, 50) inside track [10, 110) -> 25 crops starting at offset 0.
    assert seen == [(25, 0)]


def test_window_evidence_short_decode_does_not_produce_nan(tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    windows = [(1.0, 3.0), (4.5, 6.5)]

    def short_scan(
        _video: Path,
        seg: camera_evidence.WindowSegment,
        _detector: Any,
        _settings: TrackingSettings,
        *,
        src_w: int,
        src_h: int,
        work_w: int,
        work_h: int,
        collect_crops: bool,
    ) -> tuple[list[list[Face]], list[Track]]:
        assert (src_w, src_h) == (3840, 2160)
        assert (work_w, work_h) == (1280, 720)
        track = Track(id=0, shot=0)
        track.idx = [0, 1]
        track.faces = [Face(0.5, 0.5, 100.0, 200.0, 0.99)] * 2
        # Only 2 samples decoded, far before the second window at s0=45.
        return [[], []], [track]

    class _FakeDetector:
        def __init__(self, src_w: int, src_h: int, device: str) -> None:
            self.src_w = src_w
            self.src_h = src_h

    with (
        patch.object(camera_evidence, "probe_size", return_value=(3840, 2160)),
        patch.object(camera_evidence, "_cuda_ready", return_value=True),
        patch.object(camera_evidence, "GpuFaceDetector", _FakeDetector),
        patch.object(camera_evidence, "_scan_segment_video", side_effect=short_scan),
        patch.object(active_speaker, "asd_available", return_value=False),
    ):
        result = camera_evidence.window_evidence(
            video, windows, TrackingSettings(device="cuda", active_speaker=True, detect_fps=5.0)
        )
    assert result["windows"][1]["faces"] == 0
    assert result["windows"][1]["face_height"] == 0.0


def test_working_size_downscales_4k_and_preserves_even_dimensions() -> None:
    assert camera_evidence.working_size(3840, 2160, max_height=720) == (1280, 720)
    assert camera_evidence.working_size(1920, 1080, max_height=720) == (1280, 720)
    assert camera_evidence.working_size(1280, 720, max_height=720) == (1280, 720)
    assert camera_evidence.working_size(641, 481, max_height=720) == (640, 480)
    assert camera_evidence.working_size(0, 0) == (0, 0)


def test_slice_audio_window_matches_expected_sample_bounds() -> None:
    sr = active_speaker.SAMPLE_RATE
    pcm = np.arange(sr * 5, dtype=np.int16)
    sliced = camera_evidence._slice_audio_window(pcm, seg_start=10.0, win_start=11.0, win_end=12.5)
    assert sliced.size == int(1.5 * sr)
    assert int(sliced[0]) == sr
    assert camera_evidence._slice_audio_window(pcm, 10.0, 20.0, 21.0).size == 0


def test_window_evidence_empty_returns_immediately(tmp_path: Path) -> None:
    result = camera_evidence.window_evidence(tmp_path / "missing.mp4", [], TrackingSettings())
    assert result == {"windows": [], "active_speaker": False}


def test_window_evidence_groups_calls_and_preserves_input_order(tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    windows = [(30.0, 32.0), (1.0, 3.0), (3.5, 5.5)]
    scan_calls: list[tuple[float, float]] = []

    def fake_scan(
        _video: Path,
        seg: camera_evidence.WindowSegment,
        _detector: Any,
        _settings: TrackingSettings,
        *,
        src_w: int,
        src_h: int,
        work_w: int,
        work_h: int,
        collect_crops: bool,
    ) -> tuple[list[list[Face]], list[Track]]:
        scan_calls.append((seg.start, seg.end))
        assert (src_w, src_h) == (3840, 2160)
        assert (work_w, work_h) == (1280, 720)
        n = int(round((seg.end - seg.start) * 5))
        samples = [[] for _ in range(n)]
        track = Track(id=0, shot=0)
        track.idx = list(range(n))
        track.faces = [Face(0.5, 0.5, 100.0, 216.0, 0.99) for _ in range(n)]
        return samples, [track]

    class _FakeDetector:
        def __init__(self, src_w: int, src_h: int, device: str) -> None:
            self.src_w = src_w
            self.src_h = src_h

    with (
        patch.object(camera_evidence, "probe_size", return_value=(3840, 2160)),
        patch.object(camera_evidence, "_cuda_ready", return_value=True),
        patch.object(camera_evidence, "GpuFaceDetector", _FakeDetector),
        patch.object(camera_evidence, "_scan_segment_video", side_effect=fake_scan),
        patch.object(active_speaker, "asd_available", return_value=False),
    ):
        result = camera_evidence.window_evidence(
            video, windows, TrackingSettings(device="cuda", active_speaker=True, detect_fps=5.0)
        )
    # 3 windows merged into 2 segments (not 3 per-window seeks).
    assert scan_calls == [(1.0, 5.5), (30.0, 32.0)]
    assert result["active_speaker"] is False
    # Output preserves the exact original input order.
    assert [(w["start"], w["end"]) for w in result["windows"]] == windows
    assert all(w["faces"] == 1 for w in result["windows"])
    assert all(w["face_height"] == pytest.approx(216.0 / 720.0) for w in result["windows"])


def test_grouped_audio_mfcc_matches_per_window_decode_and_is_faster(tmp_path: Path) -> None:
    video = tmp_path / "synth_4k.mp4"
    subprocess.run(
        [
            ffmpeg_bin(),
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1920x1080:rate=25:duration=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=10",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(video),
        ],
        check=True,
    )
    windows = [(i * 1.0, i * 1.0 + 1.2) for i in range(8)]
    groups = camera_evidence.group_windows(windows, max_gap_s=2.0)
    assert len(groups) == 1

    # Old: 8 separate ffmpeg audio decodes.
    t0 = time.perf_counter()
    old_feats = [
        active_speaker.mfcc(camera_evidence._decode_audio_pcm(video, s, e)) for s, e in windows
    ]
    old_s = time.perf_counter() - t0

    # New: 1 grouped ffmpeg audio decode + in-memory slicing.
    t1 = time.perf_counter()
    pcm = camera_evidence._decode_audio_pcm(video, groups[0].start, groups[0].end)
    new_feats = [
        active_speaker.mfcc(
            camera_evidence._slice_audio_window(pcm, groups[0].start, s, e)
        )
        for s, e in windows
    ]
    new_s = time.perf_counter() - t1

    for old, new in zip(old_feats, new_feats, strict=True):
        common = min(old.shape[0], new.shape[0])
        assert common > 0
        # Boundary AAC priming can shift by a fraction of a millisecond; mean corr is ~1.0.
        corr = float(np.corrcoef(old[:common].ravel(), new[:common].ravel())[0, 1])
        assert corr > 0.99
    assert new_s < old_s


def test_segment_ffmpeg_cmd_omits_cuda_hwaccel_on_fallback() -> None:
    seg = camera_evidence.WindowSegment(start=1.0, end=5.0, members=((0, 1.0, 5.0),))
    cmd_cuda = camera_evidence._segment_ffmpeg_cmd(
        Path("clip.mp4"), seg, src_w=3840, src_h=2160, work_w=1280, work_h=720,
        vfps=25, device="cuda", hwaccel=True,
    )
    cmd_fallback = camera_evidence._segment_ffmpeg_cmd(
        Path("clip.mp4"), seg, src_w=3840, src_h=2160, work_w=1280, work_h=720,
        vfps=25, device="cuda", hwaccel=False,
    )
    assert "-hwaccel" in cmd_cuda
    assert "-hwaccel" not in cmd_fallback
