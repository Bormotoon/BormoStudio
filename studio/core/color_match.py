"""Auto Shot Match (CIELAB Reinhard transfer -> 17^3 .cube LUT), LUT helper, and vidstab."""

from __future__ import annotations

import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np


def _srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    c = np.clip(rgb, 0.0, 1.0)
    return np.asarray(np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4))


def _linear_to_srgb(rgb: np.ndarray) -> np.ndarray:
    c = np.clip(rgb, 0.0, 1.0)
    return np.asarray(np.where(c <= 0.0031308, c * 12.92, 1.055 * (c ** (1.0 / 2.4)) - 0.055))


def rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """Convert normalized sRGB (..., 3) in [0, 1] to CIE L*a*b* (D65)."""
    lin = _srgb_to_linear(rgb)
    # sRGB -> XYZ (D65)
    mat = np.array([
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ], dtype=np.float64)
    xyz = lin @ mat.T
    ref = np.array([0.95047, 1.0, 1.08883], dtype=np.float64)
    scaled = xyz / ref
    delta = 6.0 / 29.0
    f = np.where(scaled > delta ** 3, np.cbrt(np.maximum(scaled, 0.0)),
                 scaled / (3.0 * delta ** 2) + 4.0 / 29.0)
    l_ch = 116.0 * f[..., 1] - 16.0
    a_ch = 500.0 * (f[..., 0] - f[..., 1])
    b_ch = 200.0 * (f[..., 1] - f[..., 2])
    return np.stack([l_ch, a_ch, b_ch], axis=-1)


def lab_to_rgb(lab: np.ndarray) -> np.ndarray:
    """Convert CIE L*a*b* (D65) (..., 3) back to normalized sRGB in [0, 1]."""
    fy = (lab[..., 0] + 16.0) / 116.0
    fx = fy + lab[..., 1] / 500.0
    fz = fy - lab[..., 2] / 200.0
    delta = 6.0 / 29.0
    f = np.stack([fx, fy, fz], axis=-1)
    scaled = np.where(f > delta, f ** 3, 3.0 * (delta ** 2) * (f - 4.0 / 29.0))
    ref = np.array([0.95047, 1.0, 1.08883], dtype=np.float64)
    xyz = scaled * ref
    mat = np.array([
        [3.2404542, -1.5371385, -0.4985314],
        [-0.9692660, 1.8760108, 0.0415560],
        [0.0556434, -0.2040259, 1.0572252],
    ], dtype=np.float64)
    lin = xyz @ mat.T
    return np.asarray(np.clip(_linear_to_srgb(lin), 0.0, 1.0))


def median_delta_e(ref_rgb: np.ndarray, src_rgb: np.ndarray) -> float:
    """Compute Euclidean CIE76 Delta-E between median colors of two RGB frame arrays."""
    ref_lab = np.median(rgb_to_lab(ref_rgb.reshape(-1, 3)), axis=0)
    src_lab = np.median(rgb_to_lab(src_rgb.reshape(-1, 3)), axis=0)
    return float(np.linalg.norm(ref_lab - src_lab))


