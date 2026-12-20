"""
TIPS Reclassify
===============

ArcGIS-style Reclassify with a remap table.

Left: the raster's existing classes -- unique values with their category label
and pixel count (for classified rasters), or value ranges (for continuous
thermal rasters). Right: the new class, typed as a number or a name. Select
several rows and use *Assign* to map them all to one new class. ``NoData``
removes a class from the output.
"""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QWidget,
)

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from .layer_colors import class_labels, class_swatches, readable_text_color
    from .classification_widget import METHOD_LABELS, RAMP_LABELS
    from . import theme
    from ..core import reclass_engine as rc
    from ..core.classification_engine import compute_histogram, compute_breaks
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from gui.layer_colors import class_labels, class_swatches, readable_text_color
    from gui.classification_widget import METHOD_LABELS, RAMP_LABELS
    from gui import theme
    from core import reclass_engine as rc
    from core.classification_engine import compute_histogram, compute_breaks
    from core.path_manager import PathManager


def _ro(text):
    it = QTableWidgetItem(str(text))
    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    return it


def _num(v):
    v = float(v)
    return str(int(v)) if v.is_integer() else "{:.6g}".format(v)


class ReclassifyWidget(ToolPage):
    PRESETS = False
    TITLE = "Reclassify"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self.mode = "unique"

        self.combo = self.add_row("Raster", RasterCombo(self))
        self.combo.layerChanged.connect(self._on_layer_changed)
        # Path the table currently describes, so selecting a different raster
        # can start from the mode that suits *it*.
        self._loaded_path = None

        mw = QWidget(self)
        ml = QHBoxLayout(mw)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(10)
        self.rb_unique = QRadioButton("Unique values", self)
        self.rb_range = QRadioButton("Ranges", self)
        self.rb_unique.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_unique)
        grp.addButton(self.rb_range)
        ml.addWidget(self.rb_unique)
        ml.addWidget(self.rb_range)
        ml.addStretch(1)
        self.add_row("Old values", mw)
        self.rb_unique.toggled.connect(lambda _c: self._load_classes())

        rw = QWidget(self)
        rl = QHBoxLayout(rw)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        self.combo_method = QComboBox(self)
        for label, key in METHOD_LABELS:
            if key != "manual":
                self.combo_method.addItem(label, key)
        self.spin_n = QSpinBox(self)
        self.spin_n.setRange(2, 32)
        self.spin_n.setValue(5)
        self.btn_classify = self.secondary_button("Classify", self._load_classes, "chart")
        rl.addWidget(self.combo_method, 1)
        rl.addWidget(self.spin_n)
        rl.addWidget(self.btn_classify)
        self.range_row = rw
        self.form.addRow(self.caption("Ranges by"), rw)

        self.table = QTableWidget(0, 5, self)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(19)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setMinimumHeight(220)
        self.add_widget(self.table)

        bw = QWidget(self)
        bl = QHBoxLayout(bw)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        for text, slot, icon in (("Assign", self._assign, "edit"), ("NoData", self._set_nodata, "stop"),
                                 ("Reset", self._reset_new, "undo"), ("Add", self._add_row, "add"),
                                 ("Delete", self._delete_rows, "trash")):
            bl.addWidget(self.secondary_button(text, slot, icon))
        bl.addStretch(1)
        self.add_widget(bw)

        cw = QWidget(self)
        cl = QHBoxLayout(cw)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        cl.addWidget(self.secondary_button("Load CSV", self._load_csv, "add"))
        cl.addWidget(self.secondary_button("Save CSV", self._save_csv, "save"))
        cl.addStretch(1)
        self.add_widget(cw)

        self.chk_missing = QCheckBox("Values not in the table become NoData", self)
        self.chk_missing.setChecked(True)
        self.add_widget(self.chk_missing)

        self.combo_ramp = QComboBox(self)
        for label, key in RAMP_LABELS:
            self.combo_ramp.addItem(label, key)
        self.add_row("Colours", self.combo_ramp)

        self.out = OutputRow("classification", parent=self)
        self.add_row("File", self.out)
        self.add_run_button("Reclassify", self._run, "layers")
        self._load_classes()

    def _set_range_row_visible(self, visible):
        self.range_row.setVisible(visible)
        label = self.form.labelForField(self.range_row)
        if label is not None:
            label.setVisible(visible)

    # ── Table content ───────────────────────────────────────────────────────

    def _set_headers(self):
        # The leading swatch shows how each class is drawn on the map right now,
        # so the table can be read against the image without consulting the
        # legend separately.
        if self.mode == "range":
            heads = ["", "From", "To", "Pixels", "New class"]
        else:
            heads = ["", "Old", "Label", "Pixels", "New class"]
        self.table.setHorizontalHeaderLabels(heads)
        hh = self.table.horizontalHeader()
        self.table.setColumnWidth(0, 26)
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        for c in range(1, 4):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)

    def _on_layer_changed(self, _layer=None):
        """Re-chooses the mode for the newly selected raster.

        Selecting a continuous raster falls back to Ranges, and without this
        that fallback would stick: a classified raster chosen afterwards would
        be shown as computed ranges instead of its own classes, which is not
        what its remap table should look like.
        """
        layer = self.combo.currentLayer()
        path = layer_path(layer) if layer is not None else None
        if path != self._loaded_path and not self.rb_unique.isChecked():
            self.rb_unique.blockSignals(True)
            self.rb_unique.setChecked(True)
            self.rb_unique.blockSignals(False)
        self._loaded_path = path
        self._load_classes()

    def _load_classes(self):
        layer = self.combo.currentLayer()
        self._loaded_path = layer_path(layer) if layer is not None else None
        self.mode = "range" if self.rb_range.isChecked() else "unique"
        self._set_range_row_visible(self.mode == "range")
        self.table.setRowCount(0)
        self._set_headers()
        if layer is None:
            return
        path = layer_path(layer)
        try:
            if self.mode == "unique":
                u = rc.unique_values(path, max_values=512)
                # Category names live in the file's sidecar, which many
                # classified rasters do not carry. Where one is missing the
                # legend's own label is used, so the row is still identifiable.
                legend = {}
                try:
                    legend = class_labels(layer)
                except Exception:
                    legend = {}
                labels = [(lbl or legend.get(float(v), "")) for v, lbl in zip(u["values"], u["labels"])]
                rows = [(_num(v), lbl, n, _num(v))
                        for v, lbl, n in zip(u["values"], labels, u["counts"])]
                self._fill(rows, swatch_values=list(u["values"]))
                self.set_status("{} unique values.".format(len(rows)))
            else:
                hist = compute_histogram(path, bins=1024)
                b = compute_breaks(hist, self.combo_method.currentData(), self.spin_n.value())
                edges = b["edges"]
                rows = [(_num(edges[i]), _num(edges[i + 1]), b["class_counts"][i], str(i + 1))
                        for i in range(len(edges) - 1)]
                mids = [(edges[i] + edges[i + 1]) / 2.0 for i in range(len(edges) - 1)]
                self._fill(rows, swatch_values=mids)
                self.set_status("{} ranges from {}.".format(len(rows), self.combo_method.currentText()))
        except ValueError as exc:
            # "Too many distinct values" is the expected signal that this raster
            # is continuous, so fall back to ranges.
            if self.mode == "unique":
                self.rb_range.setChecked(True)
                self.set_status(str(exc))
            else:
                self.warn(str(exc))
        except Exception as exc:
            # Anything else (an unreadable source, a missing band) must leave an
            # empty table and a message. This runs while the panel is being
            # built, where an escaping exception takes the whole panel down.
            self.table.setRowCount(0)
            self.set_status("Could not read this raster: {}".format(exc))

    def _fill(self, rows, swatch_values=None):
        """Fills the remap table.

        Args:
            swatch_values: One value per row to take the displayed colour from.
                For unique values that is the value itself; for a range it is
                the midpoint, which is what the map paints across that band.
        """
        self.table.setRowCount(len(rows))
        layer = self.combo.currentLayer()
        colors = {}
        if layer is not None and swatch_values:
            try:
                colors = class_swatches(layer, swatch_values)
            except Exception:
                colors = {}

        for r, (a, b, n, new) in enumerate(rows):
            sw = _ro("")
            key = float(swatch_values[r]) if swatch_values and r < len(swatch_values) else None
            col = colors.get(key) if key is not None else None
            if col is not None:
                sw.setBackground(col)
                sw.setToolTip("Drawn as {}".format(col.name()))
            else:
                sw.setToolTip("No colour is assigned to this class on the map.")
            self.table.setItem(r, 0, sw)

            if self.mode == "range":
                self.table.setItem(r, 1, QTableWidgetItem(a))
                self.table.setItem(r, 2, QTableWidgetItem(b))
            else:
                self.table.setItem(r, 1, _ro(a))
                self.table.setItem(r, 2, _ro(b))
            self.table.setItem(r, 3, _ro("{:,}".format(n) if isinstance(n, int) else n))
            new_item = QTableWidgetItem(new)
            new_item.setForeground(QColor(theme.ACCENT))
            self.table.setItem(r, 4, new_item)

    def _selected_rows(self):
        return sorted({i.row() for i in self.table.selectedItems()})

    def _assign(self):
        rows = self._selected_rows()
        if not rows:
            return self.set_status("Select rows first (Ctrl or Shift click for several).")
        text, ok = QInputDialog.getText(self, "Assign new class",
                                        "New class for {} row(s) (number or name):".format(len(rows)))
        if ok and text.strip():
            for r in rows:
                self.table.item(r, 4).setText(text.strip())

    def _set_nodata(self):
        for r in self._selected_rows():
            self.table.item(r, 4).setText("NoData")

    def _reset_new(self):
        for r in range(self.table.rowCount()):
            src = self.table.item(r, 1).text() if self.mode == "unique" else str(r + 1)
            self.table.item(r, 4).setText(src)

    def _add_row(self):
        r = self.table.rowCount()
        self.table.insertRow(r)
        # Column 0 is the read-only colour swatch; a hand-added row has no
        # class on the map yet, so it simply stays blank.
        self.table.setItem(r, 0, _ro(""))
        for c in range(1, 5):
            self.table.setItem(r, c, QTableWidgetItem(""))

    def _delete_rows(self):
        for r in reversed(self._selected_rows()):
            self.table.removeRow(r)

    def rows(self):
        out = []
        for r in range(self.table.rowCount()):
            # Columns are: 0 swatch, 1 from/old, 2 to/label, 3 pixels, 4 new.
            cells = [self.table.item(r, c).text().strip() if self.table.item(r, c) else ""
                     for c in range(5)]
            if self.mode == "range":
                if cells[1] == "" or cells[2] == "":
                    continue
                out.append({"from": cells[1], "to": cells[2], "new": cells[4]})
            else:
                if cells[1] == "":
                    continue
                out.append({"old": cells[1], "new": cells[4], "label": cells[2]})
        return out

    # ── CSV ─────────────────────────────────────────────────────────────────

    def _save_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save remap table", "remap_table.csv", "CSV (*.csv)")
        if path:
            rc.rows_to_csv(self.rows(), self.mode, path)
            self.set_status("Saved {}".format(os.path.basename(path)))

    def _load_csv(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load remap table", "", "CSV (*.csv)")
        if not path:
            return
        data = rc.rows_from_csv(path)
        self.mode = data["mode"]
        self.rb_range.blockSignals(True)
        self.rb_unique.blockSignals(True)
        (self.rb_range if self.mode == "range" else self.rb_unique).setChecked(True)
        self.rb_range.blockSignals(False)
        self.rb_unique.blockSignals(False)
        self._set_range_row_visible(self.mode == "range")
        self._set_headers()
        if self.mode == "range":
            rows = [(r["from"], r["to"], "", r["new"]) for r in data["rows"]]
            self._fill(rows)
            for i in range(self.table.rowCount()):
                for c in (1, 2):
                    self.table.item(i, c).setFlags(
                        Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
        else:
            rows = [(r["old"], r.get("label", ""), "", r["new"]) for r in data["rows"]]
            self._fill(rows)
        self.set_status("Loaded {} rows.".format(len(data["rows"])))

    # ── Run ─────────────────────────────────────────────────────────────────

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a raster.")
        rows = self.rows()
        if not rows:
            return self.warn("The remap table is empty.")
        try:
            rc.resolve_codes(rows)
        except ValueError as exc:
            return self.warn(str(exc))
        out = self.out.resolve(PathManager.stem("Reclass", layer.name(), "n{}".format(len(rows))))

        def done(res):
            legend = res["legend"]
            colors = res["colors"]
            paletted = {c: (legend[c], tuple(colors.get(c, (180, 180, 180)))) for c in legend}
            self.loader.add_raster(res["output_path"], paletted=paletted if res["dtype"] != "Float32" else None)
            parts = ["{} = {}: {:,} px".format(c, legend[c], res["class_counts"].get(c, 0)) for c in sorted(legend)]
            self.set_status("; ".join(parts))

        self.submit("Reclassify", rc.reclassify, {
            "input_path": layer_path(layer), "output_path": out, "rows": rows, "mode": self.mode,
            "missing": "nodata" if self.chk_missing.isChecked() else "keep", "ramp": self.combo_ramp.currentData(),
        }, done)
