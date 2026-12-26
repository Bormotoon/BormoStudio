import json
import subprocess
from pathlib import Path

import pytest

from studio.core.project import Project
from studio.core.subtitles import Cue, SubtitleStyle, save_edits
from studio.core.timeline import TimeDomain
from studio.core.transcript import Segment, Transcript, Word
from studio.stages.base import StageContext
from studio.stages.reel_render import ReelRenderStage, clip_transcript


def test_clip_transcript_clips_and_rebases_words(tmp_path: Path) -> None:
    source = Transcript(
        tmp_path / "source.mp4",
        "en",
        10,
        [
            Segment(
                2,
                8,
                (Word("first", 2, 4), Word("last", 6, 8)),
            )
        ],
        time_domain=TimeDomain.EDITED,
    )
    result = clip_transcript(source, 3, 7, tmp_path / "reel.mp4")
    assert [(word.start, word.end) for word in result.words] == [(0, 1), (3, 4)]
    assert result.duration == 4
    assert result.time_domain is TimeDomain.FILE


def test_edited_reel_real_render_and_stable_fingerprint(tmp_path: Path) -> None:
    source = tmp_path / "program.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x90:r=25:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],
        check=True,
    )
    transcript_path = tmp_path / "edited.json"
    Transcript(
        source, "en", 3, [Segment(1, 2, (Word("hello", 1, 2),))], time_domain=TimeDomain.EDITED
    ).save(transcript_path)
    moments = tmp_path / "moments.json"
    moments.write_text('[{"start": 1, "end": 2, "candidate_id": "one"}]')
    project = Project(
        tmp_path,
        tmp_path / "work",
        transcripts={"edited": transcript_path},
        outputs={"program": [source], "reels": [moments]},
    )
    stage = ReelRenderStage()
    settings = {
        "reels": {
            "render": True,
            "burn_subtitles": True,
            "framing": "crop",
            "width": 90,
            "height": 160,
            "min_score": 0,
            "min_duration_s": 0,
        }
    }
    before = stage.fingerprint(project, settings)
    output = stage.run(StageContext(project, settings, project.work_dir))
    project.outputs = output.project_changes["outputs"]
    assert stage.fingerprint(project, settings) == before
    video = next(path for path in output.artifacts if path.suffix == ".mp4")
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-of",
            "json",
            str(video),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    # The edges follow the speech: 0.6 s before the word, 0.3 s after it.
    assert abs(float(json.loads(probe.stdout)["format"]["duration"]) - 1.9) < 0.1
    assert "00:00:00,600 --> 00:00:01,600" in video.with_suffix(".srt").read_text()
    assert video.with_suffix(".md").is_file() and video.with_suffix(".txt").is_file()
    assert any(path.name.endswith("-captioned.mp4") for path in output.artifacts)
    local = Transcript.load(video.with_suffix(".json"))
    save_edits(
        project.work_dir,
        "reel-001",
        local,
        [Cue(0.1, 0.9, "Manual correction")],
        SubtitleStyle(size=60),
    )
    assert stage.fingerprint(project, settings) != before
    stage.run(StageContext(project, settings, project.work_dir))
    assert "Manual correction" in video.with_suffix(".srt").read_text()
    assert "DejaVu Sans,60" in video.with_suffix(".ass").read_text()
    assert "PlayResX: 1080\nPlayResY: 1920" in video.with_suffix(".ass").read_text()


def test_tracking_batch_called_once_for_multiple_reels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import studio.stages.reel_render as rr

    worker_calls: list[dict[str, object]] = []

    def fake_worker(req: dict[str, object]) -> dict[str, object]:
        worker_calls.append(req)
        items = req.get("items") or []
        return {
            "items": {
                str(item["id"]): {"filter": "crop=100:100:0:0", "face_rate": 0.9, "plan": None}
                for item in items  # type: ignore[attr-defined]
            }
        }

    monkeypatch.setattr(rr, "run_vision_worker", fake_worker)
    program = tmp_path / "program.mp4"
    program.write_bytes(b"mp4")
    items = [
        (f"reel-{i:03d}", program, float(i * 10), 5.0, 1080, 1920)
        for i in range(1, 4)
    ]
    out = rr.tracking_filter_batch(items, {"tracking": True, "tracking_device": "auto"})
    assert len(worker_calls) == 1
    assert worker_calls[0]["mode"] == "track_batch"
    assert set(out.keys()) == {"reel-001", "reel-002", "reel-003"}


