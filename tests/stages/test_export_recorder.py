import subprocess
from pathlib import Path

import numpy as np
import pytest

from studio.core.project import Asset, AssetKind, AssetRole, Project
from studio.core.timeline import SourcePlacement
from studio.stages.export_recorder import recorder_pieces, track_key

SR = 48000


def _float_wav(path: Path, mono: np.ndarray) -> None:
    """A dual-mono 32-bit float WAV, like the Zoom H2essential's."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stereo = np.repeat(mono[:, None], 2, axis=1).astype("<f4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2",
                    "-i", "-", "-c:a", "pcm_f32le", str(path)], input=stereo.tobytes(),
                   check=True)


def _read(path: Path) -> tuple[np.ndarray, str]:
    codec = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                           check=True).stdout.strip()
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, "<f4").reshape(-1, 2), codec


def _recorder(source: Path, name: str, offset: float, length: float,
              ) -> tuple[Asset, SourcePlacement]:
    asset = Asset(name.replace("/", "-").lower(), Path(name), AssetKind.AUDIO,
                  AssetRole.RECORDER, manual={"media_info": {
                      "audio_codec": "pcm_f32le", "audio_channels": 2, "duration_s": length}})
    return asset, SourcePlacement(asset.id, offset, 0, length)


def test_track_kinds_drop_take_and_part_numbers() -> None:
    assert track_key(Path("030326_153740_001_FRONT.WAV")) == "FRONT"
    assert track_key(Path("030326_145845_FRONT_RAW.WAV")) == "FRONT"
    assert track_key(Path("030326_153740_000_REAR - ready.wav")) == "REAR - READY"


def test_parts_of_one_track_are_one_angle_in_integer_pcm(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    items = []
    for part, offset in (("030326_153740_FRONT", 0.0), ("030326_153740_001_FRONT", 2.0),
                         ("030326_153740_MIX", 0.0)):
        _float_wav(tmp_path / f"{part}.WAV", rng.standard_normal(2 * SR).astype("f4") * 0.1)
        items.append(_recorder(tmp_path, f"{part}.WAV", offset, 2.0))
    project = Project(tmp_path, tmp_path / "work", assets=[asset for asset, _ in items],
                      placements=[placement for _, placement in items])
    pieces = recorder_pieces(project, {}, tmp_path / "out")
    assert [(piece.angle, piece.label) for piece in pieces] == [
        ("Recorder FRONT", "Recorder FRONT 1"), ("Recorder FRONT", "Recorder FRONT 2"),
        ("Recorder MIX", "Recorder MIX")]
    # Final Cut rejected the 32-bit float originals.
    assert {_read(piece.path)[1] for piece in pieces} == {"pcm_s24le"}


def test_front_and_rear_become_one_stereo_angle(tmp_path: Path) -> None:
    rng = np.random.default_rng(2)
    front = rng.standard_normal(3 * SR).astype("f4") * 0.1
    rear = rng.standard_normal(3 * SR).astype("f4") * 0.1
    _float_wav(tmp_path / "Processed voice_front" / "a_FRONT - ready.wav", front)
    _float_wav(tmp_path / "Processed voice_rear" / "a_REAR - ready.wav", rear)
    left = _recorder(tmp_path, "Processed voice_front/a_FRONT - ready.wav", 10.0, 3.0)
    # The rear file was placed 10 ms earlier: its first 480 samples precede the front.
    right = _recorder(tmp_path, "Processed voice_rear/a_REAR - ready.wav", 9.99, 3.0)
    project = Project(tmp_path, tmp_path / "work", assets=[left[0], right[0]],
                      placements=[left[1], right[1]])
    settings = {"export": {"recorder_angles": [{
        "name": "Recorder", "left": "Processed voice_front/*",
        "right": "Processed voice_rear/*"}]}}
    pieces = recorder_pieces(project, settings, tmp_path / "out")
    assert [(piece.angle, piece.label, piece.placement) for piece in pieces] == [
        ("Recorder", "Recorder", left[1])]
    audio, codec = _read(pieces[0].path)
    assert codec == "pcm_s24le" and len(audio) == 3 * SR
    np.testing.assert_allclose(audio[:, 0], front, atol=1e-6)
    np.testing.assert_allclose(audio[:-480, 1], rear[480:], atol=1e-6)


def test_a_pattern_without_files_is_an_error(tmp_path: Path) -> None:
    _float_wav(tmp_path / "a.wav", np.zeros(SR, "f4"))
    asset, placement = _recorder(tmp_path, "a.wav", 0.0, 1.0)
    project = Project(tmp_path, tmp_path / "work", assets=[asset], placements=[placement])
    with pytest.raises(ValueError, match="no placed recorder file matches right"):
        recorder_pieces(project, {"export": {"recorder_angles": [
            {"left": "a.wav", "right": "missing/*"}]}}, tmp_path / "out")


def test_float32_above_zero_dbfs_is_preserved_in_sync_and_attenuated_in_export(
    tmp_path: Path,
) -> None:
    from studio.stages import sync_media

    t = np.arange(SR, dtype=np.float32) / SR
    # +6 dBFS sine wave (amplitude 2.0) — would hard-clip to 1.0 in integer PCM.
    hot = (2.0 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    src = tmp_path / "hot_recorder.wav"
    _float_wav(src, hot)

    info = sync_media.probe(src)
    assert info.audio_sample_fmt == "flt"
    assert sync_media.pcm_codec_for(info) == "pcm_f32le"

    asset, placement = _recorder(tmp_path, "hot_recorder.wav", 0.0, 1.0)
    project = Project(tmp_path, tmp_path / "work", assets=[asset], placements=[placement])
    pieces = recorder_pieces(project, {}, tmp_path / "out")
    audio, codec = _read(pieces[0].path)
    assert codec == "pcm_s24le"
    peak = float(np.max(np.abs(audio)))
    # Should land near -0.5 dBFS (~0.944), never clipped at 1.0.
    assert 0.90 < peak < 0.98


def test_stereo_pair_attenuates_hot_float_recorder(tmp_path: Path) -> None:
    from studio.stages.export_recorder import _stereo

    t = np.linspace(0, 1.0, 48000, endpoint=False)
    hot = (2.0 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    _float_wav(tmp_path / "left.wav", hot)
    _float_wav(tmp_path / "right.wav", hot)
    left, p_left = _recorder(tmp_path, "left.wav", 0.0, 1.0)
    right, p_right = _recorder(tmp_path, "right.wav", 0.0, 1.0)
    project = Project(
        tmp_path, tmp_path / "work", assets=[left, right], placements=[p_left, p_right]
    )
    out = tmp_path / "out" / "stereo.wav"
    _stereo(project, left, p_left, right, p_right, out)
    audio, codec = _read(out)
    assert codec == "pcm_s24le"
    peak = float(np.max(np.abs(audio)))
    assert 0.90 < peak < 0.98
