from pathlib import Path
from unittest.mock import patch

import pytest

from studio.core.project import Asset, AssetKind, AssetRole, Project
from studio.core.transcript import Transcript
from studio.stages.sync_models import AlignmentMap
from studio.stages.sync_sessions import plan_sessions


def test_reference_camera_choice_reorders_only_camera_assets(tmp_path: Path) -> None:
    from studio.stages.sync import _ordered_cameras

    cameras = [Asset(f"cam{i}", Path(f"cam{i}.mov"), AssetKind.VIDEO, AssetRole.CAMERA,
                     group_id=f"group{i}") for i in range(2)]
    project = Project(tmp_path, tmp_path / "work", assets=cameras)
    assert _ordered_cameras(project, {"sync": {"reference_camera": "group1"}}) == cameras[::-1]
    with pytest.raises(ValueError, match="unknown sync.reference_camera"):
        _ordered_cameras(project, {"sync": {"reference_camera": "missing"}})


def test_disjoint_sessions_require_explicit_offset_and_keep_valid_pairs(tmp_path: Path) -> None:
    cameras = [Asset(f"cam{i}", Path(f"cam{i}.mov"), AssetKind.VIDEO, AssetRole.CAMERA)
               for i in range(2)]
    recorders = [Asset(f"rec{i}", Path(f"rec{i}.wav"), AssetKind.AUDIO, AssetRole.RECORDER)
                 for i in range(2)]
    project = Project(tmp_path, tmp_path / "work", assets=[*cameras, *recorders])
    transcripts = {a.id: Transcript(tmp_path / a.path, "en", 10, []) for a in project.assets}

    def align(target, source, *_args, **_kwargs):
        if target.source_audio.stem[-1] != source.source_audio.stem[-1]:
            raise ValueError("different recording")
        return AlignmentMap([], -2, 1, 0, "acoustic", 5, 8)

    with patch("studio.stages.sync_sessions.align_sources", side_effect=align):
        with pytest.raises(ValueError, match="disconnected recording sessions"):
            plan_sessions(project, cameras, recorders, transcripts, {}, acoustic_first=True)
        placements, fits, rejected = plan_sessions(
            project, cameras, recorders, transcripts,
            {"session_offsets": {"cam1": 100}}, acoustic_first=True,
        )
    positions = {p.asset_id: p.offset_s for p in placements}
    assert positions == {"rec0": 0, "cam0": 2, "rec1": 100, "cam1": 102}
    assert set(fits) == {("cam0", "rec0"), ("cam1", "rec1")}
    assert "cam0:rec1" in rejected


def test_shared_recorder_connects_camera_clocks(tmp_path: Path) -> None:
    cameras = [Asset(f"cam{i}", Path(f"cam{i}.mov"), AssetKind.VIDEO, AssetRole.CAMERA)
               for i in range(2)]
    recorder = Asset("rec", Path("rec.wav"), AssetKind.AUDIO, AssetRole.RECORDER)
    project = Project(tmp_path, tmp_path / "work", assets=[*cameras, recorder])
    transcripts = {a.id: Transcript(tmp_path / a.path, "en", 20, []) for a in project.assets}
    with patch("studio.stages.sync_sessions.align_sources", side_effect=[
        AlignmentMap([], 2, 1.001, 0, "text", 25, 18),
        AlignmentMap([], -3, 1.001, 0, "text", 25, 18),
    ]):
        placements, _, _ = plan_sessions(
            project, cameras, [recorder], transcripts, {}, acoustic_first=False,
        )
    positions = {p.asset_id: p for p in placements}
    assert positions["cam1"].offset_s == pytest.approx(5)
    assert positions["cam1"].k == pytest.approx(1)
    assert positions["rec"].k == pytest.approx(1.001)


