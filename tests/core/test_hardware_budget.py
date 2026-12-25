"""Tests for cross-platform MachineProfile and dynamic ResourceBudget."""

from __future__ import annotations

from studio.core.budget import compute_budget
from studio.core.hardware import GpuDevice, GpuProcess, MachineProfile, select_best_gpu


def _gpu(
    index: int,
    name: str,
    total_mb: int,
    free_mb: int,
    *,
    vendor: str = "nvidia",
    compute_cap: str = "8.6",
    processes: tuple[GpuProcess, ...] = (),
) -> GpuDevice:
    return GpuDevice(
        index=index,
        name=name,
        vendor=vendor,
        total_vram_mb=total_mb,
        free_vram_mb=free_mb,
        compute_cap=compute_cap,
        processes=processes,
    )


def test_select_best_gpu_picks_highest_free_vram_and_respects_overrides() -> None:
    gpu0 = _gpu(0, "RTX 5060 Ti", 16311, 1600, compute_cap="12.0")
    gpu1 = _gpu(1, "RTX 3070", 8192, 7500, compute_cap="8.6")
    profile = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=16,
        total_ram_mb=32768,
        available_ram_mb=20480,
        swap_total_mb=0,
        gpus=(gpu0, gpu1),
    )

    # Without overrides: picks GPU1 because it has more free VRAM right now
    assert select_best_gpu(profile, env={}) == gpu1
    # Explicit CUDA_VISIBLE_DEVICES=0 overrides auto selection
    assert select_best_gpu(profile, env={"CUDA_VISIBLE_DEVICES": "0"}) == gpu0
    # Empty CUDA_VISIBLE_DEVICES disables GPU
    assert select_best_gpu(profile, env={"CUDA_VISIBLE_DEVICES": ""}) is None
    # Explicit preferred_index wins over env
    assert select_best_gpu(profile, preferred_index=0, env={"CUDA_VISIBLE_DEVICES": "1"}) == gpu0


def test_compute_budget_adapts_across_machine_tiers() -> None:
    # 1. Modest 8 GiB CPU-only laptop
    laptop = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=8,
        total_ram_mb=8192,
        available_ram_mb=4096,
        swap_total_mb=0,
        gpus=(),
    )
    b_laptop = compute_budget(laptop, env={})
    assert b_laptop.memory_max_mb <= 6144
    assert b_laptop.memory_high_mb < b_laptop.memory_max_mb
    assert b_laptop.workers_for("audio_decode") <= 2
    assert b_laptop.whisper_device == "cpu"
    assert b_laptop.whisper_compute_type == "int8"

    # 2. Mid-range 16 GiB PC with 8 GiB GPU (7 GiB free)
    mid_pc = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=12,
        total_ram_mb=16384,
        available_ram_mb=10240,
        swap_total_mb=0,
        gpus=(_gpu(0, "RTX 4060", 8192, 7200, compute_cap="8.9"),),
    )
    b_mid = compute_budget(mid_pc, env={})
    assert b_mid.resemble_chunk_s == 10.0
    assert b_mid.whisper_device == "cuda"
    assert b_mid.whisper_compute_type == "float16"

    # 3. 32 GiB workstation with free RTX 5060 Ti (16 GiB)
    ws = MachineProfile(
        platform="linux",
        arch="x86_64",
        cpu_logical=16,
        total_ram_mb=32768,
        available_ram_mb=22000,
        swap_total_mb=0,
        gpus=(_gpu(0, "RTX 5060 Ti", 16311, 16000, compute_cap="12.0"),),
    )
    b_ws = compute_budget(ws, env={})
    assert b_ws.resemble_chunk_s == 15.0
    assert b_ws.workers_for("audio_decode") == 4
    assert b_ws.memory_swap_max == "0"

    # 4. Apple Silicon Mac
    mac = MachineProfile(
        platform="darwin",
        arch="arm64",
        cpu_logical=10,
        total_ram_mb=32768,
        available_ram_mb=20000,
        swap_total_mb=0,
        gpus=(_gpu(0, "Apple Silicon Unified GPU", 24576, 15000, vendor="apple"),),
    )
    b_mac = compute_budget(mac, env={})
    assert b_mac.whisper_device == "mlx"
    assert b_mac.whisper_compute_type == "float16"
    assert b_mac.whisper_batch_size == 1
