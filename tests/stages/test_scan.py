from pathlib import Path

import pytest

from studio.core.project import Asset, AssetKind, AssetRole
from studio.stages.scan import apply_manual_overrides, ignore_short, scan
from tools.make_fixtures import generate


def test_scan_classifies_fixture_and_links_gopro_chapters(tmp_path: Path) -> None:
    source = generate(tmp_path / "fixture")
    assets, warnings = scan(source)
    assert warnings == []
    assert [asset.role for asset in assets].count(AssetRole.CAMERA) == 3
    assert [asset.role for asset in assets].count(AssetRole.RECORDER) == 1
    chapters = [asset for asset in assets if asset.path.parent.name == "camera-b"]
    assert chapters[0].chapter_of is None
    assert chapters[1].chapter_of == chapters[0].id
    assert all(asset.manual["media_info"]["duration_s"] > 0 for asset in assets)


def test_scan_keeps_explicit_manual_overrides() -> None:
    previous = [
        Asset(
            "camera-a",
            Path("camera-a.mp4"),
            AssetKind.VIDEO,
            AssetRole.CAMERA,
            manual={
                "media_info": {"duration_s": 1},
                "overrides": {"role": "ignore", "group_id": "wide", "device": "Manual"},
            },
        )
    ]
    scanned = [
        Asset(
            "camera-a",
            Path("camera-a.mp4"),
            AssetKind.VIDEO,
            AssetRole.CAMERA,
            device="Detected",
            group_id="detected",
            manual={"media_info": {"duration_s": 2}},
        )
    ]

    result = apply_manual_overrides(previous, scanned)

    assert result[0].role is AssetRole.IGNORE
    assert result[0].group_id == "wide"
    assert result[0].device == "Manual"
    assert result[0].manual == {
        "media_info": {"duration_s": 2},
        "overrides": {"role": "ignore", "group_id": "wide", "device": "Manual"},
    }


def _clip(name: str, duration: float, role: AssetRole = AssetRole.CAMERA) -> Asset:
    return Asset(name, Path(f"{name}.mov"), AssetKind.VIDEO, role,
                 manual={"media_info": {"duration_s": duration}})


def test_false_starts_shorter_than_the_threshold_are_ignored() -> None:
    # sony_run MVI_0851: a camera switched on and off by mistake (1.08 s).
    assets = [_clip("mvi-0851", 1.08), _clip("mvi-0849", 5.52), _clip("broken", 0.0)]
    warnings = ignore_short(assets, 3.0)
    assert [asset.role for asset in assets] == [AssetRole.IGNORE, AssetRole.CAMERA,
                                                AssetRole.CAMERA]
    assert len(warnings) == 1 and "mvi-0851.mov: 1.1 s" in warnings[0]
    assert ignore_short([_clip("mvi-0851", 1.08)], 0.0) == []


def test_a_manual_role_brings_a_short_clip_back() -> None:
    previous = [_clip("mvi-0851", 1.08)]
    previous[0].manual["overrides"] = {"role": "camera"}
    scanned = [_clip("mvi-0851", 1.08)]
    ignore_short(scanned, 3.0)
    assert apply_manual_overrides(previous, scanned)[0].role is AssetRole.CAMERA


def _shot(name: str, folder: str, device: str | None, start: float, length: float) -> Asset:
    return Asset(name, Path(folder) / f"{name}.MP4", AssetKind.VIDEO, AssetRole.CAMERA,
                 device=device, group_id=folder, manual={"media_info": {
                     "duration_s": length, "recorded_at": {"epoch": start, "source": "x"}}})


def test_one_camera_body_is_one_group_whatever_folders_its_cards_went_to() -> None:
    from studio.stages.scan import group_by_camera

    # furry: the ZV-E10 in «гость» and «Canon EOS/Card CLIP», the ILCE-6300
    # in «ведущий», «ведущий 2» and «NSFW»; DJI files name no device.
    assets = [
        _shot("c0029", "гость", "Sony ZV-E10", 1000.0, 570.0),
        _shot("c0030", "Card CLIP", "Sony ZV-E10", 1596.0, 890.0),
        _shot("c0003", "ведущий", "Sony ILCE-6300", 900.0, 1790.0),
        _shot("v2-c0001", "ведущий 2", "Sony ILCE-6300", 3000.0, 1790.0),
        _shot("nsfw-c0001", "NSFW", "Sony ILCE-6300", 5000.0, 700.0),
        _shot("dji-0659", "DCIM", None, 800.0, 550.0),
    ]
    group_by_camera(assets)
    assert {asset.id: asset.group_id for asset in assets} == {
        "c0029": "гость", "c0030": "гость", "c0003": "ведущий", "v2-c0001": "ведущий",
        "nsfw-c0001": "ведущий", "dji-0659": "DCIM"}


