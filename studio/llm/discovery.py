"""Auto-discovery of local LLM runtimes, GGUF models, and running OpenAI-compatible servers.

Never hardcodes a single LLM model: inspects the user's machine for:
- Running OpenAI-compatible endpoints (llama-server, Ollama, LM Studio, vLLM)
- Installed ``llama-server`` binaries
- Local ``.gguf`` model weights (e.g. ``/opt/llamacpp/models``, ``~/models``,
  HuggingFace cache, BormoStudio managed models)
- System tools (``ffmpeg``, ``ffprobe``, GPU availability) for onboarding checks.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_dir

SKIP_GGUF_PREFIXES = ("mmproj", "ggml-vocab", "vocab-")
DEFAULT_ENDPOINT_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("llama.cpp (11442)", "http://127.0.0.1:11442/v1"),
    ("llama.cpp (11441)", "http://127.0.0.1:11441/v1"),
    ("llama.cpp (8080)", "http://127.0.0.1:8080/v1"),
    ("llama.cpp (8081)", "http://127.0.0.1:8081/v1"),
    ("Ollama (11434)", "http://127.0.0.1:11434/v1"),
    ("LM Studio (1234)", "http://127.0.0.1:1234/v1"),
    ("vLLM (8000)", "http://127.0.0.1:8000/v1"),
)


@dataclass(frozen=True, slots=True)
class DiscoveredEndpoint:
    label: str
    base_url: str
    models: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiscoveredGGUF:
    name: str
    path: Path
    size_gb: float


@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    llama_server_bin: str | None
    endpoints: tuple[DiscoveredEndpoint, ...]
    gguf_models: tuple[DiscoveredGGUF, ...]
    has_ffmpeg: bool
    has_ffprobe: bool
    gpu_name: str


def find_llama_server_binary() -> str | None:
    """Locate an installed ``llama-server`` executable."""
    from studio.modules.binaries import managed_bin_dir

    exe_name = "llama-server.exe" if os.name == "nt" else "llama-server"
    managed = managed_bin_dir() / exe_name
    if managed.is_file() and os.access(managed, os.X_OK):
        return str(managed)
    found = shutil.which("llama-server")
    if found:
        return found
    candidates = [
        Path("/usr/local/bin/llama-server"),
        Path("/usr/bin/llama-server"),
        Path("/opt/llamacpp/bin/llama-server"),
        Path.home() / "llama.cpp" / "build" / "bin" / "llama-server",
        Path.home() / ".local" / "bin" / "llama-server",
    ]
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def _systemd_llama_port() -> int | None:
    """Check if a user systemd llama-server.service specifies a custom port."""
    service_dirs = [
        Path.home() / ".config" / "systemd" / "user" / "llama-server.service",
        Path("/etc/systemd/system/llama-server.service"),
    ]
    for svc in service_dirs:
        if not svc.is_file():
            continue
        try:
            text = svc.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        match = re.search(r"(?:--port|-p)\s+(\d+)", text)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                pass
    return None


def probe_openai_endpoint(base_url: str, timeout_s: float = 0.35) -> tuple[str, ...] | None:
    """Return advertised model IDs if an OpenAI-compatible server responds at ``base_url``."""
    url = base_url.rstrip("/") + "/models"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, ValueError):
        return None
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return ()
    names: list[str] = []
    for item in items:
        if isinstance(item, dict) and item.get("id"):
            names.append(str(item["id"]))
    return tuple(names)


def discover_running_endpoints(
    extra_urls: tuple[str, ...] = (), timeout_s: float = 0.35
) -> tuple[DiscoveredEndpoint, ...]:
    """Probe local OpenAI-compatible LLM servers currently listening."""
    candidates: list[tuple[str, str]] = list(DEFAULT_ENDPOINT_CANDIDATES)
    svc_port = _systemd_llama_port()
    if svc_port is not None:
        svc_url = f"http://127.0.0.1:{svc_port}/v1"
        if all(url != svc_url for _, url in candidates):
            candidates.insert(0, (f"llama-server ({svc_port})", svc_url))
    env_url = os.environ.get("LLAMA_SERVER_URL") or os.environ.get("OPENAI_BASE_URL")
    if env_url:
        candidates.insert(0, ("ENV endpoint", env_url.rstrip("/")))
    for url in extra_urls:
        clean = url.strip().rstrip("/")
        if clean and all(existing != clean for _, existing in candidates):
            candidates.insert(0, ("Custom", clean))

    seen: set[str] = set()
    active: list[DiscoveredEndpoint] = []
    for label, url in candidates:
        if url in seen:
            continue
        seen.add(url)
        models = probe_openai_endpoint(url, timeout_s=timeout_s)
        if models is not None:
            active.append(DiscoveredEndpoint(label=label, base_url=url, models=models))
    return tuple(active)


def discover_gguf_models(extra_dirs: tuple[Path, ...] = ()) -> tuple[DiscoveredGGUF, ...]:
    """Find usable ``.gguf`` model files in standard local directories."""
    roots = [
        Path("/opt/llamacpp/models"),
        Path("/opt/models"),
        Path(user_data_dir("BormoStudio")) / "models",
        Path.home() / "models",
        Path.home() / "llama.cpp" / "models",
        Path.home() / ".lmstudio" / "models",
        Path.home() / ".cache" / "huggingface" / "hub",
        *extra_dirs,
    ]
    seen: set[Path] = set()
    found: list[DiscoveredGGUF] = []
    for root in roots:
        if not root.is_dir():
            continue
        for current, dirs, files in os.walk(root):
            rel = Path(current).relative_to(root)
            if len(rel.parts) > 3:
                dirs.clear()
                continue
            dirs[:] = [d for d in dirs if not d.startswith(".") or d == ".cache"]
            for fname in files:
                lower = fname.lower()
                if not lower.endswith(".gguf"):
                    continue
                if any(lower.startswith(prefix) for prefix in SKIP_GGUF_PREFIXES):
                    continue
                full = (Path(current) / fname).resolve()
                if full in seen:
                    continue
                seen.add(full)
                try:
                    size_bytes = full.stat().st_size
                except OSError:
                    continue
                # Skip tiny dummy/vocab files (< 50 MB)
                if size_bytes < 50 * 1024 * 1024:
                    continue
                found.append(
                    DiscoveredGGUF(
                        name=fname[:-5],
                        path=full,
                        size_gb=round(size_bytes / (1024**3), 2),
                    )
                )
    found.sort(key=lambda item: (item.name.lower(), item.size_gb))
    return tuple(found)


def detect_gpu_summary() -> str:
    """Lightweight non-blocking GPU detection for onboarding status."""
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        import subprocess

        try:
            res = subprocess.run(
                [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip().splitlines()[0].strip()
        except OSError:
            pass
    return "CPU / Auto"


def discover_environment(
    extra_urls: tuple[str, ...] = (),
    extra_dirs: tuple[Path, ...] = (),
) -> DiscoveryReport:
    """Run full environment & local LLM discovery."""
    return DiscoveryReport(
        llama_server_bin=find_llama_server_binary(),
        endpoints=discover_running_endpoints(extra_urls=extra_urls),
        gguf_models=discover_gguf_models(extra_dirs=extra_dirs),
        has_ffmpeg=shutil.which("ffmpeg") is not None,
        has_ffprobe=shutil.which("ffprobe") is not None,
        gpu_name=detect_gpu_summary(),
    )
