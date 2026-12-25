"""Cross-platform machine hardware inventory (CPU, RAM, disk, and all GPUs).

Lightweight and zero-dependency (stdlib + optional ``nvidia-smi`` / OS queries)
so it can run during startup, preflight, and worker budgeting without importing
PyTorch, CTranslate2, or any ML runtime.
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "GpuDevice",
    "GpuProcess",
    "MachineProfile",
    "probe_gpus",
    "probe_machine",
    "probe_nvidia_gpus",
    "read_disk_free_mb",
    "read_memory_mb",
    "select_best_gpu",
]


@dataclass(frozen=True, slots=True)
class GpuProcess:
    """One compute process currently holding VRAM on a GPU."""

    pid: int
    name: str
    used_vram_mb: int
    gpu_uuid: str = ""


@dataclass(frozen=True, slots=True)
class GpuDevice:
    """Snapshot of one GPU device in PCI bus order."""

    index: int
    name: str
    vendor: str  # "nvidia", "apple", "amd", "other"
    total_vram_mb: int
    free_vram_mb: int
    pci_bus_id: str = ""
    uuid: str = ""
    compute_cap: str = ""
    processes: tuple[GpuProcess, ...] = ()

    @property
    def used_vram_mb(self) -> int:
        return max(0, self.total_vram_mb - self.free_vram_mb)

    @property
    def compute_cap_tuple(self) -> tuple[int, int]:
        parts = self.compute_cap.split(".")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return (int(parts[0]), int(parts[1]))
        return (0, 0)


@dataclass(frozen=True, slots=True)
class MachineProfile:
    """Point-in-time hardware snapshot of the current host."""

    platform: str
    arch: str
    cpu_logical: int
    total_ram_mb: int
    available_ram_mb: int
    swap_total_mb: int
    gpus: tuple[GpuDevice, ...] = ()
    disk_free_mb: int | None = None
    disk_path: str | None = None

    def summary_line(self) -> str:
        gpu_part = (
            ", ".join(
                f"GPU{g.index} {g.name} ({g.free_vram_mb}/{g.total_vram_mb} MiB free)"
                for g in self.gpus
            )
            if self.gpus
            else "CPU-only"
        )
        disk_part = (
            f" • Disk: {self.disk_free_mb / 1024:.1f} GiB free"
            if self.disk_free_mb is not None
            else ""
        )
        return (
            f"CPU: {self.cpu_logical}T • "
            f"RAM: {self.available_ram_mb / 1024:.1f}/{self.total_ram_mb / 1024:.1f} GiB free • "
            f"{gpu_part}{disk_part}"
        )


def _read_linux_meminfo() -> tuple[int, int, int] | None:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None
    values: dict[str, int] = {}
    try:
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            tokens = rest.strip().split()
            if tokens and tokens[0].isdigit():
                values[key.strip()] = int(tokens[0])  # KiB
    except OSError:
        return None
    total_kib = values.get("MemTotal")
    if not total_kib:
        return None
    avail_kib = values.get("MemAvailable", values.get("MemFree", total_kib // 2))
    swap_kib = values.get("SwapTotal", 0)
    return (total_kib // 1024, avail_kib // 1024, swap_kib // 1024)


def _read_macos_memory() -> tuple[int, int, int] | None:
    try:
        total_out = subprocess.run(
            ["sysctl", "-n", "hw.memsize"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        total_bytes = int(total_out.stdout.strip())
        total_mb = max(1, total_bytes // (1024 * 1024))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    avail_mb = total_mb // 2
    try:
        vm_out = subprocess.run(
            ["vm_stat"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        page_size = 4096
        free_pages = 0
        for line in vm_out.stdout.splitlines():
            if "page size of" in line:
                for tok in line.split():
                    if tok.isdigit():
                        page_size = int(tok)
                        break
            elif line.startswith(("Pages free:", "Pages inactive:", "Pages speculative:")):
                num = line.split(":", 1)[1].strip().rstrip(".")
                if num.isdigit():
                    free_pages += int(num)
        if free_pages > 0:
            avail_mb = min(total_mb, (free_pages * page_size) // (1024 * 1024))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return (total_mb, avail_mb, 0)


def _read_windows_memory() -> tuple[int, int, int] | None:
    if os.name != "nt":
        return None

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    try:
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        kernel32 = getattr(ctypes, "windll").kernel32  # noqa: B009
        if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total_mb = int(status.ullTotalPhys // (1024 * 1024))
            avail_mb = int(status.ullAvailPhys // (1024 * 1024))
            swap_mb = max(0, int((status.ullTotalPageFile - status.ullTotalPhys) // (1024 * 1024)))
            return (total_mb, avail_mb, swap_mb)
    except (AttributeError, OSError):
        return None
    return None


def read_memory_mb() -> tuple[int, int, int]:
    """Return ``(total_ram_mb, available_ram_mb, swap_total_mb)``."""
    if sys.platform.startswith("linux"):
        parsed = _read_linux_meminfo()
        if parsed is not None:
            return parsed
    elif sys.platform == "darwin":
        parsed = _read_macos_memory()
        if parsed is not None:
            return parsed
    elif os.name == "nt":
        parsed = _read_windows_memory()
        if parsed is not None:
            return parsed
    return (8192, 4096, 0)


def read_disk_free_mb(path: Path | None) -> int | None:
    """Return free disk space in MiB for ``path`` (or its nearest existing ancestor)."""
    if path is None:
        return None
    candidate = path.expanduser()
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            return None
        candidate = parent
    try:
        return int(shutil.disk_usage(candidate).free // (1024 * 1024))
    except OSError:
        return None


def _parse_int(text: str, default: int = 0) -> int:
    cleaned = text.strip()
    try:
        return int(float(cleaned))
    except ValueError:
        return default


def probe_nvidia_gpus(*, timeout_s: float = 5.0) -> tuple[GpuDevice, ...]:
    """Query all NVIDIA GPUs via ``nvidia-smi``, ordered by ``pci.bus_id``."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return ()
    try:
        gpu_res = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=index,uuid,name,pci.bus_id,memory.total,memory.free,compute_cap",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if gpu_res.returncode != 0 or not gpu_res.stdout.strip():
        return ()

    procs_by_uuid: dict[str, list[GpuProcess]] = {}
    try:
        app_res = subprocess.run(
            [
                nvidia_smi,
                "--query-compute-apps=gpu_uuid,pid,process_name,used_memory",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if app_res.returncode == 0:
            for line in app_res.stdout.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 4:
                    continue
                gpu_uuid, pid_s, proc_name, mem_s = parts[0], parts[1], parts[2], parts[3]
                if not pid_s.isdigit():
                    continue
                procs_by_uuid.setdefault(gpu_uuid, []).append(
                    GpuProcess(
                        pid=int(pid_s),
                        name=Path(proc_name).name or proc_name,
                        used_vram_mb=_parse_int(mem_s),
                        gpu_uuid=gpu_uuid,
                    )
                )
    except (OSError, subprocess.SubprocessError):
        pass

    raw_rows: list[tuple[str, str, str, int, int, str]] = []
    for line in gpu_res.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 7:
            continue
        _idx, uuid, name, pci_bus_id, total_s, free_s, compute_cap = parts[:7]
        raw_rows.append(
            (
                pci_bus_id,
                uuid,
                name,
                _parse_int(total_s),
                _parse_int(free_s),
                compute_cap,
            )
        )

    # Sort by PCI bus ID so device index 0, 1, ... matches CUDA_DEVICE_ORDER=PCI_BUS_ID.
    raw_rows.sort(key=lambda row: row[0].lower())
    devices: list[GpuDevice] = []
    for pci_index, (pci_bus_id, uuid, name, total_mb, free_mb, compute_cap) in enumerate(raw_rows):
        devices.append(
            GpuDevice(
                index=pci_index,
                name=name,
                vendor="nvidia",
                total_vram_mb=total_mb,
                free_vram_mb=free_mb,
                pci_bus_id=pci_bus_id,
                uuid=uuid,
                compute_cap=compute_cap,
                processes=tuple(procs_by_uuid.get(uuid, ())),
            )
        )
    return tuple(devices)


def probe_gpus(
    total_ram_mb: int | None = None,
    available_ram_mb: int | None = None,
) -> tuple[GpuDevice, ...]:
    """Detect available compute GPUs (NVIDIA CUDA or Apple Silicon unified GPU)."""
    nvidia = probe_nvidia_gpus()
    if nvidia:
        return nvidia
    if sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        if total_ram_mb is None or available_ram_mb is None:
            total_ram_mb, available_ram_mb, _ = read_memory_mb()
        return (
            GpuDevice(
                index=0,
                name="Apple Silicon Unified GPU",
                vendor="apple",
                total_vram_mb=int(total_ram_mb * 0.75),
                free_vram_mb=int(available_ram_mb * 0.75),
            ),
        )
    return ()


def probe_machine(disk_path: Path | None = None) -> MachineProfile:
    """Return a fresh ``MachineProfile`` for the current host."""
    total_ram_mb, available_ram_mb, swap_total_mb = read_memory_mb()
    gpus = probe_gpus(total_ram_mb=total_ram_mb, available_ram_mb=available_ram_mb)
    disk_free_mb = read_disk_free_mb(disk_path)
    return MachineProfile(
        platform=sys.platform,
        arch=platform.machine(),
        cpu_logical=max(1, os.cpu_count() or 1),
        total_ram_mb=total_ram_mb,
        available_ram_mb=available_ram_mb,
        swap_total_mb=swap_total_mb,
        gpus=gpus,
        disk_free_mb=disk_free_mb,
        disk_path=str(disk_path) if disk_path is not None else None,
    )


def select_best_gpu(
    profile: MachineProfile,
    *,
    preferred_index: int | None = None,
    env: Mapping[str, str] | None = None,
) -> GpuDevice | None:
    """Choose the best GPU for compute work, respecting explicit user overrides.

    Priority:
    1. Explicit ``preferred_index`` if present in ``profile.gpus``.
    2. Explicit ``CUDA_VISIBLE_DEVICES`` in ``env`` (empty string / ``-1`` -> None).
    3. Otherwise, the GPU with the most ``free_vram_mb`` (ties broken by
       ``total_vram_mb``, newer ``compute_cap``, then lower PCI index).
    """
    if not profile.gpus:
        return None
    by_index = {gpu.index: gpu for gpu in profile.gpus}
    if preferred_index is not None:
        return by_index.get(preferred_index)

    effective_env = os.environ if env is None else env
    raw_visible = effective_env.get("CUDA_VISIBLE_DEVICES")
    if raw_visible is not None:
        stripped = raw_visible.strip()
        if not stripped or stripped == "-1":
            return None
        first = stripped.split(",")[0].strip()
        if first.isdigit() and int(first) in by_index:
            return by_index[int(first)]
        for gpu in profile.gpus:
            if gpu.uuid and gpu.uuid == first:
                return gpu

    return max(
        profile.gpus,
        key=lambda g: (
            g.free_vram_mb,
            g.total_vram_mb,
            g.compute_cap_tuple,
            -g.index,
        ),
    )
