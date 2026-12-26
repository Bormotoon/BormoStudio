import subprocess
from unittest.mock import patch

import pytest

from studio.stages.program_encoder import select_encoder


def test_cpu_does_not_probe_hardware() -> None:
    with patch("studio.stages.program_encoder.subprocess.run") as run:
        assert select_encoder("cpu").codec == "libx264"
        run.assert_not_called()


@pytest.mark.parametrize("requested", ["auto", "nvenc"])
def test_usable_nvenc_is_selected(requested: str) -> None:
    with patch("studio.stages.program_encoder.subprocess.run") as run:
        run.return_value.returncode = 0
        assert select_encoder(requested).codec == "h264_nvenc"
        assert "h264_nvenc" in run.call_args.args[0]


def test_auto_falls_back_but_explicit_nvenc_fails() -> None:
    with patch("studio.stages.program_encoder.subprocess.run") as run:
        run.return_value.returncode = 1
        run.return_value.stderr = "driver unavailable"
        choice = select_encoder("auto")
        assert choice.codec == "libx264"
        assert "driver unavailable" in choice.reason
        with pytest.raises(RuntimeError, match="driver unavailable"):
            select_encoder("nvenc")


def test_probe_timeout_falls_back() -> None:
    with patch("studio.stages.program_encoder.subprocess.run",
               side_effect=subprocess.TimeoutExpired("ffmpeg", 20)):
        assert select_encoder("auto").codec == "libx264"


def test_unknown_encoder_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown"):
        select_encoder("typo")


def test_auto_prefers_videotoolbox_on_macos_with_a_bitrate() -> None:
    with patch("studio.stages.program_encoder.sys.platform", "darwin"), patch(
        "studio.stages.program_encoder.subprocess.run"
    ) as run:
        run.return_value.returncode = 0
        choice = select_encoder("auto")
        assert choice.codec == "h264_videotoolbox" and choice.options == ("-b:v", "12M")
        assert "h264_videotoolbox" in run.call_args.args[0]
        assert "-b:v" in run.call_args.args[0]


def test_explicit_videotoolbox_fails_loudly_and_auto_falls_back() -> None:
    with patch("studio.stages.program_encoder.sys.platform", "darwin"), patch(
        "studio.stages.program_encoder.subprocess.run"
    ) as run:
        run.return_value.returncode = 1
        run.return_value.stderr = "Error: cannot create compression session"
        assert select_encoder("auto").codec == "libx264"
        with pytest.raises(RuntimeError, match="VideoToolbox"):
            select_encoder("videotoolbox")


@pytest.mark.parametrize(
    ("platform", "expected_order"),
    [
        ("darwin", ("videotoolbox",)),
        ("win32", ("nvenc", "amf", "qsv")),
        ("linux", ("nvenc", "vaapi", "qsv")),
    ],
)
def test_auto_hardware_platform_order(platform: str, expected_order: tuple[str, ...]) -> None:
    from studio.stages.program_encoder import _auto_hardware_candidates

    with patch("studio.stages.program_encoder.sys.platform", platform):
        assert _auto_hardware_candidates() == expected_order


