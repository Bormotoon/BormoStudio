"""Dynamic resource budgeting derived from ``MachineProfile``.

Replaces static host-specific constants (hardcoded 10G/12G cgroup caps,
fixed GPU index 0, CPU-only worker counts, fixed 15s/60s diffusion chunks)
with limits computed from the actual RAM, CPU cores, and free VRAM of the
machine running BormoStudio.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from studio.core.hardware import GpuDevice, MachineProfile, probe_machine, select_best_gpu

__all__ = [
    "TASK_MEMORY_PROFILES",
    "ResourceBudget",
    "compute_budget",
    "current_budget",
]

# (estimated_ram_per_worker_mb, io_concurrency_cap)
TASK_MEMORY_PROFILES: dict[str, tuple[int, int]] = {
    "probe": (150, 8),
    "audio_decode": (900, 4),
    "ffmpeg_render": (1200, 3),
    "default": (512, 8),
}


@dataclass(frozen=True, slots=True)
class ResourceBudget:
    """Computed resource envelope for one run on the current host."""

    profile: MachineProfile
    memory_high_mb: int
    memory_max_mb: int
    memory_swap_max: str
    cpu_quota_fraction: float
    selected_gpu: GpuDevice | None
    resemble_chunk_s: float
    whisper_device: str
    whisper_compute_type: str
    whisper_batch_size: int
    safe_ram_mb: int
    cpu_cap: int

    @property
    def memory_high_arg(self) -> str:
        return f"{self.memory_high_mb}M"

    @property
    def memory_max_arg(self) -> str:
        return f"{self.memory_max_mb}M"

    def workers_for(self, kind: str = "default", *, requested: int | None = None) -> int:
        """Memory- and I/O-aware worker count for ``kind``."""
        if requested is not None and requested > 0:
            return requested
        ram_per_worker, io_cap = TASK_MEMORY_PROFILES.get(kind, TASK_MEMORY_PROFILES["default"])
        mem_cap = max(1, self.safe_ram_mb // max(1, ram_per_worker))
        return max(1, min(self.cpu_cap, mem_cap, io_cap))

    def summary_line(self) -> str:
        gpu_txt = (
            f"GPU{self.selected_gpu.index} {self.selected_gpu.name} "
            f"({self.selected_gpu.free_vram_mb / 1024:.1f}/"
            f"{self.selected_gpu.total_vram_mb / 1024:.1f} GiB free)"
            if self.selected_gpu is not None
            else "CPU"
        )
        return (
            f"{gpu_txt} • RAM cap: {self.memory_high_mb / 1024:.1f}/"
            f"{self.memory_max_mb / 1024:.1f} GiB • "
            f"Decode workers: {self.workers_for('audio_decode')} • "
            f"Resemble chunk: {self.resemble_chunk_s:.0f}s"
        )


def _clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _resemble_chunk_for_gpu(gpu: GpuDevice | None) -> float:
    if gpu is None or gpu.vendor != "nvidia":
        return 10.0
    free_mb = gpu.free_vram_mb
    if free_mb >= 12000:
        return 15.0
    if free_mb >= 6000:
        return 10.0
    if free_mb >= 4000:
        return 6.0
    return 4.0


def _whisper_defaults_for_gpu(gpu: GpuDevice | None) -> tuple[str, str, int]:
    if gpu is None:
        return ("cpu", "int8", 1)
    if gpu.vendor == "apple":
        return ("mlx", "float16", 1)
    if gpu.vendor == "nvidia":
        free_mb = gpu.free_vram_mb
        if free_mb >= 6000:
            return ("cuda", "float16", 16)
        if free_mb >= 3500:
            return ("cuda", "int8_float16", 8)
        if free_mb >= 2000:
            return ("cuda", "int8", 4)
    return ("cpu", "int8", 1)


def compute_budget(
    profile: MachineProfile,
    *,
    preferred_gpu: int | None = None,
    env: Mapping[str, str] | None = None,
) -> ResourceBudget:
    """Derive safe RAM caps, worker concurrency, GPU selection, and ML batch/chunk sizes."""
    # Leave headroom for OS + desktop apps (at least 4 GiB on >= 12 GiB hosts,
    # or 25% of total RAM on smaller machines).
    os_reserve_mb = 4096 if profile.total_ram_mb >= 12288 else max(1536, profile.total_ram_mb // 4)
    hard_ceiling_mb = max(2048, profile.total_ram_mb - os_reserve_mb)
    # Never budget more than 75% of currently available RAM unless that drops below 2 GiB.
    avail_budget_mb = max(2048, int(profile.available_ram_mb * 0.75))
    memory_max_mb = _clamp_int(avail_budget_mb, 2048, hard_ceiling_mb)
    memory_high_mb = max(1536, int(memory_max_mb * 0.85))
    # Safe working RAM for parallel workers is 50% of memory_high to leave room
    # for the parent process, Python runtime, and OS page cache.
    safe_ram_mb = max(1024, int(memory_high_mb * 0.50))

    cpu_cap = max(1, (profile.cpu_logical * 3) // 4)
    cpu_quota_fraction = 0.50 if profile.cpu_logical >= 8 else 0.75

    selected_gpu = select_best_gpu(profile, preferred_index=preferred_gpu, env=env)
    resemble_chunk_s = _resemble_chunk_for_gpu(selected_gpu)
    w_device, w_compute, w_batch = _whisper_defaults_for_gpu(selected_gpu)

    return ResourceBudget(
        profile=profile,
        memory_high_mb=memory_high_mb,
        memory_max_mb=memory_max_mb,
        memory_swap_max="0",
        cpu_quota_fraction=cpu_quota_fraction,
        selected_gpu=selected_gpu,
        resemble_chunk_s=resemble_chunk_s,
        whisper_device=w_device,
        whisper_compute_type=w_compute,
        whisper_batch_size=w_batch,
        safe_ram_mb=safe_ram_mb,
        cpu_cap=cpu_cap,
    )


def current_budget(
    *,
    disk_path: Path | None = None,
    preferred_gpu: int | None = None,
    env: Mapping[str, str] | None = None,
) -> ResourceBudget:
    """Convenience helper: probe the current host and return its ``ResourceBudget``."""
    return compute_budget(probe_machine(disk_path=disk_path), preferred_gpu=preferred_gpu, env=env)
