"""Real ffmpeg tests for HDR (HLG/PQ) detection and SDR Rec.709 tone-mapping."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from studio.core.media import (
    COLORSPACE_FALLBACK_FILTER,
    ZSCALE_TONEMAP_FILTER,
    MediaInfo,
    _ffmpeg_filters,
    hdr_to_sdr_filter,
    is_hdr,
    probe,
    should_tonemap,
)
from studio.core.project import Asset, AssetKind, AssetRole, Project
from studio.core.settings import LATER_DEFAULTS, Settings, SettingsError, load_settings
from studio.core.settings_schema import items as schema_items
from studio.core.timeline import EditMap, KeepRange, SourcePlacement
from studio.stages.program import render_project_program
from studio.stages.reel_render import render_edited_reel_single_pass


def _make_video(
    path: Path,
    *,
    pix_fmt: str = "yuv420p",
    transfer: str = "bt709",
    primaries: str = "bt709",
    colorspace: str = "bt709",
    duration: float = 1.5,
) -> None:
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=25:d={duration}",
        "-f", "lavfi", "-i", f"sine=f=440:r=48000:d={duration}",
        "-vf",
        f"setparams=color_primaries={primaries}:color_trc={transfer}:colorspace={colorspace}",
        "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", pix_fmt,
        "-color_primaries", primaries,
        "-color_trc", transfer,
        "-colorspace", colorspace,
        "-c:a", "aac", "-shortest",
        str(path),
    ]
    subprocess.run(cmd, check=True)


def test_hdr_settings_schema_and_later_defaults() -> None:
    assert "program.hdr_to_sdr" in schema_items()
    assert LATER_DEFAULTS["program.hdr_to_sdr"] == "auto"
    assert Settings().program.hdr_to_sdr == "auto"
    for mode in ("auto", "on", "off"):
        assert load_settings([], [f'program.hdr_to_sdr="{mode}"']).program.hdr_to_sdr == mode
    with pytest.raises(SettingsError):
        load_settings([], ["program.hdr_to_sdr=invalid"])


def test_hdr_filter_selection_zscale_vs_colorspace_fallback() -> None:
    hdr_info = MediaInfo(
        duration_s=1.0, container_duration_s=1.0, fps="25", width=320, height=180,
        video_codec="h264", audio_codec="aac", audio_channels=1, audio_sample_rate=48000,
        audio_stream_index=1, is_cfr=True, tags={},
        color_transfer="arib-std-b67", color_primaries="bt2020",
        color_space="bt2020nc", pix_fmt="yuv420p10le",
    )
    sdr_info = MediaInfo(
        duration_s=1.0, container_duration_s=1.0, fps="25", width=320, height=180,
        video_codec="h264", audio_codec="aac", audio_channels=1, audio_sample_rate=48000,
        audio_stream_index=1, is_cfr=True, tags={},
        color_transfer="bt709", color_primaries="bt709",
        color_space="bt709", pix_fmt="yuv420p",
    )
    assert is_hdr(hdr_info) is True
    assert is_hdr(sdr_info) is False
    assert hdr_to_sdr_filter(mode="auto", info=sdr_info) is None
    assert hdr_to_sdr_filter(mode="off", info=hdr_info) is None

    _ffmpeg_filters.cache_clear()
    with patch("studio.core.media._ffmpeg_filters", return_value=frozenset({"zscale", "tonemap"})):
        assert hdr_to_sdr_filter(mode="auto", info=hdr_info) == ZSCALE_TONEMAP_FILTER
    with patch("studio.core.media._ffmpeg_filters", return_value=frozenset({"colorspace"})):
        assert hdr_to_sdr_filter(mode="auto", info=hdr_info) == COLORSPACE_FALLBACK_FILTER
        assert hdr_to_sdr_filter(mode="on", info=sdr_info) == COLORSPACE_FALLBACK_FILTER


@pytest.mark.parametrize("transfer", ["arib-std-b67", "smpte2084"])
def test_real_hdr_to_sdr_program_and_reel_render(tmp_path: Path, transfer: str) -> None:
    hdr = tmp_path / f"hdr_{transfer}.mp4"
    _make_video(
        hdr,
        pix_fmt="yuv420p10le",
        transfer=transfer,
        primaries="bt2020",
        colorspace="bt2020nc",
    )
    info = probe(hdr)
    assert info.color_transfer == transfer
    assert is_hdr(info) is True
    assert should_tonemap(hdr, "auto") is not None

    work = tmp_path / "_studio"
    work.mkdir()
    project = Project(
        source_dir=tmp_path,
        work_dir=work,
        assets=[
            Asset(
                "cam1", hdr.name, AssetKind.VIDEO, AssetRole.CAMERA, info.duration_s,
                48000, 1, manual={"media_info": info.to_dict()},
            )
        ],
        placements=[SourcePlacement("cam1", 0.0, 0.0, info.duration_s, 1.0)],
    )
    prog_out = work / "program.mp4"
    render_project_program(
        project,
        EditMap("main", (KeepRange(0.0, 1.0),)),
        prog_out,
        encoder="cpu",
        fps="25",
        max_height=180,
        hdr_to_sdr="auto",
    )
    prog_info = probe(prog_out)
    assert prog_info.pix_fmt == "yuv420p"
    assert prog_info.color_space == "bt709"
    assert prog_info.color_transfer == "bt709"

    reel_out = work / "reel-001.mp4"
    render_edited_reel_single_pass(
        hdr,
        reel_out,
        0.0,
        1.0,
        "25",
        {"framing": "source", "encoder": "cpu", "width": 320, "height": 180},
        hdr_to_sdr="auto",
    )
    reel_info = probe(reel_out)
    assert reel_info.pix_fmt == "yuv420p"
    assert reel_info.color_space == "bt709"
    assert reel_info.color_transfer == "bt709"


def test_real_sdr_source_skips_tonemap(tmp_path: Path) -> None:
    sdr = tmp_path / "sdr.mp4"
    _make_video(sdr, pix_fmt="yuv420p", transfer="bt709", primaries="bt709", colorspace="bt709")
    info = probe(sdr)
    assert is_hdr(info) is False
    assert should_tonemap(sdr, "auto") is None
