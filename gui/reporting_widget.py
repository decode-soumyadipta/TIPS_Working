"""Export the live QGIS map canvas as a compact A4 PDF report."""

from __future__ import annotations

import datetime

from qgis.PyQt.QtCore import QMarginsF, QPointF, QRect, QSize, Qt
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
    QPolygonF,
    QRegion,
)
from qgis.PyQt.QtWidgets import QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

try:
    from .styles import SECONDARY_BUTTON_STYLE
    from ..core.path_manager import PathManager
    from ..core.reporting import resolve_report_path
except (ImportError, ValueError):
    from gui.styles import SECONDARY_BUTTON_STYLE
    from core.path_manager import PathManager
    from core.reporting import resolve_report_path


class ReportingWidget(QWidget):
    """A single-action report exporter for the current main QGIS canvas."""

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.loader = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        hint = QLabel(
            "Exports the current canvas view, including visible layers and canvas overlays, "
            "to an A4 PDF. The view is not changed."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.title_edit = QLineEdit("TIPS Map Report", self)
        self.title_edit.setPlaceholderText("Report title")
        layout.addWidget(self.title_edit)

        self.export_button = QPushButton("Export current canvas to PDF", self)
        self.export_button.setStyleSheet(SECONDARY_BUTTON_STYLE)
        self.export_button.clicked.connect(self.export_current_canvas)
        layout.addWidget(self.export_button)

        self.status = QLabel("A4 portrait | 300 dpi | collision-safe output", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch(1)

    def set_enabled(self, enabled: bool):
        self.setEnabled(enabled)

    def _capture_canvas(self, canvas, target_size: QSize):
        """Render the current view at print resolution.

        The map is re-rendered from the canvas's own map settings (same extent,
        rotation, layers, labels and TIPS drawings) at the target size, with the
        DPI scaled so symbols and text keep their on-screen proportions. The
        view's aspect ratio is preserved; the image is letterboxed in the page
        colour. If rendering fails, a screenshot of the canvas is used instead.
        """
        from qgis.PyQt.QtGui import QImage

        image = QImage(target_size, QImage.Format_ARGB32)
        image.fill(QColor(255, 255, 255))
        cw, ch = max(1, canvas.width()), max(1, canvas.height())
        scale = min(target_size.width() / float(cw), target_size.height() / float(ch))
        out = QSize(max(1, int(cw * scale)), max(1, int(ch * scale)))
        left = (target_size.width() - out.width()) // 2
        top = (target_size.height() - out.height()) // 2

        painter = QPainter(image)
        try:
            from qgis.core import QgsMapRendererCustomPainterJob
            settings = canvas.mapSettings()
            settings.setOutputSize(out)
            settings.setOutputDpi(settings.outputDpi() * scale)
            settings.setBackgroundColor(canvas.canvasColor())
            painter.translate(left, top)
            painter.fillRect(QRect(0, 0, out.width(), out.height()), canvas.canvasColor())
            job = QgsMapRendererCustomPainterJob(settings, painter)
            job.start()
            job.waitForFinished()
        except Exception:
            painter.resetTransform()
            shot = canvas.grab().toImage().scaled(out, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawImage(left, top, shot)
        painter.end()
        return image

    @staticmethod
    def _draw_north_arrow(painter: QPainter, center: QPointF, rotation: float, size: float):
        """Draw geographic north in page coordinates for the canvas rotation."""
        painter.save()
        painter.translate(center)
        painter.rotate(-rotation)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QPen(QColor(30, 30, 30), max(2.0, size * 0.035)))
        painter.setBrush(QColor(255, 255, 255, 235))
        half = size * 0.22
        tip = size * 0.52
        tail = size * 0.30
        painter.drawPolygon(QPolygonF([
            QPointF(0, -tip), QPointF(half, tail), QPointF(0, tail * 0.45),
            QPointF(-half, tail),
        ]))
        painter.setFont(QFont("Sans Serif", max(10, int(size * 0.22)), QFont.Bold))
        painter.drawText(QRect(int(-size * 0.18), int(size * 0.58), int(size * 0.36), int(size * 0.3)), Qt.AlignCenter, "N")
        painter.restore()

    @staticmethod
    def _configure_a4(writer):
        """Set A4 portrait with 12 mm margins across PyQt5 builds.

        Older PyQt5 (QGIS 3.16) only binds ``setPageSize(QPagedPaintDevice.PageSize)``
        and rejects a ``QPageSize`` object, newer builds accept both. Try the
        page-layout API first, then fall back to the enum overload.
        """
        margins = QMarginsF(12, 12, 12, 12)
        try:
            layout = QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Portrait,
                                 margins, QPageLayout.Millimeter)
            if writer.setPageLayout(layout) is not False:
                return
        except (TypeError, AttributeError):
            pass
        try:
            writer.setPageSize(QPageSize(QPageSize.A4))
        except TypeError:
            from qgis.PyQt.QtGui import QPagedPaintDevice
            writer.setPageSize(QPagedPaintDevice.A4)
        try:
            writer.setPageMargins(margins, QPageLayout.Millimeter)
        except TypeError:
            from qgis.PyQt.QtGui import QPagedPaintDevice
            m = QPagedPaintDevice.Margins()
            m.left = m.right = m.top = m.bottom = 12.0
            writer.setMargins(m)

    def export_current_canvas(self):
        canvas = self.iface.mapCanvas()
        if canvas is None or canvas.width() < 2 or canvas.height() < 2:
            QMessageBox.warning(self, "Report", "The QGIS map canvas is not ready.")
            return None

        output_dir = PathManager.get_activity_dir("reporting")
        output_path = resolve_report_path(output_dir)
        writer = QPdfWriter(output_path)
        writer.setResolution(300)
        self._configure_a4(writer)

        page_rect = writer.pageLayout().paintRectPixels(writer.resolution())
        header_height = int(writer.resolution() * 0.35)
        map_rect = QRect(page_rect.left(), page_rect.top() + header_height,
                         page_rect.width(), page_rect.height() - header_height)
        image = self._capture_canvas(canvas, map_rect.size())

        painter = QPainter(writer)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawText(QRect(page_rect.left(), page_rect.top(), page_rect.width(), header_height),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         self.title_edit.text().strip() or "TIPS Map Report")
        painter.drawImage(map_rect, image)
        arrow_size = min(map_rect.width(), map_rect.height()) * 0.065
        arrow_center = QPointF(map_rect.left() + arrow_size * 0.9,
                               map_rect.top() + arrow_size * 0.9)
        rotation = float(canvas.rotation()) if hasattr(canvas, "rotation") else 0.0
        self._draw_north_arrow(painter, arrow_center, rotation, arrow_size)
        painter.setFont(QFont("Sans Serif", max(8, int(writer.resolution() * 0.045))))
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        painter.drawText(QRect(page_rect.left(), page_rect.bottom() - int(writer.resolution() * 0.18),
                               page_rect.width(), int(writer.resolution() * 0.16)),
                         Qt.AlignRight | Qt.AlignVCenter, timestamp)
        painter.end()

        self.status.setText("Saved: {}".format(output_path))
        QMessageBox.information(self, "Report exported", "Saved A4 PDF:\n{}".format(output_path))
        return output_path