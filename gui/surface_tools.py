"""
TIPS Thermal Surface (DEM & 3D)
===============================

Builds a temperature surface model from a thermal raster and shows it in an
interactive 3D view, optionally with an optical image draped over the relief.
All exported products share the thermal raster's exact grid.
"""

from __future__ import annotations

import logging
import math
import os

import numpy as np
from qgis.PyQt.QtCore import QMutex, QPoint, Qt, QThread, QTimer, QWaitCondition, pyqtSignal
from qgis.PyQt.QtGui import QImage, QPainter, QColor, QFont
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
    QPushButton, QSlider, QVBoxLayout, QWidget,
)
from qgis.core import QgsMapLayerProxyModel
from qgis.gui import QgsMapLayerComboBox
try:
    from .layer_combo import LayerCombo
except ImportError:
    from gui.layer_combo import LayerCombo

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from .styles import SECONDARY_BUTTON_STYLE, PRIMARY_BUTTON_STYLE
    from . import theme
    from ..core import thermal_surface_engine as ts
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from gui.styles import SECONDARY_BUTTON_STYLE, PRIMARY_BUTTON_STYLE
    from gui import theme
    from core import thermal_surface_engine as ts
    from core.path_manager import PathManager

try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


RAMPS = [("Ironbow", "ironbow"), ("Thermal", "thermal"), ("Turbo", "turbo"), ("Rainbow", "rainbow"),
         ("Hot", "hot"), ("Magma", "magma"), ("Viridis", "viridis"), ("Grayscale", "grayscale")]
STRETCHES = [("Linear", "linear"), ("Histogram equalize", "equalize"), ("Square root", "sqrt"), ("Logarithmic", "log")]
PREVIEW_MAX_CELLS = 420


def build_preview(thermal_path, smooth_sigma, clip_percent, eo_path=None, max_cells=PREVIEW_MAX_CELLS,
                  progress_callback=None, is_cancelled=None):
    """Prepares the decimated arrays the interactive viewer draws (runs in a task).

    The thermal raster and the optical image are both read *already decimated*
    onto the preview grid. Nothing is ever read at full resolution here, so
    opening the 3D view costs about the same whether the scene is a few hundred
    pixels across or tens of thousands.
    """
    def _emit(p, m):
        if progress_callback:
            progress_callback(float(p), m)

    _emit(10, "Reading thermal surface at preview resolution...")
    s = ts.build_surface(thermal_path, smooth_sigma, clip_percent, "auto", max_cells=max_cells)
    if is_cancelled and is_cancelled():
        raise RuntimeError("Cancelled.")

    eo = None
    if eo_path:
        _emit(55, "Resampling the overlay image onto the preview grid...")
        eo = ts.drape_rgb(s["info"], eo_path)

    _emit(90, "Preparing 3D view...")
    return {
        "z": s["z"], "t": s["smoothed"], "t_raw": s["temperature"],
        "t_low": s["t_low"], "t_high": s["t_high"],
        "cell_m": s["cell_x_m"], "vertical_scale": s["vertical_scale"], "eo": eo,
        "step": s["step"], "sigma": s["sigma_applied"], "info": s["info"],
        "relief_sigma": s["relief_sigma"],
    }


