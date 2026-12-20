"""Formal multi-page A4 map report with a live, expandable preview.

The report is a portrait A4 document:

* an optional cover page (title, site, author, summary, contents), and
* one page per captured map view with a large map, WGS 84 edge labels, north
  arrow, scale bar, colour scale, caption and observations.

Pages are drawn in a fixed logical space of 2100 x 2970 units (0.1 mm each).
The same drawing code feeds the PDF writer and the on-screen preview, so the
preview is exactly what is exported.
"""

from __future__ import annotations

import datetime
import math
import os
import shutil
import tempfile
import uuid
import weakref

from qgis.PyQt.QtCore import QMarginsF, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QIcon,
    QImage,
    QLinearGradient,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
    QPixmap,
    QPolygonF,
)
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
try:
    from .icons import get_icon
except ImportError:
    from gui.icons import get_icon
from qgis.core import (
    QgsColorRampShader,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsSingleBandPseudoColorRenderer,
)

try:
    from .styles import SECONDARY_BUTTON_STYLE
    from ..core.path_manager import PathManager
    from ..core.reporting import resolve_report_path
except (ImportError, ValueError):
    from gui.styles import SECONDARY_BUTTON_STYLE
    from core.path_manager import PathManager
    from core.reporting import resolve_report_path

# Logical page, 1 unit = 0.1 mm (A4 portrait).
PAGE_W, PAGE_H = 2100, 2970
MARGIN = 150
NAVY = QColor("#262626")      # text and map frame
TEAL = QColor("#B08A2E")      # gold accent
GREY = QColor("#7A7468")
LIGHT = QColor("#E4DCC8")
RED = QColor("#B00020")


class _SnapshotFolder:
    """Scratch folder for captured map images, removed explicitly on cleanup."""

    def __init__(self):
        self.name = tempfile.mkdtemp(prefix="tips_report_")

    def cleanup(self):
        shutil.rmtree(self.name, ignore_errors=True)


class _PreviewLabel(QLabel):
    """Label that tells its owner when it was resized so the page can be redrawn."""

    resized = pyqtSignal()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()


