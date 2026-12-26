"""Tests for the voice-enhancement dispatch (engine/enhance.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from studio.stages import sync_enhance as enhance
from studio.stages.sync_media import AudioInfo as MediaInfo


def _info(
    path: Path, duration: float = 2.0, sr: int = 48000, ch: int = 2, bits: int = 24
) -> MediaInfo:
    return MediaInfo(
        duration=duration,
        audio_codec="pcm_s24le",
        audio_channels=ch,
        audio_sample_rate=sr,
        audio_bits_per_sample=bits,
    )


def test_is_available_off_always_true(tmp_path: Path) -> None:
    assert enhance.is_available("off", tmp_path) is True


def test_is_available_denoise_needs_sep_venv(tmp_path: Path) -> None:
    assert enhance.is_available("denoise", tmp_path) is False
    cli = tmp_path / ".sep-venv" / "bin" / "audio-separator"
    cli.parent.mkdir(parents=True)
    cli.write_text("#!/bin/sh\n")
    cli.chmod(0o755)
    assert enhance.is_available("denoise", tmp_path) is True
    assert enhance.is_available("denoise_dereverb", tmp_path) is True


def test_is_available_unwired_modes_are_false(tmp_path: Path) -> None:
    for mode in ("sgmse_denoise", "sgmse_dereverb", "reuse"):
        assert enhance.is_available(mode, tmp_path) is False
        assert mode not in enhance.IMPLEMENTED_MODES


def _install_fake_sep_venv(tmp_path: Path, resemble: bool = False) -> None:
    bin_dir = tmp_path / ".sep-venv" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("audio-separator", "python"):
        entry = bin_dir / name
        # Executable, because availability now requires it: a non-executable
        # placeholder used to count as a working backend.
        entry.write_text("#!/bin/sh\n")
        entry.chmod(0o755)
    if resemble:
        pkg = tmp_path / ".sep-venv" / "lib" / "python3.12" / "site-packages" / "resemble_enhance"
        pkg.mkdir(parents=True)


def test_is_available_resemble_needs_its_package(tmp_path: Path) -> None:
    # Installed into .sep-venv, but it's a different tool from audio-separator:
    # having the separator alone must NOT report resemble as available.
    _install_fake_sep_venv(tmp_path)
    assert enhance.is_available("resemble", tmp_path) is False
    _install_fake_sep_venv(tmp_path, resemble=True)
    assert enhance.is_available("resemble", tmp_path) is True


def test_unavailable_reason_names_the_fix(tmp_path: Path) -> None:
    assert enhance.unavailable_reason("off", tmp_path) is None
    assert "setup_sep_venv.sh" in (enhance.unavailable_reason("denoise", tmp_path) or "")
    assert "resemble-enhance" in (enhance.unavailable_reason("resemble", tmp_path) or "")
    assert "denoise_fast" in (enhance.unavailable_reason("deepfilter", tmp_path) or "")
    assert "mossformer" in (enhance.unavailable_reason("mossformer", tmp_path) or "")
    assert "not available yet" in (enhance.unavailable_reason("reuse", tmp_path) or "")
    assert "Unknown" in (enhance.unavailable_reason("bogus", tmp_path) or "")


def test_deepfilter_and_mossformer_module_recipes_and_settings() -> None:
    from studio.core.settings import load_settings
    from studio.modules.manager import RECIPES

    assert "denoise_fast" in RECIPES
    assert "mossformer" in RECIPES
    for mode in ("deepfilter", "mossformer"):
        assert mode in enhance.MODES
        assert mode in enhance.IMPLEMENTED_MODES
        assert load_settings([], [f"sync.voice_enhance={mode}"]).sync.voice_enhance == mode


def test_deepfilter_batch_conforms_and_timeout_becomes_runtime_error(
    tmp_path: Path, monkeypatch
) -> None:
    import subprocess
    import wave

    import numpy as np

    src = tmp_path / "голос тест.wav"
    sr = 48000
    t = np.arange(sr, dtype=np.float64) / sr
    pcm = (np.sin(2 * np.pi * 440 * t) * 0.3 * 32768).astype("<i2")
    with wave.open(str(src), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    fake_py = tmp_path / "fake_python"
    fake_py.write_text("#!/bin/sh\n")
    monkeypatch.setattr(enhance, "_module_interpreter", lambda name: fake_py)

    # Mock run_logged to write a slightly shorter 44.1 kHz output to prove conform fixes it.
    def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        out_dir = Path(cmd[3])
        staged = next(Path(cmd[2]).glob("*.wav"))
        with wave.open(str(out_dir / staged.name), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            wf.writeframes(pcm[:30000].tobytes())
        return subprocess.CompletedProcess(cmd, 0, "OK " + staged.name + "\n", "")

    monkeypatch.setattr(enhance, "run_logged", _fake_run)
    res = enhance.run_batch("deepfilter", [src], tmp_path / "out", tmp_path)
    assert src in res and res[src].is_file()
    out_info = enhance.probe(res[src])
    assert out_info.audio_sample_rate == 48000
    assert abs(out_info.duration - 1.0) < 0.01

    # Timeout must be normalized to RuntimeError so optional fallback catches it.
    def _timeout(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.setattr(enhance, "run_logged", _timeout)
    with pytest.raises(RuntimeError, match="timed out"):
        enhance.run_batch("mossformer", [src], tmp_path / "out2", tmp_path)


def test_run_batch_off_is_noop(tmp_path: Path) -> None:
    assert enhance.run_batch("off", [tmp_path / "a.wav"], tmp_path, tmp_path) == {}


def test_run_batch_empty_paths_is_noop(tmp_path: Path) -> None:
    assert enhance.run_batch("denoise", [], tmp_path, tmp_path) == {}


def test_run_batch_unknown_mode_raises(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="Unknown voice_enhance mode"):
        enhance.run_batch("bogus", [tmp_path / "a.wav"], tmp_path, tmp_path)


def test_run_batch_unwired_mode_raises_not_available(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not available yet"):
        enhance.run_batch("sgmse_denoise", [tmp_path / "a.wav"], tmp_path, tmp_path)


def test_run_batch_resemble_requires_its_cli(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="resemble-enhance"):
        enhance.run_batch("resemble", [tmp_path / "a.wav"], tmp_path, tmp_path)


def test_run_batch_denoise_requires_sep_venv(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="sep-venv"):
        enhance.run_batch("denoise", [tmp_path / "a.wav"], tmp_path, tmp_path)


def test_run_batch_denoise_conforms_each_output(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "voice.wav"
    src.write_bytes(b"RIFF")
    produced = tmp_path / "raw_denoised.wav"

    monkeypatch.setattr(
        enhance.separation,
        "run_separator_batch",
        lambda paths, out_dir, repo_root, model, stem, **kw: {src: produced},
    )
    monkeypatch.setattr(enhance, "probe", lambda p: _info(p, duration=3.5, sr=48000, ch=2, bits=24))

    calls: list[tuple] = []

    def fake_conform(input_path, output_path, duration, sample_rate, channels, codec):
        calls.append((input_path, output_path, duration, sample_rate, channels, codec))
        return output_path

    monkeypatch.setattr(enhance, "conform_wav_to", fake_conform)

    result = enhance.run_batch("denoise", [src], tmp_path, tmp_path)
    assert src in result
    assert calls == [(produced, result[src], 3.5, 48000, 2, "pcm_s24le")]


def test_run_batch_denoise_dereverb_chains_both_passes(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "voice.wav"
    src.write_bytes(b"RIFF")
    dry = tmp_path / "dry.wav"
    dereverbed = tmp_path / "dereverbed.wav"

    calls: list[str] = []

    def fake_run_separator_batch(paths, out_dir, repo_root, model, stem, **kw):
        if stem == enhance._DENOISE_STEM:
            calls.append("denoise")
            return {src: dry}
        calls.append("dereverb")
        assert paths == [dry]
        return {dry: dereverbed}

    monkeypatch.setattr(enhance.separation, "run_separator_batch", fake_run_separator_batch)
    monkeypatch.setattr(enhance, "probe", lambda p: _info(p))
    monkeypatch.setattr(enhance, "conform_wav_to", lambda *a, **k: a[1])

    result = enhance.run_batch("denoise_dereverb", [src], tmp_path, tmp_path)
    assert calls == ["denoise", "dereverb"]
    assert src in result


# --- resemble ---------------------------------------------------------------


def _fake_resemble(monkeypatch, tmp_path: Path, produce: bool = True):
    """Stand in for the .sep-venv runner process: mirror in_dir -> out_dir."""
    _install_fake_sep_venv(tmp_path, resemble=True)
    seen: list[list[str]] = []

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        if cmd and "nvidia-smi" in str(cmd[0]):
            return _Proc()
        seen.append(cmd)
        in_dir, out_dir = Path(cmd[2]), Path(cmd[3])  # python runner in_dir out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        if produce:
            for f in in_dir.iterdir():
                (out_dir / f.name).write_bytes(b"RIFF")
        return _Proc()

    monkeypatch.setattr(enhance.subprocess, "run", fake_run)
    monkeypatch.setattr(enhance, "probe", lambda p: _info(p))
    monkeypatch.setattr(enhance, "conform_wav_to", lambda *a, **k: a[1])
    return seen


def test_run_batch_resemble_maps_outputs_back_to_inputs(tmp_path: Path, monkeypatch) -> None:
    # Two clips from different cameras can share a filename — the staged
    # names must still map each output back to the right original.
    a = tmp_path / "camA" / "DJI_0001.wav"
    b = tmp_path / "camB" / "DJI_0001.wav"
    for p in (a, b):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"RIFF")

    seen = _fake_resemble(monkeypatch, tmp_path)
    result = enhance.run_batch("resemble", [a, b], tmp_path / "work", tmp_path)

    assert set(result) == {a, b}
    assert result[a] != result[b]
    assert len(seen) == 1  # one process for the whole batch, not one per clip


def test_run_batch_resemble_no_output_raises(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "voice.wav"
    src.write_bytes(b"RIFF")
    _fake_resemble(monkeypatch, tmp_path, produce=False)
    with pytest.raises(RuntimeError, match="produced no output"):
        enhance.run_batch("resemble", [src], tmp_path / "work", tmp_path)


def test_resemble_staging_links_actually_open(tmp_path: Path, monkeypatch) -> None:
    """Staged inputs must be READABLE, not merely present.

    Symlinking a RELATIVE source path stores that text verbatim, so a link in
    enhance_tmp/resemble_in pointing at "output/audio_synced/a.wav" resolves
    against the LINK's own directory and lands on nothing. Creating a dangling
    symlink succeeds, so the copy fallback never fired and the runner received
    a directory of broken links — while every existence check passed.
    """
    import os

    src_dir = tmp_path / "output" / "audio_synced"
    src_dir.mkdir(parents=True)
    src = src_dir / "a.wav"
    src.write_bytes(b"RIFF" + b"\0" * 1024)

    opened: list[bytes] = []
    _install_fake_sep_venv(tmp_path, resemble=True)

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        if cmd and "nvidia-smi" in str(cmd[0]):
            return _Proc()
        in_dir, out_dir = Path(cmd[2]), Path(cmd[3])
        out_dir.mkdir(parents=True, exist_ok=True)
        for staged in sorted(in_dir.glob("*.wav")):
            # THE assertion: the runner must be able to read what it was given.
            opened.append(staged.read_bytes())
            (out_dir / staged.name).write_bytes(b"RIFF")
        return _Proc()

    monkeypatch.setattr(enhance.subprocess, "run", fake_run)
    monkeypatch.setattr(enhance, "probe", lambda p: _info(p))
    monkeypatch.setattr(enhance, "conform_wav_to", lambda *a, **k: a[1])

    # Run from a directory that is NOT the source's parent, so a relative
    # symlink target would resolve to nothing.
    cwd = os.getcwd()
    os.chdir(tmp_path / "output")
    try:
        relative_src = Path(os.path.relpath(src))
        got = enhance._resemble_batch([relative_src], tmp_path / "work", tmp_path)
    finally:
        os.chdir(cwd)
    assert got
    assert opened and opened[0].startswith(b"RIFF")


def test_resemble_timeout_becomes_a_runtime_error(tmp_path: Path, monkeypatch) -> None:
    """A slow OPTIONAL stage must degrade, not destroy the run: TimeoutExpired
    is a SubprocessError and slipped past every caller's fallback."""
    import subprocess

    src = tmp_path / "a.wav"
    src.write_bytes(b"RIFF" + b"\0" * 1024)
    _install_fake_sep_venv(tmp_path, resemble=True)

    def timeout_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(enhance.subprocess, "run", timeout_run)
    monkeypatch.setattr(enhance, "probe", lambda p: _info(p))
    with pytest.raises(RuntimeError, match="timed out"):
        enhance._resemble_batch([src], tmp_path / "out", tmp_path)