class _RenderWorker(QThread):
    """Renders frames off the GUI thread.

    The viewer stays interactive because the GUI thread only ever hands over a
    camera and paints whatever frame came back; it never runs the renderer
    itself. Requests coalesce -- if the camera moves again while a frame is in
    flight, the stale request is dropped rather than queued, so dragging cannot
    build up a backlog of frames nobody will see.
    """

    frame_ready = pyqtSignal(object, int, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mutex = QMutex()
        self._wait = QWaitCondition()
        self._request = None
        self._stop = False
        self._seq = 0

    def request(self, scene, camera, width, height, quality):
        self._mutex.lock()
        self._seq += 1
        self._request = (self._seq, scene, dict(camera), int(width), int(height), float(quality))
        self._wait.wakeAll()
        self._mutex.unlock()
        return self._seq

    def stop(self):
        self._mutex.lock()
        self._stop = True
        self._wait.wakeAll()
        self._mutex.unlock()
        self.wait(2000)

    def run(self):
        while True:
            self._mutex.lock()
            while self._request is None and not self._stop:
                self._wait.wait(self._mutex)
            if self._stop:
                self._mutex.unlock()
                return
            seq, scene, cam, w, h, q = self._request
            self._request = None
            self._mutex.unlock()
            try:
                img = ts.render_perspective(
                    scene["height"], scene["colors"], cam["yaw"], cam["pitch"], cam["zoom"],
                    cam["exag"], w, h, sky=(20, 21, 24), pan=cam["pan"], quality=q,
                    depth_cue=cam.get("depth_cue", 0.35))
                self.frame_ready.emit(np.ascontiguousarray(img), w, h, seq)
            except Exception:
                # A dropped frame must never take the viewer down; the next
                # camera change simply renders again.
                logging.getLogger(__name__).exception("3D frame render failed")


class Surface3DView(QWidget):
    """Interactive perspective view of a thermal surface.

    Mouse conventions follow desktop 3D viewers:

    * Left button drag        - orbit (horizontal) and tilt (vertical)
    * Middle button drag, or right button drag, or Shift + left drag - pan
    * Wheel                   - zoom toward or away from the surface
    * Double click            - reset the camera
    * Arrow keys / +- keys    - the same moves from the keyboard
    """

    RESET = {"yaw": 35.0, "pitch": 0.45, "zoom": 1.0, "pan": (0.0, 0.0)}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 320)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.OpenHandCursor)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.scene = None
        self.yaw, self.pitch, self.zoom, self.exag = 35.0, 0.45, 1.0, 1.0
        self.pan = [0.0, 0.0]
        self.depth_cue = 0.35
        self._img = None
        self._img_seq = -1
        self._drag_pos = None
        self._drag_mode = None
        self._pending_hi = False
        self.hint = ""

        self._worker = _RenderWorker(self)
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.start()

        # Fires once the camera has been still briefly, replacing the cheap
        # interaction frame with a full-quality one.
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(140)
        self._settle.timeout.connect(self._render_final)

    # ── Scene and rendering ─────────────────────────────────────────────────

    def set_scene(self, height_map, colors):
        self.scene = {"height": height_map, "colors": colors}
        self._render_final()

    # Final frames are rendered larger than the widget and scaled down when
    # painted. That downscale is what removes the stair-stepping along the
    # surface silhouette and the colour banding, at the cost of rendering more
    # pixels -- affordable because it only happens once the camera settles.
    SUPERSAMPLE = 1.7
    INTERACTIVE_SCALE = 0.55

    def _camera(self):
        return {"yaw": self.yaw, "pitch": self.pitch, "zoom": self.zoom,
                "exag": self.exag, "pan": tuple(self.pan), "depth_cue": self.depth_cue}

    def _render(self, quality):
        if self.scene is None:
            return
        w, h = max(160, self.width()), max(120, self.height())
        scale = self.SUPERSAMPLE if quality >= 1.0 else self.INTERACTIVE_SCALE
        self._worker.request(self.scene, self._camera(), int(w * scale), int(h * scale), quality)

    def _render_interactive(self):
        self._render(0.35)
        self._settle.start()

    def _render_final(self):
        self._settle.stop()
        self._render(1.0)

    def _on_frame(self, arr, w, h, seq):
        if seq < self._img_seq:
            return
        self._img_seq = seq
        self._img = QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888).copy()
        self.update()

    def grab_image(self):
        return self._img

    def closeEvent(self, e):
        self._worker.stop()
        super().closeEvent(e)

    # ── Painting ────────────────────────────────────────────────────────────

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(20, 21, 24))
        if self._img is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(self.rect(), self._img)
        f = QFont("Segoe UI")
        f.setPixelSize(max(10, theme.FONT_SIZE_SMALL - 1))
        p.setFont(f)
        p.setPen(QColor(theme.TEXT_DIM))
        p.drawText(10, self.height() - 26,
                   "Left drag: orbit    Middle / right drag or Shift+drag: pan    "
                   "Wheel: zoom    Double click: reset")
        p.drawText(10, self.height() - 10,
                   "yaw {:.0f} deg   tilt {:.0f}%   zoom {:.2f}x   exaggeration {:.2f}x{}".format(
                       self.yaw % 360, self.pitch * 100, self.zoom, self.exag,
                       "   " + self.hint if self.hint else ""))

    def resizeEvent(self, e):
        self._settle.start()

    # ── Interaction ─────────────────────────────────────────────────────────

    def mousePressEvent(self, e):
        self._drag_pos = e.pos()
        pan_button = e.button() in (Qt.MiddleButton, Qt.RightButton)
        shift = bool(e.modifiers() & Qt.ShiftModifier)
        self._drag_mode = "pan" if (pan_button or shift) else "orbit"
        self.setCursor(Qt.SizeAllCursor if self._drag_mode == "pan" else Qt.ClosedHandCursor)
        e.accept()

    def mouseMoveEvent(self, e):
        if self._drag_pos is None:
            return
        d = e.pos() - self._drag_pos
        self._drag_pos = e.pos()
        if self._drag_mode == "pan":
            # Pan in the surface plane, along the camera's own axes, scaled by
            # the current zoom so a drag moves the same distance on screen
            # whatever the camera distance.
            size = float(max(self.scene["height"].shape)) if self.scene is not None else 100.0
            k = size / (max(self.width(), 1) * max(self.zoom, 0.05)) * 1.6
            yaw = math.radians(self.yaw)
            rx, ry = math.cos(yaw), math.sin(yaw)          # screen-right in surface axes
            fx, fy = math.sin(yaw), -math.cos(yaw)         # screen-up (into the scene)
            self.pan[0] -= (d.x() * rx - d.y() * fx) * k
            self.pan[1] -= (d.x() * ry - d.y() * fy) * k
        else:
            self.yaw += d.x() * 0.35   # the surface follows the cursor: drag left turns it left
            self.pitch = min(1.0, max(0.0, self.pitch + d.y() * 0.004))
        self._render_interactive()
        e.accept()

    def mouseReleaseEvent(self, e):
        self._drag_pos = None
        self._drag_mode = None
        self.setCursor(Qt.OpenHandCursor)
        self._render_final()
        e.accept()

    def mouseDoubleClickEvent(self, e):
        self.reset_camera()
        e.accept()

    def reset_camera(self):
        self.yaw = self.RESET["yaw"]
        self.pitch = self.RESET["pitch"]
        self.zoom = self.RESET["zoom"]
        self.pan = list(self.RESET["pan"])
        self._render_final()

    def wheelEvent(self, e):
        delta = e.pixelDelta().y() * 2 or e.angleDelta().y()
        if not delta:
            return
        factor = 1.15 ** (max(-480, min(480, delta)) / 120.0)
        self.zoom = min(8.0, max(0.25, self.zoom * factor))
        self._render_interactive()
        e.accept()

    def keyPressEvent(self, e):
        k = e.key()
        step = 8.0 if e.modifiers() & Qt.ShiftModifier else 3.0
        if k == Qt.Key_Left:
            self.yaw -= step
        elif k == Qt.Key_Right:
            self.yaw += step
        elif k == Qt.Key_Up:
            self.pitch = min(1.0, self.pitch + step * 0.01)
        elif k == Qt.Key_Down:
            self.pitch = max(0.0, self.pitch - step * 0.01)
        elif k in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom = min(8.0, self.zoom * 1.15)
        elif k in (Qt.Key_Minus, Qt.Key_Underscore):
            self.zoom = max(0.25, self.zoom / 1.15)
        elif k in (Qt.Key_Home, Qt.Key_R):
            self.reset_camera()
            return
        else:
            super().keyPressEvent(e)
            return
        self._render_interactive()
        e.accept()


