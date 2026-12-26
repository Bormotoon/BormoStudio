"""Zero-CLI managed binary installer (llama-server, ffmpeg) and VRAM GGUF recommender."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

from studio.core.names import APP


@dataclass(frozen=True, slots=True)
class BinarySpec:
    name: str  # "llama-server" | "ffmpeg"
    platform_key: str  # e.g. "linux-x86_64", "macos-arm64", "windows-x86_64"
    version: str
    url: str
    sha256: str
    executable_name: str
    archive_member: str = ""  # empty = raw file or auto-locate by executable_name


def managed_bin_dir(base_dir: Path | None = None) -> Path:
    """Return the managed user-local bin directory for downloaded executables."""
    return base_dir if base_dir is not None else Path(user_data_dir(APP)) / "bin"


def current_platform_key() -> str:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "darwin":
        arch = "arm64" if machine in {"arm64", "aarch64"} else "x86_64"
        return f"macos-{arch}"
    if sys_name == "windows":
        return "windows-x86_64"
    arch = "aarch64" if machine in {"arm64", "aarch64"} else "x86_64"
    return f"linux-{arch}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _safe_member_name(name: str) -> str:
    norm = name.replace("\\", "/")
    if norm.startswith("/") or ".." in Path(norm).parts:
        raise ValueError(f"unsafe archive member path: {name!r}")
    return norm


def _extract_member(archive_path: Path, target_dir: Path, spec: BinarySpec) -> Path:
    lower = archive_path.name.lower()
    target_exe = target_dir / spec.executable_name

    if lower.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
        with tarfile.open(archive_path, "r:*") as tf:
            chosen = None
            for member in tf.getmembers():
                safe_name = _safe_member_name(member.name)
                if not member.isfile():
                    continue
                if spec.archive_member and safe_name == spec.archive_member:
                    chosen = member
                    break
                if Path(safe_name).name == spec.executable_name:
                    chosen = member
                    break
            if chosen is None:
                raise ValueError(f"executable {spec.executable_name!r} not found in archive")
            stream = tf.extractfile(chosen)
            if stream is None:
                raise ValueError(f"cannot read archive member: {chosen.name}")
            tmp_out = target_dir / f".{spec.executable_name}.tmp"
            with stream, tmp_out.open("wb") as out_fh:
                shutil.copyfileobj(stream, out_fh)
            tmp_out.replace(target_exe)
    elif lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            chosen_name = None
            for info in zf.infolist():
                safe_name = _safe_member_name(info.filename)
                if info.is_dir():
                    continue
                if spec.archive_member and safe_name == spec.archive_member:
                    chosen_name = info.filename
                    break
                if Path(safe_name).name == spec.executable_name:
                    chosen_name = info.filename
                    break
            if chosen_name is None:
                raise ValueError(f"executable {spec.executable_name!r} not found in zip archive")
            tmp_out = target_dir / f".{spec.executable_name}.tmp"
            with zf.open(chosen_name, "r") as in_fh, tmp_out.open("wb") as out_fh:
                shutil.copyfileobj(in_fh, out_fh)
            tmp_out.replace(target_exe)
    else:
        tmp_out = target_dir / f".{spec.executable_name}.tmp"
        shutil.copy2(archive_path, tmp_out)
        tmp_out.replace(target_exe)

    if os.name != "nt":
        mode = target_exe.stat().st_mode
        target_exe.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target_exe


def download_and_install_binary(
    spec: BinarySpec,
    *,
    dest_dir: Path | None = None,
    timeout_s: float = 120.0,
) -> Path:
    """Download ``spec.url``, verify SHA-256 strictly, and atomically install into ``bin/``."""
    expected = spec.sha256.strip().lower()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        raise ValueError(f"invalid SHA-256 digest for {spec.name}: {spec.sha256!r}")
    if not spec.url.startswith(("http://", "https://")):
        raise ValueError(f"unsupported binary URL scheme: {spec.url!r}")

    target_dir = managed_bin_dir(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(spec.url.split("?", 1)[0]).suffix
    if spec.url.lower().split("?", 1)[0].endswith(".tar.gz"):
        suffix = ".tar.gz"

    with tempfile.TemporaryDirectory(prefix=".bin-dl-", dir=target_dir) as tmp_dir:
        dl_path = Path(tmp_dir) / f"payload{suffix}"
        req = urllib.request.Request(spec.url, headers={"User-Agent": f"{APP}/1.0"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp, dl_path.open("wb") as fh:
            shutil.copyfileobj(resp, fh)

        actual = _sha256_file(dl_path)
        if actual != expected:
            raise ValueError(
                f"SHA-256 mismatch for {spec.name}: expected {expected}, got {actual}"
            )
        return _extract_member(dl_path, target_dir, spec)


def recommend_gguf_for_hardware(vram_gb: float) -> dict[str, Any]:
    """Recommend an appropriate starter GGUF model tier for the available GPU VRAM."""
    vram = max(0.0, float(vram_gb))
    if vram <= 6.5:
        return {
            "tier": "compact",
            "params": "4B",
            "quant": "Q4_K_M",
            "approx_size_gb": 2.6,
            "recommended_ctx": 8192,
            "note": "Compact 4B model fits comfortably in ≤6 GB VRAM or CPU RAM.",
        }
    if vram <= 12.5:
        return {
            "tier": "balanced",
            "params": "8B-12B",
            "quant": "Q4_K_M",
            "approx_size_gb": 6.5,
            "recommended_ctx": 16384,
            "note": "Balanced 8B-12B Q4_K_M model for 8-12 GB VRAM.",
        }
    if vram < 24.0:
        return {
            "tier": "quality",
            "params": "14B-27B",
            "quant": "IQ4_XS",
            "approx_size_gb": 13.5,
            "recommended_ctx": 24576,
            "note": "High-quality 14B-27B IQ4_XS model for 16-23 GB VRAM.",
        }
    return {
        "tier": "studio",
        "params": "27B-32B",
        "quant": "Q4_K_M",
        "approx_size_gb": 18.5,
        "recommended_ctx": 32768,
        "note": "Studio-grade 27B-32B Q4_K_M model for 24+ GB VRAM.",
    }


BINARY_CATALOG: dict[tuple[str, str], BinarySpec] = {
    ("llama-server", "linux-x86_64"): BinarySpec(
        name="llama-server",
        platform_key="linux-x86_64",
        version="b4700",
        url="",
        sha256="",
        executable_name="llama-server",
    ),
    ("llama-server", "macos-arm64"): BinarySpec(
        name="llama-server",
        platform_key="macos-arm64",
        version="b4700",
        url="",
        sha256="",
        executable_name="llama-server",
    ),
    ("llama-server", "windows-x86_64"): BinarySpec(
        name="llama-server",
        platform_key="windows-x86_64",
        version="b4700",
        url="",
        sha256="",
        executable_name="llama-server.exe",
    ),
    ("ffmpeg", "linux-x86_64"): BinarySpec(
        name="ffmpeg",
        platform_key="linux-x86_64",
        version="7.1",
        url="",
        sha256="",
        executable_name="ffmpeg",
    ),
    ("ffmpeg", "macos-arm64"): BinarySpec(
        name="ffmpeg",
        platform_key="macos-arm64",
        version="7.1",
        url="",
        sha256="",
        executable_name="ffmpeg",
    ),
    ("ffmpeg", "windows-x86_64"): BinarySpec(
        name="ffmpeg",
        platform_key="windows-x86_64",
        version="7.1",
        url="",
        sha256="",
        executable_name="ffmpeg.exe",
    ),
}


def resolve_binary_spec(
    name: str,
    platform_key: str | None = None,
    *,
    manifest_path: Path | None = None,
) -> BinarySpec | None:
    """Resolve a ``BinarySpec`` from a local JSON manifest, env override, or built-in catalog."""
    import json

    plat = platform_key or current_platform_key()
    env_url = os.environ.get("BORMOCATALOG_URL", "").strip()
    source: Any = None
    if manifest_path is not None and manifest_path.is_file():
        source = json.loads(manifest_path.read_text(encoding="utf-8"))
    elif env_url and Path(env_url).is_file():
        source = json.loads(Path(env_url).read_text(encoding="utf-8"))
    if isinstance(source, dict):
        entry = source.get(f"{name}:{plat}")
        if isinstance(entry, dict):
            return BinarySpec(
                name=str(entry.get("name", name)),
                platform_key=str(entry.get("platform_key", plat)),
                version=str(entry.get("version", "")),
                url=str(entry.get("url", "")),
                sha256=str(entry.get("sha256", "")),
                executable_name=str(entry.get("executable_name", name)),
                archive_member=str(entry.get("archive_member", "")),
            )
    return BINARY_CATALOG.get((name, plat))


def auto_setup_plan_and_install(
    *,
    auto: bool = False,
    manifest_path: Path | None = None,
    dest_dir: Path | None = None,
    vram_gb: float = 0.0,
) -> dict[str, Any]:
    """Inspect missing binaries and optionally download/install them from catalog/manifest."""
    from studio.llm.discovery import find_llama_server_binary

    exe_suffix = ".exe" if os.name == "nt" else ""
    bin_root = managed_bin_dir(dest_dir)
    bin_states: dict[str, str] = {}
    checks = {
        "ffmpeg": bool(
            shutil.which("ffmpeg")
            or (bin_root / f"ffmpeg{exe_suffix}").is_file()
            or (bin_root / "ffmpeg").is_file()
        ),
        "llama-server": bool(
            find_llama_server_binary()
            or (bin_root / f"llama-server{exe_suffix}").is_file()
            or (bin_root / "llama-server").is_file()
        ),
    }
    for name, present in checks.items():
        if present:
            bin_states[name] = "already_present"
            continue
        spec = resolve_binary_spec(name, manifest_path=manifest_path)
        if spec is None or not spec.url or not spec.sha256:
            bin_states[name] = "manifest_required"
            continue
        if not auto:
            bin_states[name] = "available"
            continue
        download_and_install_binary(spec, dest_dir=dest_dir)
        bin_states[name] = "installed"

    return {
        "platform": current_platform_key(),
        "managed_bin_dir": str(managed_bin_dir(dest_dir)),
        "binaries": bin_states,
        "recommended_gguf": recommend_gguf_for_hardware(vram_gb),
    }
