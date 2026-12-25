"""The recorder clock: losses found against cameras, put back, transcripts moved."""

import wave
from pathlib import Path

import numpy as np
import pytest

from studio.core.transcript import Segment, Transcript, Word
from studio.stages.sync_models import AlignmentMap
from studio.stages.sync_recorder_clock import (
    ClipTrack,
    Line,
    Loss,
    RecorderClock,
    _locate,
    agree_on_take,
    build_clock,
    clip_losses,
    refit,
    repair_transcript,
    takes,
    track_clip,
    write_repaired,
)

SR = 16000


def _speech(seconds: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    signal = rng.standard_normal(int(seconds * SR)).astype(np.float32) * 0.003
    t = 0.3
    while t < seconds - 1:
        length = rng.uniform(0.2, 0.6)
        start, end = int(t * SR), int((t + length) * SR)
        signal[start:end] += rng.standard_normal(end - start).astype(np.float32) * 0.2
        t += length + rng.uniform(0.1, 0.5)
    return signal


def _drop(signal: np.ndarray, losses: list[tuple[float, float]]) -> np.ndarray:
    """``signal`` with ``(true time, seconds)`` cut out, like a phone dropping buffers."""
    keep = np.ones(signal.size, dtype=bool)
    for at, length in losses:
        keep[int(at * SR):int((at + length) * SR)] = False
    return signal[keep]


@pytest.fixture(scope="module")
def session() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    truth = _speech(320, 3)
    # The recorder loses 300 ms at real 100 s and 150 ms at real 180 s.
    recorder = _drop(truth, [(100.0, 0.3), (180.0, 0.15)])
    camera = truth[int(50 * SR):int(250 * SR)] + np.random.default_rng(4).standard_normal(
        int(200 * SR)).astype(np.float32) * 0.003
    return truth, recorder, camera


def _track(camera: np.ndarray, recorder: np.ndarray, camera_id: str = "cam",
           start: float = 50.0) -> ClipTrack:
    line = Line(-start)
    track = ClipTrack(camera_id, track_clip(camera, recorder, 0.0, line, camera.size / SR), line,
                      camera.size / SR)
    clip_losses(track, camera, recorder, 0.0)
    return track


def test_losses_are_found_sized_and_located(session) -> None:  # type: ignore[no-untyped-def]
    _truth, recorder, camera = session
    clock = build_clock("rec", [_track(camera, recorder)], [])
    applied = clock.applied
    assert [round(loss.lost_ms) for loss in applied] == [300, 150]
    # File times: the second loss sits 0.3 s earlier in the file than in reality.
    assert [loss.located_by for loss in applied] == ["fine", "fine"]
    assert applied[0].rec_s == pytest.approx(100.0, abs=0.08)
    assert applied[1].rec_s == pytest.approx(179.7, abs=0.08)
    assert clock.to_repaired(150.0) == pytest.approx(150.3)
    assert clock.to_file(clock.to_repaired(200.0)) == pytest.approx(200.0)


def test_a_camera_that_heard_across_without_a_step_contradicts(session) -> None:  # type: ignore[no-untyped-def]
    truth, recorder, camera = session
    # A second camera on a recorder that lost nothing at 100 s (its own glitch
    # is the first camera's): build both against the clean recording.
    clean = _track(truth[int(60 * SR):int(140 * SR)], truth, "other", 60.0)
    glitch = _track(camera, recorder)
    clock = build_clock("rec", [glitch, clean], [])
    first = next(loss for loss in clock.losses if abs(loss.rec_s - 100.0) < 1.0)
    assert first.contradicted_by == ["other"] and not first.applied


def test_repaired_recorder_runs_with_real_time(session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    truth, recorder, camera = session
    source = tmp_path / "rec.wav"
    with wave.open(str(source), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SR)
        handle.writeframes((np.clip(recorder, -1, 1) * 32767).astype("<i2").tobytes())
    clock = build_clock("rec", [_track(camera, recorder)], [])
    repaired = write_repaired(source, tmp_path / "out.wav", clock, {}, sample_rate=SR,
                              channels=1, codec="pcm_s16le")
    with wave.open(str(repaired), "rb") as handle:
        data = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2") / 32767.0
    assert data.size == pytest.approx(truth.size, abs=SR * 0.004)
    # After both losses the repaired file is where reality is (within a few ms).
    window = truth[int(250 * SR):int(254 * SR)]
    best = max(range(-160, 161),
               key=lambda lag: float(np.dot(window, data[int(250 * SR) + lag:
                                                          int(254 * SR) + lag])))
    assert abs(best) <= 48  # 3 ms


def test_clips_and_words_follow_the_repaired_clock(session) -> None:  # type: ignore[no-untyped-def]
    _truth, recorder, camera = session
    track = _track(camera, recorder)
    clock = build_clock("rec", [track], [])
    fit = refit(AlignmentMap([], 50.0 * 0.0, 1.0, 0.0, "text"), clock, track.points, 200.0)
    assert fit.provenance == "acoustic"
    assert fit.k == pytest.approx(1.0, abs=2e-5)
    assert fit.offset == pytest.approx(-50.0, abs=0.003)
    words = Transcript(Path("rec.wav"), "ru", 319.55, [
        Segment(10.0, 10.5, (Word("раз", 10.0, 10.5),)),
        Segment(150.0, 150.5, (Word("два", 150.0, 150.5),)),
    ])
    moved = repair_transcript(words, clock, Path("repaired.wav"))
    assert [round(word.start, 3) for word in moved.words] == [10.0, 150.3]
    assert moved.duration == pytest.approx(320.0)
    assert moved.source_audio == Path("repaired.wav")


def test_a_lone_false_peak_is_not_a_jump() -> None:
    clock = RecorderClock("rec", [Loss(10.0, -120.0, "fine", ["cam"])])
    assert clock.applied == []  # recorders lose samples; they do not gain them


def test_a_loss_inside_a_tracking_window_is_still_located(session) -> None:  # type: ignore[no-untyped-def]
    truth, _recorder, camera = session
    # 1.1 s lost at real 100 s (clip 50 s): beyond the tracking lag, so the
    # tracker reacquires seconds later, and the 3 s window centred 1.2 s after
    # the loss still matched the old offset (sony_run dji-0927).
    recorder = _drop(truth, [(100.0, 1.1)])
    at = _locate(camera, recorder, 0.0, Line(-50.0), 51.2, 59.2, 0.0, -1.1)
    assert at == pytest.approx(50.0, abs=0.06)


def _observed(camera_id: str, loss: Loss, around: float) -> ClipTrack:
    """A clip with windows every second around ``around`` and one loss of its own."""
    points = [(t - around + 100.0, t, 100.0) for t in np.arange(around - 30, around + 30, 1.0)
              if not loss.span or not loss.span[0] < t < loss.span[1]]
    return ClipTrack(camera_id, points, Line(around - 100.0), 200.0, [loss])


def test_a_loss_one_clip_located_and_another_only_bracketed_is_one_loss() -> None:
    # sony_run: mvi-0853 located 1101 ms at 5955.6 s; dji-0927 lost the track
    # there and put the same loss in the middle of its gap, at 5961.6 s.
    fine = Loss(5955.56, 1101.5, "fine", ["mvi-0853"], span=(5955.6, 5963.6))
    rough = Loss(5961.57, 1100.7, "between windows", ["dji-0927"], span=(5956.8, 5966.3))
    clock = build_clock("rec", [_observed("mvi-0853", fine, 5955.0),
                                _observed("dji-0927", rough, 5960.0)], [])
    assert len(clock.losses) == 1
    loss = clock.losses[0]
    assert loss.seen_by == ["dji-0927", "mvi-0853"] and loss.contradicted_by == []
    assert loss.applied and loss.rec_s == pytest.approx(5955.56)


def test_silence_written_by_the_recorder_is_not_measured(session) -> None:  # type: ignore[no-untyped-def]
    truth, _recorder, _camera = session
    # Five minutes of zeros, then the recorder replays a 2.2 s old buffer and
    # catches up (sony_run, 355 s): the windows next to the zeros agree on a
    # false +2.2 s; the clip must keep its true offset and lose nothing.
    recorder = truth.copy()
    recorder[int(60 * SR):int(100 * SR)] = 0.0
    recorder[int(100 * SR):int(102.2 * SR)] = truth[int(97.8 * SR):int(100 * SR)]
    camera = truth[int(50 * SR):int(250 * SR)]
    track = _track(camera, recorder)
    assert track.losses == []
    assert all(abs(point[1] - (point[0] + 50.0)) < 0.002 for point in track.points)


def test_a_tracker_off_after_impossible_jumps_finds_no_loss_between_files() -> None:
    # furry dji-0667: the tracker followed false peaks back by 2341 and 2854 ms
    # near the end of the file; the "end" it read put 5165 ms between it and
    # dji-0668, which was continuous with it, and the repair inserted 5 s.
    points = [(t, t + 100.0 + (2.341 if t > 440 else 0.0) + (2.854 if t > 460 else 0.0), 100.0)
              for t in np.arange(0.0, 471.0, 1.0)]
    first = ClipTrack("dji-0667", points, Line(-100.0), 500.0,
                      [Loss(541.0, -2341.0, "between windows", ["dji-0667"]),
                       Loss(563.3, -2854.0, "between windows", ["dji-0667"])])
    second = ClipTrack("dji-0668", [(t, t + 600.0, 100.0) for t in np.arange(0.0, 30.0, 1.0)],
                       Line(-600.0), 400.0, [])
    clock = build_clock("rec", [first, second], [("dji-0667", "dji-0668")])
    assert clock.applied == []


def test_a_loss_one_track_of_a_take_saw_is_not_the_recorders() -> None:
    # furry: front, mix and rear of one Zoom take, repaired one by one, found
    # losses in different places; the recorder had lost nothing.
    front = RecorderClock("front", [Loss(3340.2, 5164.6, "between files", ["dji-0667"]),
                                    Loss(1189.1, 17.8, "between windows", ["dji-0663"])])
    mix = RecorderClock("mix", [Loss(3343.6, 5156.7, "between files", ["dji-0667"])])
    rear = RecorderClock("rear", [])
    ready = RecorderClock("front-ready", [Loss(3364.9, 33.8, "fine", ["dji-0668"])])
    agree_on_take([front, mix, rear, ready])
    assert [clock.applied for clock in (front, mix, rear, ready)] == [[], [], [], []]
    assert front.losses[1].overruled_by == ["front-ready", "mix", "rear"]


def test_a_loss_most_tracks_saw_is_put_into_every_track_alike() -> None:
    front = RecorderClock("front", [Loss(384.3, 26.4, "between windows", ["dji-0703"],
                                         span=(383.0, 386.0))])
    mix = RecorderClock("mix", [Loss(384.5, 16.8, "fine", ["dji-0703"], fill=("dji-0703", 349.4))])
    rear = RecorderClock("rear", [Loss(384.3, 16.8, "between windows", ["c0033"])])
    ready = RecorderClock("rear-ready", [])
    agree_on_take([front, mix, rear, ready])
    for clock in (front, mix, rear, ready):
        assert [(loss.rec_s, loss.lost_ms) for loss in clock.applied] == [(384.5, 16.8)]
    assert ready.applied[0].fill == ("dji-0703", 349.4)
    assert ready.applied[0].seen_by == ["c0033", "dji-0703"]


def test_tracks_of_a_take_are_found_where_a_clip_meets_them() -> None:
    class Recorder:
        def __init__(self, recorder_id: str) -> None:
            self.id = recorder_id

    recorders = [Recorder(name) for name in ("front", "rear", "ready", "tail", "next")]
    lines = {("dji", "front"): Line(-100.0), ("dji", "rear"): Line(-100.1),
             ("dji", "ready"): Line(-100.0), ("dji", "tail"): Line(1588.0),
             ("cam", "next"): Line(-5.0)}
    durations = {"front": 5591.0, "rear": 5591.0, "ready": 5592.0, "tail": 644.5,
                 "next": 5591.0}
    assert sorted(map(sorted, takes(recorders, lines, durations))) == [
        ["front", "ready", "rear"], ["next"], ["tail"]]


def test_agree_on_take_two_tracks_uses_contradiction() -> None:
    from studio.stages.sync_recorder_clock import Loss, RecorderClock, agree_on_take

    # Case 1: uncontradicted loss on 1 of 2 tracks stays active (not overruled).
    front_ok = RecorderClock("front", [Loss(100.0, 200.0, "fine", ["cam"])])
    rear_silent = RecorderClock("rear", [])
    agree_on_take([front_ok, rear_silent])
    assert not front_ok.losses[0].overruled_by

    # Case 2: actively contradicted loss on 1 of 2 tracks IS overruled.
    front_bad = RecorderClock(
        "front",
        [Loss(100.0, 200.0, "fine", ["cam1", "cam2"], contradicted_by=["cam3"])],
    )
    rear_empty = RecorderClock("rear", [])
    agree_on_take([front_bad, rear_empty])
    assert front_bad.losses[0].overruled_by == ["rear"]


def test_camera_fill_uses_stream_index_and_pan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from studio.stages import sync_recorder_clock

    seen_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"\x00\x00\x00\x00", stderr=b"")

    monkeypatch.setattr(sync_recorder_clock.subprocess, "run", fake_run)
    sync_recorder_clock.decode_fill(
        tmp_path / "cam.mov", 5.0, 0.2, 48000, stream=2, audio_filter="pan=mono|c0=c1"
    )
    assert len(seen_cmds) == 1
    cmd = seen_cmds[0]
    assert cmd[cmd.index("-map") + 1] == "0:2"
    assert cmd[cmd.index("-af") + 1] == "pan=mono|c0=c1"