def test_two_bodies_of_one_model_overlap_in_time_and_stay_apart() -> None:
    from studio.stages.scan import group_by_camera

    assets = [_shot("a1", "left", "Sony ZV-E10", 0.0, 600.0),
              _shot("b1", "right", "Sony ZV-E10", 10.0, 600.0),
              _shot("a2", "left", "Sony ZV-E10", 700.0, 600.0)]
    group_by_camera(assets)
    assert [asset.group_id for asset in assets] == ["left", "right", "left"]


def test_a_sony_sidecar_names_the_camera(tmp_path: Path) -> None:
    from studio.stages.scan import _sidecar_device

    (tmp_path / "C0001.MP4").write_bytes(b"")
    (tmp_path / "C0001M01.XML").write_text(
        '<NonRealTimeMeta><Device manufacturer="Sony" modelName="ILCE-6300" '
        'serialNo="4294967295"/></NonRealTimeMeta>', encoding="utf-8")
    (tmp_path / "C0002.MP4").write_bytes(b"")
    (tmp_path / "C0002M01.XML").write_text(
        '<Device manufacturer="Sony" modelName="ZV-E10" serialNo="5012345"/>', encoding="utf-8")
    assert _sidecar_device(tmp_path / "C0001.MP4") == "Sony ILCE-6300"
    assert _sidecar_device(tmp_path / "C0002.MP4") == "Sony ZV-E10 #5012345"
    assert _sidecar_device(tmp_path / "C0003.MP4") is None


def test_preliminary_order_applies_roles_tracks_and_changes_fingerprint(tmp_path: Path) -> None:
    import json

    from studio.core.project import Project
    from studio.stages.scan import ScanStage, apply_preliminary_order

    source = tmp_path / "src"
    work = tmp_path / "work"
    source.mkdir()
    work.mkdir()
    (source / "clip1.mp4").write_bytes(b"data")
    project = Project(source, work)
    fp_before = ScanStage().fingerprint(project, {})

    (work / "preliminary_order.json").write_text(
        json.dumps({
            "roles": {"clip1.mp4": "recorder"},
            "clip_tracks": {"clip1.mp4": "Host Mic"},
        }),
        encoding="utf-8",
    )
    fp_after = ScanStage().fingerprint(project, {})
    assert fp_after != fp_before

    assets = [Asset("c1", Path("clip1.mp4"), AssetKind.VIDEO, AssetRole.CAMERA, group_id="auto")]
    apply_preliminary_order(work, assets)
    assert assets[0].role is AssetRole.RECORDER
    assert assets[0].group_id == "Host Mic"


def test_scan_stage_applies_saved_preliminary_order_with_separate_staging_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from studio.core.media import MediaInfo
    from studio.slint_gui.preview_timeline import PreviewClip, save_preliminary_order

    source = tmp_path / "source"
    source.mkdir()
    (source / "clip1.mp4").write_bytes(b"video")
    work = tmp_path / "work"
    staging = tmp_path / ".staging" / "worker-1"
    work.mkdir()
    staging.mkdir(parents=True)

    # Producer: save_preliminary_order writes to project.work_dir with "tracks" mapping.
    clip = PreviewClip(
        rel_path="clip1.mp4",
        name="clip1.mp4",
        role="recorder",
        track="Host Mic",
        sort_basis="manual",
        order_index=0,
        mtime_epoch=0.0,
        duration_s=10.0,
    )
    save_preliminary_order(work, [clip])

    fake_info = MediaInfo(
        duration_s=10.0,
        container_duration_s=10.0,
        video_codec="h264",
        audio_codec="aac",
        audio_sample_rate=48000,
        audio_channels=1,
        audio_stream_index=1,
        width=1920,
        height=1080,
        fps=25.0,
        is_cfr=True,
        tags={},
    )
    monkeypatch.setattr("studio.stages.scan.probe", lambda _path: fake_info)

    from studio.core.project import AssetRole, Project
    from studio.stages.base import StageContext
    from studio.stages.scan import ScanStage

    project = Project(source, work)
    # Consumer: ScanStage runs with staging_dir != project.work_dir.
    output = ScanStage().run(StageContext(project, {"scan": {"channel_analysis": "off"}}, staging))
    assets = output.project_changes["assets"]
    assert len(assets) == 1
    assert assets[0].role is AssetRole.RECORDER
    assert assets[0].group_id == "Host Mic"