def test_clip_locate_could_not_find_is_placed_by_text_without_a_new_scan(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch

    from studio.core.transcript import Segment, Transcript, Word
    from studio.stages import sync_alignment
    from studio.stages.sync_models import AlignmentMap

    words = (Word("слово", 1.0, 1.4),)
    camera = Transcript(Path("cam.mov"), "ru", 900.0, [Segment(1.0, 1.4, words)])
    recorder = Transcript(Path("rec.wav"), "ru", 13500.0, [Segment(1.0, 1.4, words)])
    text_map = AlignmentMap([], -4850.0, 1.0, 40.0, "text", 12, 800.0)
    with patch.object(sync_alignment, "acoustic_coarse_align",
                      side_effect=AssertionError("full recorder scan repeated")), \
            patch.object(sync_alignment, "align", return_value=text_map), \
            patch.object(sync_alignment, "evaluate_alignment",
                         return_value=SimpleNamespace(accepted=True, reason_text="")):
        result = sync_alignment.align_sources(
            camera, recorder, Path("cam.mov"), Path("rec.wav"), {}, acoustic_first=True,
            acoustic_search=False,
        )
    assert result is text_map


def test_fitting_reports_progress_per_pair(tmp_path: Path) -> None:
    cameras = [Asset(f"cam{i}", Path(f"DJI_09{i}.mov"), AssetKind.VIDEO, AssetRole.CAMERA)
               for i in range(3)]
    recorder = Asset("rec", Path("rec.wav"), AssetKind.AUDIO, AssetRole.RECORDER)
    project = Project(tmp_path, tmp_path / "work", assets=[*cameras, recorder])
    transcripts = {a.id: Transcript(tmp_path / a.path, "en", 10, []) for a in project.assets}
    calls = []
    with patch("studio.stages.sync_sessions.align_sources",
               return_value=AlignmentMap([], -2, 1, 0, "acoustic", 5, 8)):
        plan_sessions(project, cameras, [recorder], transcripts, {}, acoustic_first=True,
                      progress=lambda done, total, name: calls.append((done, total, name)))
    assert calls == [(0, 3, "DJI_090.mov"), (1, 3, "DJI_091.mov"), (2, 3, "DJI_092.mov")]


def _part(name: str, start: float, length: float) -> Asset:
    return Asset(name, Path(f"{name}.wav"), AssetKind.AUDIO, AssetRole.RECORDER, manual={
        "media_info": {"duration_s": length, "tags": {"encoded_by": "ZOOM H2essential"},
                       "recorded_at": {"epoch": start, "source": "bwf", "precision": 0.001}}})


def test_parts_of_one_take_follow_each_other_without_a_camera_across_the_join(
        tmp_path: Path) -> None:
    # furry: no camera covered the joins of 153740_000/_001; the parts were
    # joined by a false recorder-to-recorder text match instead.
    cameras = [Asset(f"cam{i}", Path(f"cam{i}.mov"), AssetKind.VIDEO, AssetRole.CAMERA)
               for i in range(2)]
    recorders = [_part("rec0", 1000.0, 50.0), _part("rec1", 1050.0, 40.0)]
    project = Project(tmp_path, tmp_path / "work", assets=[*cameras, *recorders])
    transcripts = {a.id: Transcript(tmp_path / a.path, "en", 10, []) for a in cameras}
    transcripts |= {"rec0": Transcript(tmp_path / "rec0.wav", "en", 50, []),
                    "rec1": Transcript(tmp_path / "rec1.wav", "en", 40, [])}

    def align(target, source, *_args, **_kwargs):
        pair = (target.source_audio.stem, source.source_audio.stem)
        if pair == ("cam0", "rec0"):
            return AlignmentMap([], -20, 1, 0, "acoustic", 5, 8)  # cam0 at rec0 20 s
        if pair == ("cam1", "rec1"):
            return AlignmentMap([], -5, 1, 0, "acoustic", 5, 8)  # cam1 at rec1 5 s
        if pair[0].startswith("rec"):
            return AlignmentMap([], 777, 1, 0, "text", 9, 20)  # a false match
        raise ValueError("no shared sound")

    with patch("studio.stages.sync_sessions.align_sources", side_effect=align):
        placements, fits, _ = plan_sessions(
            project, cameras, recorders, transcripts, {}, acoustic_first=True)
    positions = {p.asset_id: p.offset_s for p in placements}
    assert positions["rec1"] - positions["rec0"] == pytest.approx(50)
    assert positions["cam1"] - positions["cam0"] == pytest.approx(50 + 5 - 20)
    assert not any(target.startswith("rec") for target, _ in fits)


def test_recordings_apart_on_the_device_clock_are_never_matched_to_each_other(
        tmp_path: Path) -> None:
    cameras = [Asset(f"cam{i}", Path(f"cam{i}.mov"), AssetKind.VIDEO, AssetRole.CAMERA)
               for i in range(2)]
    recorders = [_part("rec0", 1000.0, 50.0), _part("rec1", 2000.0, 40.0)]
    project = Project(tmp_path, tmp_path / "work", assets=[*cameras, *recorders])
    transcripts = {a.id: Transcript(tmp_path / a.path, "en", 10, []) for a in project.assets}

    def align(target, source, *_args, **_kwargs):
        pair = (target.source_audio.stem, source.source_audio.stem)
        if pair in {("cam0", "rec0"), ("cam1", "rec1")}:
            return AlignmentMap([], -2, 1, 0, "acoustic", 5, 8)
        if pair[0].startswith("rec"):
            return AlignmentMap([], 777, 1, 0, "text", 9, 20)
        raise ValueError("no shared sound")

    with patch("studio.stages.sync_sessions.align_sources", side_effect=align):
        with pytest.raises(ValueError, match="disconnected recording sessions"):
            plan_sessions(project, cameras, recorders, transcripts, {}, acoustic_first=True)
