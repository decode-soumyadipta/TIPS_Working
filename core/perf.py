"""
TIPS Performance & Hardware Management
======================================

One place that answers three questions the rest of the plugin keeps asking:

* How much memory may this operation use?
* How many threads may it use?
* How big a piece of a raster may it read at once?

Why this matters
----------------
The plugin is built for modest hardware processing potentially hundreds of
thermal scenes. The two ways a desktop GIS becomes unresponsive are (1) reading
a whole raster into RAM until the machine swaps, and (2) letting a background
worker take every core and every byte of the shared GDAL block cache while the
main thread is still trying to draw the map. Both are avoided by budgeting up
front instead of reacting after the fact.

Everything degrades safely: if hardware cannot be interrogated, conservative
defaults are used rather than optimistic ones.
"""

from __future__ import annotations

import ctypes
import math
import os
import sys
from typing import Dict, Optional, Tuple

try:
    from osgeo import gdal
except ImportError:  # pragma: no cover
    gdal = None


# Fraction of *available* RAM a single background operation may budget for its
# own arrays. Deliberately below half: QGIS itself, the render cache and any
# other queued operation all draw on the same pool.
ARRAY_BUDGET_FRACTION = 0.35

# Fraction of available RAM given to GDAL's shared block cache. The cache is
# shared with the map canvas, so a worker that grows it without limit starves
# rendering -- the exact cause of a frozen-looking window during a heavy read.
GDAL_CACHE_FRACTION = 0.12
GDAL_CACHE_MIN = 64 * 1024 * 1024
GDAL_CACHE_MAX = 768 * 1024 * 1024

# A worker leaves at least this many cores for the GUI thread and the OS.
RESERVED_CORES = 1

_configured = False


# ─────────────────────────────────────────────────────────────────────────────
# Hardware interrogation
# ─────────────────────────────────────────────────────────────────────────────

def _windows_memory() -> Optional[Tuple[int, int]]:
    class _MemStat(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = _MemStat()
    stat.dwLength = ctypes.sizeof(_MemStat)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return None
    return int(stat.ullTotalPhys), int(stat.ullAvailPhys)


def _posix_memory() -> Optional[Tuple[int, int]]:
    try:
        total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, AttributeError, OSError):
        return None
    avail = total // 2
    try:
        with open("/proc/meminfo", "r") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) * 1024
                    break
    except (IOError, OSError, ValueError, IndexError):
        pass
    return int(total), int(avail)


def memory_status() -> Dict[str, int]:
    """Total and currently available physical memory in bytes.

    Falls back to a deliberately small assumption (4 GB total, 1.5 GB free) if
    the platform cannot be interrogated, so budgets stay safe on unknown hosts.
    """
    mem = None
    try:
        mem = _windows_memory() if sys.platform.startswith("win") else _posix_memory()
    except Exception:
        mem = None
    if not mem or mem[0] <= 0:
        mem = (4 * 1024 ** 3, 1536 * 1024 ** 2)
    return {"total": mem[0], "available": mem[1]}


def cpu_count() -> int:
    try:
        n = os.cpu_count() or 1
    except Exception:
        n = 1
    return max(1, int(n))


def worker_threads(maximum: Optional[int] = None) -> int:
    """Threads a background operation may use, always leaving the GUI a core."""
    n = max(1, cpu_count() - RESERVED_CORES)
    if maximum:
        n = min(n, int(maximum))
    return n


def gpu_available() -> bool:
    """True when a CUDA device is both present and selected by the user.

    Delegates entirely to the device layer so there is exactly one definition
    of "the GPU is in use" in the plugin.
    """
    try:
        try:
            from .gpu_utils import is_gpu_active
        except (ImportError, ValueError):
            from core.gpu_utils import is_gpu_active
        return bool(is_gpu_active())
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Budgets
# ─────────────────────────────────────────────────────────────────────────────

def array_budget_bytes() -> int:
    """Bytes a single operation may spend on in-memory arrays."""
    avail = memory_status()["available"]
    return max(64 * 1024 * 1024, int(avail * ARRAY_BUDGET_FRACTION))


def fits_in_memory(width: int, height: int, n_arrays: int = 3, itemsize: int = 8) -> bool:
    """Whether a full-raster read of this size is within the array budget.

    ``n_arrays`` is how many arrays of that shape the algorithm holds at once
    (a read plus a smoothed copy plus a result is the common case).
    """
    need = int(width) * int(height) * int(n_arrays) * int(itemsize)
    return need <= array_budget_bytes()


def block_rows(width: int, n_arrays: int = 3, itemsize: int = 8, minimum: int = 64,
               maximum: int = 4096) -> int:
    """Rows to process per strip so a streaming operation stays inside budget."""
    per_row = max(1, int(width) * int(n_arrays) * int(itemsize))
    rows = int(array_budget_bytes() // per_row)
    return int(max(minimum, min(maximum, rows)))


def decimation_step(width: int, height: int, max_cells: int) -> int:
    """Integer decimation factor bringing the larger dimension under ``max_cells``."""
    longest = max(int(width), int(height))
    if longest <= max_cells or max_cells <= 0:
        return 1
    return int(math.ceil(longest / float(max_cells)))


# ─────────────────────────────────────────────────────────────────────────────
# Global configuration
# ─────────────────────────────────────────────────────────────────────────────

def configure(force: bool = False) -> Dict[str, object]:
    """Applies GDAL and thread settings appropriate to this machine.

    Safe to call repeatedly; the work is done once unless ``force`` is set.
    Called by the dock at start-up and by every long-running job, so a job
    launched outside the GUI (the command-line entry points) is configured too.
    """
    global _configured
    if _configured and not force:
        return status()

    avail = memory_status()["available"]
    cache = int(min(GDAL_CACHE_MAX, max(GDAL_CACHE_MIN, avail * GDAL_CACHE_FRACTION)))
    threads = worker_threads()

    if gdal is not None:
        try:
            gdal.SetCacheMax(cache)
            # Warping and compression honour these; capping them is what keeps a
            # background read from monopolising every core.
            gdal.SetConfigOption("GDAL_NUM_THREADS", str(threads))
            gdal.SetConfigOption("GDAL_SWATH_SIZE", str(max(16 * 1024 * 1024, cache // 4)))
            # Overviews make downsampled reads near-instant; use them whenever
            # a caller asks for fewer pixels than the raster has.
            gdal.SetConfigOption("GDAL_FORCE_CACHING", "NO")
            gdal.SetConfigOption("VRT_SHARED_SOURCE", "0")
            # Sidecar discovery on network paths is a common source of stalls.
            gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
        except Exception:
            pass

    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, str(threads))

    _configured = True
    return status()


def status() -> Dict[str, object]:
    """Human-readable summary of the active budget, for the log panel."""
    mem = memory_status()
    return {
        "cores": cpu_count(),
        "worker_threads": worker_threads(),
        "ram_total_gb": round(mem["total"] / float(1024 ** 3), 1),
        "ram_available_gb": round(mem["available"] / float(1024 ** 3), 1),
        "gdal_cache_mb": int(gdal.GetCacheMax() / (1024 * 1024)) if gdal is not None else 0,
        "gpu": gpu_available(),
    }


def summary_line() -> str:
    s = status()
    return ("{} cores ({} for work), {} GB RAM free of {} GB, GDAL cache {} MB, "
            "compute: {}".format(s["cores"], s["worker_threads"], s["ram_available_gb"],
                                 s["ram_total_gb"], s["gdal_cache_mb"],
                                 "GPU + CPU" if s["gpu"] else "CPU"))
