"""
TIPS Multi-Layer Swipe Tool Card Widget
=======================================
Collapsible card in the TIPS dockwidget to launch and control the
Multi-Layer Real-Paper Curtain Swipe Comparison Tool.
"""

from __future__ import annotations

import os
import sys

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QWidget, QVBoxLayout, QPushButton

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE
    from .swipe_dialog import MultiLayerSwipeDialog
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE
    from gui.swipe_dialog import MultiLayerSwipeDialog


class SwipeWidget(CollapsibleCard):
    """
    Card panel for launching the Multi-Layer Interactive Curtain Swipe Tool.
    """
    def __init__(self, iface, parent=None):
        super().__init__(
            title="Multi-Layer Swipe Tool",
            parent=parent,
            initially_expanded=False
        )
        self.iface = iface
        self._swipe_dialog: MultiLayerSwipeDialog | None = None

        layout = self.contentLayout()
        layout.setSpacing(6)

        self.btn_open_swipe = QPushButton("Open Swipe Compare", self)
        self.btn_open_swipe.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_open_swipe.setToolTip(
            "Opens a curtain-swipe window comparing up to 3 layers with a movable divider and stack ordering."
        )
        self.btn_open_swipe.clicked.connect(self._open_swipe_window)
        layout.addWidget(self.btn_open_swipe)

    def _open_swipe_window(self):
        if self._swipe_dialog is None or not self._swipe_dialog.isVisible():
            self._swipe_dialog = MultiLayerSwipeDialog(self.iface, self.window())
            self._swipe_dialog.show()
        else:
            self._swipe_dialog.raise_()
            self._swipe_dialog.activateWindow()

    def set_enabled(self, enabled: bool):
        self.btn_open_swipe.setEnabled(enabled)
