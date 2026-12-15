"""
TIPS Synchronised Mask Editor
=============================

One editing surface for a mask that exists as two artefacts -- a raster and a
vector. The analyst edits the polygons; the raster is regenerated from them
automatically on every save, so the pair can never drift apart.

Why the vector is the single editing surface
--------------------------------------------
Editing both artefacts independently invites exactly the inconsistency this
tool exists to prevent: a polygon deleted from the shapefile but still present
in the GeoTIFF, and area statistics that disagree depending on which file was
read. Polygons are also the natural surface for this kind of correction --
QGIS's digitising tools let an analyst add, delete, reshape and split mask
regions precisely -- whereas pixel painting has no equivalent native tooling.

How the raster stays in sync
----------------------------
On Windows a raster loaded in QGIS is held open by GDAL, and replacing the file
(write a temporary copy, then rename over the original) fails with a
PermissionError. The mask raster is therefore rewritten *in place* through a
GDAL update-mode handle -- verified to succeed while QGIS holds the layer -- and
the layer's provider is then reloaded so the canvas shows the new mask
immediately. Geometry is burned straight from the committed QGIS features, so
the sync never depends on the shapefile having been flushed to disk yet.
"""

from __future__ import annotations

import logging
import os

from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSpinBox,
                                 QVBoxLayout, QWidget)
from qgis.core import QgsFeature, QgsFeatureRequest, QgsGeometry, QgsProject, QgsRasterLayer, QgsVectorLayer

try:
    from .icons import get_icon
    from .styles import SECONDARY_BUTTON_STYLE, SUCCESS_BUTTON_STYLE, DANGER_BUTTON_STYLE
    from .canvas_tools import CanvasToolSession, ClickTool, GeometryDrawTool, to_crs
    from .brush_tool import BrushMapTool
    from . import theme
    from ..core import mask_paint
    from ..core import vector_io as vio
except (ImportError, ValueError):
    from gui.icons import get_icon
    from gui.styles import SECONDARY_BUTTON_STYLE, SUCCESS_BUTTON_STYLE, DANGER_BUTTON_STYLE
    from gui.canvas_tools import CanvasToolSession, ClickTool, GeometryDrawTool, to_crs
    from gui.brush_tool import BrushMapTool
    from gui import theme
    from core import mask_paint
    from core import vector_io as vio

logger = logging.getLogger(__name__)

try:
    from osgeo import gdal, ogr, osr
    gdal.UseExceptions()
    HAS_GDAL = True
except ImportError:  # pragma: no cover
    HAS_GDAL = False


MASK_BURN_VALUE = 255


def burn_features_into_mask(vector_layer: QgsVectorLayer, raster_path: str) -> "tuple":
    """Rewrites a mask raster in place from a vector layer's current features.

    The raster keeps its exact grid (size, transform, CRS); only pixel values
    change. Features are reprojected to the raster CRS when the two differ.

    Returns:
        ``(mask_pixels, polygons_burned)``. The polygon count is taken from the
        features actually burned, not ``featureCount()``, which still reports
        the pre-commit total while ``afterCommitChanges`` is being handled.

    Raises:
        RuntimeError: If GDAL is unavailable or the raster cannot be updated.
    """
    if not HAS_GDAL:
        raise RuntimeError("GDAL is required to synchronise the mask raster.")
    if not os.path.isfile(raster_path):
        raise RuntimeError("Mask raster not found: {}".format(raster_path))

    ds = gdal.Open(raster_path, gdal.GA_Update)
    if ds is None:
        raise RuntimeError("Could not open the mask raster for update: {}".format(raster_path))

    try:
        band = ds.GetRasterBand(1)
        band.Fill(0)

        raster_srs = osr.SpatialReference()
        raster_srs.ImportFromWkt(ds.GetProjection())
        if hasattr(raster_srs, "SetAxisMappingStrategy"):
            raster_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

        mem_ds = ogr.GetDriverByName("Memory").CreateDataSource("mask_sync")
        mem_layer = mem_ds.CreateLayer("mask", srs=raster_srs, geom_type=ogr.wkbMultiPolygon)

        vec_srs = osr.SpatialReference()
        vec_srs.ImportFromWkt(vector_layer.crs().toWkt())
        if hasattr(vec_srs, "SetAxisMappingStrategy"):
            vec_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        transform = None
        if not vec_srs.IsSame(raster_srs):
            transform = osr.CoordinateTransformation(vec_srs, raster_srs)

        n_feats = 0
        for feat in vector_layer.getFeatures(QgsFeatureRequest()):
            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue
            ogr_geom = ogr.CreateGeometryFromWkb(bytes(geom.asWkb()))
            if ogr_geom is None:
                continue
            if transform is not None:
                ogr_geom.Transform(transform)
            out = ogr.Feature(mem_layer.GetLayerDefn())
            out.SetGeometry(ogr_geom)
            mem_layer.CreateFeature(out)
            n_feats += 1

        if n_feats:
            gdal.RasterizeLayer(ds, [1], mem_layer, burn_values=[MASK_BURN_VALUE])
        band.FlushCache()

        arr = band.ReadAsArray()
        n_px = int((arr != 0).sum()) if arr is not None else 0
    finally:
        ds = None

    return n_px, n_feats