class Surface3DDialog(QDialog):
    def __init__(self, data, ramp, stretch, parent=None):
        super().__init__(parent)
        self.setWindowTitle("TIPS Thermal Surface 3D")
        self.setStyleSheet(theme.GLOBAL_QSS)
        self.resize(1080, 720)
        self.data = data
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)
        self.view = Surface3DView(self)
        root.addWidget(self.view, 1)

        bar = QGridLayout()
        bar.setHorizontalSpacing(8)
        bar.setVerticalSpacing(4)

        def lbl(t):
            l = QLabel(t, self)
            l.setStyleSheet(theme.field_label_style())
            return l

        self.sl_exag = QSlider(Qt.Horizontal, self)
        self.sl_exag.setRange(0, 400)
        self.sl_exag.setValue(100)
        self.combo_ramp = QComboBox(self)
        for l_, k in RAMPS:
            self.combo_ramp.addItem(l_, k)
        self.combo_ramp.setCurrentIndex(max(0, self.combo_ramp.findData(ramp)))
        self.combo_stretch = QComboBox(self)
        for l_, k in STRETCHES:
            self.combo_stretch.addItem(l_, k)
        self.combo_stretch.setCurrentIndex(max(0, self.combo_stretch.findData(stretch)))
        self.sl_az = QSlider(Qt.Horizontal, self)
        self.sl_az.setRange(0, 359)
        self.sl_az.setValue(315)
        self.sl_alt = QSlider(Qt.Horizontal, self)
        self.sl_alt.setRange(5, 90)
        self.sl_alt.setValue(45)
        self.sl_shade = QSlider(Qt.Horizontal, self)
        self.sl_shade.setRange(0, 100)
        self.sl_shade.setValue(60)
        self.chk_drape = QCheckBox("Drape EO image", self)
        self.chk_drape.setEnabled(data.get("eo") is not None)
        self.chk_drape.setChecked(data.get("eo") is not None)
        self.sl_opacity = QSlider(Qt.Horizontal, self)
        self.sl_opacity.setRange(0, 100)
        self.sl_opacity.setValue(75)
        self.sl_opacity.setEnabled(data.get("eo") is not None)
        self.sl_depth = QSlider(Qt.Horizontal, self)
        self.sl_depth.setRange(0, 80)
        self.sl_depth.setValue(35)
        self.sl_depth.setToolTip(
            "Fades distant ground toward the background. Without it a perspective "
            "view reads as a flat pattern rather than as depth.")
        self.sl_relief = QSlider(Qt.Horizontal, self)
        self.sl_relief.setRange(0, 80)
        self.sl_relief.setValue(int(round(data.get("relief_sigma", 3.0) * 10)))
        self.sl_relief.setToolTip(
            "Smoothing of the relief only, in preview cells. Colours are not affected, "
            "so values stay faithful while the surface stays readable.")

        bar.addWidget(lbl("Exaggeration"), 0, 0); bar.addWidget(self.sl_exag, 0, 1)
        bar.addWidget(lbl("Colours"), 0, 2); bar.addWidget(self.combo_ramp, 0, 3)
        bar.addWidget(lbl("Stretch"), 0, 4); bar.addWidget(self.combo_stretch, 0, 5)
        bar.addWidget(lbl("Sun azimuth"), 1, 0); bar.addWidget(self.sl_az, 1, 1)
        bar.addWidget(lbl("Sun altitude"), 1, 2); bar.addWidget(self.sl_alt, 1, 3)
        bar.addWidget(lbl("Shading"), 1, 4); bar.addWidget(self.sl_shade, 1, 5)
        bar.addWidget(lbl("Relief smoothing"), 2, 0); bar.addWidget(self.sl_relief, 2, 1)
        bar.addWidget(lbl("Depth cue"), 2, 2); bar.addWidget(self.sl_depth, 2, 3)
        bar.addWidget(self.chk_drape, 2, 4)
        bar.addWidget(lbl("Overlay opacity"), 3, 0); bar.addWidget(self.sl_opacity, 3, 1)
        btns = QWidget(self)
        bl = QHBoxLayout(btns)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        btn_reset = QPushButton("Reset view", self)
        btn_reset.setStyleSheet(SECONDARY_BUTTON_STYLE)
        btn_reset.clicked.connect(self.view.reset_camera)
        btn_save = QPushButton("Save image", self)
        btn_save.setStyleSheet(SECONDARY_BUTTON_STYLE)
        btn_save.clicked.connect(self._save)
        bl.addWidget(btn_reset)
        bl.addWidget(btn_save)
        bar.addWidget(btns, 2, 5)
        self._relief_timer = QTimer(self)
        self._relief_timer.setSingleShot(True)
        self._relief_timer.timeout.connect(self._reshape)
        self.sl_relief.valueChanged.connect(lambda _v: self._relief_timer.start(120))
        self.sl_depth.valueChanged.connect(self._on_depth_cue)
        for c in (1, 3, 5):
            bar.setColumnStretch(c, 1)
        root.addLayout(bar)

        # The temperature range the relief encodes, so a reader can convert
        # what they see back into degrees rather than guessing.
        info = QLabel(
            "Relief spans {:.2f} to {:.2f} (clipped range of the source values) at "
            "{:.3f} m per unit. Preview grid {} x {} cells, 1:{} of the source, "
            "smoothing {:.1f} cells.".format(
                data["t_low"], data["t_high"], data["vertical_scale"],
                data["z"].shape[1], data["z"].shape[0], data.get("step", 1),
                data.get("sigma", 0.0)), self)
        info.setWordWrap(True)
        info.setStyleSheet(theme.hint_style())
        root.addWidget(info)

        self._recolor_timer = QTimer(self)
        self._recolor_timer.setSingleShot(True)
        self._recolor_timer.timeout.connect(self._recolor)
        for w in (self.sl_az, self.sl_alt, self.sl_shade, self.sl_opacity):
            w.valueChanged.connect(lambda _v: self._recolor_timer.start(90))
        for w in (self.combo_ramp, self.combo_stretch):
            w.currentIndexChanged.connect(lambda _v: self._recolor_timer.start(10))
        self.chk_drape.toggled.connect(lambda _v: self._recolor_timer.start(10))
        self.sl_exag.valueChanged.connect(self._on_exag)
        self._recolor()

    def _on_depth_cue(self, v):
        self.view.depth_cue = v / 100.0
        self.view._render_interactive()

    def _on_exag(self, v):
        self.view.exag = v / 100.0
        self.view._render_interactive()

    def closeEvent(self, e):
        self.view._worker.stop()
        super().closeEvent(e)

    def _reshape(self):
        """Rebuilds the height field after the relief-smoothing slider moved."""
        d = self.data
        d["z"] = ts.height_field(d["t_raw"], d["t_low"], d["t_high"],
                                 d["vertical_scale"], self.sl_relief.value() / 10.0)
        self._recolor()

    def _recolor(self):
        d = self.data
        z = d["z"]
        hs = ts.hillshade(z, d["cell_m"], d["cell_m"], self.sl_az.value(), self.sl_alt.value())
        base = ts.colorize(d["t"], d["t_low"], d["t_high"], self.combo_ramp.currentData(), self.combo_stretch.currentData())
        if self.chk_drape.isChecked() and d.get("eo") is not None:
            a = self.sl_opacity.value() / 100.0
            base = (d["eo"].astype(np.float64) * a + base.astype(np.float64) * (1 - a)).astype(np.uint8)
        colors = ts.shade_rgb(base, hs, self.sl_shade.value() / 100.0)
        # Heights in cell units so relief is proportional to horizontal distance.
        self.view.set_scene(z / d["cell_m"], colors)

    def _save(self):
        img = self.view.grab_image()
        if img is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save 3D view", "thermal_surface_3d.png", "PNG (*.png);;JPEG (*.jpg)")
        if path:
            img.save(path)


