"""
TIPS Timelapse Player
=====================

A dark video-player window for reviewing a thermal time series frame by frame,
with the acquisition context an analyst needs to interpret change correctly:

* **Acquisition time** for every frame in UTC, IST and the scene's civil local
  time, plus day/night. Metadata is read automatically from the sidecar next to
  each image; a frame without one says so instead of showing guessed values.
* **Activity-mask outlines**: when TIPS has already extracted an activity mask
  for an image, its polygon boundaries can be drawn over that frame -- outline
  only, never filled -- so change in the detected footprint over time can be
  seen directly on the imagery.
* **Export** of the same view to MP4, AVI or animated GIF, with the same
  annotations and outlines, running in the background.

Responsiveness
--------------
Frames are decoded in a worker thread and appear as they arrive, so a long
series opens immediately instead of blocking on the slowest scene. Playback
paints pre-scaled pixmaps cached per viewport size, so each tick is a plain blit
rather than a full-resolution smooth rescale -- the difference between stutter
and smooth playback at higher frame rates.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from qgis.PyQt.QtCore import QSize, Qt, QThread, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QFont, QImage, QKeySequence, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QShortcut,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE, DANGER_BUTTON_STYLE
    from .icons import get_icon
    from . import theme
    from ..core.timeseries_engine import (
        compute_frame_placement,
        draw_mask_vector_overlay,
        export_timelapse_video,
        find_mask_vector_for_image,
        load_raster_preview_frame,
    )
    from ..core.metadata_reader import read_acquisition_info
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE, DANGER_BUTTON_STYLE
    from gui.icons import get_icon
    from gui import theme
    from core.timeseries_engine import (
        compute_frame_placement,
        draw_mask_vector_overlay,
        export_timelapse_video,
        find_mask_vector_for_image,
        load_raster_preview_frame,
    )
    from core.metadata_reader import read_acquisition_info
    from core.path_manager import PathManager


FRAME_W, FRAME_H = 1280, 720
OUTLINE_RGB = (0, 229, 255)   # cyan: the one hue absent from the thermal ramp


# ─────────────────────────────────────────────────────────────────────────────
# Workers
# ─────────────────────────────────────────────────────────────────────────────

class FrameLoader(QThread):
    """Decodes preview frames and reads acquisition metadata off the GUI thread."""

    frame_ready = pyqtSignal(int, object, object)   # index, RGB ndarray, metadata dict
    progress = pyqtSignal(int, int)                 # loaded, total

    def __init__(self, image_paths: List[str], parent=None):
        super().__init__(parent)
        self.image_paths = list(image_paths)
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        total = len(self.image_paths)
        for i, path in enumerate(self.image_paths):
            if self._stop:
                return
            try:
                frame = load_raster_preview_frame(path, target_width=FRAME_W, target_height=FRAME_H)
            except Exception:
                frame = np.zeros((FRAME_H, FRAME_W, 3), dtype=np.uint8)
            try:
                meta = read_acquisition_info(path)
            except Exception as exc:
                meta = {"found": False, "message": "Metadata unreadable: {}".format(exc)}
            self.frame_ready.emit(i, frame, meta)
            self.progress.emit(i + 1, total)


class ExportWorker(QThread):
    """Runs a timelapse export in the background."""

    progress = pyqtSignal(float, str)
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, kwargs: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.kwargs = kwargs
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            res = export_timelapse_video(
                progress_callback=lambda p, m: self.progress.emit(float(p), str(m)),
                is_cancelled=lambda: self._cancel,
                **self.kwargs
            )
            self.done.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# Viewport
# ─────────────────────────────────────────────────────────────────────────────

class VideoViewport(QWidget):
    """Paints the current frame from a size-keyed pixmap cache."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(560, 315)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._pixmap: Optional[QPixmap] = None
        self._scaled: Optional[QPixmap] = None
        self._scaled_for: Optional[QSize] = None
        self._lines: List[str] = []
        self._day_night = ""
        self._placeholder = "Loading frames..."

    def set_frame(self, pixmap: Optional[QPixmap], lines: List[str], day_night: str):
        self._pixmap = pixmap
        self._scaled = None
        self._scaled_for = None
        self._lines = lines
        self._day_night = day_night
        self.update()

    def set_placeholder(self, text: str):
        self._placeholder = text
        self.update()

    def resizeEvent(self, event):
        self._scaled = None
        super().resizeEvent(event)

    def _scaled_pixmap(self) -> Optional[QPixmap]:
        if self._pixmap is None or self._pixmap.isNull():
            return None
        if self._scaled is None or self._scaled_for != self.size():
            self._scaled = self._pixmap.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._scaled_for = self.size()
        return self._scaled

    def paintEvent(self, event):
        p = QPainter(self)
        W, H = self.width(), self.height()
        p.fillRect(0, 0, W, H, QColor(theme.BG_BASE))

        pm = self._scaled_pixmap()
        if pm is None:
            p.setPen(QColor(theme.TEXT_DIM))
            p.setFont(QFont("Segoe UI", 11))
            p.drawText(self.rect(), Qt.AlignCenter, self._placeholder)
            return

        p.drawPixmap((W - pm.width()) // 2, (H - pm.height()) // 2, pm)

        if not self._lines:
            return

        # Acquisition banner, painted as vector text so it stays crisp at any
        # window size rather than being baked into the scaled bitmap.
        p.setRenderHint(QPainter.Antialiasing, True)
        head_font = QFont("Segoe UI", 11, QFont.Normal)
        body_font = QFont("Consolas", 9)
        line_h = 17
        pad = 10
        box_h = pad * 2 + 20 + line_h * (len(self._lines) - 1)
        box_w = min(W - 16, 470)
        p.fillRect(8, 8, box_w, box_h, QColor(12, 14, 18, 205))

        p.setFont(head_font)
        p.setPen(QColor(theme.TEXT_HEADING))
        p.drawText(8 + pad, 8 + pad + 14, self._lines[0])

        p.setFont(body_font)
        p.setPen(QColor(theme.TEXT))
        y = 8 + pad + 14 + line_h + 2
        for line in self._lines[1:]:
            p.drawText(8 + pad, y, line)
            y += line_h

        if self._day_night:
            badge = self._day_night.upper()
            col = {"DAY": theme.AMBER, "NIGHT": theme.BLUE}.get(badge.split()[0], theme.VIOLET)
            p.setFont(QFont("Segoe UI", 9, QFont.Normal))
            fm = p.fontMetrics()
            # horizontalAdvance() replaced width() in Qt 5.11; support both.
            bw = (fm.horizontalAdvance(badge) if hasattr(fm, "horizontalAdvance") else fm.width(badge)) + 16
            bx = 8 + box_w - bw - pad
            p.setBrush(QColor(col))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(bx, 8 + pad, bw, 20, 4, 4)
            p.setPen(QColor(theme.BG_BASE))
            p.drawText(bx, 8 + pad, bw, 20, Qt.AlignCenter, badge)


# ─────────────────────────────────────────────────────────────────────────────
# Dialog
# ─────────────────────────────────────────────────────────────────────────────

class TimelapseDialog(QDialog):
    """Timelapse player with acquisition metadata, mask outlines and export."""

    COLS = ["#", "Image", "Date", "UTC", "IST", "Local", "Day/Night", "Mask"]

    def __init__(self, image_paths: List[str], dates: List[str], iface=None, parent=None,
                 search_roots: Optional[List[str]] = None):
        super().__init__(parent)
        self.iface = iface
        self.image_paths = list(image_paths)
        self.dates = list(dates)
        n = len(self.image_paths)

        self._frames: List[Optional[np.ndarray]] = [None] * n
        self._meta: List[Optional[Dict[str, Any]]] = [None] * n
        self._pixmaps: Dict[tuple, QPixmap] = {}
        self._mask_vectors: List[Optional[str]] = [None] * n
        self._current = 0
        self._playing = False
        self._export_worker: Optional[ExportWorker] = None

        self.setWindowTitle("TIPS Timelapse Player")
        self.setStyleSheet(theme.GLOBAL_QSS)
        self.resize(1320, 820)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)

        self._locate_mask_vectors(search_roots)
        self._build_ui()

        QShortcut(QKeySequence(Qt.Key_Space), self, activated=self._toggle_play)
        QShortcut(QKeySequence(Qt.Key_Right), self, activated=self._step_next)
        QShortcut(QKeySequence(Qt.Key_Left), self, activated=self._step_prev)

        self._loader = FrameLoader(self.image_paths, self)
        self._loader.frame_ready.connect(self._on_frame_ready)
        self._loader.progress.connect(self._on_load_progress)
        self._loader.start()

    # ── UI construction ─────────────────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        split = QSplitter(Qt.Horizontal, self)

        # Left: viewport + transport
        left = QWidget(split)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)

        self.viewport = VideoViewport(left)
        lv.addWidget(self.viewport, 1)

        transport = QFrame(left)
        transport.setObjectName("Transport")
        transport.setStyleSheet(
            "QFrame#Transport {{ background-color: {}; border: 1px solid {}; border-radius: 5px; }}"
            .format(theme.BG_SURFACE, theme.BORDER)
        )
        tv = QVBoxLayout(transport)
        tv.setContentsMargins(8, 6, 8, 6)
        tv.setSpacing(4)

        srow = QHBoxLayout()
        self.lbl_time = QLabel("--", transport)
        self.lbl_time.setStyleSheet(theme.label_style(theme.FONT_SIZE, bold=True, color=theme.BLUE))
        self.lbl_time.setMinimumWidth(150)
        self.slider = QSlider(Qt.Horizontal, transport)
        self.slider.setRange(0, max(0, len(self.image_paths) - 1))
        self.slider.setTickPosition(QSlider.TicksBelow)
        self.slider.setTickInterval(1)
        self.slider.valueChanged.connect(self._show)
        self.lbl_counter = QLabel("0/{}".format(len(self.image_paths)), transport)
        self.lbl_counter.setStyleSheet(theme.label_style(theme.FONT_SIZE, bold=True, color=theme.TEXT_DIM))
        self.lbl_counter.setMinimumWidth(56)
        self.lbl_counter.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        srow.addWidget(self.lbl_time)
        srow.addWidget(self.slider, 1)
        srow.addWidget(self.lbl_counter)
        tv.addLayout(srow)

        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.btn_prev = QPushButton(get_icon("prev"), "", transport)
        self.btn_prev.setToolTip("Previous frame (Left arrow)")
        self.btn_play = QPushButton(get_icon("play", color="#FFFFFF"), "Play", transport)
        self.btn_play.setToolTip("Play / pause (Space)")
        self.btn_next = QPushButton(get_icon("next"), "", transport)
        self.btn_next.setToolTip("Next frame (Right arrow)")
        for b in (self.btn_prev, self.btn_next):
            b.setStyleSheet(SECONDARY_BUTTON_STYLE)
            b.setFixedWidth(40)
        self.btn_play.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_play.setMinimumWidth(90)
        self.btn_prev.clicked.connect(self._step_prev)
        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_next.clicked.connect(self._step_next)
        brow.addWidget(self.btn_prev)
        brow.addWidget(self.btn_play)
        brow.addWidget(self.btn_next)

        self.chk_loop = QCheckBox("Loop", transport)
        self.chk_loop.setChecked(True)
        brow.addWidget(self.chk_loop)
        brow.addStretch(1)

        lbl_speed = QLabel("Speed", transport)
        lbl_speed.setStyleSheet(theme.field_label_style())
        self.slider_speed = QSlider(Qt.Horizontal, transport)
        self.slider_speed.setRange(1, 24)
        self.slider_speed.setValue(2)
        self.slider_speed.setFixedWidth(130)
        self.slider_speed.valueChanged.connect(self._on_speed)
        self.lbl_speed = QLabel("2 fps", transport)
        self.lbl_speed.setStyleSheet(theme.hint_style())
        self.lbl_speed.setMinimumWidth(42)
        brow.addWidget(lbl_speed)
        brow.addWidget(self.slider_speed)
        brow.addWidget(self.lbl_speed)
        tv.addLayout(brow)

        lv.addWidget(transport)

        self.table = QTableWidget(len(self.image_paths), len(self.COLS), left)
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMaximumHeight(170)
        self.table.cellClicked.connect(lambda r, _c: self._show(r))
        for i, path in enumerate(self.image_paths):
            self._set_cell(i, 0, str(i + 1))
            self._set_cell(i, 1, Path(path).name)
            self._set_cell(i, 2, self.dates[i] if i < len(self.dates) else "")
            for c in (3, 4, 5, 6):
                self._set_cell(i, c, "...")
            self._set_cell(i, 7, "Yes" if self._mask_vectors[i] else "-",
                           QColor(theme.TEAL) if self._mask_vectors[i] else QColor(theme.TEXT_FAINT))
        lv.addWidget(self.table)

        # Right: sidebar
        side = QWidget(split)
        side.setMinimumWidth(300)
        side.setMaximumWidth(380)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(8)

        sv.addWidget(self._section_label("ACQUISITION", theme.BLUE))
        info = QFrame(side)
        info.setObjectName("Info")
        info.setStyleSheet(
            "QFrame#Info {{ background-color: {}; border: 1px solid {}; border-radius: 5px; }}"
            .format(theme.BG_SURFACE, theme.BORDER)
        )
        grid = QGridLayout(info)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        self._info_fields = {}
        for row, (key, label) in enumerate((
            ("date", "Date"), ("utc", "UTC"), ("ist", "IST"), ("local", "Local"),
            ("zone", "Time zone"), ("place", "Location"), ("daynight", "Day / Night"),
            ("sun", "Sun elevation"), ("platform", "Platform"), ("meta", "Metadata"),
        )):
            k = QLabel(label, info)
            k.setStyleSheet(theme.field_label_style())
            v = QLabel("-", info)
            v.setStyleSheet(theme.label_style(theme.FONT_SIZE, color=theme.TEXT))
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(k, row, 0, Qt.AlignTop)
            grid.addWidget(v, row, 1)
            self._info_fields[key] = v
        grid.setColumnStretch(1, 1)
        sv.addWidget(info)

        sv.addWidget(self._section_label("OVERLAY", theme.TEAL))
        n_masks = sum(1 for m in self._mask_vectors if m)
        self.chk_overlay = QCheckBox("Show activity mask outlines", side)
        self.chk_overlay.setEnabled(n_masks > 0)
        self.chk_overlay.setChecked(n_masks > 0)
        self.chk_overlay.toggled.connect(self._on_overlay_toggled)
        sv.addWidget(self.chk_overlay)
        self.lbl_overlay = QLabel(
            "Mask vectors found for {} of {} frames.".format(n_masks, len(self.image_paths))
            if n_masks else "No activity mask vectors found for these images. Run Activity Mask Extraction first.",
            side,
        )
        self.lbl_overlay.setStyleSheet(theme.hint_style())
        self.lbl_overlay.setWordWrap(True)
        sv.addWidget(self.lbl_overlay)

        # Any loaded polygon or line layer can be drawn over every frame, not
        # only the mask that happens to sit beside each image. Site boundaries,
        # an area of interest or a hand-drawn annotation are just as often what
        # a reader needs to see the change against.
        l_src = QLabel("Outline source", side)
        l_src.setStyleSheet(theme.field_label_style())
        sv.addWidget(l_src)
        self.combo_overlay_src = QComboBox(side)
        self.combo_overlay_src.addItem("Each frame's own mask (automatic)", None)
        for lyr in self._candidate_overlay_layers():
            self.combo_overlay_src.addItem(lyr.name(), lyr.source().split("|")[0])
        self.combo_overlay_src.setToolTip(
            "Automatic draws the mask found beside each image, so the outline follows "
            "that frame. Choosing a layer draws that same layer over every frame.")
        self.combo_overlay_src.currentIndexChanged.connect(self._on_overlay_source_changed)
        sv.addWidget(self.combo_overlay_src)

        sv.addWidget(self._section_label("EXPORT", theme.GREEN))
        exp = QGridLayout()
        exp.setHorizontalSpacing(8)
        exp.setVerticalSpacing(6)
        l_q = QLabel("Quality", side)
        l_q.setStyleSheet(theme.field_label_style())
        self.combo_quality = QComboBox(side)
        self.combo_quality.addItem("1080p", "1080p")
        self.combo_quality.addItem("720p", "720p")
        self.combo_quality.addItem("Original resolution", "original")
        l_f = QLabel("Format", side)
        l_f.setStyleSheet(theme.field_label_style())
        self.combo_format = QComboBox(side)
        self.combo_format.addItem("MP4 video", "mp4")
        self.combo_format.addItem("AVI video", "avi")
        self.combo_format.addItem("Animated GIF", "gif")
        exp.addWidget(l_q, 0, 0)
        exp.addWidget(self.combo_quality, 0, 1)
        exp.addWidget(l_f, 1, 0)
        exp.addWidget(self.combo_format, 1, 1)
        exp.setColumnStretch(1, 1)
        sv.addLayout(exp)

        erow = QHBoxLayout()
        self.btn_export = QPushButton(get_icon("export", color="#FFFFFF"), "Export", side)
        self.btn_export.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_export.clicked.connect(self._start_export)
        self.btn_cancel_export = QPushButton("Cancel", side)
        self.btn_cancel_export.setStyleSheet(DANGER_BUTTON_STYLE)
        self.btn_cancel_export.setVisible(False)
        self.btn_cancel_export.clicked.connect(self._cancel_export)
        erow.addWidget(self.btn_export, 1)
        erow.addWidget(self.btn_cancel_export)
        sv.addLayout(erow)

        self.progress = QProgressBar(side)
        self.progress.setVisible(False)
        sv.addWidget(self.progress)
        self.lbl_export = QLabel("Uses the current playback speed as the video frame rate.", side)
        self.lbl_export.setStyleSheet(theme.hint_style())
        self.lbl_export.setWordWrap(True)
        sv.addWidget(self.lbl_export)

        sv.addStretch(1)

        split.addWidget(left)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        root.addWidget(split, 1)

    def _section_label(self, text: str, color: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setStyleSheet(
            "font-size: {}px; font-weight: normal; color: {}; letter-spacing: 1px;".format(theme.FONT_SIZE_SMALL, color)
        )
        return lbl

    def _set_cell(self, r: int, c: int, text: str, color: Optional[QColor] = None):
        item = self.table.item(r, c)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(r, c, item)
        item.setText(text)
        if color is not None:
            item.setForeground(color)

    # ── Overlay sources ─────────────────────────────────────────────────────

    @staticmethod
    def _candidate_overlay_layers():
        """Loaded vector layers that can sensibly be stroked onto a frame."""
        from qgis.core import QgsProject, QgsVectorLayer, QgsWkbTypes
        out = []
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer) or not lyr.isValid():
                continue
            if lyr.geometryType() not in (QgsWkbTypes.PolygonGeometry, QgsWkbTypes.LineGeometry):
                continue
            src = (lyr.source() or "").split("|")[0]
            if src and os.path.exists(src):
                out.append(lyr)
        return out

    def _overlay_path_for(self, idx: int):
        """Vector to draw on frame ``idx``, or None."""
        if not self.chk_overlay.isChecked():
            return None
        chosen = self.combo_overlay_src.currentData()
        if chosen:
            return chosen
        return self._mask_vectors[idx]

    def _overlay_list(self):
        """Per-frame overlay paths for the exporter."""
        if not self.chk_overlay.isChecked():
            return None
        chosen = self.combo_overlay_src.currentData()
        if chosen:
            return [chosen] * len(self.image_paths)
        return self._mask_vectors

    def _on_overlay_source_changed(self, _idx):
        self._pixmaps.clear()
        chosen = self.combo_overlay_src.currentData()
        if chosen:
            self.chk_overlay.setEnabled(True)
            if not self.chk_overlay.isChecked():
                self.chk_overlay.setChecked(True)
            self.lbl_overlay.setText(
                "Drawing {} over every frame.".format(os.path.basename(chosen)))
        else:
            n = sum(1 for m in self._mask_vectors if m)
            self.chk_overlay.setEnabled(n > 0)
            self.lbl_overlay.setText(
                "Mask vectors found for {} of {} frames.".format(n, len(self.image_paths))
                if n else "No mask vectors found beside these images.")
        self._show(self._current)

    # ── Mask discovery ──────────────────────────────────────────────────────

    def _locate_mask_vectors(self, extra_roots: Optional[List[str]]):
        roots: List[str] = []
        try:
            out_root = PathManager.get_default_output_dir()
            for key in ("activity_mask", "anomaly"):
                roots.append(os.path.join(out_root, PathManager.ACTIVITY_SUBFOLDERS[key]))
        except Exception:
            pass
        roots.extend(extra_roots or [])
        for i, path in enumerate(self.image_paths):
            try:
                self._mask_vectors[i] = find_mask_vector_for_image(path, roots)
            except Exception:
                self._mask_vectors[i] = None

    # ── Loading ─────────────────────────────────────────────────────────────

    def _on_frame_ready(self, idx: int, frame, meta):
        self._frames[idx] = frame
        self._meta[idx] = meta or {}
        self._fill_row(idx)
        if idx == self._current or all(f is None for i, f in enumerate(self._frames) if i < idx):
            self._show(self._current)

    def _on_load_progress(self, loaded: int, total: int):
        if loaded >= total:
            self.viewport.set_placeholder("")
        else:
            self.viewport.set_placeholder("Loading frames {} / {}...".format(loaded, total))

    def _fill_row(self, i: int):
        m = self._meta[i] or {}
        if m.get("found"):
            self._set_cell(i, 3, m.get("datetime_utc", "-"))
            self._set_cell(i, 4, m.get("datetime_ist", "-"))
            self._set_cell(i, 5, m.get("datetime_local", "-"))
            dn = m.get("day_night", "Unknown")
            self._set_cell(i, 6, dn, QColor(
                theme.AMBER if dn.startswith("Day") else theme.BLUE if dn.startswith("Night") else theme.VIOLET
            ))
        else:
            for c in (3, 4, 5):
                self._set_cell(i, c, "-", QColor(theme.TEXT_FAINT))
            self._set_cell(i, 6, "No metadata", QColor(theme.TEXT_FAINT))

    # ── Frame display ───────────────────────────────────────────────────────

    def _pixmap_for(self, idx: int) -> Optional[QPixmap]:
        overlay_path = self._overlay_path_for(idx)
        key = (idx, overlay_path)
        if key in self._pixmaps:
            return self._pixmaps[key]
        frame = self._frames[idx]
        if frame is None:
            return None
        if overlay_path:
            frame = frame.copy()
            placement = compute_frame_placement(self.image_paths[idx], FRAME_W, FRAME_H)
            if placement:
                try:
                    draw_mask_vector_overlay(frame, overlay_path, placement,
                                             color_rgb=OUTLINE_RGB, thickness=2)
                except Exception:
                    pass
        frame = np.ascontiguousarray(frame)
        h, w = frame.shape[:2]
        img = QImage(frame.data, w, h, 3 * w, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        self._pixmaps[key] = pm
        return pm

    def _banner_lines(self, idx: int) -> List[str]:
        m = self._meta[idx] or {}
        head = "{}    Frame {} / {}".format(self.dates[idx] if idx < len(self.dates) else "", idx + 1, len(self.image_paths))
        if not m.get("found"):
            return [head, m.get("message", "No metadata file found at the image folder.")]
        return [
            head,
            "UTC    {}".format(m.get("datetime_utc", "-")),
            "IST    {}".format(m.get("datetime_ist", "-")),
            "Local  {}".format(m.get("datetime_local", "-")),
        ]

    def _show(self, idx: int):
        if not self.image_paths:
            return
        idx = max(0, min(len(self.image_paths) - 1, int(idx)))
        self._current = idx

        m = self._meta[idx] or {}
        self.viewport.set_frame(
            self._pixmap_for(idx), self._banner_lines(idx),
            m.get("day_night", "") if m.get("found") else "",
        )

        self.lbl_time.setText(self.dates[idx] if idx < len(self.dates) else "--")
        self.lbl_counter.setText("{}/{}".format(idx + 1, len(self.image_paths)))
        if self.slider.value() != idx:
            self.slider.blockSignals(True)
            self.slider.setValue(idx)
            self.slider.blockSignals(False)
        self.table.blockSignals(True)
        self.table.selectRow(idx)
        self.table.blockSignals(False)
        self._update_sidebar(idx)

    def _update_sidebar(self, idx: int):
        m = self._meta[idx] or {}
        f = self._info_fields
        f["date"].setText(self.dates[idx] if idx < len(self.dates) else "-")
        if not m.get("found"):
            for k in ("utc", "ist", "local", "zone", "place", "daynight", "sun", "platform"):
                f[k].setText("-")
            f["meta"].setText(m.get("message", "No metadata file found at the image folder.") if m else "Loading...")
            return

        f["utc"].setText(m.get("datetime_utc", "-"))
        f["ist"].setText(m.get("datetime_ist", "-"))
        f["local"].setText(m.get("datetime_local", "-"))
        zone = m.get("local_timezone") or "Solar approximation"
        if m.get("local_is_dst"):
            zone += " (daylight saving)"
        f["zone"].setText(zone)
        place = ", ".join(x for x in (m.get("province"), m.get("country")) if x)
        f["place"].setText(place or "-")
        dn = m.get("day_night", "Unknown")
        f["daynight"].setText(dn)
        f["daynight"].setStyleSheet(theme.label_style(
            theme.FONT_SIZE, bold=True,
            color=theme.AMBER if dn.startswith("Day") else theme.BLUE if dn.startswith("Night") else theme.VIOLET,
        ))
        sun = m.get("sun_elevation_deg")
        f["sun"].setText("{:.2f} deg ({})".format(sun, m.get("sun_elevation_source") or "")
                         if sun is not None else "-")
        f["platform"].setText(str(m.get("platform") or "-"))
        f["meta"].setText(os.path.basename(m.get("metadata_file") or "") or "-")

    # ── Transport ───────────────────────────────────────────────────────────

    def _interval_ms(self) -> int:
        return max(20, int(round(1000.0 / max(1, self.slider_speed.value()))))

    def _toggle_play(self):
        self._playing = not self._playing
        if self._playing:
            self.btn_play.setIcon(get_icon("pause", color="#FFFFFF"))
            self.btn_play.setText("Pause")
            self._timer.start(self._interval_ms())
        else:
            self.btn_play.setIcon(get_icon("play", color="#FFFFFF"))
            self.btn_play.setText("Play")
            self._timer.stop()

    def _tick(self):
        nxt = self._current + 1
        if nxt >= len(self.image_paths):
            if self.chk_loop.isChecked():
                nxt = 0
            else:
                self._toggle_play()
                return
        # Skip frames still decoding rather than freezing on a blank viewport.
        if self._frames[nxt] is None:
            return
        self._show(nxt)

    def _step_next(self):
        if self.image_paths:
            self._show((self._current + 1) % len(self.image_paths))

    def _step_prev(self):
        if self.image_paths:
            self._show((self._current - 1) % len(self.image_paths))

    def _on_speed(self, val: int):
        self.lbl_speed.setText("{} fps".format(val))
        if self._playing:
            self._timer.start(self._interval_ms())

    def _on_overlay_toggled(self, _checked):
        self._show(self._current)

    # ── Export ──────────────────────────────────────────────────────────────

    def _start_export(self):
        if self._export_worker is not None:
            return
        quality = self.combo_quality.currentData()
        fmt = self.combo_format.currentData()
        fps = self.slider_speed.value()
        out_path = PathManager.resolve_output_path(
            activity_key="timeseries",
            base_name=PathManager.stem("Timelapse", "", str(quality), "{}fps".format(fps)).rstrip("_"),
            ext=".{}".format(fmt),
        )

        overlay = self._overlay_list()
        self._export_worker = ExportWorker({
            "image_paths": self.image_paths,
            "acquisition_dates": self.dates,
            "output_path": out_path,
            "fps": fps,
            "quality": quality,
            "format_type": fmt,
            "overlay_vectors": overlay,
            "overlay_color": OUTLINE_RGB,
            "show_acquisition_times": True,
        }, self)
        self._export_worker.progress.connect(self._on_export_progress)
        self._export_worker.done.connect(self._on_export_done)
        self._export_worker.failed.connect(self._on_export_failed)

        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.btn_export.setEnabled(False)
        self.btn_cancel_export.setVisible(True)
        self.lbl_export.setText("Exporting...")
        self._export_worker.start()

    def _cancel_export(self):
        if self._export_worker is not None:
            self._export_worker.cancel()
            self.lbl_export.setText("Cancelling...")

    def _on_export_progress(self, pct: float, msg: str):
        self.progress.setValue(int(pct))
        self.lbl_export.setText(msg)

    def _export_finished_ui(self):
        self._export_worker = None
        self.progress.setVisible(False)
        self.btn_export.setEnabled(True)
        self.btn_cancel_export.setVisible(False)

    def _on_export_done(self, res):
        self._export_finished_ui()
        path = res.get("output_path", "")
        note = ""
        if res.get("container_changed"):
            note = "\n\nThis system has no encoder for the requested container, so the video was written as {}.".format(
                os.path.splitext(path)[1].upper().lstrip("."))
        self.lbl_export.setText("Saved: {}".format(os.path.basename(path)))
        QMessageBox.information(
            self, "Export Complete",
            "Timelapse saved ({} frames, {}, codec {}):\n{}{}".format(
                res.get("frame_count"), res.get("resolution"), res.get("codec"), path, note),
        )

    def _on_export_failed(self, msg: str):
        self._export_finished_ui()
        if "cancelled" in msg.lower():
            self.lbl_export.setText("Export cancelled.")
            return
        self.lbl_export.setText("Export failed.")
        QMessageBox.critical(self, "Export Failed", "Timelapse export failed:\n{}".format(msg))

    # ── Teardown ────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        self._timer.stop()
        if self._loader.isRunning():
            self._loader.stop()
            self._loader.wait(3000)
        if self._export_worker is not None and self._export_worker.isRunning():
            self._export_worker.cancel()
            self._export_worker.wait(5000)
        super().closeEvent(event)