class ReportPreviewDialog(QDialog):
    """Large, scrollable preview of every page. Stays in step with the report."""

    ZOOMS = (("Fit width", 0), ("50%", 0.5), ("75%", 0.75), ("100%", 1.0), ("150%", 1.5), ("200%", 2.0))

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.setWindowTitle("TIPS report preview")
        self.resize(900, 1000)
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Zoom"))
        self.zoom = QComboBox()
        for label, value in self.ZOOMS:
            self.zoom.addItem(label, value)
        self.zoom.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.zoom)
        self.info = QLabel("")
        bar.addWidget(self.info, 1)
        export = QPushButton("Export PDF")
        export.clicked.connect(self.owner.export_current_canvas)
        bar.addWidget(export)
        outer.addLayout(bar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.holder = QWidget()
        self.column = QVBoxLayout(self.holder)
        self.column.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.column.setSpacing(18)
        self.scroll.setWidget(self.holder)
        outer.addWidget(self.scroll)
        self.labels = []

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.zoom.currentData() == 0:
            self.refresh()

    def refresh(self, *args):
        entries = self.owner.entries()
        while len(self.labels) < len(entries):
            label = QLabel()
            label.setStyleSheet("background:white; border:1px solid #888;")
            self.column.addWidget(label, 0, Qt.AlignHCenter)
            self.labels.append(label)
        for label in self.labels[len(entries):]:
            label.hide()
        zoom = self.zoom.currentData()
        view = self.scroll.viewport().width() - 40
        width = max(300, view) if not zoom else round(794 * zoom)
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        for label, entry in zip(self.labels, entries):
            image, _ = self.owner.render_entry(entry, round(width * dpr))
            image.setDevicePixelRatio(dpr)
            label.setPixmap(QPixmap.fromImage(image))
            label.setFixedSize(width, round(width * PAGE_H / PAGE_W))
            label.show()
        self.info.setText("{} page{}".format(len(entries), "" if len(entries) == 1 else "s"))


class ReportingWidget(QWidget):
    """Capture map snapshots and assemble a formal multi-page A4 report."""

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        # Explicit folder removed when the widget is destroyed (no implicit-cleanup warning).
        self.folder = _SnapshotFolder()
        weakref.finalize(self, self.folder.cleanup)
        self.logo = QImage()
        self._images = {}
        self._current = 0
        self._dialog = None
        self._refreshing = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh_previews)

        layout = QVBoxLayout(self)
        layout.setSpacing(6)

        # ---- live preview (always visible) -----------------------------------
        self.preview = _PreviewLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(300)
        self.preview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.preview.setStyleSheet("background:#3a3f44; border:1px solid #666;")
        self.preview.resized.connect(self.schedule_preview)
        layout.addWidget(self.preview)
        nav = QHBoxLayout()
        self.prev_btn = QPushButton(get_icon("chevron-left", size=14), "")
        self.next_btn = QPushButton(get_icon("chevron-right", size=14), "")
        self.expand_btn = QPushButton("Expand")
        for b in (self.prev_btn, self.next_btn, self.expand_btn):
            b.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.prev_btn.clicked.connect(lambda: self.goto(self._current - 1))
        self.next_btn.clicked.connect(lambda: self.goto(self._current + 1))
        self.expand_btn.clicked.connect(self.open_dialog)
        self.page_label = QLabel("")
        self.page_label.setAlignment(Qt.AlignCenter)
        nav.addWidget(self.prev_btn)
        nav.addWidget(self.page_label, 1)
        nav.addWidget(self.next_btn)
        nav.addWidget(self.expand_btn)
        layout.addLayout(nav)

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs)

        def buttons(parent_layout, *pairs):
            row = QHBoxLayout()
            for title, fn in pairs:
                btn = QPushButton(title)
                btn.setStyleSheet(SECONDARY_BUTTON_STYLE)
                btn.clicked.connect(fn)
                row.addWidget(btn)
            parent_layout.addLayout(row)

        # ---- tab 1: cover ----------------------------------------------------
        cover_tab = QWidget()
        cover = QVBoxLayout(cover_tab)
        self.cover_box = QCheckBox("Include a cover page")
        self.cover_box.setChecked(True)
        self.cover_box.toggled.connect(self.schedule_preview)
        cover.addWidget(self.cover_box)
        self.report_title = QLineEdit("Thermal Analysis Report")
        self.report_site = QLineEdit()
        self.report_author = QLineEdit()
        self.report_summary = QPlainTextEdit()
        self.report_summary.setFixedHeight(90)
        for w, text in ((self.report_title, "Report title"), (self.report_site, "Site or area"),
                        (self.report_author, "Prepared by"), (self.report_summary, "Summary")):
            w.setPlaceholderText(text)
            w.textChanged.connect(self.schedule_preview)
            cover.addWidget(w)
        self.report_title.setMaxLength(110)
        cover.addStretch()
        self.tabs.addTab(cover_tab, "Cover")

        # ---- tab 2: pages ----------------------------------------------------
        pages_tab = QWidget()
        pl = QVBoxLayout(pages_tab)
        buttons(pl, ("Add view", self.add_view), ("Update map", self.update_map), ("Remove", self.remove))
        self.pages = QListWidget()
        self.pages.setDragDropMode(QAbstractItemView.InternalMove)
        self.pages.setIconSize(QSize(90, 56))
        self.pages.setFixedHeight(130)
        self.pages.currentItemChanged.connect(self.load_text)
        self.pages.model().rowsMoved.connect(self.schedule_preview)
        pl.addWidget(self.pages)
        self.title_edit = QLineEdit("Thermal analysis")
        self.subtitle = QLineEdit()
        self.footer = QPlainTextEdit()
        self.footer.setFixedHeight(120)
        for widget, text in zip(self.fields(), ["Figure title", "Subtitle", "Observations"]):
            widget.setPlaceholderText(text)
            widget.textChanged.connect(self.edit_text)
            pl.addWidget(widget)
        self.title_edit.setMaxLength(95)
        self.subtitle.setMaxLength(150)
        pl.addStretch()
        self.tabs.addTab(pages_tab, "Pages")

        # ---- tab 3: export ---------------------------------------------------
        export_tab = QWidget()
        el = QVBoxLayout(export_tab)
        buttons(el, ("Choose logo", self.choose_logo), ("Clear logo", self.clear_logo))
        self.coordinates = QCheckBox("Coordinates, north arrow and scale bar")
        self.coordinates.setChecked(True)
        self.coordinates.toggled.connect(self.schedule_preview)
        el.addWidget(self.coordinates)
        self.palette = QCheckBox("Colour scale")
        self.palette.setChecked(True)
        self.palette.toggled.connect(self.schedule_preview)
        el.addWidget(self.palette)
        self.export_button = QPushButton("Export PDF")
        self.export_button.clicked.connect(self.export_current_canvas)
        el.addWidget(self.export_button)
        el.addStretch()
        self.tabs.addTab(export_tab, "Export")

        self.status = QLabel("Frame the map, then press Add view on the Pages tab.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.schedule_preview()

    # ---------------------------------------------------------------- fields
    def fields(self):
        return self.title_edit, self.subtitle, self.footer

    def set_enabled(self, enabled):
        self.setEnabled(enabled)

    def choose_logo(self):
        path, _ = QFileDialog.getOpenFileName(self, "Report logo", "", "Logo (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.logo = QImage(path)
            self.status.setText("Unreadable image" if self.logo.isNull() else "Logo · " + os.path.basename(path))
            self.schedule_preview()

    def clear_logo(self):
        self.logo = QImage()
        self.status.setText("Logo removed")
        self.schedule_preview()

    def load_text(self, item, *args):
        if item:
            for w, value in zip(self.fields(), item.data(Qt.UserRole)["text"]):
                w.blockSignals(True)
                if w is self.footer:
                    w.setPlainText(value)
                else:
                    w.setText(value)
                w.blockSignals(False)
            self._current = self.entry_index_for_row(self.pages.currentRow())
        self.schedule_preview()

    def text_values(self):
        return [self.title_edit.text(), self.subtitle.text(), self.footer.toPlainText()]

    def edit_text(self, *args):
        item = self.pages.currentItem()
        if item:
            data = item.data(Qt.UserRole)
            data["text"] = self.text_values()
            item.setData(Qt.UserRole, data)
            item.setText(data["text"][0] or "Untitled")
        self.schedule_preview()

    def meta(self):
        return dict(title=self.report_title.text().strip() or "Thermal Analysis Report",
                    site=self.report_site.text().strip(), author=self.report_author.text().strip(),
                    summary=self.report_summary.toPlainText().strip(),
                    date=datetime.datetime.now().strftime("%d %B %Y"))

    # ----------------------------------------------------------------- pages
    def remove(self):
        if self.pages.currentItem():
            item = self.pages.takeItem(self.pages.currentRow())
            path = item.data(Qt.UserRole)["path"]
            self._images.pop(path, None)
            try:
                os.unlink(path)
            except OSError:
                pass
            self.schedule_preview()

    def update_map(self):
        self.capture(self.pages.currentItem())

    def add_view(self):
        self.capture(None)

    def capture(self, item):
        try:
            data = self.snapshot()
            if item is None:
                item = QListWidgetItem()
                item.setData(Qt.UserRole, data)
                self.pages.addItem(item)
            else:
                old = item.data(Qt.UserRole)["path"]
                self._images.pop(old, None)
                try:
                    os.unlink(old)
                except OSError:
                    pass
                item.setData(Qt.UserRole, data)
            item.setText(data["text"][0] or "Untitled")
            item.setIcon(QIcon(QPixmap(data["path"]).scaled(160, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            self.pages.setCurrentItem(item)
            self.status.setText("Captured map · {} pages. Update map after moving drawings.".format(self.pages.count()))
            self.schedule_preview()
        except Exception as exc:
            self.status.setText(str(exc))

    def snapshot(self):
        canvas = self.iface.mapCanvas()
        ms = QgsMapSettings(canvas.mapSettings())
        size = ms.outputSize()
        if size.isEmpty() or not ms.layers():
            raise ValueError("Load and frame a map first.")
        # Large enough to fill the full text width of an A4 page at 300 dpi.
        out = size.scaled(3600, 3600, Qt.KeepAspectRatio)
        ms.setOutputDpi(ms.outputDpi() * out.width() / size.width())
        ms.setOutputSize(out)
        job = QgsMapRendererParallelJob(ms)
        job.start()
        job.waitForFinished()
        image = job.renderedImage()
        path = os.path.join(self.folder.name, uuid.uuid4().hex + ".png")
        if image.isNull() or job.errors() or not image.save(path):
            raise ValueError("Map rendering failed. Check visible layers and disk space.")
        data = dict(path=path, text=self.text_values(), crs=ms.destinationCrs().authid(),
                    date=datetime.datetime.now().strftime("%d %b %Y  %H:%M"))
        for layer in ms.layers():
            renderer = layer.renderer() if hasattr(layer, "renderer") else None
            if isinstance(renderer, QgsSingleBandPseudoColorRenderer) and renderer.shader():
                fn = renderer.shader().rasterShaderFunction()
                if isinstance(fn, QgsColorRampShader) and fn.colorRampType() == QgsColorRampShader.Interpolated:
                    items = fn.colorRampItemList()
                    if items and items[-1].value > items[0].value:
                        data["ramp"] = [[i.value, i.color.name()] for i in items]
                        data["layer"] = layer.name()
                break
        if ms.destinationCrs().isValid():
            try:
                data.update(self.geography(ms))
            except Exception:
                pass
        return data

    @staticmethod
    def geography(ms):
        project = QgsProject.instance()
        crs = ms.destinationCrs()
        ll = QgsCoordinateReferenceSystem("EPSG:4326")
        tr = QgsCoordinateTransform(crs, ll, project)
        pixel = ms.mapToPixel()
        w, h = ms.outputSize().width(), ms.outputSize().height()

        def point(u, v):
            return pixel.toMapCoordinates(round(u * w), round(v * h))

        ticks = []
        for edge in range(4):
            for i in range(1, 6):
                t = i / 6.
                p = tr.transform(point(t, edge) if edge < 2 else point(edge - 2, t))
                ticks.append([edge, t, p.x(), p.y()])
        c = tr.transform(point(.5, .5))
        n = QgsCoordinateTransform(ll, crs, project).transform(QgsPointXY(c.x(), c.y() + .00001))
        q = pixel.transform(n.x(), n.y())
        angle = math.degrees(math.atan2(q.x() - round(w / 2), round(h / 2) - q.y()))
        dist = QgsDistanceArea()
        dist.setSourceCrs(crs, project.transformContext())
        dist.setEllipsoid("WGS84")
        metres = dist.measureLine(point(.4, .5), point(.6, .5))
        if not math.isfinite(metres) or metres <= 0:
            raise ValueError("Invalid scale")
        return dict(ticks=ticks, angle=angle, metres=metres)

    def page_data(self):
        return [self.pages.item(i).data(Qt.UserRole) for i in range(self.pages.count())]

    # --------------------------------------------------------------- entries
    def entries(self):
        """Every page of the report as drawing instructions, cover first."""
        pages = self.page_data()
        cover = self.cover_box.isChecked()
        total = len(pages) + (1 if cover else 0)
        out = []
        if cover:
            out.append(dict(kind="cover", pages=pages, total=total))
        for i, page in enumerate(pages):
            out.append(dict(kind="map", page=page, fig=i + 1, number=i + 1 + (1 if cover else 0), total=total))
        if not pages:
            out.append(dict(kind="empty", number=len(out) + 1, total=max(total, len(out) + 1)))
        return out

    def entry_index_for_row(self, row):
        return max(0, row) + (1 if self.cover_box.isChecked() else 0)

    # -------------------------------------------------------------- drawing
    @staticmethod
    def font(p, size, bold=False, italic=False):
        font = QFont("Arial")
        font.setPixelSize(max(1, int(size)))
        font.setBold(bold)
        font.setItalic(italic)
        p.setFont(font)

    def fit_text(self, p, rect, text, sizes, flags, bold=False):
        """Draw ``text`` at the largest size in ``sizes`` that fits ``rect``."""
        for size in sizes:
            self.font(p, size, bold)
            if p.boundingRect(QRectF(rect), flags, text).height() <= rect.height() + 0.5:
                p.drawText(QRectF(rect), flags, text)
                return True
        p.drawText(QRectF(rect), flags, text)
        return False

    def draw_header(self, p, meta):
        x = MARGIN
        if not self.logo.isNull():
            logo = self.logo.scaled(520, 110, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage(MARGIN, 60 + (110 - logo.height()) // 2, logo)
            x = MARGIN + logo.width() + 40
        self.font(p, 30)
        p.setPen(GREY)
        name = p.fontMetrics().elidedText(meta["title"], Qt.ElideRight, PAGE_W - MARGIN - x)
        p.drawText(QRect(x, 60, PAGE_W - MARGIN - x, 110), Qt.AlignVCenter | Qt.AlignRight, name)
        p.fillRect(MARGIN, 185, PAGE_W - 2 * MARGIN, 3, TEAL)

    def draw_footer(self, p, number, total):
        self.font(p, 28)
        p.setPen(GREY)
        p.drawText(QRect(0, 2840, PAGE_W, 60), Qt.AlignCenter, "{} / {}".format(number, total))

    def paint(self, p, entry, meta=None):
        """Draw one page into the 2100 x 2970 logical space."""
        meta = meta or self.meta()
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        try:
            p.fillRect(0, 0, PAGE_W, PAGE_H, Qt.white)
            kind = entry["kind"]
            if kind == "cover":
                self.paint_cover(p, entry, meta)
            elif kind == "map":
                self.paint_map(p, entry, meta)
            else:
                self.font(p, 44)
                p.setPen(GREY)
                p.drawText(QRect(MARGIN, 1100, PAGE_W - 2 * MARGIN, 600), Qt.AlignCenter | Qt.TextWordWrap,
                           "No map pages yet.\nFrame the map, then press “Add view”.")
        finally:
            p.restore()

    def paint_cover(self, p, entry, meta):
        pages = entry["pages"]
        if not self.logo.isNull():
            logo = self.logo.scaled(620, 260, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            p.drawImage(MARGIN, 150, logo)
        p.fillRect(MARGIN, 520, 260, 10, TEAL)
        p.setPen(NAVY)
        flags = Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop
        self.fit_text(p, QRect(MARGIN, 590, PAGE_W - 2 * MARGIN, 330), meta["title"], (112, 96, 80, 64), flags, True)
        y = 960
        rows = [("Site", meta["site"]), ("Prepared by", meta["author"]), ("Date", meta["date"])]
        if pages and pages[0].get("crs"):
            rows.append(("Projection", pages[0]["crs"]))
        for label, value in rows:
            if not value:
                continue
            self.font(p, 30, True)
            p.setPen(TEAL)
            p.drawText(QRect(MARGIN, y, 520, 60), Qt.AlignVCenter | Qt.AlignLeft, label.upper())
            self.font(p, 40)
            p.setPen(NAVY)
            p.drawText(QRect(MARGIN + 540, y, PAGE_W - 2 * MARGIN - 540, 60), Qt.AlignVCenter | Qt.AlignLeft, value)
            y += 80
        y += 50
        if meta["summary"]:
            self.font(p, 30, True)
            p.setPen(TEAL)
            p.drawText(QRect(MARGIN, y, 800, 60), Qt.AlignVCenter | Qt.AlignLeft, "SUMMARY")
            p.setPen(NAVY)
            box = QRect(MARGIN, y + 70, PAGE_W - 2 * MARGIN, 560)
            self.fit_text(p, box, meta["summary"], (40, 36, 32, 28), flags)
            y += 680
        if pages:
            self.font(p, 30, True)
            p.setPen(TEAL)
            p.drawText(QRect(MARGIN, y, 800, 60), Qt.AlignVCenter | Qt.AlignLeft, "CONTENTS")
            y += 80
            for i, page in enumerate(pages[:14]):
                if y > 2700:
                    break
                self.font(p, 36)
                p.setPen(NAVY)
                text = "Figure {}   {}".format(i + 1, page["text"][0] or "Untitled")
                left = QRect(MARGIN, y, PAGE_W - 2 * MARGIN - 160, 56)
                p.drawText(left, Qt.AlignVCenter | Qt.AlignLeft,
                           p.fontMetrics().elidedText(text, Qt.ElideRight, left.width() - 30))
                p.drawText(QRect(PAGE_W - MARGIN - 140, y, 140, 56), Qt.AlignVCenter | Qt.AlignRight, str(i + 2))
                y += 66

    def image_for(self, path):
        if path not in self._images:
            self._images[path] = QImage(path)
        return self._images[path]

    def paint_map(self, p, entry, meta):
        page = entry["page"]
        title, sub, notes = page["text"]
        self.draw_header(p, meta)
        full = PAGE_W - 2 * MARGIN
        p.setPen(NAVY)
        flags = Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignVCenter
        self.fit_text(p, QRect(MARGIN, 215, full, 100),
                      "Figure {}.  {}".format(entry["fig"], title or "Untitled"), (60, 52, 44, 36), flags, True)
        if sub:
            p.setPen(GREY)
            self.fit_text(p, QRect(MARGIN, 318, full, 60), sub, (38, 34, 30), flags)

        has_geo = self.coordinates.isChecked() and "ticks" in page
        has_ramp = self.palette.isChecked() and bool(page.get("ramp"))
        text_flags = Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop

        # Reserve room for the notes first; the map takes what is left, so text always fits.
        notes_size, notes_h = 36, 0
        if notes.strip():
            for size in (38, 34, 30, 27, 24):
                self.font(p, size)
                need = p.boundingRect(QRectF(0, 0, full, 5000), text_flags, notes).height()
                notes_size, notes_h = size, int(math.ceil(need))
                if need <= 760:
                    break
        top = 470
        info_h = 200 if (has_geo or has_ramp) else 0
        caption_h = 80
        notes_block = (notes_h + 110) if notes.strip() else 0
        avail = 2790 - top - 120 - info_h - caption_h - notes_block
        avail = int(max(560, min(1760, avail)))

        image = self.image_for(page["path"])
        box = image.size().scaled(full - 30, avail, Qt.KeepAspectRatio)
        left = (PAGE_W - box.width()) // 2
        rect = QRect(left, top, box.width(), box.height())
        p.drawImage(rect, image)
        p.setPen(QPen(NAVY, 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(rect)
        bottom = top + box.height()

        if has_geo:
            p.setPen(QPen(NAVY, 2))
            self.font(p, 26)
            for edge, t, lon, lat in page["ticks"]:
                if edge < 2:
                    x = left + round(t * box.width())
                    y = top + edge * box.height()
                    p.drawLine(x, y, x, y + (12 if edge else -12))
                    label = "{:.5f}°{}".format(abs(lon), "E" if lon >= 0 else "W")
                    p.drawText(QRect(x - 140, y + (16 if edge else -62), 280, 46), Qt.AlignCenter, label)
                else:
                    x = left + (edge - 2) * box.width()
                    y = top + round(t * box.height())
                    p.drawLine(x, y, x + (12 if edge == 3 else -12), y)
                    p.save()
                    p.translate(x + (40 if edge == 3 else -40), y)
                    p.rotate(-90)
                    label = "{:.5f}°{}".format(abs(lat), "N" if lat >= 0 else "S")
                    p.drawText(QRect(-140, -24, 280, 48), Qt.AlignCenter, label)
                    p.restore()

        row = bottom + 120
        if has_geo:
            m = page["metres"]
            base = 10 ** math.floor(math.log10(m))
            length = max(k * base for k in (1, 2, 5) if k * base <= m)
            px = round(box.width() * .2 * length / m)
            p.fillRect(left, row + 70, px, 8, NAVY)
            self.font(p, 28)
            p.setPen(NAVY)
            p.drawText(left, row + 125, "{:g} km".format(length / 1000) if length >= 1000 else "{:g} m".format(length))
            p.save()
            p.translate(left + box.width() - 50, row + 85)
            p.rotate(page["angle"])
            p.setPen(QPen(NAVY, 2))
            p.setBrush(TEAL)
            p.drawPolygon(QPolygonF([QPointF(0, -58), QPointF(30, 45), QPointF(0, 24), QPointF(-30, 45)]))
            self.font(p, 34, True)
            p.drawText(QRect(-35, -111, 70, 50), Qt.AlignCenter, "N")
            p.restore()
        if has_ramp:
            ramp = page["ramp"]
            lo, hi = ramp[0][0], ramp[-1][0]
            mid = PAGE_W // 2
            gradient = QLinearGradient(mid - 330, 0, mid + 330, 0)
            for value, color in ramp:
                gradient.setColorAt((value - lo) / (hi - lo), QColor(color))
            p.fillRect(mid - 330, row + 55, 660, 30, gradient)
            self.font(p, 30)
            p.setPen(NAVY)
            p.drawText(QRect(mid - 640, row + 40, 290, 60), Qt.AlignRight | Qt.AlignVCenter, format(lo, ".7g"))
            p.drawText(QRect(mid + 350, row + 40, 290, 60), Qt.AlignLeft | Qt.AlignVCenter, format(hi, ".7g"))
            self.font(p, 26)
            name = p.fontMetrics().elidedText(page.get("layer", ""), Qt.ElideMiddle, 900)
            p.drawText(QRect(mid - 450, row + 100, 900, 40), Qt.AlignCenter, name)

        y = row + info_h
        self.font(p, 27)
        p.setPen(GREY)
        p.drawText(QRect(MARGIN, y, full, 46), Qt.AlignVCenter | Qt.AlignLeft,
                   "{}   ·   {}".format(page["crs"], page["date"]))
        y += caption_h
        if notes.strip():
            self.font(p, 30, True)
            p.setPen(TEAL)
            p.drawText(QRect(MARGIN, y, 900, 56), Qt.AlignVCenter | Qt.AlignLeft, "OBSERVATIONS")
            p.setPen(NAVY)
            self.font(p, notes_size)
            area = QRect(MARGIN, y + 70, full, 2800 - (y + 70))
            if p.boundingRect(QRectF(area), text_flags, notes).height() > area.height() + 0.5:
                self.font(p, 28, True)
                p.setPen(RED)
                p.drawText(QRect(MARGIN, 2740, full, 70), Qt.AlignVCenter | Qt.AlignLeft,
                           "These notes are too long for one page.")
                entry["overflow"] = True
            else:
                p.drawText(QRectF(area), text_flags, notes)
        self.draw_footer(p, entry["number"], entry["total"])

    # -------------------------------------------------------------- preview
    def render_entry(self, entry, width_px):
        """Render one page to an image ``width_px`` wide. Returns (image, overflowed)."""
        height = round(width_px * PAGE_H / PAGE_W)
        image = QImage(width_px, height, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.white)
        entry.pop("overflow", None)
        p = QPainter(image)
        try:
            p.scale(width_px / PAGE_W, height / PAGE_H)
            self.paint(p, entry)
        finally:
            p.end()
        return image, bool(entry.get("overflow"))

    def _tab_changed(self, index):
        """Cover tab shows the cover; Pages tab shows the selected page."""
        if index == 0 and self.cover_box.isChecked():
            self._current = 0
        elif index == 1 and self.pages.count():
            self._current = self.entry_index_for_row(max(0, self.pages.currentRow()))
        self.schedule_preview()

    def schedule_preview(self, *args):
        if not self._refreshing:
            self._timer.start()

    def goto(self, index):
        entries = self.entries()
        index = max(0, min(index, len(entries) - 1))
        self._current = index
        offset = 1 if self.cover_box.isChecked() else 0
        self._refreshing = True
        try:
            if index >= offset and self.pages.count():
                self.pages.setCurrentRow(index - offset)
            else:
                self.pages.clearSelection()
                self.pages.setCurrentItem(None)
        finally:
            self._refreshing = False
        self.refresh_previews()

    def refresh_previews(self):
        try:
            entries = self.entries()
            self._current = max(0, min(self._current, len(entries) - 1))
            width = max(200, self.preview.width() - 12)
            dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
            image, overflow = self.render_entry(entries[self._current], round(width * dpr))
            image.setDevicePixelRatio(dpr)
            self.preview.setPixmap(QPixmap.fromImage(image))
            self.preview.setMinimumHeight(0)
            self.preview.setFixedHeight(round(width * PAGE_H / PAGE_W) + 12)
            self.page_label.setText("Page {} of {}".format(self._current + 1, len(entries)))
            self.prev_btn.setEnabled(self._current > 0)
            self.next_btn.setEnabled(self._current < len(entries) - 1)
            if overflow:
                self.status.setText("Notes are too long for this page. Shorten them.")
            if self._dialog is not None and self._dialog.isVisible():
                self._dialog.refresh()
        except Exception as exc:
            self.status.setText("Preview failed: {}".format(exc))

    def open_dialog(self):
        if self._dialog is None:
            self._dialog = ReportPreviewDialog(self, self.window())
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()
        self._dialog.refresh()

    # --------------------------------------------------------------- export
    def export_current_canvas(self):
        try:
            if self.pages.count():
                entries = self.entries()
            else:
                live = self.snapshot()
                cover = self.cover_box.isChecked()
                entries = []
                if cover:
                    entries.append(dict(kind="cover", pages=[live], total=2))
                entries.append(dict(kind="map", page=live, fig=1, number=len(entries) + 1,
                                    total=2 if cover else 1))
            if self.coordinates.isChecked() and any(e["kind"] == "map" and "ticks" not in e["page"]
                                                    for e in entries):
                raise ValueError("Check map CRS or disable geographic labels before exporting.")
            meta = self.meta()
            folder = PathManager.get_activity_dir("reporting")
            path = resolve_report_path(folder)
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                pdf = os.path.join(temp, "report.pdf")
                writer = QPdfWriter(pdf)
                writer.setResolution(300)
                writer.setTitle(meta["title"])
                writer.setCreator("TIPS - Thermal Image Processing Suite")
                writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Portrait,
                                                 QMarginsF(0, 0, 0, 0), QPageLayout.Millimeter))
                p = QPainter(writer)
                try:
                    if not p.isActive():
                        raise IOError("Cannot write report.")
                    for index, entry in enumerate(entries, 1):
                        if index > 1 and not writer.newPage():
                            raise IOError("Could not add page.")
                        p.save()
                        p.scale(writer.width() / PAGE_W, writer.height() / PAGE_H)
                        entry.pop("overflow", None)
                        self.paint(p, entry, meta)
                        p.restore()
                        if entry.get("overflow"):
                            raise ValueError("Shorten the notes on page {}.".format(index))
                finally:
                    p.end()
                    del p, writer
                os.rename(pdf, path)
            self.status.setText("Saved " + path)
            return path
        except Exception as exc:
            self.status.setText(str(exc))
