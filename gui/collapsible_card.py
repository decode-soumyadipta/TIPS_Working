"""
TIPS Collapsible Card Widget
Formal collapsible section container with native Qt styling and arrow indicator.
"""

import os
import sys

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QFrame
)
from qgis.PyQt.QtGui import QCursor

try:
    from .styles import TIPS_CARD_STYLE
    from .icons import get_icon
except (ImportError, ValueError):
    from gui.styles import TIPS_CARD_STYLE
    from gui.icons import get_icon


class CollapsibleCard(QFrame):
    """
    A formal collapsible container with title and smooth toggleable body.
    """
    toggled = pyqtSignal(bool)

    def __init__(self, title, icon_path=None, parent=None, initially_expanded=True):
        super().__init__(parent)
        self.setObjectName("SectionCard")
        self.setStyleSheet(TIPS_CARD_STYLE)

        self._is_expanded = initially_expanded

        # Main Layout
        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(0, 0, 0, 0)
        self._main_layout.setSpacing(0)

        # Header Frame (Clickable)
        self._header_frame = QFrame(self)
        self._header_frame.setObjectName("CardHeader")
        self._header_frame.setCursor(QCursor(Qt.PointingHandCursor))
        self._header_frame.mousePressEvent = self._on_header_clicked

        header_layout = QHBoxLayout(self._header_frame)
        header_layout.setContentsMargins(8, 6, 8, 6)
        header_layout.setSpacing(8)

        # Arrow Indicator (formal chevron icon, not a text glyph)
        self._arrow_label = QLabel(self._header_frame)
        self._arrow_label.setPixmap(get_icon("chevron-down" if self._is_expanded else "chevron-right", size=14).pixmap(12, 12))
        header_layout.addWidget(self._arrow_label)

        # Title
        self._title_label = QLabel(title, self._header_frame)
        self._title_label.setObjectName("CardTitle")
        self._title_label.setStyleSheet("font-size: 13px; font-weight: normal; color: #FFFFFF; background: transparent;")
        header_layout.addWidget(self._title_label)

        header_layout.addStretch()

        self._main_layout.addWidget(self._header_frame)

        # Body Container
        self._content_widget = QWidget(self)
        self._content_layout = QVBoxLayout(self._content_widget)
        self._content_layout.setContentsMargins(8, 8, 8, 8)
        self._content_layout.setSpacing(6)

        self._content_widget.setVisible(self._is_expanded)
        self._main_layout.addWidget(self._content_widget)

    def _on_header_clicked(self, event):
        self.toggle()

    def toggle(self):
        self.setExpanded(not self._is_expanded)

    def setExpanded(self, expand):
        self._is_expanded = expand
        self._arrow_label.setPixmap(get_icon("chevron-down" if self._is_expanded else "chevron-right", size=14).pixmap(12, 12))
        self._content_widget.setVisible(self._is_expanded)
        self.toggled.emit(self._is_expanded)

    def isExpanded(self):
        return self._is_expanded

    def addWidget(self, widget):
        self._content_layout.addWidget(widget)

    def addLayout(self, layout):
        self._content_layout.addLayout(layout)

    def set_page_mode(self, enabled=True):
        """Shows the card as a full page: no header, always expanded.

        The navigator presents one tool at a time with its own title bar, so
        the card's collapsible header would only duplicate that title.
        """
        self._header_frame.setVisible(not enabled)
        if enabled:
            self.setExpanded(True)
            self._content_layout.setContentsMargins(8, 6, 8, 8)
            self._content_layout.setSpacing(6)

    def title(self):
        return self._title_label.text()

    def contentLayout(self):
        return self._content_layout
