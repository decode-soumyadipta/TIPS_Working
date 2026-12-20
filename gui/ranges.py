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


@lru_cache(maxsize=48)
def _scan(path, band, stamp):
    ds = rio.gdal.Open(path)
    count = 0
    mean = m2 = 0.
    lo, hi = np.inf, -np.inf
    for window in rio.iter_windows(ds.RasterXSize, ds.RasterYSize, 1024):
        a = rio.read_block(ds, *window, band=band)
        v = a[np.isfinite(a)]
        if not v.size:
            continue
        lo, hi = min(lo, v.min()), max(hi, v.max())
        n = count + v.size
        delta = v.mean() - mean
        m2 += v.var()*v.size + delta**2*count*v.size/n
        mean += delta*v.size/n
        count = n
    if not count:
        lo = hi = mean = m2 = np.nan
    return SimpleNamespace(minimumValue=lo, maximumValue=hi, mean=mean,
                           stdDev=np.sqrt(m2/max(count, 1)))


def stats_for(layer, band=1):
    path = rio.clean_path(layer.source())
    if layer.providerType() == "gdal" and os.path.isfile(path) and path.lower().endswith((".tif", ".tiff")):
        stamp = tuple(os.stat(p).st_mtime_ns for p in (path, path+".msk", path+".aux.xml") if os.path.exists(p))
        return _scan(path, band, stamp)
    return layer.dataProvider().bandStatistics(band, QgsRasterBandStats.All, layer.extent(), 0)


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