def _make_test_program(path: Path, duration_s: float = 4.0) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=s=320x180:r=25:d={duration_s}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_s}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )


def _is_video_encode(cmd: list[str]) -> bool:
    if not cmd or cmd[0] != "ffmpeg":
        return False
    # Exclude single-frame jpg extraction and -c:v copy / -f null passes.
    if "-frames:v" in cmd or "-f" in cmd and "null" in cmd:
        return False
    if "-c:v" in cmd:
        idx = cmd.index("-c:v")
        if idx + 1 < len(cmd) and cmd[idx + 1] == "copy":
            return False
    return True


def test_single_pass_reel_encode_avoids_chained_reencodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import studio.stages.reel_render as rr

    source = tmp_path / "program.mp4"
    _make_test_program(source, duration_s=3.0)
    transcript_path = tmp_path / "edited.json"
    Transcript(
        source, "en", 3.0, [Segment(0.5, 2.5, (Word("hello", 0.5, 2.5),))],
        time_domain=TimeDomain.EDITED,
    ).save(transcript_path)
    moments = tmp_path / "moments.json"
    moments.write_text(json.dumps([
        {"start": 0.5, "end": 2.0, "candidate_id": "m1", "hook": "Big Hook", "title": "T"},
    ]))
    project = Project(
        tmp_path, tmp_path / "work",
        transcripts={"edited": transcript_path},
        outputs={"program": [source], "reels": [moments]},
    )

    real_run_logged = rr.run_logged
    commands: list[list[str]] = []

    def spy_run_logged(cmd: list[str], **kwargs: object) -> object:
        commands.append(list(cmd))
        return real_run_logged(cmd, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(rr, "run_logged", spy_run_logged)
    settings = {
        "reels": {
            "render": True,
            "layout": "title",
            "framing": "crop",
            "width": 180,
            "height": 320,
            "burn_subtitles": True,
            "loudness_lufs": 0,
            "covers": False,
            "preview_reel": False,
            "min_score": 0,
            "min_duration_s": 0,
        }
    }
    output = ReelRenderStage().run(StageContext(project, settings, project.work_dir))
    assert output.artifacts
    video_encodes = [cmd for cmd in commands if _is_video_encode(cmd)]
    # Previously 4 chained H.264 encodes (source -> framed -> title -> captioned).
    # Now strictly 2: one for clean reel-001.mp4 (trim+crop+title) and one for captioned.
    assert len(video_encodes) == 2, f"unexpected encodes: {video_encodes}"
    assert not any("-framed.mp4" in arg for cmd in video_encodes for arg in cmd)

    # With burn_subtitles=False, strictly 1 encode total for trim+crop+title!
    commands.clear()
    settings_clean = {"reels": {**settings["reels"], "burn_subtitles": False}}
    ReelRenderStage().run(StageContext(project, settings_clean, project.work_dir))
    video_encodes_clean = [cmd for cmd in commands if _is_video_encode(cmd)]
    assert len(video_encodes_clean) == 1, f"unexpected encodes: {video_encodes_clean}"


def test_reel_render_parallel_preserves_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import studio.stages.reel_render as rr

    source = tmp_path / "program.mp4"
    _make_test_program(source, duration_s=5.0)
    transcript_path = tmp_path / "edited.json"
    Transcript(
        source, "en", 5.0,
        [
            Segment(0.2, 1.2, (Word("one", 0.2, 1.2),)),
            Segment(1.6, 2.6, (Word("two", 1.6, 2.6),)),
            Segment(3.0, 4.0, (Word("three", 3.0, 4.0),)),
        ],
        time_domain=TimeDomain.EDITED,
    ).save(transcript_path)
    moments = tmp_path / "moments.json"
    moments.write_text(json.dumps([
        {"start": 0.2, "end": 1.2, "candidate_id": "first", "title": "First"},
        {"start": 1.6, "end": 2.6, "candidate_id": "second", "title": "Second"},
        {"start": 3.0, "end": 4.0, "candidate_id": "third", "title": "Third"},
    ]))
    project = Project(
        tmp_path, tmp_path / "work",
        transcripts={"edited": transcript_path},
        outputs={"program": [source], "reels": [moments]},
    )
    monkeypatch.setattr(rr, "_render_worker_count", lambda _s, _d: 3)
    settings = {
        "reels": {
            "render": True,
            "framing": "crop",
            "width": 180,
            "height": 320,
            "loudness_lufs": 0,
            "covers": False,
            "preview_reel": False,
            "min_score": 0,
            "min_duration_s": 0,
        }
    }
    output = ReelRenderStage().run(StageContext(project, settings, project.work_dir))
    report = json.loads(next(p for p in output.artifacts if p.name == "render.json").read_text())
    assert [row["candidate_id"] for row in report["reels"]] == ["first", "second", "third"]
    assert [row["video"] for row in report["reels"]] == [
        "reel-001.mp4", "reel-002.mp4", "reel-003.mp4"
    ]


def test_title_layout_batch_tracking_subtracts_title_band(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from studio.stages.reel_layout import title_band_height

    source = tmp_path / "program.mp4"
    _make_test_program(source, duration_s=4.0)
    transcript_path = tmp_path / "edited.json"
    Transcript(
        source, "en", 4.0,
        [
            Segment(0.2, 1.2, (Word("one", 0.2, 1.2),)),
            Segment(1.6, 2.6, (Word("two", 1.6, 2.6),)),
        ],
        time_domain=TimeDomain.EDITED,
    ).save(transcript_path)
    moments = tmp_path / "moments.json"
    moments.write_text(json.dumps([
        {"start": 0.2, "end": 1.2, "candidate_id": "first", "title": "First"},
        {"start": 1.6, "end": 2.6, "candidate_id": "second", "title": "Second"},
    ]))
    project = Project(
        tmp_path, tmp_path / "work",
        transcripts={"edited": transcript_path},
        outputs={"program": [source], "reels": [moments]},
    )
    seen_heights: list[int] = []

    def _fake_worker(request: dict[str, object], timeout: float = 3600) -> dict[str, object]:
        assert request["mode"] == "track_batch"
        items = request["items"]
        assert isinstance(items, list)
        seen_heights.extend(item["height"] for item in items)
        return {
            "items": {
                item["id"]: {"filter": None, "face_rate": 0.9, "plan": "crop"}
                for item in items
            }
        }

    monkeypatch.setattr("studio.stages.reel_render.run_vision_worker", _fake_worker)
    settings: dict[str, dict[str, object]] = {
        "reels": {
            "render": True,
            "tracking": True,
            "framing": "crop",
            "layout": "title",
            "width": 180,
            "height": 320,
            "loudness_lufs": 0,
            "covers": False,
            "preview_reel": False,
            "min_score": 0,
            "min_duration_s": 0,
        }
    }
    ReelRenderStage().run(StageContext(project, settings, project.work_dir))
    expected_h = 320 - title_band_height(settings["reels"])
    assert seen_heights == [expected_h, expected_h]


def test_timeline_single_camera_reels_use_batch_tracking_and_single_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from studio.core.project import Asset, AssetKind, AssetRole
    from studio.core.timeline import SourcePlacement
    from studio.stages import reel_render as rr

    camera = tmp_path / "cam_a.mp4"
    _make_test_program(camera, duration_s=5.0)
    transcript_path = tmp_path / "timeline.json"
    Transcript(
        camera, "en", 5.0,
        [
            Segment(0.2, 1.2, (Word("one", 0.2, 1.2),)),
            Segment(1.6, 2.6, (Word("two", 1.6, 2.6),)),
            Segment(3.0, 4.0, (Word("three", 3.0, 4.0),)),
        ],
        time_domain=TimeDomain.TIMELINE,
    ).save(transcript_path)
    moments = tmp_path / "moments.json"
    moments.write_text(json.dumps([
        {"start": 0.2, "end": 1.2, "candidate_id": "keep1", "title": "Keep 1"},
        {"start": 1.6, "end": 2.6, "candidate_id": "drop_face", "title": "Drop Face"},
        {"start": 3.0, "end": 4.0, "candidate_id": "keep2", "title": "Keep 2"},
    ]))
    project = Project(
        tmp_path,
        tmp_path / "work",
        assets=[
            Asset(
                "cam_a",
                Path("cam_a.mp4"),
                AssetKind.VIDEO,
                AssetRole.CAMERA,
                manual={"media_info": {"audio_codec": "aac"}},
            )
        ],
        placements=[SourcePlacement("cam_a", offset_s=0.0, in_s=0.5, duration_s=4.5, k=1.0)],
        transcripts={"timeline": transcript_path},
        outputs={"reels": [moments]},
    )

    batch_calls: list[list[dict[str, object]]] = []
    single_pass_calls: list[tuple[Path, float, float]] = []
    fallback_calls: list[str] = []

    def _fake_worker(request: dict[str, object], timeout: float = 3600) -> dict[str, object]:
        assert request["mode"] == "track_batch"
        items = request["items"]
        assert isinstance(items, list)
        batch_calls.append(items)
        return {
            "items": {
                item["id"]: {
                    "filter": None,
                    "face_rate": 0.05 if item["id"] == "reel-002" else 0.9,
                    "plan": "crop",
                }
                for item in items
            }
        }

    orig_single_pass = rr.render_edited_reel_single_pass

    def _spy_single_pass(
        source: Path,
        output: Path,
        start: float,
        duration: float,
        fps: str,
        area_settings: dict[str, object],
        **kwargs: object,
    ) -> dict[str, object]:
        single_pass_calls.append((source, start, duration))
        return orig_single_pass(
            source, output, start, duration, fps, area_settings, **kwargs  # type: ignore[arg-type]
        )

    def _spy_fallback(*args: object, **kwargs: object) -> None:
        fallback_calls.append("render_reel_source")
        raise AssertionError("render_reel_source should not run for single-camera TIMELINE reels")

    monkeypatch.setattr(rr, "run_vision_worker", _fake_worker)
    monkeypatch.setattr(rr, "render_edited_reel_single_pass", _spy_single_pass)
    monkeypatch.setattr(rr, "render_reel_source", _spy_fallback)

    settings: dict[str, dict[str, object]] = {
        "reels": {
            "render": True,
            "tracking": True,
            "framing": "crop",
            "face_min_ratio": 0.3,
            "render_rejected": False,
            "width": 180,
            "height": 320,
            "loudness_lufs": 0,
            "covers": False,
            "preview_reel": False,
            "min_score": 0,
            "min_duration_s": 0,
        }
    }
    output = ReelRenderStage().run(StageContext(project, settings, project.work_dir))

    # Batch tracking ran once across all 3 reels using the camera source with in_s=0.5 offset.
    assert len(batch_calls) == 1
    assert [item["id"] for item in batch_calls[0]] == ["reel-001", "reel-002", "reel-003"]
    assert all(Path(str(item["video"])) == camera.resolve() for item in batch_calls[0])
    assert batch_calls[0][0]["start"] == pytest.approx(0.7, abs=0.25)

    # Single-pass ran only for the 2 accepted reels; reel-002 was rejected before ffmpeg.
    assert len(single_pass_calls) == 2
    assert fallback_calls == []

    report = json.loads(next(p for p in output.artifacts if p.name == "render.json").read_text())
    assert [row["candidate_id"] for row in report["reels"]] == ["keep1", "keep2"]
    rejected_path = next(p for p in output.artifacts if p.name == "rejected.json")
    rejected = json.loads(rejected_path.read_text())
    assert [row["candidate_id"] for row in rejected] == ["drop_face"]
    assert rejected[0]["encoded"] is False