class MaskEditorController(QObject):
    """Tracks one raster/vector mask pair and keeps the raster in sync."""

    status_changed = pyqtSignal(str)
    editing_changed = pyqtSignal(bool)

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.vector_layer = None
        self.raster_layer = None
        self.raster_path = None
        # Set while polygons are being rebuilt from the raster, so the commit
        # that follows does not immediately burn them back over it.
        self._suppress_sync = False

    def attach(self, vector_layer: QgsVectorLayer, raster_layer: QgsRasterLayer, raster_path: str):
        """Binds a freshly produced mask pair to the editor."""
        self.detach()
        self.vector_layer = vector_layer
        self.raster_layer = raster_layer
        self.raster_path = raster_path

        if vector_layer is not None:
            vector_layer.afterCommitChanges.connect(self._on_committed)
            vector_layer.editingStarted.connect(lambda: self.editing_changed.emit(True))
            vector_layer.editingStopped.connect(lambda: self.editing_changed.emit(False))
            vector_layer.willBeDeleted.connect(self.detach)
        if raster_layer is not None:
            raster_layer.willBeDeleted.connect(self._on_raster_removed)

        self.status_changed.emit("Mask ready. Edit the polygons; the raster follows on save.")

    def detach(self):
        # Reaching for a signal on a layer QGIS has already destroyed raises
        # before the disconnect can be attempted, so the liveness check has to
        # come first -- "Remove all layers" destroys the C++ object and then
        # fires the very signal that brings us here.
        if self._layer_alive(self.vector_layer):
            try:
                self.vector_layer.afterCommitChanges.disconnect(self._on_committed)
            except (TypeError, RuntimeError):
                pass
        self.vector_layer = None
        self.raster_layer = None
        self.raster_path = None

    def _on_raster_removed(self):
        self.raster_layer = None

    def has_mask(self) -> bool:
        return self._layer_alive(self.vector_layer)

    @staticmethod
    def _layer_alive(layer) -> bool:
        try:
            return layer is not None and layer.isValid()
        except RuntimeError:
            # The underlying C++ layer has been deleted.
            return False

    def is_editing(self) -> bool:
        return self.has_mask() and self.vector_layer.isEditable()

    # ── Editing actions ─────────────────────────────────────────────────────

    def start_editing(self):
        if not self.has_mask():
            self.status_changed.emit("No mask to edit. Run the extraction first.")
            return False
        layer = self.vector_layer
        if not layer.isEditable():
            layer.startEditing()
        return True

    # Editing is done programmatically on the layer's edit buffer, driven by
    # TIPS's own canvas tools. Nothing depends on QGIS's digitising toolbar,
    # the active layer, or the user's snapping configuration.

    def add_area(self, geom, crs):
        """Adds a drawn polygon to the mask."""
        if not self.start_editing():
            return
        layer = self.vector_layer
        g = to_crs(geom, crs, layer.crs())
        if g.isEmpty():
            return
        layer.beginEditCommand("TIPS add mask area")
        f = QgsFeature(layer.fields())
        f.setGeometry(g)
        idx = layer.fields().indexOf("Mask_ID")
        if idx >= 0:
            ids = [ft["Mask_ID"] or 0 for ft in layer.getFeatures()]
            f.setAttribute(idx, (max(ids) if ids else 0) + 1)
        layer.addFeature(f)
        layer.endEditCommand()
        layer.triggerRepaint()
        self.status_changed.emit("Area added. Save and Sync to update the raster.")
        self.editing_changed.emit(True)

    def erase_area(self, geom, crs):
        """Cuts a drawn polygon out of every mask polygon it overlaps."""
        if not self.start_editing():
            return
        layer = self.vector_layer
        cutter = to_crs(geom, crs, layer.crs())
        request = QgsFeatureRequest().setFilterRect(cutter.boundingBox())
        changed = removed = 0
        layer.beginEditCommand("TIPS erase mask area")
        for f in list(layer.getFeatures(request)):
            g = f.geometry()
            if not g.intersects(cutter):
                continue
            rest = g.difference(cutter)
            if rest is None or rest.isEmpty() or rest.area() <= 0:
                layer.deleteFeature(f.id())
                removed += 1
            else:
                layer.changeGeometry(f.id(), rest)
                changed += 1
        layer.endEditCommand()
        layer.triggerRepaint()
        self.status_changed.emit("{} polygon(s) trimmed, {} removed. Save and Sync to apply.".format(changed, removed))
        self.editing_changed.emit(True)

    def delete_at(self, point, crs):
        """Deletes every mask polygon containing the clicked point."""
        if not self.start_editing():
            return
        layer = self.vector_layer
        pt = to_crs(QgsGeometry.fromPointXY(point), crs, layer.crs())
        request = QgsFeatureRequest().setFilterRect(pt.boundingBox().buffered(1e-9))
        hits = [f.id() for f in layer.getFeatures(request) if f.geometry().contains(pt)]
        if not hits:
            self.status_changed.emit("No mask polygon at that location.")
            return
        layer.beginEditCommand("TIPS delete mask polygon")
        layer.deleteFeatures(hits)
        layer.endEditCommand()
        layer.triggerRepaint()
        self.status_changed.emit("{} polygon(s) deleted. Save and Sync to apply.".format(len(hits)))
        self.editing_changed.emit(True)

    # ── Brush editing (raster is the authority) ─────────────────────────────

    def paint_stroke(self, points, crs, radius_px, erase=False):
        """Paints a brush stroke into the mask raster, then rebuilds the polygons.

        A brush edits pixels, so the raster is written first and the polygons are
        regenerated from it. Any uncommitted polygon edit is saved beforehand,
        because rebuilding would otherwise silently throw it away.
        """
        if not self.has_mask() or not self.raster_path:
            self.status_changed.emit("No mask to edit. Run the extraction first.")
            return
        if self.vector_layer.isEditable() and self.vector_layer.isModified():
            self.status_changed.emit("Saving your polygon edits first...")
            if not self.vector_layer.commitChanges():
                self.status_changed.emit(
                    "Could not save the pending polygon edits, so the brush was not applied.")
                return

        crs_wkt = crs.toWkt() if crs is not None else ""
        pts = [(p.x(), p.y()) for p in points]
        try:
            res = mask_paint.paint_stroke(self.raster_path, pts, crs_wkt,
                                          float(radius_px), erase=erase,
                                          paint_value=MASK_BURN_VALUE)
        except Exception as exc:
            logger.warning("Brush stroke failed: %s", exc)
            self.status_changed.emit("Brush failed: {}".format(exc))
            return

        if not res.get("changed"):
            self.status_changed.emit("Nothing changed: the stroke fell outside the mask raster.")
            return

        if self._layer_alive(self.raster_layer):
            provider = self.raster_layer.dataProvider()
            if provider is not None:
                provider.reloadData()
            self.raster_layer.triggerRepaint()

        n_poly = self.rebuild_vector_from_raster()
        self.status_changed.emit(
            "{} {:,} pixel(s); mask now {:,} pixel(s) in {} polygon(s).".format(
                "Erased" if erase else "Painted", res["changed"],
                res.get("mask_pixels") or 0, n_poly))
        self.editing_changed.emit(False)

    def rebuild_vector_from_raster(self):
        """Replaces the vector's features with polygons traced from the raster.

        The features are rewritten through the layer's own edit buffer rather
        than by recreating the file, so the layer keeps its identity, its
        styling and its place in the Layers panel, and nothing has to fight the
        operating system for a file the map is currently drawing.
        """
        if not self.has_mask() or not self.raster_path:
            return 0
        built = vio.mask_polygons(self.raster_path, mode="threshold", threshold=1,
                                  min_area_pixels=1, separate_parts=True)
        layer = self.vector_layer
        fields = layer.fields()
        id_idx = fields.indexOf("Mask_ID")

        if not layer.isEditable():
            layer.startEditing()
        layer.beginEditCommand("TIPS rebuild mask polygons")
        layer.deleteFeatures([f.id() for f in layer.getFeatures()])
        feats = []
        for i, wkt in enumerate(built["geometries"], start=1):
            g = QgsGeometry.fromWkt(wkt)
            if g is None or g.isEmpty():
                continue
            f = QgsFeature(fields)
            f.setGeometry(g)
            if id_idx >= 0:
                f.setAttribute(id_idx, i)
            feats.append(f)
        layer.addFeatures(feats)
        layer.endEditCommand()
        # Committing here would re-fire the vector-to-raster sync, which would
        # burn these polygons back over the pixels just painted. The raster is
        # already correct, so the commit is done without that round trip.
        self._suppress_sync = True
        try:
            if not layer.commitChanges():
                logger.warning("Rebuild commit failed: %s", "; ".join(layer.commitErrors()))
        finally:
            self._suppress_sync = False
        layer.triggerRepaint()
        return len(feats)

    def undo(self):
        if self.is_editing():
            self.vector_layer.undoStack().undo()
            self.vector_layer.triggerRepaint()

    def save_and_sync(self):
        if not self.has_mask():
            return
        layer = self.vector_layer
        if layer.isEditable():
            if not layer.commitChanges():
                errors = "; ".join(layer.commitErrors()) or "unknown error"
                self.status_changed.emit("Save failed: {}".format(errors))
                return
            # commitChanges() fires afterCommitChanges, which performs the sync.
        else:
            self.sync_raster()

    def discard(self):
        if self.has_mask() and self.vector_layer.isEditable():
            self.vector_layer.rollBack()
            self.vector_layer.triggerRepaint()
            self.status_changed.emit("Edits discarded. Mask unchanged.")

    # ── Synchronisation ─────────────────────────────────────────────────────

    def _on_committed(self):
        if self._suppress_sync:
            return
        self.sync_raster()

    def sync_raster(self):
        if not self.has_mask() or not self.raster_path:
            return
        try:
            n_px, n_poly = burn_features_into_mask(self.vector_layer, self.raster_path)
        except Exception as exc:
            logger.warning("Mask raster sync failed: %s", exc)
            self.status_changed.emit("Raster sync failed: {}".format(exc))
            return

        if self._layer_alive(self.raster_layer):
            provider = self.raster_layer.dataProvider()
            if provider is not None:
                provider.reloadData()
            self.raster_layer.triggerRepaint()

        self.status_changed.emit(
            "Saved and synced: {} polygon(s), {:,} mask pixel(s) in the raster.".format(n_poly, n_px)
        )


