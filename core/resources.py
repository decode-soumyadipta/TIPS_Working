"""Memory awareness for large rasters.

Heavy tools estimate what they need *before* reading anything. Scenes that fit
comfortably in RAM are processed in memory as before. Larger scenes are
processed in tiles by the tools that support it, and tools that cannot tile
stop early with a clear message instead of exhausting memory.
"""
import os
import subprocess
import sys

# Peak bytes per pixel measured for the whole-array implementations (float64 work arrays).
BYTES_PER_PIXEL = {
    "hotspot": 105, "gradient": 100, "change": 80, "trend": 90, "anomaly": 60,
    "activity": 65, "zonal": 40, "vectorize": 40, "radiometry": 60, "default": 60,
}
SAFETY = 0.55        # use at most this share of the memory that is free right now


class LargeScene(ValueError):
    """Raised when a scene cannot be processed with the memory that is available."""


def total_memory():
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        pass
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("l", ctypes.c_ulong), ("m", ctypes.c_ulong), ("tp", ctypes.c_ulonglong),
                        ("ap", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                        ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
        s = MS(); s.l = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
        return int(s.tp)
    except Exception:
        return 8 * 1024 ** 3


def available_memory():
    """Bytes that can be used now (free + reclaimable cache)."""
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:
        pass
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=3).stdout
            page = 4096
            for line in out.splitlines():
                if "page size of" in line:
                    page = int(line.split("page size of")[1].split()[0])
            pages = {}
            for line in out.splitlines()[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    v = v.strip().rstrip(".")
                    if v.isdigit():
                        pages[k.strip()] = int(v)
            free = pages.get("Pages free", 0) + pages.get("Pages inactive", 0) + pages.get("Pages speculative", 0) \
                + pages.get("Pages purgeable", 0)
            if free:
                return free * page
        elif sys.platform.startswith("linux"):
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) * 1024
        elif sys.platform.startswith("win"):
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("m", ctypes.c_ulong), ("tp", ctypes.c_ulonglong),
                            ("ap", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                            ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
            s = MS(); s.l = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
            return int(s.ap)
    except Exception:
        pass
    return int(total_memory() * 0.5)


def pixel_count(path):
    from osgeo import gdal
    ds = gdal.Open(path)
    if ds is None:
        return 0
    n = ds.RasterXSize * ds.RasterYSize
    ds = None
    return n


def estimate_bytes(path, tool, factor=1.0):
    return int(pixel_count(path) * BYTES_PER_PIXEL.get(tool, BYTES_PER_PIXEL["default"]) * factor + 300 * 1024 ** 2)


def fits_in_memory(path, tool):
    return estimate_bytes(path, tool) <= SAFETY * available_memory()


def gb(n):
    return "{:.1f} GB".format(n / 1024 ** 3)


def require_memory(path, tool, label, advice=None, factor=1.0):
    """Stop early, with a clear message, when a whole-scene tool cannot fit in memory."""
    need, have = estimate_bytes(path, tool, factor), available_memory()
    if need <= SAFETY * have:
        return
    px = pixel_count(path)
    raise LargeScene(
        "{} needs about {} of memory for this {:,}-pixel scene and about {} is free, so it was not started "
        "(nothing was changed). {}".format(
            label, gb(need), px, gb(have),
            advice or "Use Extract by Mask to cut the area you need, or Aggregate to a coarser cell size, "
                      "then run it again."))
