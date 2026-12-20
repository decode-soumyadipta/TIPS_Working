"""
TIPS Tool Page Base
===================

Common building blocks for tool pages so every tool looks and behaves the same:
compact label/field rows, single-band raster pickers, an output row with format
choice and auto-generated path, a run button, and background execution through
the dock's task runner.

A page runs work by emitting ``run_requested`` with a *generic job*:

    {"task_type": "generic", "label": "...", "func": callable,
     "kwargs": {...}, "on_done": callable(result)}

The dock executes ``func(progress_callback=..., is_cancelled=..., **kwargs)``
in a QgsTask and calls ``on_done(result)`` on the main thread, so pages never
need dock-specific handler code.
"""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import QgsMapLayerProxyModel, QgsProject, QgsRasterLayer, QgsVectorLayer
from qgis.gui import QgsMapLayerComboBox

try:
    from .layer_combo import LayerCombo
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from .icons import get_icon
    from . import theme
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.layer_combo import LayerCombo
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE
    from gui.icons import get_icon
    from gui import theme
    from core.path_manager import PathManager


try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


RASTER_FORMATS = [("GeoTIFF (.tif)", ".tif")]
VECTOR_FORMATS = [("GeoPackage (.gpkg)", ".gpkg"), ("Shapefile (.shp)", ".shp"),
                  ("GeoJSON (.geojson)", ".geojson"), ("KML (.kml)", ".kml"), ("CSV (.csv)", ".csv")]


def layer_path(layer) -> str:
    try:
        return layer.source().split("|")[0] if layer is not None else ""
    except RuntimeError:
        return ""


class RasterCombo(LayerCombo):
    """Thermal raster picker: every raster is listed, multi-band ones are faded out
    (TIPS tools work on one thermal band) instead of silently disappearing."""

    def __init__(self, parent=None, allow_empty=False):
        super().__init__(parent, role="thermal", allow_empty=allow_empty)


class OutputRow(QWidget):
    """Output path with format selector and an auto-generated default."""

    def __init__(self, activity_key, formats=None, parent=None):
        super().__init__(parent)
        self.activity_key = activity_key
        self.formats = formats or RASTER_FORMATS
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.edit = QLineEdit(self)
        self.edit.setPlaceholderText("Automatic (output folder)")
        lay.addWidget(self.edit, 1)
        self.combo_fmt = None
        if len(self.formats) > 1:
            self.combo_fmt = QComboBox(self)
            for label, ext in self.formats:
                self.combo_fmt.addItem(label.split(" ")[0], ext)
            self.combo_fmt.setToolTip("Output format")
            self.combo_fmt.currentIndexChanged.connect(self._sync_ext)
            lay.addWidget(self.combo_fmt)
        btn = QToolButton(self)
        btn.setText("...")
        btn.setToolTip("Choose output file")
        btn.clicked.connect(self._browse)
        lay.addWidget(btn)

    def ext(self):
        return self.combo_fmt.currentData() if self.combo_fmt else self.formats[0][1]

    def _sync_ext(self):
        t = self.edit.text().strip()
        if t:
            self.edit.setText(os.path.splitext(t)[0] + self.ext())

    def _browse(self):
        filt = ";;".join("{} (*{})".format(l, e) for l, e in self.formats)
        path, _ = QFileDialog.getSaveFileName(self, "Output", self.edit.text(), filt)
        if path:
            base, ext = os.path.splitext(path)
            if ext.lower() not in [e for _, e in self.formats]:
                path = base + self.ext()
            self.edit.setText(path)

    def resolve_prefix(self, base_name, expected_suffixes):
        """Prefix (no extension) for tools that write several products."""
        t = self.edit.text().strip()
        if t:
            return os.path.splitext(t)[0]
        return PathManager.resolve_prefix(self.activity_key, base_name, expected_suffixes)

    def resolve(self, base_name, expected_suffixes=None):
        """Explicit path if given, else a collision-free path in the output folder."""
        t = self.edit.text().strip()
        if t:
            base, ext = os.path.splitext(t)
            return base + (ext if ext else self.ext())
        if expected_suffixes:
            return PathManager.resolve_prefix(self.activity_key, base_name, expected_suffixes)
        return PathManager.resolve_output_path(self.activity_key, base_name, ext=self.ext())