def test_resemble_batch_passes_gpu_device_env(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "voice.wav"
    src.write_bytes(b"RIFF")
    _install_fake_sep_venv(tmp_path, resemble=True)
    captured_env: list[dict[str, str] | None] = []

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        if cmd and "nvidia-smi" in str(cmd[0]):
            return _Proc()
        captured_env.append(kw.get("env"))
        in_dir, out_dir = Path(cmd[2]), Path(cmd[3])
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in in_dir.iterdir():
            (out_dir / f.name).write_bytes(b"RIFF")
        return _Proc()

    monkeypatch.setattr(enhance.subprocess, "run", fake_run)
    monkeypatch.setattr(enhance, "probe", lambda p: _info(p))
    monkeypatch.setattr(enhance, "conform_wav_to", lambda *a, **k: a[1])

    enhance.run_batch("resemble", [src], tmp_path / "work", tmp_path)
    assert captured_env and captured_env[0] is not None
    assert captured_env[0]["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert "CUDA_VISIBLE_DEVICES" in captured_env[0]


def test_resemble_runner_streams_chunks_and_crossfades(tmp_path: Path) -> None:
    """Verify _RESEMBLE_RUNNER streams in 15s chunks, preserves length & amplitude."""
    import importlib.util
    import subprocess
    import sys

    assert "CHUNK_S = float(sys.argv[7])" in enhance._RESEMBLE_RUNNER
    assert "torch.inference_mode()" in enhance._RESEMBLE_RUNNER

    repo_root = Path(__file__).resolve().parents[2]
    py = (
        Path(sys.executable)
        if importlib.util.find_spec("soundfile") is not None
        else enhance.separation.separator_python(repo_root)
    )
    if py is None:
        pytest.skip("Neither current venv nor .sep-venv provides soundfile")

    # Create a tiny fake site-packages with stub torch and resemble_enhance
    stubs = tmp_path / "stubs"
    (stubs / "resemble_enhance" / "enhancer").mkdir(parents=True)
    (stubs / "resemble_enhance" / "__init__.py").write_text("")
    (stubs / "resemble_enhance" / "enhancer" / "__init__.py").write_text("")
    (stubs / "resemble_enhance" / "enhancer" / "download.py").write_text(
        f"from pathlib import Path\nREPO_DIR = Path({str(tmp_path)!r})\n"
    )
    (stubs / "resemble_enhance" / "enhancer" / "inference.py").write_text(
        "def enhance(dwav, sr, device, nfe, solver, lambd, tau, run_dir=None):\n"
        "    return dwav, sr\n"
    )
    (stubs / "torch.py").write_text(
        "import contextlib\n"
        "class _Cuda:\n"
        "    @staticmethod\n"
        "    def is_available(): return False\n"
        "    @staticmethod\n"
        "    def empty_cache(): pass\n"
        "cuda = _Cuda()\n"
        "class _Tensor:\n"
        "    def __init__(self, arr): self._arr = arr\n"
        "    def detach(self): return self\n"
        "    def cpu(self): return self\n"
        "    def numpy(self): return self._arr\n"
        "def from_numpy(arr): return _Tensor(arr)\n"
        "@contextlib.contextmanager\n"
        "def inference_mode(): yield\n"
    )

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    sr = 100  # 100 Hz -> 40s = 4000 samples (> 2 chunks at CHUNK_S=15.0)
    total_samples = 40 * sr

    mk_wav = subprocess.run(
        [
            str(py),
            "-c",
            (
                "import numpy as np, soundfile as sf, sys; "
                f"sf.write(sys.argv[1], np.full(({total_samples}, 2), 0.5, dtype='float32'), "
                f"{sr}, subtype='FLOAT')"
            ),
            str(in_dir / "0000_long.wav"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mk_wav.returncode == 0, mk_wav.stderr

    runner = tmp_path / "_resemble_runner.py"
    runner.write_text(enhance._RESEMBLE_RUNNER)

    res = subprocess.run(
        [str(py), str(runner), str(in_dir), str(out_dir), "64", "midpoint", "1.0", "0.5"],
        env={"PYTHONPATH": str(stubs), "PATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    out_wav = out_dir / "0000_long.wav"
    assert out_wav.exists()
    assert not list(out_dir.glob("*.tmp"))

    check_wav = subprocess.run(
        [
            str(py),
            "-c",
            (
                "import numpy as np, soundfile as sf, sys; "
                "d, s = sf.read(sys.argv[1], dtype='float32'); "
                f"assert s == {sr}, s; "
                f"assert len(d) == {total_samples}, len(d); "
                "assert np.allclose(d, 0.5, atol=1e-5)"
            ),
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_wav.returncode == 0, check_wav.stderr


def test_resemble_runner_retries_on_cuda_oom(tmp_path: Path) -> None:
    """When enhance() raises CUDA OOM on a 15s chunk, runner halves chunk_s and succeeds."""
    import importlib.util
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    py = (
        Path(sys.executable)
        if importlib.util.find_spec("soundfile") is not None
        else enhance.separation.separator_python(repo_root)
    )
    if py is None:
        pytest.skip("Neither current venv nor .sep-venv provides soundfile")

    stubs = tmp_path / "stubs"
    (stubs / "resemble_enhance" / "enhancer").mkdir(parents=True)
    (stubs / "resemble_enhance" / "__init__.py").write_text("")
    (stubs / "resemble_enhance" / "enhancer" / "__init__.py").write_text("")
    (stubs / "resemble_enhance" / "enhancer" / "download.py").write_text(
        f"from pathlib import Path\nREPO_DIR = Path({str(tmp_path)!r})\n"
    )
    (stubs / "resemble_enhance" / "enhancer" / "inference.py").write_text(
        "def enhance(dwav, sr, device, nfe, solver, lambd, tau, run_dir=None):\n"
        "    if len(dwav.numpy()) > 1000:\n"
        "        raise RuntimeError('CUDA out of memory')\n"
        "    return dwav, sr\n"
    )
    (stubs / "torch.py").write_text(
        "import contextlib\n"
        "class _Cuda:\n"
        "    @staticmethod\n"
        "    def is_available(): return False\n"
        "    @staticmethod\n"
        "    def empty_cache(): pass\n"
        "cuda = _Cuda()\n"
        "class _Tensor:\n"
        "    def __init__(self, arr): self._arr = arr\n"
        "    def detach(self): return self\n"
        "    def cpu(self): return self\n"
        "    def numpy(self): return self._arr\n"
        "def from_numpy(arr): return _Tensor(arr)\n"
        "@contextlib.contextmanager\n"
        "def inference_mode(): yield\n"
    )

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    sr = 100
    total_samples = 20 * sr  # 20s -> first 15s chunk (1500) OOMs, halves to 7.5s (750) -> OK!
    mk_wav = subprocess.run(
        [
            str(py),
            "-c",
            (
                "import numpy as np, soundfile as sf, sys; "
                f"sf.write(sys.argv[1], np.full(({total_samples}, 1), 0.25, dtype='float32'), "
                f"{sr}, subtype='FLOAT')"
            ),
            str(in_dir / "0000_oom.wav"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mk_wav.returncode == 0, mk_wav.stderr

    runner_script = tmp_path / "_resemble_runner.py"
    runner_script.write_text(enhance._RESEMBLE_RUNNER)

    res = subprocess.run(
        [
            str(py),
            str(runner_script),
            str(in_dir),
            str(out_dir),
            "64",
            "midpoint",
            "1.0",
            "0.5",
            "15.0",
        ],
        env={"PYTHONPATH": str(stubs), "PATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "CUDA OOM, retrying with chunk=7.5s" in res.stderr
    assert "PROGRESS 1/1 " in res.stdout
    assert (out_dir / "0000_oom.wav").exists()
