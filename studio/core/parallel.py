"""Memory- and CPU-aware worker counts for parallel pipeline stages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from studio.core.budget import ResourceBudget


def cpu_workers(
    settings: dict[str, Any],
    *,
    kind: str = "default",
    budget: ResourceBudget | None = None,
) -> int:
    """Return ``compute.cpu_workers`` when explicitly set, or a RAM-safe auto count.

    ``kind`` selects the per-worker RAM and I/O concurrency profile from
    ``studio.core.budget.TASK_MEMORY_PROFILES`` (e.g. ``"probe"``,
    ``"audio_decode"``, ``"ffmpeg_render"``, ``"default"``).
    """
    compute = settings.get("compute", {}) if isinstance(settings, dict) else {}
    value = compute.get("cpu_workers", 0) if isinstance(compute, dict) else 0
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    if budget is None:
        from studio.core.budget import current_budget

        budget = current_budget()
    return budget.workers_for(kind)