class ToolPage(CollapsibleCard):
    """Base class for a single-tool page."""

    run_requested = pyqtSignal(dict)
    TITLE = "Tool"
    PRESETS = True      # show the Presets menu (pages that only display or draw set False)

    def __init__(self, iface, parent=None):
        super().__init__(title=self.TITLE, parent=parent, initially_expanded=False)
        self.iface = iface
        self.loader = None          # set by the dock (LayerLoader)
        self._inputs = []
        lay = self.contentLayout()
        lay.setSpacing(6)
        self.form = QFormLayout()
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setHorizontalSpacing(8)
        self.form.setVerticalSpacing(5)
        self.form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        lay.addLayout(self.form)
        if self.PRESETS:
            try:
                from .presets import attach_presets
            except ImportError:
                from gui.presets import attach_presets
            attach_presets(self, self.TITLE)

    # ── Builders ────────────────────────────────────────────────────────────

    def caption(self, text):
        lbl = QLabel(text, self)
        lbl.setStyleSheet(theme.field_label_style())
        return lbl

    def add_row(self, label, widget):
        self.form.addRow(self.caption(label), widget)
        self._inputs.append(widget)
        return widget

    def advanced_row(self, label, widget):
        if not hasattr(self, "_advanced"):
            toggle = self.secondary_button("Advanced settings", lambda on: self._advanced.setVisible(on))
            toggle.setCheckable(True)
            self.form.addRow(toggle)
            self._advanced = QWidget(self)
            self._advanced.setVisible(False)
            self._advanced_form = QFormLayout(self._advanced)
            self._advanced_form.setContentsMargins(0, 0, 0, 0)
            self._advanced_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            self.form.addRow(self._advanced)
        self._advanced_form.addRow(self.caption(label), widget)
        self._inputs.append(widget)
        return widget

    def add_section(self, text):
        lbl = QLabel(text.upper(), self)
        lbl.setStyleSheet(
            "font-size: {}px; color: {}; letter-spacing: 1px; padding-top: 6px; "
            "background: transparent;".format(theme.FONT_SIZE_SMALL, theme.ACCENT))
        self.form.addRow(lbl)
        return lbl

    def add_widget(self, widget):
        self.form.addRow(widget)
        self._inputs.append(widget)
        return widget

    def add_run_button(self, text, slot, icon="play"):
        self.btn_run = QPushButton(get_icon(icon, color="#FFFFFF", size=14), text, self)
        self.btn_run.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_run.clicked.connect(slot)
        self.contentLayout().addWidget(self.btn_run)
        self.lbl_status = QLabel("", self)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(theme.hint_style())
        self.contentLayout().addWidget(self.lbl_status)
        return self.btn_run

    def secondary_button(self, text, slot, icon=None):
        b = QPushButton(text, self)
        if icon:
            b.setIcon(get_icon(icon, size=14))
        b.setStyleSheet(SECONDARY_BUTTON_STYLE)
        b.clicked.connect(slot)
        return b

    # ── Execution ───────────────────────────────────────────────────────────

    def submit(self, label, func, kwargs, on_done):
        self.set_status("Running...")
        self.run_requested.emit({"task_type": "generic", "label": label, "func": func,
                                 "kwargs": kwargs, "on_done": on_done})

    def set_status(self, text):
        if hasattr(self, "lbl_status"):
            self.lbl_status.setText(text)

    def warn(self, text):
        self.set_status(text)
        if self.iface:
            self.iface.messageBar().pushWarning("TIPS", text)

    def set_enabled(self, enabled):
        for w in self._inputs:
            try:
                w.setEnabled(enabled)
            except RuntimeError:
                pass
        if hasattr(self, "btn_run"):
            self.btn_run.setEnabled(enabled)
