"""Inventory tab and the Insert data dialog.

Insert data indexes folders of thermal scenes without copying anything. The
Inventory tab then searches that index by place (centre + radius), by
attributes (date, time of day, day/night, name) or both at once, and loads the
chosen GeoTIFFs into QGIS.
"""

from __future__ import annotations

import datetime as dt
import html
import os

from qgis.PyQt.QtCore import QDate, QSize, Qt, QTime, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QPixmap, QTextDocument
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QPushButton,
    QTimeEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
)

try:
    from ..core import inventory as inv
    from .icons import get_icon
    from . import theme
except (ImportError, ValueError):
    from core import inventory as inv
    from gui.icons import get_icon
    from gui import theme

MAX_CARDS = 150
SOFT = "#B8BAC6"      # secondary text
PANEL_QSS = (
    "QLabel, QCheckBox, QLineEdit, QComboBox, QDateEdit, QTimeEdit, QPushButton, QToolButton"
    "{font-size:12px;font-weight:normal;}"
    "QLabel{color:%s;}" % theme.TEXT
)
#: 12 px, regular weight, for the controls of the Inventory panel (see the note in InventoryPanel).
SMALL_TEXT_QSS = "font-size:12px;font-weight:normal;"
FILTER_FONT_QSS = (
    "QFrame#FilterBox QLabel, QFrame#FilterBox QCheckBox, QFrame#FilterBox QLineEdit, "
    "QFrame#FilterBox QComboBox, QFrame#FilterBox QDateEdit, QFrame#FilterBox QTimeEdit, "
    "QFrame#FilterBox QPushButton, QFrame#FilterBox QToolButton{font-size:12px;font-weight:normal;}"
    "QFrame#FilterBox QLabel{color:%s;}" % theme.TEXT
)
THUMB = 104


class InsertDataDialog(QDialog):
    """Pick folders and index them. Files stay where they are."""

    ingested = pyqtSignal()

    def __init__(self, inventory, parent=None):
        super().__init__(parent)
        self.inventory = inventory
        self._cancel = False
        self.setStyleSheet(theme.GLOBAL_QSS + PANEL_QSS)
        self.setWindowTitle("Insert data")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        note = QLabel("Choose folders with your scenes. They are indexed in place; nothing is copied.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.folders = QListWidget()
        self.folders.setMinimumHeight(110)
        lay.addWidget(self.folders)
        row = QHBoxLayout()
        add = QPushButton(get_icon("add", size=14), " Add folder")
        add.clicked.connect(self.add_folder)
        rem = QPushButton("Remove")
        rem.clicked.connect(self.remove_folder)
        row.addWidget(add)
        row.addWidget(rem)
        row.addStretch()
        lay.addLayout(row)
        self.recursive = QCheckBox("Include sub-folders")
        self.recursive.setChecked(True)
        lay.addWidget(self.recursive)
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        self.go = QPushButton("Index folders")
        self.go.clicked.connect(self.run)
        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self.close_or_cancel)
        row.addWidget(self.go)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        self._running = False

    def add_folder(self):
        start = self.folders.item(self.folders.count() - 1).text() if self.folders.count() else ""
        path = QFileDialog.getExistingDirectory(self, "Select a scene folder", start)
        if path and path not in [self.folders.item(i).text() for i in range(self.folders.count())]:
            self.folders.addItem(path)

    def remove_folder(self):
        for item in self.folders.selectedItems():
            self.folders.takeItem(self.folders.row(item))

    def close_or_cancel(self):
        if self._running:
            self._cancel = True
        else:
            self.accept()

    def _progress(self, done, total, name):
        self.bar.setMaximum(max(total, 1))
        self.bar.setValue(done)
        if name:
            self.status.setText("Reading {}  ({} of {})".format(name, done + 1, total))
        QApplication.processEvents()
        return not self._cancel

    def run(self):
        paths = [self.folders.item(i).text() for i in range(self.folders.count())]
        if not paths:
            self.status.setText("Add at least one folder.")
            return
        self._cancel = False
        self._running = True
        self.go.setEnabled(False)
        self.close_btn.setText("Stop")
        self.bar.setVisible(True)
        self.bar.setValue(0)
        try:
            result = self.inventory.ingest(paths, self.recursive.isChecked(), self._progress)
        except Exception as exc:
            self.status.setText("Could not index: {}".format(exc))
            result = None
        finally:
            self._running = False
            self.go.setEnabled(True)
            self.close_btn.setText("Close")
            self.bar.setVisible(False)
        if result is None:
            return
        if result["found"] == 0:
            self.status.setText("No GeoTIFF files found in the chosen folders.")
        else:
            text = "{} new, {} refreshed.".format(result["added"], result["updated"])
            if result.get("masks"):
                text += "  {} UDM mask file{} left out (masks are not listed as scenes).".format(
                    result["masks"], "" if result["masks"] == 1 else "s")
            if result["stopped"]:
                text = "Stopped. " + text
            if result["skipped"]:
                text += "  {} skipped (not georeferenced): {}".format(
                    len(result["skipped"]), "; ".join(result["skipped"][:3]) + (" …" if len(result["skipped"]) > 3 else ""))
            self.status.setText(text)
        self.ingested.emit()


