"""Running long external processes without holding their output in memory.

``subprocess.run(capture_output=True)`` buffers the child's ENTIRE stdout and
stderr in the parent's memory. That is fine for ``ffprobe -version`` and wrong
for the ML backends: a separator or enhancement pass over a whole shoot runs
for tens of minutes and prints a progress line per chunk, so the parent
accumulates megabytes of text it will use at most the last few hundred bytes of
— while the machine is already under memory pressure from the model itself.

``run_logged`` streams both streams to files on disk instead and returns a
bounded tail of each. Memory use is constant regardless of how chatty or
long-running the child is, and the FULL log is still on disk for as long as the
caller's directory lives, which is more than the old behaviour offered: it kept
everything in RAM and then discarded all but the slice used in an error
message.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "ProcResult",
    "attach_windows_memory_limit",
    "child_death_and_nice_preexec",
    "cpu_quota_command",
    "gpu_device_env",
    "low_io_priority_command",
    "run_logged",
    "stop_systemd_scope",
    "terminate_process_tree",
]

_PR_SET_PDEATHSIG = 1


def child_death_and_nice_preexec(*, nice_delta: int = 10) -> Callable[[], None] | None:
    """Return a POSIX ``preexec_fn`` that ties child lifetime to parent and lowers CPU priority.

    On Linux, ``PR_SET_PDEATHSIG(SIGTERM)`` ensures the kernel delivers ``SIGTERM``
    to the child if the parent dies unexpectedly (even on ``SIGKILL`` or desktop
    session restart). ``os.nice`` keeps heavy media/ML workers from starving an
    interactive desktop.
    """
    if os.name == "nt":
        return None
    is_linux = sys.platform.startswith("linux")

    def _preexec() -> None:
        if is_linux:
            with contextlib.suppress(OSError, AttributeError):
                libc = ctypes.CDLL("libc.so.6", use_errno=True)
                libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
        if nice_delta > 0:
            with contextlib.suppress(OSError):
                os.nice(nice_delta)

    return _preexec


def low_io_priority_command(cmd: Sequence[str]) -> list[str]:
    """Prefix ``cmd`` with ``ionice -c 2 -n 7`` on Linux when available."""
    args = list(cmd)
    if sys.platform.startswith("linux"):
        ionice = shutil.which("ionice")
        if ionice:
            return [ionice, "-c", "2", "-n", "7", *args]
    return args


@functools.lru_cache(maxsize=1)
def _systemd_user_scope_available() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    systemd_run = shutil.which("systemd-run")
    if not systemd_run:
        return False
    try:
        res = subprocess.run(
            [systemd_run, "--user", "--scope", "--quiet", "-p", "CPUQuota=100%", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def cpu_quota_command(
    cmd: Sequence[str],
    *,
    fraction: float | None = None,
    memory_high: str | None = None,
    memory_max: str | None = None,
    memory_swap_max: str = "0",
    unit_name: str | None = None,
) -> list[str]:
    """Wrap ``cmd`` in a Linux user systemd scope capping CPU, I/O weight, and RAM.

    When ``memory_high``, ``memory_max``, or ``fraction`` are omitted, they are
    computed dynamically from ``studio.core.budget.current_budget()`` based on
    the host's actual total and available RAM so the same binary adapts safely
    from an 8 GiB laptop to a 128 GiB workstation.
    """
    args = list(cmd)
    if not _systemd_user_scope_available():
        return args
    systemd_run = shutil.which("systemd-run")
    if not systemd_run:
        return args
    if memory_high is None or memory_max is None or fraction is None:
        from studio.core.budget import current_budget

        budget = current_budget()
        if memory_high is None:
            memory_high = budget.memory_high_arg
        if memory_max is None:
            memory_max = budget.memory_max_arg
        if fraction is None:
            fraction = budget.cpu_quota_fraction
    cores = os.cpu_count() or 2
    quota_pct = max(100, int(round(cores * 100 * max(0.25, min(0.75, fraction)))))
    prefix = [
        systemd_run,
        "--user",
        "--scope",
        "--quiet",
    ]
    if unit_name:
        prefix.append(f"--unit={unit_name}")
    prefix.extend(
        [
            "-p",
            f"CPUQuota={quota_pct}%",
            "-p",
            "CPUWeight=20",
            "-p",
            "IOWeight=20",
            "-p",
            f"MemoryHigh={memory_high}",
            "-p",
            f"MemoryMax={memory_max}",
            "-p",
            f"MemorySwapMax={memory_swap_max}",
        ]
    )
    return [*prefix, *args]


def stop_systemd_scope(unit_name: str | None, *, timeout: float = 5.0) -> None:
    """Stop a user systemd scope created by ``cpu_quota_command``, if still active."""
    if not unit_name or not sys.platform.startswith("linux"):
        return
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [systemctl, "--user", "stop", unit_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )


def gpu_device_env(
    base_env: dict[str, str] | None = None,
    *,
    gpu_index: int | None = None,
    device_spec: str | None = None,
) -> dict[str, str]:
    """Return env pinned to the chosen or best GPU (PCI_BUS_ID order) with NVIDIA CUDA libs.

    Priority:
    1. Explicit ``device_spec``: ``"cpu"`` hides CUDA devices (``CUDA_VISIBLE_DEVICES=""``);
       a non-negative integer string (``"0"``, ``"1"``, ...) pins that PCI-ordered GPU;
       ``"auto"`` or empty falls through to automatic selection.
    2. Explicit ``gpu_index`` (``-1`` for CPU, non-negative int for that PCI-ordered GPU).
    3. Existing ``CUDA_VISIBLE_DEVICES`` in ``base_env`` / ``os.environ`` (preserved).
    4. Otherwise, the GPU with the most free VRAM reported by ``studio.core.hardware``.
    """
    env = dict(os.environ if base_env is None else base_env)
    env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    spec = (device_spec or "").strip().lower()
    if spec == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
    elif spec.isdigit():
        env["CUDA_VISIBLE_DEVICES"] = spec
    elif gpu_index is not None:
        env["CUDA_VISIBLE_DEVICES"] = "" if gpu_index < 0 else str(gpu_index)
    elif "CUDA_VISIBLE_DEVICES" not in env:
        selected = "0"
        with contextlib.suppress(Exception):
            from studio.core.arbiter import arbiter_active
            from studio.core.hardware import probe_machine, select_best_gpu

            if not arbiter_active():
                best = select_best_gpu(probe_machine(), env=env)
                if best is not None and best.vendor == "nvidia":
                    selected = str(best.index)
        env["CUDA_VISIBLE_DEVICES"] = selected
    if sys.platform.startswith("linux"):
        extra_dirs: list[str] = []
        for root in sys.path:
            nvidia_root = Path(root) / "nvidia"
            if nvidia_root.is_dir():
                for lib_dir in sorted(nvidia_root.glob("*/lib")):
                    if lib_dir.is_dir():
                        extra_dirs.append(str(lib_dir))
        if extra_dirs:
            existing = env.get("LD_LIBRARY_PATH", "")
            parts = [p for p in existing.split(":") if p]
            merged = list(dict.fromkeys([*extra_dirs, *parts]))
            env["LD_LIBRARY_PATH"] = ":".join(merged)
    return env


def attach_windows_memory_limit(
    process: subprocess.Popen[Any],
    memory_max_mb: int,
) -> int | None:
    """Attach a Win32 Job Object capping ``process`` RAM and killing descendants on close.

    Returns the Job Object handle on Windows (keep it alive for the lifetime of
    ``process``), or ``None`` on POSIX / if Win32 API calls fail.
    """
    if os.name != "nt" or memory_max_mb <= 0:
        return None
    try:
        kernel32 = getattr(ctypes, "windll").kernel32  # noqa: B009
        job = int(kernel32.CreateJobObjectW(None, None))
        if not job:
            return None

        class _IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimit),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _ExtendedLimit()
        # JOB_OBJECT_LIMIT_JOB_MEMORY (0x800) | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)
        info.BasicLimitInformation.LimitFlags = 0x0800 | 0x2000
        info.JobMemoryLimit = int(memory_max_mb) * 1024 * 1024
        # JobObjectExtendedLimitInformation = 9
        ok_set = kernel32.SetInformationJobObject(
            ctypes.c_void_p(job), 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        proc_handle = getattr(process, "_handle", None)
        if ok_set and proc_handle:
            if kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job), ctypes.c_void_p(int(proc_handle))
            ):
                return job
        kernel32.CloseHandle(ctypes.c_void_p(job))
    except Exception:
        return None
    return None


def terminate_process_tree(process: subprocess.Popen[Any], grace_s: float = 5.0) -> None:
    """Terminate ``process`` and its entire POSIX process group, escalating to SIGKILL."""
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(OSError):
            process.terminate()
        if process.poll() is not None:
            return
    try:
        process.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(OSError):
                process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2.0)

# How much of each stream to keep in memory. Errors are explained by the END of
# a log (the traceback, the last failing file), not its beginning.
DEFAULT_TAIL_BYTES = 64 * 1024


class ProcResult:
    """A finished process: exit code, bounded output tails, and log paths."""

    def __init__(
        self,
        returncode: int,
        stdout: str,
        stderr: str,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.stdout_path = stdout_path
        self.stderr_path = stderr_path


def _tail(path: Path, limit: int) -> str:
    """The last ``limit`` bytes of ``path``, decoded leniently."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > limit:
                fh.seek(size - limit)
            data = fh.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def run_logged(
    cmd: Sequence[str],
    *,
    timeout: float,
    log_dir: Path | None = None,
    tail_bytes: int = DEFAULT_TAIL_BYTES,
    keep_logs: bool = False,
    env: dict[str, str] | None = None,
    on_stdout_line: Callable[[str], None] | None = None,
) -> ProcResult:
    """Run ``cmd`` with its output streamed to disk; return a bounded tail.

    ``timeout`` is honoured exactly as ``subprocess.run``'s is, and the same
    ``subprocess.TimeoutExpired`` is raised — callers normalise it into a
    ``RuntimeError`` so an optional stage can degrade rather than take the run
    down with it.

    When ``on_stdout_line`` is supplied, stdout is read line-by-line while still
    mirroring every byte to the on-disk log file so callers can forward live
    progress without buffering the full output in RAM.
    """
    workdir = log_dir or Path(tempfile.mkdtemp(prefix="ws_proclog_"))
    workdir.mkdir(parents=True, exist_ok=True)
    fd_out, out_name = tempfile.mkstemp(dir=workdir, prefix="stdout_", suffix=".log")
    fd_err, err_name = tempfile.mkstemp(dir=workdir, prefix="stderr_", suffix=".log")
    out_path, err_path = Path(out_name), Path(err_name)
    try:
        with os.fdopen(fd_out, "wb") as out_fh, os.fdopen(fd_err, "wb") as err_fh:
            if on_stdout_line is None:
                completed = subprocess.run(  # noqa: S603 - argv list, never a shell
                    list(cmd),
                    stdout=out_fh,
                    stderr=err_fh,
                    timeout=timeout,
                    check=False,
                    env=env,
                )
                returncode = completed.returncode
            else:
                proc = subprocess.Popen(  # noqa: S603 - argv list, never a shell
                    list(cmd),
                    stdout=subprocess.PIPE,
                    stderr=err_fh,
                    env=env,
                    start_new_session=os.name != "nt",
                )
                deadline = time.monotonic() + timeout
                assert proc.stdout is not None
                try:
                    for raw_line in proc.stdout:
                        out_fh.write(raw_line)
                        out_fh.flush()
                        with contextlib.suppress(Exception):
                            decoded = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                            on_stdout_line(decoded)
                        if time.monotonic() > deadline:
                            terminate_process_tree(proc, grace_s=2.0)
                            raise subprocess.TimeoutExpired(list(cmd), timeout)
                    remaining = max(0.1, deadline - time.monotonic())
                    returncode = proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    terminate_process_tree(proc, grace_s=2.0)
                    raise
        return ProcResult(
            returncode,
            _tail(out_path, tail_bytes),
            _tail(err_path, tail_bytes),
            out_path if keep_logs else None,
            err_path if keep_logs else None,
        )
    finally:
        if not keep_logs:
            for path in (out_path, err_path):
                with contextlib.suppress(OSError):
                    path.unlink()
            if log_dir is None:
                with contextlib.suppress(OSError):
                    workdir.rmdir()
