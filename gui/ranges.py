"""Full-resolution band statistics and continuous legends for derived layers."""
import os
from functools import lru_cache
from types import SimpleNamespace
import numpy as np
from qgis.core import (QgsRasterBandStats, QgsColorRampShader, QgsContrastEnhancement,
                       QgsSingleBandGrayRenderer, QgsSingleBandPseudoColorRenderer)
try:
    from ..core import raster_io as rio
except ImportError:
    from core import raster_io as rio


try:
    from .qgis_compat import renderer_band
except (ImportError, ValueError):
    from gui.qgis_compat import renderer_band


#: Above this many pixels per band (8 million) a raster counts as "large": its statistics are sampled, not read in full.
LARGE_PIXELS = 8_000_000
#: Sampling grid for large rasters: GRID x GRID windows of TILE x TILE pixels spread over the whole image.
_GRID, _TILE = 10, 256


def _finish(count, mean, m2, lo, hi, approximate):
    if not count:
        lo = hi = mean = m2 = np.nan
    return SimpleNamespace(minimumValue=lo, maximumValue=hi, mean=mean,
                           stdDev=np.sqrt(m2/max(count, 1)), approximate=approximate)


class _Acc:
    """Running count / mean / variance / range over blocks of values."""
    def __init__(self):
        self.count, self.mean, self.m2, self.lo, self.hi = 0, 0., 0., np.inf, -np.inf

    def add(self, a):
        v = a[np.isfinite(a)]
        if not v.size:
            return
        self.lo, self.hi = min(self.lo, v.min()), max(self.hi, v.max())
        n = self.count + v.size
        delta = v.mean() - self.mean
        self.m2 += v.var()*v.size + delta**2*self.count*v.size/n
        self.mean += delta*v.size/n
        self.count = n

    def result(self, approximate):
        return _finish(self.count, self.mean, self.m2, self.lo, self.hi, approximate)


@lru_cache(maxsize=96)
def _scan_path(path, band, stamp, exact):
    """Statistics of one band read from the file. Safe to call from a worker thread."""
    ds = rio.gdal.Open(path)
    if ds is None:
        return _finish(0, 0, 0, 0, 0, not exact)
    acc = _Acc()
    w, h = ds.RasterXSize, ds.RasterYSize
    if exact or w*h <= LARGE_PIXELS:
        for window in rio.iter_windows(w, h, 1024):
            acc.add(rio.read_block(ds, *window, band=band))
        return acc.result(False)
    # A large image: read a spread of small windows (about 6.5 Mpx in all) instead of every pixel.
    xs = np.linspace(0, max(w-_TILE, 0), _GRID).astype(int)
    ys = np.linspace(0, max(h-_TILE, 0), _GRID).astype(int)
    for y in ys:
        for x in xs:
            acc.add(rio.read_block(ds, int(x), int(y), min(_TILE, w-int(x)), min(_TILE, h-int(y)), band=band))
    return acc.result(True)


def stats_key(layer):
    """``(path, stamp, is_large)`` for a layer backed by a file GDAL can read, else None.

    Cheap and GUI-thread only: it touches the QGIS layer. Pass the result to ``stats_path`` in a worker.
    """
    try:
        path = rio.clean_path(layer.source())
        if layer.providerType() != "gdal" or not os.path.isfile(path):
            return None
        stamp = tuple(os.stat(p).st_mtime_ns for p in (path, path+".msk", path+".aux.xml") if os.path.exists(p))
        return path, stamp, layer.width()*layer.height() > LARGE_PIXELS
    except Exception:
        return None


def stats_path(path, stamp, band=1, exact=False):
    """Band statistics from the file; sampled for large images unless ``exact``. Thread-safe."""
    return _scan_path(path, band, stamp, bool(exact))


def stats_for(layer, band=1, exact=None):
    """Band statistics. Exact for ordinary rasters; sampled for large ones so the GUI never stalls.

    ``exact=True`` forces a full read (slow on a large image); ``exact=False`` forces sampling. The
    result's ``approximate`` flag says which one was returned.
    """
    key = stats_key(layer)
    if key is not None:
        path, stamp, large = key
        return stats_path(path, stamp, band, exact if exact is not None else False)
    sample = 0 if exact else (250000 if layer.width()*layer.height() > LARGE_PIXELS else 0)
    st = layer.dataProvider().bandStatistics(band, QgsRasterBandStats.All, layer.extent(), sample)
    return SimpleNamespace(minimumValue=st.minimumValue, maximumValue=st.maximumValue, mean=st.mean,
                           stdDev=st.stdDev, approximate=bool(sample))


def fit_legend(layer, limits=None, invert=False):
    r = layer.renderer()
    if isinstance(r, QgsSingleBandGrayRenderer):
        band = renderer_band(r)
    elif isinstance(r, QgsSingleBandPseudoColorRenderer) and r.shader():
        band = renderer_band(r)
        fn = r.shader().rasterShaderFunction()
        if not isinstance(fn, QgsColorRampShader) or fn.colorRampType() != QgsColorRampShader.Interpolated:
            return
    else:
        return
    if limits is None:
        st = stats_for(layer, band)
        lo, hi = st.minimumValue, st.maximumValue
    else:
        lo, hi = limits
    if not np.isfinite([lo, hi]).all():
        return
    if isinstance(r, QgsSingleBandGrayRenderer):
        ce = QgsContrastEnhancement(layer.dataProvider().dataType(band))
        ce.setContrastEnhancementAlgorithm(QgsContrastEnhancement.StretchToMinimumMaximum)
        ce.setMinimumValue(lo)
        ce.setMaximumValue(hi)
        r.setContrastEnhancement(ce)
    else:
        items = fn.colorRampItemList()
        if not items:
            return
        start, span = items[0].value, items[-1].value-items[0].value
        updated = []
        for item in items:
            t = (item.value-start)/span if span else 0.
            value = lo + (1-t if invert else t)*(hi-lo)
            updated.append(QgsColorRampShader.ColorRampItem(value, item.color, format(value, ".9g")))
        r.setClassificationMin(lo)
        r.setClassificationMax(hi)
        fn.setMinimumValue(lo)
        fn.setMaximumValue(hi)
        fn.setColorRampItemList(sorted(updated, key=lambda x:x.value) if hi > lo else updated[:1])