def generate_reinhard_cube_lut(
    ref_rgb: np.ndarray,
    src_rgb: np.ndarray,
    output_path: Path,
    *,
    size: int = 17,
    strength: float = 0.65,
) -> Path:
    """Generate a 3D ``.cube`` LUT mapping ``src_rgb`` toward ``ref_rgb`` via CIELAB Reinhard."""
    grid_n = max(5, min(33, int(size)))
    alpha = max(0.0, min(1.0, float(strength)))

    ref_lab = rgb_to_lab(np.clip(ref_rgb.reshape(-1, 3), 0.0, 1.0))
    src_lab = rgb_to_lab(np.clip(src_rgb.reshape(-1, 3), 0.0, 1.0))

    ref_mean = ref_lab.mean(axis=0)
    src_mean = src_lab.mean(axis=0)
    ref_std = np.maximum(ref_lab.std(axis=0), 1e-3)
    src_std = np.maximum(src_lab.std(axis=0), 1e-3)
    ratio = np.clip(ref_std / src_std, 0.5, 2.0)

    # .cube order: R varies fastest, then G, then B.
    axis = np.linspace(0.0, 1.0, grid_n, dtype=np.float64)
    bb, gg, rr = np.meshgrid(axis, axis, axis, indexing="ij")
    grid_rgb = np.stack([rr, gg, bb], axis=-1).reshape(-1, 3)

    grid_lab = rgb_to_lab(grid_rgb)
    matched_lab = (grid_lab - src_mean) * ratio + ref_mean
    blended_lab = (1.0 - alpha) * grid_lab + alpha * matched_lab
    out_rgb = np.clip(lab_to_rgb(blended_lab), 0.0, 1.0)

    lines = [
        "# BormoStudio Auto Shot Match LUT (CIELAB Reinhard)",
        f"LUT_3D_SIZE {grid_n}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    for r_val, g_val, b_val in out_rgb:
        lines.append(f"{r_val:.6f} {g_val:.6f} {b_val:.6f}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_suffix(".cube.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(output_path)
    return output_path


def extract_rgb_frame(
    video_path: Path,
    at_s: float = 0.0,
    *,
    width: int = 160,
    height: int = 90,
) -> np.ndarray:
    """Decode one downscaled RGB24 frame from ``video_path`` as float64 in [0, 1]."""
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-ss", f"{max(0.0, float(at_s)):.3f}",
        "-i", str(video_path),
        "-frames:v", "1",
        "-vf", f"scale={width}:{height}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=False)
    if res.returncode or not res.stdout:
        raise RuntimeError(f"failed to extract frame from {video_path}")
    arr = np.frombuffer(res.stdout, dtype=np.uint8)
    expected = width * height * 3
    if arr.size < expected:
        raise RuntimeError(f"incomplete frame data from {video_path}")
    return arr[:expected].reshape((height, width, 3)).astype(np.float64) / 255.0


def apply_cube_lut(
    video_path: Path,
    lut_path: Path,
    output_path: Path,
) -> None:
    """Apply a 3D ``.cube`` LUT to ``video_path`` via ffmpeg ``lut3d`` (path-safe cwd)."""
    if not lut_path.is_file():
        raise FileNotFoundError(f"LUT file not found: {lut_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".lut-", dir=output_path.parent) as tmp_dir:
        tmp = Path(tmp_dir)
        safe_lut = tmp / "match.cube"
        safe_lut.write_bytes(lut_path.read_bytes())
        tmp_out = tmp / f"out{output_path.suffix or '.mp4'}"
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-i", str(video_path.resolve()),
            "-vf", "lut3d=file=match.cube:interp=tetrahedral",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(tmp_out),
        ]
        res = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, check=False)
        if res.returncode:
            raise RuntimeError(f"lut3d apply failed: {res.stderr.strip()}")
        tmp_out.replace(output_path)


@lru_cache(maxsize=4)
def has_vidstab(ffmpeg_bin: str = "ffmpeg") -> bool:
    """Return True if the installed ffmpeg supports ``vidstabdetect`` and ``vidstabtransform``."""
    try:
        res = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-filters"],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    text = res.stdout or ""
    return "vidstabdetect" in text and "vidstabtransform" in text


def stabilize_video(
    video_path: Path,
    output_path: Path,
    cache_dir: Path,
    *,
    shakiness: int = 5,
    smoothing: int = 10,
) -> tuple[Path, str | None]:
    """Two-pass vidstab stabilization with cached ``.trf`` motion vectors.

    Returns ``(result_path, warning_or_none)``. Falls back gracefully to
    ``video_path`` when ffmpeg lacks ``vidstabdetect``/``vidstabtransform``.
    """
    if not has_vidstab():
        return video_path, "ffmpeg lacks vidstab filters; skipping stabilization"
    if not video_path.is_file():
        return video_path, f"video not found for stabilization: {video_path}"

    from studio.core.digest import file_digest

    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = file_digest(video_path)[:16]
    trf_path = cache_dir / f"{video_path.stem}_{digest}.trf"
    if not trf_path.is_file():
        with tempfile.TemporaryDirectory(prefix=".vidstab-", dir=cache_dir) as tmp_dir:
            tmp_trf = Path(tmp_dir) / "transforms.trf"
            detect_cmd = [
                "ffmpeg", "-nostdin", "-v", "error", "-y",
                "-i", str(video_path.resolve()),
                "-vf", f"vidstabdetect=shakiness={int(shakiness)}:result=transforms.trf",
                "-f", "null", "-",
            ]
            res = subprocess.run(
                detect_cmd, cwd=tmp_dir, capture_output=True, text=True, check=False
            )
            if res.returncode or not tmp_trf.is_file():
                return video_path, f"vidstabdetect failed: {res.stderr.strip()}"
            tmp_trf.replace(trf_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vidstab-out-", dir=output_path.parent) as tmp_dir:
        tmp = Path(tmp_dir)
        local_trf = tmp / "transforms.trf"
        local_trf.write_bytes(trf_path.read_bytes())
        tmp_out = tmp / f"out{output_path.suffix or '.mp4'}"
        trans_cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y",
            "-i", str(video_path.resolve()),
            "-vf", f"vidstabtransform=input=transforms.trf:smoothing={int(smoothing)}",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(tmp_out),
        ]
        res = subprocess.run(
            trans_cmd, cwd=tmp_dir, capture_output=True, text=True, check=False
        )
        if res.returncode:
            return video_path, f"vidstabtransform failed: {res.stderr.strip()}"
        tmp_out.replace(output_path)
    return output_path, None
