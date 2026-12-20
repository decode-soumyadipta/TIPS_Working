"""
TIPS Frame Composite
====================

Combines every frame of a HotSat Primary acquisition into one calibrated,
orthorectified image with a fraction of a single frame's noise. The engine and
its science are described in :mod:`core.frame_stack`; this page only gathers
the few choices that genuinely belong to the analyst.
"""

from __future__ import annotations

import os

from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QWidget,
)
from qgis.core import QgsMapLayerProxyModel, QgsRasterLayer
from qgis.gui import QgsMapLayerComboBox

try:
    from .tool_base import ToolPage, OutputRow, layer_path
    from . import theme
    from ..core import frame_stack as fs
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, OutputRow, layer_path
    from gui import theme
    from core import frame_stack as fs
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


class FrameCompositeWidget(ToolPage):
    TITLE = "Frame Composite (images at T1, T2, etc.)"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self._info = None

        row = QWidget(self)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)
        self.edit_src = QLineEdit(self)
        self.edit_src.setPlaceholderText("Primary acquisition folder, archive or any frame")
        self.edit_src.setToolTip(
            "The acquisition to combine. Point at its folder, its frames folder "
            "or archive, or any one frame -- the rest are found from the frame "
            "index. Selecting a frame layer in the map fills this in.")
        self.edit_src.editingFinished.connect(self._inspect)
        btn = QPushButton("Browse", self)
        btn.clicked.connect(self._browse)
        rl.addWidget(self.edit_src, 1)
        rl.addWidget(btn)
        self.add_row("Acquisition", row)

        self.lbl_info = QLabel("Choose a Primary acquisition.", self)
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_info)

        self.combo_method = QComboBox(self)
        self.combo_method.addItem("Robust mean (recommended)", "robust_mean")
        self.combo_method.addItem("Median", "median")
        self.combo_method.setToolTip(
            "How the aligned frames are combined. The robust mean drops samples "
            "that stray from the other frames -- a glint, a missed bad pixel -- "
            "and averages the rest, giving the lowest noise. The median is more "
            "conservative and about 25% noisier.")
        self.add_row("Combine by", self.combo_method)

        self.chk_fpn = QCheckBox("Remove the detector's fixed pattern", self)
        self.chk_fpn.setChecked(True)
        self.chk_fpn.setToolTip(
            "Each detector pixel carries a small, constant offset that frame "
            "averaging cannot remove. Because the scene drifts across the "
            "detector during the burst, the pattern can be measured from the "
            "frames themselves and subtracted.")
        self.add_widget(self.chk_fpn)

        self.combo_dem = QgsMapLayerComboBox(self)
        set_layer_filters(self.combo_dem, "RasterLayer")
        self.combo_dem.setAllowEmptyLayer(True)
        self.combo_dem.setLayer(None)
        self.combo_dem.setToolTip(
            "Optional terrain model for orthorectification. Without one, the "
            "scene's reference height is used, which is exact on flat ground; "
            "relief moves pixels by roughly a tenth of the height difference "
            "times the off-nadir angle. Heights above sea level are converted "
            "to the ellipsoid automatically (EGM96, bundled).")
        self.combo_dem.layerChanged.connect(self._sync_dem)
        self.add_row("Terrain model", self.combo_dem)

        self.chk_ellipsoid = QCheckBox("Terrain heights are above the ellipsoid, not sea level", self)
        self.chk_ellipsoid.setVisible(False)
        self.add_widget(self.chk_ellipsoid)

        self.spin_px = QDoubleSpinBox(self)
        self.spin_px.setDecimals(2)
        self.spin_px.setRange(0.0, 100.0)
        self.spin_px.setSingleStep(0.25)
        self.spin_px.setSpecialValueText("Native")
        self.spin_px.setValue(0.0)
        self.spin_px.setSuffix(" m")
        self.spin_px.setToolTip(
            "Output pixel size. Native uses the ground sampling the sensor model "
            "gives for this acquisition. A finer size only interpolates: the "
            "frames of a burst do not sample the ground at enough different "
            "sub-pixel positions to add real detail.")
        self.advanced_row("Pixel size", self.spin_px)

        self.out = OutputRow("frame_composite", parent=self)
        self.add_row("Output", self.out)
        self.add_run_button("Build composite", self._run, "play")

        if iface is not None:
            try:
                iface.currentLayerChanged.connect(self._from_layer)
            except Exception:
                pass

    # ── Input ───────────────────────────────────────────────────────────────

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Primary acquisition folder", self.edit_src.text() or "")
        if folder:
            self.edit_src.setText(folder)
            self._inspect()

    def _from_layer(self, layer):
        """Fills the acquisition from a selected frame layer, when it is one."""
        if not isinstance(layer, QgsRasterLayer):
            return
        path = layer_path(layer)
        try:
            info = fs.discover(path)
        except Exception:
            return
        self.edit_src.setText(info["product_dir"])
        self._show(info)

    def _inspect(self):
        text = self.edit_src.text().strip()
        if not text:
            self._info = None
            self.lbl_info.setText("Choose a Primary acquisition.")
            return
        try:
            info = fs.discover(text)
        except Exception as exc:
            self._info = None
            self.lbl_info.setText(str(exc))
            return
        self._show(info)

    def _show(self, info):
        self._info = info
        self.lbl_info.setText("{}: {}".format(info["product_name"], fs.summarise(info)))

    def _sync_dem(self, layer):
        self.chk_ellipsoid.setVisible(layer is not None)

    # ── Run ─────────────────────────────────────────────────────────────────

    def _run(self):
        if self._info is None:
            self._inspect()
        if self._info is None:
            return self.warn("Choose a Primary acquisition first.")
        info = self._info
        dem = self.combo_dem.currentLayer()
        stem = PathManager.stem("Composite", info["product_name"])
        out_path = self.out.resolve(stem)

        def done(res):
            self.loader.add_raster(res["output_path"])
            n = res["noise"]
            parts = ["{} of {} frames combined".format(res["frames_used"], res["frames_total"])]
            if res["frames_rejected"]:
                # The full reasons are in metadata.json; the status says why briefly.
                def short(why):
                    for key, word in (("blurred", "blurred"), ("noise", "noisy"),
                                      ("registered", "could not be aligned")):
                        if key in why:
                            return word
                    return why
                parts.append("left out: " + ", ".join(
                    "frame {} ({})".format(os.path.splitext(name)[0][-4:], short(why))
                    for name, why in res["frames_rejected"]))
            parts.append("noise {:.0f} mK per frame, {:.0f} mK in the composite".format(
                1000 * n["single_frame_nedt_k"], 1000 * n["composite_total_nedt_k"]))
            if res.get("fixed_pattern"):
                parts.append("detector pattern of {:.0f} mK removed".format(
                    1000 * res["fixed_pattern"]["nedt_k"]))
            parts.append("{:.2f} m pixels, EPSG:{}".format(res["pixel_size_m"], res["epsg"]))
            parts.append("frames agree on location to {:.1f} m".format(
                res["geolocation"]["frame_consistency_m"]))
            parts.append("saved with metadata.json in {}".format(
                os.path.basename(os.path.dirname(res["output_path"]))))
            self.set_status(". ".join(x[:1].upper() + x[1:] for x in parts) + ".")

        self.submit("Frame composite", fs.build_composite, dict(
            source=info["product_dir"], output_path=out_path,
            method=self.combo_method.currentData(),
            pixel_size=self.spin_px.value() or None,
            dem_path=layer_path(dem) if dem is not None else None,
            dem_is_geoid=not self.chk_ellipsoid.isChecked(),
            remove_fixed_pattern=self.chk_fpn.isChecked()), done)
