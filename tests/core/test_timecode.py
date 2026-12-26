"""Tests for T14: SMPTE/LTC timecode and enriched NLE exports (chapters + reel ranges)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from studio.core.timecode import (
    decode_ltc_timecode,
    encode_ltc_stream,
    extract_media_timecode,
    format_smpte_timecode,
    parse_smpte_timecode,
)
from studio.stages.export import (
    Sequence,
    SequenceClip,
    SequenceMarker,
    write_fcpxml,
    write_xmeml,
)
from studio.stages.export_otio import write_otio


def test_smpte_parse_and_format_ndf_and_df() -> None:
    assert abs(parse_smpte_timecode("01:02:03:10", 25) - (3723.4)) < 1e-6
    assert format_smpte_timecode(3723.4, 25) == "01:02:03:10"
    # Drop-frame 29.97 roundtrip
    sec = parse_smpte_timecode("00:10:00;00", "30000/1001")
    assert format_smpte_timecode(sec, "30000/1001", drop_frame=True) == "00:10:00;00"
    assert extract_media_timecode({"TIMECODE": "02:15:30:12"}) == "02:15:30:12"
    assert extract_media_timecode({"comment": "hello"}) is None
    with pytest.raises(ValueError):
        parse_smpte_timecode("bad", 25)
    with pytest.raises(ValueError):
        parse_smpte_timecode("00:00:00:30", 25)


def test_ltc_encode_decode_roundtrip() -> None:
    signal = encode_ltc_stream(14, 23, 59, 0, frame_count=3, fps=25, sample_rate=48000)
    decoded = decode_ltc_timecode(signal, sample_rate=48000)
    assert decoded == "14:23:59:01"

    # Silence returns None.
    assert decode_ltc_timecode(np.zeros(48000, dtype=np.float32), sample_rate=48000) is None
    # Pure sine returns None.
    t = np.arange(48000) / 48000
    assert decode_ltc_timecode(np.sin(2 * np.pi * 440 * t).astype(np.float32), 48000) is None


def test_nle_exports_chapter_and_reel_range_markers(tmp_path: Path) -> None:
    media = tmp_path / "cam1.mp4"
    media.write_bytes(b"")
    seq = Sequence(
        name="Episode",
        fps=Fraction(25),
        width=1920,
        height=1080,
        clips=(
            SequenceClip(
                asset_id="cam1",
                path=media,
                source_in_s=0.0,
                duration_s=60.0,
                timeline_start_s=0.0,
                lane=0,
                has_audio=True,
                has_video=True,
            ),
        ),
        markers=(
            SequenceMarker(0.0, "Вступление", "chapter"),
            SequenceMarker(15.0, "Reel 01: Хук", "reel", duration_s=20.0),
            SequenceMarker(40.0, "Pause", "pause"),
        ),
    )

    fcp = write_fcpxml(seq, tmp_path / "out.fcpxml", media_base=tmp_path)
    fcp_root = ET.parse(fcp).getroot()
    assert len(fcp_root.findall(".//chapter-marker")) == 1
    assert fcp_root.find(".//chapter-marker").attrib["value"] == "Вступление"  # type: ignore[union-attr]
    markers = fcp_root.findall(".//marker")
    assert any(m.attrib.get("note") == "reel" for m in markers)

    xml = write_xmeml(seq, tmp_path / "out.xml")
    xml_root = ET.parse(xml).getroot()
    x_markers = xml_root.findall(".//sequence/marker")
    reel_m = [m for m in x_markers if (m.findtext("comment") or "") == "reel"]
    assert len(reel_m) == 1
    assert int(reel_m[0].findtext("out") or "-1") > int(reel_m[0].findtext("in") or "0")

    otio = write_otio(seq, tmp_path / "out.otio")
    otio_data = json.loads(otio.read_text(encoding="utf-8"))
    o_markers = otio_data["tracks"]["markers"]
    colors = {m["metadata"]["kind"]: m["color"] for m in o_markers}
    assert colors == {"chapter": "GREEN", "reel": "BLUE", "pause": "RED"}
    reel_o = next(m for m in o_markers if m["metadata"]["kind"] == "reel")
    assert reel_o["marked_range"]["duration"]["value"] == 500.0
