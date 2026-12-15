"""
TIPS Status Bar
===============

Compact task status: one line of text, a thin progress bar, a cancel button and
a collapsible log.

Steady progress
---------------
Engines report progress at milestones, and some single steps (a GDAL warp, a
model inference pass) take many seconds between two milestones. A bar that sits
frozen during such a step looks hung. This bar therefore animates: it eases
toward each reported value, and while a task is busy it keeps advancing slowly
toward -- but never reaching -- the next plausible milestone. It can never pass
99% until the task itself reports completion, so it is never ahead of reality
by more than a small, bounded margin.
"""

import datetime

from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QTextEdit, QToolButton, QVBoxLayout,
)

try:
    from . import theme
    from .icons import get_icon
except (ImportError, ValueError):
    from gui import theme
    from gui.icons import get_icon


class LogWidget(QFrame):
    cancel_requested = pyqtSignal()

    TICK_MS = 50

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StatusBar")
        self.setStyleSheet("QFrame#StatusBar {{ border-top: 1px solid {}; background: {}; }}".format(
            theme.BORDER, theme.BG_BASE))

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(3)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.status_label = QLabel("Ready", self)
        self.status_label.setStyleSheet(theme.label_style(theme.FONT_SIZE_SMALL, color=theme.TEXT_DIM))
        row.addWidget(self.status_label, 1)

        self.pct_label = QLabel("", self)
        self.pct_label.setStyleSheet(theme.label_style(theme.FONT_SIZE_SMALL, color=theme.ACCENT))
        row.addWidget(self.pct_label)

        # How many operations are waiting behind the running one. Hidden when
        # nothing is queued so the strip stays quiet during ordinary single runs.
        self.queue_label = QLabel("", self)
        self.queue_label.setStyleSheet(theme.label_style(theme.FONT_SIZE_SMALL, color=theme.TEXT_DIM))
        self.queue_label.setVisible(False)
        row.addWidget(self.queue_label)

        self.btn_cancel = QToolButton(self)
        self.btn_cancel.setIcon(get_icon("stop", color=theme.RED, size=14))
        self.btn_cancel.setToolTip("Cancel")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)
        row.addWidget(self.btn_cancel)

        self.btn_toggle_console = QToolButton(self)
        self.btn_toggle_console.setText("Log")
        self.btn_toggle_console.setCheckable(True)
        self.btn_toggle_console.setStyleSheet(
            "QToolButton {{ font-size: {}px; color: {}; padding: 1px 5px; }}".format(theme.FONT_SIZE_SMALL, theme.TEXT_DIM))
        self.btn_toggle_console.toggled.connect(self._toggle_console)
        row.addWidget(self.btn_toggle_console)
        root.addLayout(row)

        self.pbar = QProgressBar(self)
        self.pbar.setRange(0, 1000)
        self.pbar.setValue(0)
        self.pbar.setTextVisible(False)
        self.pbar.setFixedHeight(3)
        self.pbar.setStyleSheet(
            "QProgressBar {{ background: {}; border: none; min-height: 3px; max-height: 3px; }}"
            "QProgressBar::chunk {{ background: {}; }}".format(theme.BG_INPUT, theme.ACCENT_DEEP))
        root.addWidget(self.pbar)

        self.log_edit = QTextEdit(self)
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumHeight(140)
        self.log_edit.setStyleSheet(
            "QTextEdit {{ font-family: Consolas, monospace; font-size: {}px; color: {}; "
            "background: {}; border: 1px solid {}; }}".format(theme.FONT_SIZE_SMALL, theme.TEXT_DIM,
                                                              theme.BG_INPUT, theme.BORDER))
        self.log_edit.setVisible(False)
        root.addWidget(self.log_edit)

        self._shown = 0.0      # displayed value 0..100
        self._target = 0.0     # last reported value
        self._busy = False
        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK_MS)
        self._timer.timeout.connect(self._animate)

    # ── Console ─────────────────────────────────────────────────────────────

    def _toggle_console(self, show):
        self.log_edit.setVisible(show)

    def append_log(self, text: str):
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_edit.append("{}  {}".format(stamp, text))

    def clear_log(self):
        self.log_edit.clear()

    def set_queue_depth(self, n: int):
        """Shows how many operations are waiting to run."""
        n = int(n or 0)
        self.queue_label.setVisible(n > 0)
        self.queue_label.setText("+{} queued".format(n) if n else "")
        self.queue_label.setToolTip(
            "Operations waiting for the running one to finish. They start automatically, "
            "in the order they were requested." if n else "")

    # ── Progress ────────────────────────────────────────────────────────────

    def _set_status(self, message):
        msg = (message or "").strip()
        self.status_label.setToolTip(msg)
        self.status_label.setText(msg if len(msg) <= 64 else msg[:61] + "...")

    def set_progress(self, percent, message: str = ""):
        p = max(0.0, min(100.0, float(percent)))
        if self._busy and p < self._target - 0.5 and p < 5:
            # A worker restarting its own 0-100 scale (e.g. a subprocess phase).
            self._shown = p
            self._target = p
        else:
            self._target = max(self._target, p) if self._busy else p
        if not self._busy:
            self._shown = p
            self._render()
        if message:
            self._set_status(message)
            self.append_log(message)

    def _animate(self):
        if self._shown < self._target:
            # Ease toward the reported value.
            self._shown += max(0.15, (self._target - self._shown) * 0.25)
            self._shown = min(self._shown, self._target)
        elif self._busy and self._target < 99.0:
            # Creep within a bounded band beyond the last report, slowing as it
            # approaches the band edge, so long single steps still show motion.
            ceiling = min(99.0, self._target + max(3.0, (100.0 - self._target) * 0.12))
            self._shown += (ceiling - self._shown) * 0.006
        self._render()

    def _reset_if_idle(self):
        if not self._busy:
            self._shown = 0.0
            self._target = 0.0
            self._render()

    def _render(self):
        self.pbar.setValue(int(round(self._shown * 10)))
        self.pct_label.setText("{:.0f}%".format(self._shown) if self._busy else "")

    def set_busy(self, busy: bool, message: str = ""):
        self._busy = bool(busy)
        self.btn_cancel.setVisible(self._busy)
        if self._busy:
            self._shown = 0.0
            self._target = 0.0
            self._timer.start()
            if message:
                self._set_status(message)
                self.append_log(message)
        else:
            self._timer.stop()
            if self._target >= 99.5:
                self._shown = 100.0
            self._render()
            # Leave the completed bar visible briefly, then clear it so an idle
            # panel never shows a full bar that reads as "still busy".
            QTimer.singleShot(1500, self._reset_if_idle)
            # Keep the final task message (e.g. "Classification complete") visible
            # rather than replacing it with a generic "Ready".