@pytest.mark.parametrize(
    ("requested", "codec", "label"),
    [
        ("nvenc", "h264_nvenc", "NVENC"),
        ("videotoolbox", "h264_videotoolbox", "VideoToolbox"),
        ("qsv", "h264_qsv", "Intel QSV"),
        ("amf", "h264_amf", "AMD AMF"),
        ("vaapi", "h264_vaapi", "VAAPI"),
    ],
)
def test_all_five_hardware_encoders(requested: str, codec: str, label: str) -> None:
    from studio.stages.program_encoder import clear_encoder_cache

    clear_encoder_cache()
    with (
        patch("studio.stages.program_encoder._vaapi_device_exists", return_value=True),
        patch("studio.stages.program_encoder.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        choice = select_encoder(requested)
        assert choice.codec == codec
        assert label in choice.reason
        if requested == "vaapi":
            assert "-vaapi_device" in choice.input_options
            assert choice.vf_suffix == "format=nv12,hwupload"


def test_vaapi_missing_device_fails_fast_and_auto_falls_through() -> None:
    from studio.stages.program_encoder import clear_encoder_cache

    clear_encoder_cache()
    with (
        patch("studio.stages.program_encoder.sys.platform", "linux"),
        patch("studio.stages.program_encoder._vaapi_device_exists", return_value=False),
        patch("studio.stages.program_encoder.subprocess.run") as run,
    ):
        run.return_value.returncode = 1
        run.return_value.stderr = "no encoder"
        with pytest.raises(RuntimeError, match="not found"):
            select_encoder("vaapi")
        choice = select_encoder("auto")
        assert choice.codec == "libx264"
        assert "VAAPI unavailable" in choice.reason


def test_linux_auto_falls_back_from_nvenc_to_vaapi_to_qsv() -> None:
    from studio.stages.program_encoder import clear_encoder_cache

    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "h264_qsv" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 1, "", "unsupported")

    clear_encoder_cache()
    with (
        patch("studio.stages.program_encoder.sys.platform", "linux"),
        patch("studio.stages.program_encoder._vaapi_device_exists", return_value=True),
        patch("studio.stages.program_encoder.subprocess.run", side_effect=_fake_run),
    ):
        choice = select_encoder("auto")
        assert choice.codec == "h264_qsv"


def test_encoder_probe_cache_avoids_reprobing() -> None:
    from studio.stages.program_encoder import clear_encoder_cache

    clear_encoder_cache()
    with patch("studio.stages.program_encoder.subprocess.run") as run:
        run.return_value.returncode = 0
        select_encoder("nvenc", use_cache=True)
        select_encoder("nvenc", use_cache=True)
        assert run.call_count == 1
        clear_encoder_cache()
        select_encoder("nvenc", use_cache=True)
        assert run.call_count == 2


def test_reel_codec_vaapi_and_qsv_args() -> None:
    from studio.stages import reel_codec
    from studio.stages.program_encoder import EncoderChoice

    reel_codec._choice.cache_clear()
    with patch(
        "studio.stages.reel_codec.select_encoder",
        return_value=EncoderChoice(
            "vaapi", "h264_vaapi", "ok", ("-b:v", "12M"),
            input_options=("-vaapi_device", "/dev/dri/renderD128"),
            vf_suffix="format=nv12,hwupload",
        ),
    ):
        args = reel_codec.video_codec_args({"encoder": "vaapi", "video_bitrate": "6M"})
        assert args == ["-c:v", "h264_vaapi", "-b:v", "6M"]
        assert reel_codec.codec_input_args({"encoder": "vaapi"}) == [
            "-vaapi_device", "/dev/dri/renderD128"
        ]
        assert reel_codec.codec_vf_suffix({"encoder": "vaapi"}) == "format=nv12,hwupload"
    reel_codec._choice.cache_clear()
    with patch(
        "studio.stages.reel_codec.select_encoder",
        return_value=EncoderChoice("qsv", "h264_qsv", "ok", ("-b:v", "12M")),
    ):
        assert reel_codec.video_codec_args({"encoder": "qsv", "video_bitrate": "5M"}) == [
            "-c:v", "h264_qsv", "-b:v", "5M", "-pix_fmt", "yuv420p"
        ]
    reel_codec._choice.cache_clear()


def test_settings_accept_all_hardware_encoders() -> None:
    from studio.core.settings import load_settings

    for enc in ("auto", "nvenc", "videotoolbox", "qsv", "amf", "vaapi", "libx264", "cpu"):
        s = load_settings([], [f"program.encoder={enc}", f"reels.encoder={enc}"])
        assert s.program.encoder == enc
        assert s.reels.encoder == enc
