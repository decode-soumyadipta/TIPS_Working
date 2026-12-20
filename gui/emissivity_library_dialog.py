"""Pick an emissivity from the searchable material library."""

from __future__ import annotations

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

try:
    from ..core import emissivity_library as lib
    from . import theme
except (ImportError, ValueError):
    from core import emissivity_library as lib
    from gui import theme

_QSS = ("QLabel, QLineEdit, QComboBox, QPushButton, QTableWidget {font-size:12px;font-weight:normal;}")


class EmissivityLibraryDialog(QDialog):
    """Search by name or category, then use the value for the sensor's wavelength."""

    COLUMNS = ["Material", "Category", "8-14 µm", "3-5 µm", "Confidence"]

    def __init__(self, wavelength_um=0.0, parent=None):
        super().__init__(parent)
        self.wavelength = wavelength_um
        self.chosen = None          # (Material, value) after accept
        self.setStyleSheet(theme.GLOBAL_QSS + _QSS)
        self.setWindowTitle("Emissivity library")
        self.resize(640, 560)
        lay = QVBoxLayout(self)

        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search material, e.g. concrete, basalt, roof")
        self.search.textChanged.connect(self.refresh)
        self.category = QComboBox()
        self.category.addItem("All categories", None)
        for c in lib.CATEGORIES:
            self.category.addItem(c, c)
        self.category.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.search, 1)
        row.addWidget(self.category)
        lay.addLayout(row)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.table.itemDoubleClicked.connect(lambda *_: self.use())
        lay.addWidget(self.table, 1)

        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.RichText)
        self.detail.setMinimumHeight(110)
        self.detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lay.addWidget(self.detail)

        foot = QHBoxLayout()
        self.band_note = QLabel("")
        self.band_note.setWordWrap(True)
        foot.addWidget(self.band_note, 1)
        self.use_btn = QPushButton("Use this value")
        self.use_btn.clicked.connect(self.use)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        foot.addWidget(self.use_btn)
        foot.addWidget(close)
        lay.addLayout(foot)
        caution = QLabel("Typical values. Moisture, roughness and age move them within the range shown.")
        caution.setWordWrap(True)
        caution.setStyleSheet("color:#8E90A0;font-size:11px;")
        lay.addWidget(caution)
        if wavelength_um and lib.MWIR_LOW <= wavelength_um < lib.MWIR_HIGH:
            self.band_note.setText("Sensor {:g} µm: the 3-5 µm value is used.".format(wavelength_um))
        elif wavelength_um:
            self.band_note.setText("Sensor {:g} µm: the 8-14 µm value is used.".format(wavelength_um))
        else:
            self.band_note.setText("Enter the sensor wavelength first to pick the matching window.")
        self.refresh()

    def _rows(self):
        return self._shown

    def refresh(self, *args):
        self._shown = lib.search(self.search.text(), self.category.currentData())
        self.table.setRowCount(len(self._shown))
        for r, m in enumerate(self._shown):
            cells = [m.name, m.category, "{:.2f}".format(m.lwir),
                     "{:.2f}".format(m.mwir) if m.mwir is not None else "-", m.confidence]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c in (2, 3):
                    item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r, c, item)
        if self._shown:
            self.table.selectRow(0)
        else:
            self.detail.setText("No material matches.")
        self.use_btn.setEnabled(bool(self._shown))

    def current(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self._shown[rows[0].row()] if rows and rows[0].row() < len(self._shown) else None

    def show_detail(self):
        m = self.current()
        if m is None:
            return
        value, rng, band, fell_back = m.for_wavelength(self.wavelength)
        lines = ["<div style='font-size:13px'>{}</div>".format(m.name),
                 "<div style='color:#B8BAC6'>8-14 µm: {:.2f} (range {:.2f}-{:.2f})".format(m.lwir, *m.lwir_range)]
        if m.mwir is not None:
            lines[-1] += "<br>3-5 µm: {:.2f} (range {:.2f}-{:.2f})".format(m.mwir, *m.mwir_range)
        else:
            lines[-1] += "<br>3-5 µm: no reliable single value"
        lines[-1] += "</div>"
        if m.note:
            lines.append("<div>{}</div>".format(m.note))
        if fell_back:
            lines.append("<div style='color:#E9B04E'>No 3-5 µm value for this material; the 8-14 µm value is used. Treat it with caution.</div>")
        lines.append("<div style='color:#8E90A0;font-size:11px'>Sources: {}</div>".format("; ".join(m.sources)))
        self.detail.setText("".join(lines))

    def use(self):
        m = self.current()
        if m is None:
            return
        value, _rng, _band, _fb = m.for_wavelength(self.wavelength)
        self.chosen = (m, value)
        self.accept()