class ThermalSurfaceWidget(ToolPage):
    TITLE = "Thermal Surface 3D"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.combo = self.add_row("Thermal raster", RasterCombo(self))

        self.spin_smooth = QDoubleSpinBox(self)
        self.spin_smooth.setRange(0, 20)
        self.spin_smooth.setSingleStep(0.5)
        self.spin_smooth.setValue(1.5)
        self.spin_smooth.setSuffix(" px")
        self.advanced_row("Smoothing", self.spin_smooth)

        self.spin_clip = QDoubleSpinBox(self)
        self.spin_clip.setRange(0, 10)
        self.spin_clip.setSingleStep(0.5)
        self.spin_clip.setValue(1.0)
        self.spin_clip.setSuffix(" %")
        self.spin_clip.setToolTip("Clip this percentage at both ends of the temperature range")
        self.advanced_row("Clip range", self.spin_clip)

        self.chk_auto_vs = QCheckBox("Auto", self)
        self.chk_auto_vs.setChecked(True)
        self.spin_vs = QDoubleSpinBox(self)
        self.spin_vs.setRange(0.001, 100000)
        self.spin_vs.setValue(10)
        self.spin_vs.setSuffix(" m per deg")
        self.spin_vs.setEnabled(False)
        self.chk_auto_vs.toggled.connect(lambda c: self.spin_vs.setEnabled(not c))
        w = QWidget(self)
        wl = QHBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(4)
        wl.addWidget(self.chk_auto_vs)
        wl.addWidget(self.spin_vs, 1)
        self.advanced_row("Vertical scale", w)

        self.combo_ramp = QComboBox(self)
        for l_, k in RAMPS:
            self.combo_ramp.addItem(l_, k)
        self.add_row("Colours", self.combo_ramp)
        self.combo_stretch = QComboBox(self)
        for l_, k in STRETCHES:
            self.combo_stretch.addItem(l_, k)
        self.advanced_row("Stretch", self.combo_stretch)

        self.combo_eo = LayerCombo(self, role="eo", allow_empty=True)
        set_layer_filters(self.combo_eo, "RasterLayer")
        self.combo_eo.setAllowEmptyLayer(True)
        self.combo_eo.setLayer(None)
        self.add_row("Drape EO", self.combo_eo)

        self.spin_opacity = QDoubleSpinBox(self)
        self.spin_opacity.setRange(0, 1)
        self.spin_opacity.setSingleStep(0.05)
        self.spin_opacity.setValue(0.75)
        self.advanced_row("EO opacity", self.spin_opacity)

        self.combo_detail = QComboBox(self)
        for label, cells in [("Fast (300 cells)", 300), ("Balanced (420 cells)", 420),
                             ("Detailed (600 cells)", 600), ("Maximum (850 cells)", 850)]:
            self.combo_detail.addItem(label, cells)
        self.combo_detail.setCurrentIndex(2)
        self.combo_detail.setToolTip(
            "Size of the grid the 3D view draws. The raster is read decimated to this "
            "size, so a larger value costs more time and memory but resolves finer relief. "
            "It affects the interactive view only, never exported products.")
        self.advanced_row("Preview detail", self.combo_detail)

        self.btn_view = self.secondary_button("Open 3D view", self._open_view, "layers")
        self.add_widget(self.btn_view)
        self.out = OutputRow("surface", parent=self)
        self.add_row("Output prefix", self.out)
        self.add_run_button("Export surface products", self._export, "export")

    def _open_view(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a thermal raster.")
        eo = self.combo_eo.currentLayer()
        ramp, stretch = self.combo_ramp.currentData(), self.combo_stretch.currentData()

        def done(data):
            dlg = Surface3DDialog(data, ramp, stretch, self.iface.mainWindow() if self.iface else None)
            dlg.show()
            self._dialog = dlg
            self.set_status("3D view opened: {} x {} cells at 1:{} of the source.".format(
                data["z"].shape[1], data["z"].shape[0], data["step"]))

        self.submit("Thermal surface preview", build_preview, {
            "thermal_path": layer_path(layer), "smooth_sigma": self.spin_smooth.value(),
            "clip_percent": self.spin_clip.value(), "eo_path": layer_path(eo) if eo else None,
            "max_cells": self.combo_detail.currentData(),
        }, done)

    def _export(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a thermal raster.")
        eo = self.combo_eo.currentLayer()
        prefix = self.out.resolve_prefix(PathManager.stem("Surface", layer.name()),
                                         ["@height", "@hillshade", "@relief", "@draped"])

        def done(res):
            outs = res["outputs"]
            self.loader.add_raster(outs["surface"])
            self.loader.add_raster(outs["hillshade"])
            self.loader.add_raster(outs["relief"])
            if "draped" in outs:
                self.loader.add_raster(outs["draped"])
            self.set_status("Surface: z = (T - {:.2f}) x {:.3f} m per deg. Products: {}.".format(
                res["t_low"], res["vertical_scale"], ", ".join(os.path.basename(p) for p in outs.values())))

        self.submit("Thermal surface export", ts.export_products, {
            "thermal_path": layer_path(layer), "out_prefix": prefix, "smooth_sigma": self.spin_smooth.value(),
            "clip_percent": self.spin_clip.value(),
            "vertical_scale": "auto" if self.chk_auto_vs.isChecked() else self.spin_vs.value(),
            "ramp": self.combo_ramp.currentData(), "stretch": self.combo_stretch.currentData(),
            "eo_path": layer_path(eo) if eo else None, "eo_opacity": self.spin_opacity.value(),
        }, done)

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        self.btn_view.setEnabled(enabled)
