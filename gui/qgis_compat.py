"""Small QGIS-version shims.

Each helper uses the current QGIS API when it exists and the older one
otherwise, so the plugin keeps working on QGIS 3.16 LTR through 3.4x without
emitting deprecation warnings on newer builds.
"""

from qgis.core import QgsField, QgsMapLayerProxyModel

try:
    from qgis.core import Qgis
except ImportError:  # very old QGIS
    Qgis = None

try:
    from qgis.PyQt.QtCore import QMetaType
except ImportError:
    QMetaType = None

from qgis.PyQt.QtCore import QVariant


def set_layer_filters(combo, *names):
    """Restrict a map-layer combo box to the named layer kinds.

    ``names`` are members such as ``"RasterLayer"``, ``"VectorLayer"``,
    ``"PolygonLayer"`` or ``"PointLayer"``.
    """
    new = getattr(Qgis, "LayerFilter", None) if Qgis is not None else None
    if new is not None and all(hasattr(new, n) for n in names):
        flags = Qgis.LayerFilters(getattr(new, names[0]))
        for n in names[1:]:
            flags |= Qgis.LayerFilters(getattr(new, n))
        combo.setFilters(flags)
        return
    flags = getattr(QgsMapLayerProxyModel, names[0])
    for n in names[1:]:
        flags = flags | getattr(QgsMapLayerProxyModel, n)
    combo.setFilters(flags)


_FIELD_TYPES = {"Int": "Int", "Double": "Double", "String": "QString"}


def make_field(name, kind):
    """Create a ``QgsField``. ``kind`` is ``"Int"``, ``"Double"`` or ``"String"``."""
    if QMetaType is not None and hasattr(QMetaType, "Type"):
        member = getattr(QMetaType.Type, _FIELD_TYPES[kind], None)
        if member is not None:
            try:
                return QgsField(name, member)
            except TypeError:
                pass
    return QgsField(name, getattr(QVariant, kind))


def renderer_band(renderer):
    """Band index a single-band renderer reads, without deprecated calls."""
    if hasattr(renderer, "inputBand"):
        return renderer.inputBand()
    if hasattr(renderer, "grayBand"):
        return renderer.grayBand()
    return renderer.band()


def label_placement_over_point():
    """The "over point" label placement for this QGIS version."""
    new = getattr(Qgis, "LabelPlacement", None) if Qgis is not None else None
    if new is not None and hasattr(new, "OverPoint"):
        return new.OverPoint
    from qgis.core import QgsPalLayerSettings
    return QgsPalLayerSettings.OverPoint