class MaskEditorPanel(QFrame):
    """Compact editing toolbar embedded under a mask extraction page."""

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.setObjectName("MaskEditorPanel")
        self.setStyleSheet("QFrame#MaskEditorPanel {{ border-top: 1px solid {}; }}".format(theme.BORDER))
        self.iface = iface
        self.controller = MaskEditorController(iface, self)
        self.session = CanvasToolSession(iface)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(4)

        title = QLabel("EDIT MASK", self)
        title.setStyleSheet("font-size: {}px; color: {}; letter-spacing: 1px;".format(theme.FONT_SIZE_SMALL, theme.ACCENT))
        root.addWidget(title)

        row1 = QHBoxLayout()
        row1.setSpacing(4)
        self.btn_add = self._btn("Add area", "add", self._start_add, "Draw a polygon to add to the mask", True)
        self.btn_erase = self._btn("Erase area", "trash", self._start_erase, "Draw a polygon to cut out of the mask", True)
        self.btn_delete = self._btn("Delete polygon", "target", self._start_delete, "Click a mask polygon to delete it", True)
        for b in (self.btn_add, self.btn_erase, self.btn_delete):
            row1.addWidget(b)
        root.addLayout(row1)

        row_brush = QHBoxLayout()
        row_brush.setSpacing(4)
        self.btn_brush = self._btn("Brush", "edit", self._start_brush,
                                   "Paint mask pixels directly. Drag to draw; the wheel resizes the brush.",
                                   True)
        self.btn_unbrush = self._btn("Erase brush", "backspace", self._start_unbrush,
                                     "Rub mask pixels out. Drag to erase; the wheel resizes the brush.",
                                     True)
        row_brush.addWidget(self.btn_brush)
        row_brush.addWidget(self.btn_unbrush)
        root.addLayout(row_brush)

        size_row = QWidget(self)
        sl = QHBoxLayout(size_row)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(6)
        lbl_size = QLabel("Brush width", size_row)
        lbl_size.setStyleSheet(theme.field_label_style())
        self.spin_brush = QSpinBox(size_row)
        self.spin_brush.setRange(1, 500)
        self.spin_brush.setValue(8)
        self.spin_brush.setSuffix(" px")
        self.spin_brush.setToolTip(
            "Brush diameter in mask-raster pixels, so a stroke covers exactly the cells "
            "you see it cover. The mouse wheel changes it while painting.")
        self.spin_brush.valueChanged.connect(self._on_brush_size)
        sl.addWidget(lbl_size)
        sl.addWidget(self.spin_brush, 1)
        root.addWidget(size_row)

        row2 = QHBoxLayout()
        row2.setSpacing(4)
        self.btn_undo = self._btn("Undo", "undo", self.controller.undo, "Undo the last edit")
        self.btn_save = self._btn("Save and Sync", "sync", self._save, "Save polygon edits and rebuild the mask raster", primary=True)
        self.btn_discard = self._btn("Discard", "stop", self._discard, "Throw away unsaved edits")
        row2.addWidget(self.btn_undo)
        row2.addWidget(self.btn_save, 1)
        row2.addWidget(self.btn_discard)
        root.addLayout(row2)

        self.lbl_status = QLabel("Run an extraction to enable editing.", self)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        self.controller.status_changed.connect(self.lbl_status.setText)
        self.controller.editing_changed.connect(lambda _e: self._refresh())
        self._tool_buttons = (self.btn_add, self.btn_erase, self.btn_delete,
                              self.btn_brush, self.btn_unbrush)
        self._refresh()

    def _btn(self, text, icon, slot, tip, checkable=False, primary=False):
        b = QPushButton(get_icon(icon, color="#FFFFFF" if primary else theme.TEXT, size=14), text, self)
        b.setStyleSheet(SUCCESS_BUTTON_STYLE if primary else SECONDARY_BUTTON_STYLE)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.clicked.connect(slot)
        return b

    def _exclusive(self, active):
        for b in self._tool_buttons:
            if b is not active:
                b.setChecked(False)

    def _start_add(self, on):
        self._exclusive(self.btn_add)
        if not on:
            return self.session.stop()
        tool = GeometryDrawTool(self.iface.mapCanvas(), "polygon", QColor(theme.GREEN))
        tool.geometry_finished.connect(self.controller.add_area)
        self.session.start(tool)
        self.lbl_status.setText("Draw the area to add. Right click finishes; keep drawing to add more.")

    def _start_erase(self, on):
        self._exclusive(self.btn_erase)
        if not on:
            return self.session.stop()
        tool = GeometryDrawTool(self.iface.mapCanvas(), "polygon", QColor(theme.RED))
        tool.geometry_finished.connect(self.controller.erase_area)
        self.session.start(tool)
        self.lbl_status.setText("Draw the area to erase. Right click finishes.")

    def _start_delete(self, on):
        self._exclusive(self.btn_delete)
        if not on:
            return self.session.stop()
        tool = ClickTool(self.iface.mapCanvas())
        tool.clicked.connect(self.controller.delete_at)
        self.session.start(tool)
        self.lbl_status.setText("Click a mask polygon to delete it.")

    def _brush_radius_map_units(self):
        """Half the brush width, converted from mask pixels into map units."""
        try:
            from ..core import raster_io as _rio
        except (ImportError, ValueError):
            from core import raster_io as _rio
        ri = _rio.info(self.controller.raster_path)
        return mask_paint.radius_map_units(ri, self.spin_brush.value() / 2.0)

    def _start_brush(self, on):
        self._begin_brush(on, erase=False)

    def _start_unbrush(self, on):
        self._begin_brush(on, erase=True)

    def _begin_brush(self, on, erase):
        btn = self.btn_unbrush if erase else self.btn_brush
        if not on:
            self.session.stop()
            return
        if not self.controller.has_mask() or not self.controller.raster_path:
            btn.setChecked(False)
            self.lbl_status.setText("Run an extraction first, then edit its mask.")
            return
        self._exclusive(btn)
        try:
            radius = self._brush_radius_map_units()
        except Exception as exc:
            btn.setChecked(False)
            self.lbl_status.setText("Could not read the mask raster: {}".format(exc))
            return
        tool = BrushMapTool(self.iface.mapCanvas(), radius, erase=erase)
        tool.stroke_finished.connect(
            lambda pts, crs, e=erase: self._on_stroke(pts, crs, e))
        tool.radius_changed.connect(self._on_wheel_radius)
        self._brush = tool
        self.session.start(tool)
        self.lbl_status.setText(
            "Drag on the map to {} mask pixels. The wheel resizes the brush.".format(
                "erase" if erase else "paint"))

    def _on_wheel_radius(self, radius_map_units):
        """Keeps the width box in step when the wheel resizes the brush."""
        try:
            from ..core import raster_io as _rio
        except (ImportError, ValueError):
            from core import raster_io as _rio
        try:
            ri = _rio.info(self.controller.raster_path)
            px = max(1, int(round(radius_map_units / max(ri.res[0], 1e-12) * 2.0)))
        except Exception:
            return
        self.spin_brush.blockSignals(True)
        self.spin_brush.setValue(min(px, self.spin_brush.maximum()))
        self.spin_brush.blockSignals(False)

    def _on_brush_size(self, _v):
        brush = getattr(self, "_brush", None)
        if brush is None:
            return
        try:
            brush.set_radius(self._brush_radius_map_units())
        except Exception:
            pass

    def _on_stroke(self, points, crs, erase):
        self.controller.paint_stroke(points, crs, self.spin_brush.value() / 2.0, erase=erase)
        self._refresh()

    def _stop_tools(self):
        self._exclusive(None)
        self.session.stop()

    def _save(self):
        self._stop_tools()
        self.controller.save_and_sync()
        self._refresh()

    def _discard(self):
        self._stop_tools()
        self.controller.discard()
        self._refresh()

    def attach(self, vector_layer, raster_layer, raster_path):
        self.controller.attach(vector_layer, raster_layer, raster_path)
        self._refresh()

    def _refresh(self):
        has = self.controller.has_mask()
        editing = self.controller.is_editing()
        for b in self._tool_buttons:
            b.setEnabled(has)
        self.btn_save.setEnabled(has)
        self.btn_undo.setEnabled(has and editing)
        self.btn_discard.setEnabled(has and editing)
        self.spin_brush.setEnabled(has)

    def set_enabled(self, enabled: bool):
        if enabled:
            self._refresh()
        else:
            self._stop_tools()
            for b in self._tool_buttons + (self.btn_undo, self.btn_save, self.btn_discard):
                b.setEnabled(False)
            self.spin_brush.setEnabled(False)