class SceneCard(QFrame):
    """One scene in the results list."""

    load_clicked = pyqtSignal(str)
    toggled = pyqtSignal()

    _pixmaps = {}

    def __init__(self, rec, distance, loaded, parent=None):
        super().__init__(parent)
        self.rec = rec
        exists = os.path.exists(rec["path"])
        self.setObjectName("SceneCard")
        self.setStyleSheet(
            "QFrame#SceneCard{{background:{bg};border:1px solid {bd};border-radius:4px;}}"
            "QLabel{{background:transparent;color:{fg};font-size:11px;font-weight:normal;}}".format(
                bg=theme.BG_SURFACE, bd=theme.BORDER, fg=theme.TEXT))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(4)
        lay = QHBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        outer.addLayout(lay)
        self.check = QCheckBox()
        self.check.setEnabled(exists)
        self.check.toggled.connect(lambda *_: self.toggled.emit())
        lay.addWidget(self.check, 0, Qt.AlignTop)

        thumb = QLabel()
        thumb.setFixedSize(THUMB, THUMB)
        thumb.setAlignment(Qt.AlignCenter)
        thumb.setStyleSheet("background:{};border:1px solid {};".format(theme.BG_INPUT, theme.BORDER))
        pm = self._pixmap(rec.get("thumbnail"))
        if pm is not None:
            thumb.setPixmap(pm)
        else:
            thumb.setText("No preview")
        lay.addWidget(thumb, 0, Qt.AlignTop)

        info = self.info = QLabel()
        info.setTextFormat(Qt.RichText)
        info.setWordWrap(True)
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        info.setText(self._html(rec, distance, exists, loaded))
        info.setMinimumWidth(120)
        info.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lay.addWidget(info, 1)

        btn = QToolButton()
        btn.setIcon(get_icon("load", size=20))
        btn.setIconSize(QSize(20, 20))
        btn.setToolTip("Load into QGIS" if exists else "File not found")
        btn.setEnabled(exists)
        btn.setFixedSize(34, 34)
        btn.clicked.connect(lambda: self.load_clicked.emit(rec["id"]))
        lay.addWidget(btn, 0, Qt.AlignTop)

        if not exists:
            self.setEnabled(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()

    def _fit_height(self):
        """Grow or shrink to the wrapped text so neighbouring cards never overlap."""
        # QLabel under-counts rich text with a table, so measure the text the way it is drawn.
        width = max(self.info.width(), 120)
        doc = QTextDocument()
        doc.setDefaultFont(self.info.font())
        doc.setHtml(self.info.text())
        doc.setTextWidth(width)
        text_h = max(int(doc.size().height()) + 6, self.info.heightForWidth(width))
        self.info.setMinimumHeight(text_h)                 # the label gets all the room its text needs
        need = max(THUMB + 18, text_h + 24)
        if self.height() != need or self.minimumHeight() != need:
            self.setFixedHeight(need)
            self.updateGeometry()
            if self.parentWidget() is not None:
                self.parentWidget().update()

    @classmethod
    def _pixmap(cls, path):
        if not path or not os.path.exists(path):
            return None
        try:
            key = (path, os.path.getmtime(path))
        except OSError:
            return None
        if key not in cls._pixmaps:
            pm = QPixmap(path)
            cls._pixmaps[key] = (pm.scaled(THUMB - 2, THUMB - 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                                 if not pm.isNull() else None)
            if len(cls._pixmaps) > 400:
                cls._pixmaps.pop(next(iter(cls._pixmaps)))
        return cls._pixmaps[key]

    @staticmethod
    def _html(rec, distance, exists, loaded):
        esc = html.escape
        c = rec["corners"]
        names = ("NW", "NE", "SE", "SW")
        pts = {n: esc(inv.fmt_latlon(p[0], p[1], 3)) for n, p in zip(names, c)}
        corners = ("<table cellspacing='0' cellpadding='0' style='font-size:10px;color:#B8BAC6'>"
                   "<tr><td><nobr>NW {NW}</nobr></td></tr><tr><td><nobr>NE {NE}</nobr></td></tr>"
                   "<tr><td><nobr>SW {SW}</nobr></td></tr><tr><td><nobr>SE {SE}</nobr></td></tr></table>").format(**pts)
        if rec.get("kind") == "eo":
            return SceneCard._html_eo(rec, distance, exists, loaded, corners)
        date_line, time_line = inv.fmt_when(rec)
        dn = rec.get("day_night", "Unknown")
        colour = {"Day": "#E9B04E", "Night": "#8FA8FF"}.get(dn, "#A4A6B3")
        facts = []
        if rec.get("platform"):
            facts.append(esc(str(rec["platform"])))
        gsd = rec.get("gsd_m") or rec.get("pixel_size")
        if gsd:
            facts.append("{:g} m".format(gsd))
        if rec.get("sun_elevation") is not None:
            facts.append("sun {:.0f}°".format(rec["sun_elevation"]))
        if rec.get("cloud_pct") is not None:
            facts.append("cloud {:g}%".format(rec["cloud_pct"]))
        facts.append("{} × {}".format(rec["width"], rec["height"]))
        facts.append("{:g} MB".format(rec["size_mb"]))
        if distance is not None:
            facts.append("{:.1f} km away".format(distance) if distance > 0 else "covers this point")
        place = ", ".join(str(rec[k]) for k in ("province", "country") if rec.get(k))
        title = esc(os.path.splitext(rec["name"])[0]).replace("_", "_&#8203;")
        out = ["<div style='font-size:12px;color:#FFFFFF'>{}".format(title)]
        if loaded:
            out.append(" <span style='color:{}'>· in project</span>".format(theme.GREEN))
        if not exists:
            out.append(" <span style='color:{}'>· file not found</span>".format(theme.RED))
        out.append("</div>")
        out.append("<div style='font-size:11px;color:#FFFFFF'>{}&nbsp;&nbsp;<span style='color:{}'>{}</span>&nbsp;&nbsp;"
                   "<span style='color:{}'>{}</span></div>".format(esc(date_line), SOFT, esc(time_line), colour, esc(dn.upper())))
        out.append("<div style='font-size:11px;color:{}'>Centre&nbsp;&nbsp;<span style='color:#FFFFFF'>{}</span>{}</div>".format(
            SOFT, esc(inv.fmt_latlon(*rec["centre"])), " · " + esc(place) if place else ""))
        out.append(corners)
        out.append("<div style='color:#8E90A0;font-size:10px'>{}</div>".format(" · ".join(facts)))
        if not rec.get("has_metadata"):
            out.append("<div style='color:#8E90A0;font-size:10px'>No metadata file beside this image.</div>")
        return "".join(out)


def _eo_html(rec, distance, exists, loaded, corners):
    """Card text for an EO base layer: what the file itself says, with no capture date or time."""
    esc = html.escape
    title = esc(os.path.splitext(rec["name"])[0]).replace("_", "_&#8203;")
    out = ["<div style='font-size:12px;color:#FFFFFF'>{}".format(title)]
    if loaded:
        out.append(" <span style='color:{}'>· in project</span>".format(theme.GREEN))
    if not exists:
        out.append(" <span style='color:{}'>· file not found</span>".format(theme.RED))
    out.append("</div>")
    out.append("<div style='font-size:11px'><span style='color:#2FB5A5'>EO BASE LAYER</span>"
               "&nbsp;&nbsp;<span style='color:#FFFFFF'>{} bands</span></div>".format(rec.get("bands", "?")))
    out.append("<div style='font-size:11px;color:{}'>Centre&nbsp;&nbsp;<span style='color:#FFFFFF'>{}</span></div>".format(
        SOFT, esc(inv.fmt_latlon(*rec["centre"]))))
    out.append(corners)
    facts = []
    gsd = rec.get("pixel_size")
    if gsd:
        facts.append("{:g} {}".format(gsd, "deg/px" if gsd < 0.01 and str(rec.get("crs", "")).endswith("4326") else "m/px"))
    facts.append("{} × {}".format(rec["width"], rec["height"]))
    if rec.get("crs"):
        facts.append(esc(str(rec["crs"])))
    facts.append("{:g} MB".format(rec["size_mb"]))
    if distance is not None:
        facts.append("{:.1f} km away".format(distance) if distance > 0 else "covers this point")
    out.append("<div style='color:#8E90A0;font-size:10px'>{}</div>".format(" · ".join(facts)))
    return "".join(out)


SceneCard._html_eo = staticmethod(_eo_html)


class InventoryPanel(QWidget):
    """Search the index and load scenes."""

    def __init__(self, iface, loader, inventory, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.loader = loader
        self.inventory = inventory
        self._cards = []
        self._shown = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

        # No stylesheet on the panel itself. A stylesheet set here (even a one-line font rule) crashed
        # QGIS 3.16 / Qt 5.11 at start-up when this panel, which holds QDateEdit/QTimeEdit, was added to
        # the dock's tab widget (reproduced: 100% of real launches). The dock's own stylesheet already
        # reaches every child; the 12 px text below is applied to the filter box and footer controls.
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # ---- filters ------------------------------------------------------
        box = QFrame()
        box.setObjectName("FilterBox")
        box.setStyleSheet("QFrame#FilterBox{{background:{};border:1px solid {};border-radius:4px;}}"
                          "QFrame#FilterBox QLabel{{background:transparent;}}".format(theme.BG_SURFACE, theme.BORDER)
                          + FILTER_FONT_QSS)
        grid = QGridLayout(box)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)

        def label(text):
            lab = QLabel(text)
            lab.setStyleSheet("color:{};".format(SOFT))
            return lab

        self.lat = QLineEdit()
        self.lat.setPlaceholderText("Latitude")
        self.lon = QLineEdit()
        self.lon.setPlaceholderText("Longitude")
        self.buffer = QLineEdit()
        self.buffer.setPlaceholderText("Buffer km (20)")
        self.buffer.setToolTip("Search radius around the centre. Empty means {:g} km.".format(inv.DEFAULT_BUFFER_KM))
        self.map_btn = QToolButton()
        self.map_btn.setIcon(get_icon("target", size=16))
        self.map_btn.setToolTip("Use the centre of the map view")
        self.map_btn.clicked.connect(self.use_map_centre)
        grid.addWidget(label("Place"), 0, 0)
        grid.addWidget(self.lat, 0, 1)
        grid.addWidget(self.lon, 0, 2)
        grid.addWidget(self.buffer, 0, 3)
        grid.addWidget(self.map_btn, 0, 4)

        self.use_date = QCheckBox("Date")
        self.d_from = QDateEdit()
        self.d_to = QDateEdit()
        for w in (self.d_from, self.d_to):
            w.setCalendarPopup(True)
            w.setDisplayFormat("dd MMM yyyy")
            w.setDate(QDate.currentDate())
            w.setEnabled(False)
        self.use_date.toggled.connect(lambda on: (self.d_from.setEnabled(on), self.d_to.setEnabled(on)))
        grid.addWidget(self.use_date, 1, 0)
        grid.addWidget(self.d_from, 1, 1, 1, 2)
        grid.addWidget(self.d_to, 1, 3, 1, 2)

        self.use_time = QCheckBox("Time")
        self.t_from = QTimeEdit(QTime(0, 0))
        self.t_to = QTimeEdit(QTime(23, 59))
        for w in (self.t_from, self.t_to):
            w.setDisplayFormat("HH:mm")
            w.setEnabled(False)
        self.use_time.toggled.connect(lambda on: (self.t_from.setEnabled(on), self.t_to.setEnabled(on)))
        self.basis = QComboBox()
        self.basis.addItem("Local", "local")
        self.basis.addItem("UTC", "utc")
        self.basis.setToolTip("Which clock the date and time filters use")
        grid.addWidget(self.use_time, 2, 0)
        grid.addWidget(self.t_from, 2, 1)
        grid.addWidget(self.t_to, 2, 2)
        grid.addWidget(self.basis, 2, 3, 1, 2)

        self.daynight = QComboBox()
        self.daynight.addItem("Day or night", None)
        self.daynight.addItem("Day only", "Day")
        self.daynight.addItem("Night only", "Night")
        self.kindbox = QComboBox()
        self.kindbox.addItem("All images", None)
        self.kindbox.addItem("Thermal images", "thermal")
        self.kindbox.addItem("EO base layers (multiband)", "eo")
        self.kindbox.setToolTip("Decided from the file itself: two or more bands = EO base layer; "
                                "one temperature band = thermal.")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Name contains")
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear_filters)
        grid.addWidget(label("Filter"), 3, 0)
        grid.addWidget(self.kindbox, 3, 1, 1, 2)
        grid.addWidget(self.daynight, 3, 3, 1, 2)
        grid.addWidget(label(""), 4, 0)
        grid.addWidget(self.name, 4, 1, 1, 3)
        grid.addWidget(self.clear_btn, 4, 4)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(3, 1)
        root.addWidget(box)

        for w in (self.lat, self.lon, self.buffer, self.name):
            w.textChanged.connect(self.schedule)
        for w in (self.use_date, self.use_time):
            w.toggled.connect(self.schedule)
        for w in (self.d_from, self.d_to):
            w.dateChanged.connect(self.schedule)
        for w in (self.t_from, self.t_to):
            w.timeChanged.connect(self.schedule)
        for w in (self.basis, self.daynight, self.kindbox):
            w.currentIndexChanged.connect(self.schedule)

        # ---- result bar ------------------------------------------------------
        bar = QHBoxLayout()
        self.count = QLabel("")
        bar.addWidget(self.count, 1)
        self.select_all = QCheckBox("Select all")
        self.select_all.toggled.connect(self.set_all)
        bar.addWidget(self.select_all)
        root.addLayout(bar)

        self.results = QScrollArea()
        self.results.setWidgetResizable(True)
        self.results.setFrameShape(QFrame.NoFrame)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._holder = QWidget()
        self._column = QVBoxLayout(self._holder)
        self._column.setContentsMargins(0, 0, 4, 0)
        self._column.setSpacing(6)
        self._column.addStretch()
        self.results.setWidget(self._holder)
        root.addWidget(self.results, 1)

        foot = QHBoxLayout()
        self.load_btn = QPushButton(get_icon("load", size=16), " Load selected")
        self.load_btn.clicked.connect(self.load_selected)
        self.remove_btn = QPushButton("Remove from index")
        self.remove_btn.setToolTip("Forget the selected scenes. Their files are not touched.")
        self.remove_btn.clicked.connect(self.remove_selected)
        foot.addWidget(self.load_btn, 1)
        foot.addWidget(self.remove_btn)
        root.addLayout(foot)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        for w in (self.count, self.select_all, self.load_btn, self.remove_btn, self.status):
            w.setStyleSheet(SMALL_TEXT_QSS)
        self.count.setStyleSheet(SMALL_TEXT_QSS + "color:{};".format(theme.TEXT))
        self.status.setStyleSheet(SMALL_TEXT_QSS + "color:{};".format(theme.TEXT))
        self.refresh()

    # ---------------------------------------------------------------- filters
    def schedule(self, *args):
        self._timer.start()

    def clear_filters(self):
        for w in (self.lat, self.lon, self.buffer, self.name):
            w.clear()
        self.use_date.setChecked(False)
        self.use_time.setChecked(False)
        self.daynight.setCurrentIndex(0)
        self.kindbox.setCurrentIndex(0)
        self.refresh()

    def use_map_centre(self):
        try:
            canvas = self.iface.mapCanvas()
            crs = canvas.mapSettings().destinationCrs()
            tr = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance())
            p = tr.transform(canvas.center())
            self.lat.setText("{:.5f}".format(p.y()))
            self.lon.setText("{:.5f}".format(p.x()))
        except Exception as exc:
            self.status.setText("Could not read the map centre: {}".format(exc))

    @staticmethod
    def _number(text):
        try:
            return float(text.strip().replace(",", "."))
        except ValueError:
            return None

    def _location(self):
        """(lat, lon, buffer_km) with ``lat``/``lon`` None unless both are valid."""
        lat_text = self.lat.text()
        # A pasted "lat, lon" pair in the first box fills both.
        if "," in lat_text and not self.lon.text().strip():
            a, _, b = lat_text.partition(",")
            if self._number(a) is not None and self._number(b) is not None:
                self.lon.blockSignals(True)
                self.lat.blockSignals(True)
                self.lat.setText(a.strip())
                self.lon.setText(b.strip())
                self.lat.blockSignals(False)
                self.lon.blockSignals(False)
        lat, lon = self._number(self.lat.text()), self._number(self.lon.text())
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None, None, None
        return lat, lon, self._number(self.buffer.text())

    def _query(self):
        lat, lon, buf = self._location()
        q = dict(lat=lat, lon=lon, buffer_km=buf, day_night=self.daynight.currentData(),
                 text=self.name.text(), time_basis=self.basis.currentData(), kind=self.kindbox.currentData())
        if self.use_date.isChecked():
            q["date_from"] = self.d_from.date().toPyDate()
            q["date_to"] = self.d_to.date().toPyDate()
        if self.use_time.isChecked():
            q["time_from"] = self.t_from.time().toPyTime()
            q["time_to"] = self.t_to.time().toPyTime()
        return q

    # ---------------------------------------------------------------- results
    def _loaded_paths(self):
        out = set()
        for layer in QgsProject.instance().mapLayers().values():
            try:
                out.add(os.path.abspath(layer.source().split("|")[0]))
            except Exception:
                pass
        return out

    def refresh(self):
        self._seed_dates()
        results = self.inventory.search(**self._query())
        for card in self._cards:
            self._column.removeWidget(card)
            card.deleteLater()
        self._cards = []
        self.select_all.blockSignals(True)
        self.select_all.setChecked(False)
        self.select_all.blockSignals(False)
        loaded = self._loaded_paths()
        for rec, dist in results[:MAX_CARDS]:
            card = SceneCard(rec, dist, os.path.abspath(rec["path"]) in loaded)
            card.load_clicked.connect(lambda rid: self.load_ids([rid]))
            card.toggled.connect(self._update_buttons)
            self._column.insertWidget(self._column.count() - 1, card)
            self._cards.append(card)
        total = len(self.inventory.records)
        lat, lon, buf = self._location()
        if not total:
            self.count.setText("Inventory is empty. Use Insert data to index your scene folders.")
        else:
            text = "{} of {} scenes".format(len(results), total)
            if lat is not None:
                text += " within {:g} km of {}".format(buf if buf else inv.DEFAULT_BUFFER_KM, inv.fmt_latlon(lat, lon))
            if len(results) > MAX_CARDS:
                text += " · showing the first {}. Narrow the search to see the rest.".format(MAX_CARDS)
            self.count.setText(text)
        self.count.setTextFormat(Qt.RichText)
        self.count.setWordWrap(True)
        self._update_buttons()

    def _seed_dates(self):
        """Default the date boxes to the span of the data, unless the user is using them."""
        if self.use_date.isChecked() or not self.inventory.records:
            return
        days = []
        for rec in self.inventory.records.values():
            raw = rec.get("utc")
            if raw:
                days.append(dt.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S").date())
        if days:
            for w, d in ((self.d_from, min(days)), (self.d_to, max(days))):
                w.blockSignals(True)
                w.setDate(QDate(d.year, d.month, d.day))
                w.blockSignals(False)

    def selected_ids(self):
        return [c.rec["id"] for c in self._cards if c.check.isChecked()]

    def _update_buttons(self, *args):
        n = len(self.selected_ids())
        self.load_btn.setText(" Load selected ({})".format(n) if n else " Load selected")
        self.load_btn.setEnabled(n > 0)
        self.remove_btn.setEnabled(n > 0)

    def set_all(self, on):
        for c in self._cards:
            if c.check.isEnabled():
                c.check.setChecked(on)

    # ---------------------------------------------------------------- actions
    def load_selected(self):
        self.load_ids(self.selected_ids())

    def load_ids(self, ids):
        loaded, failed = [], []
        for i, rid in enumerate(ids):
            rec = self.inventory.records.get(rid)
            if rec is None:
                continue
            layer = self.loader.add_raster(rec["path"], replace=False, zoom=(i == len(ids) - 1))
            (loaded if layer is not None else failed).append(rec["name"])
        if loaded:
            msg = "Loaded {}.".format(os.path.splitext(loaded[0])[0] if len(loaded) == 1
                                      else "{} scenes".format(len(loaded)))
            self.status.setText(msg + (" Could not open {}.".format(", ".join(failed)) if failed else ""))
            try:
                self.iface.messageBar().pushSuccess("Inventory", msg)
            except Exception:
                pass
        elif failed:
            self.status.setText("Could not open {}.".format(", ".join(failed)))
        self.refresh()

    def remove_selected(self):
        ids = self.selected_ids()
        if not ids:
            return
        ok = QMessageBox.question(self, "Remove from index",
                                  "Remove {} scene{} from the index? The files stay on disk.".format(
                                      len(ids), "" if len(ids) == 1 else "s"))
        if ok == QMessageBox.Yes:
            self.inventory.remove(ids)
            self.status.setText("Removed {} from the index.".format(len(ids)))
            self.refresh()
