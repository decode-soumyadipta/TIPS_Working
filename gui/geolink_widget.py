"""
TIPS Geo-Linking Control Panel Card
Provides formal controls to launch the onscreen 2-pane comparison sub-window
and manage synchronized comparison between thermal layers.
"""

import os
import sys

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QFrame
)

try:
    from .collapsible_card import CollapsibleCard
    from .styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE, SUCCESS_BUTTON_STYLE
    from .geolink_canvas import GeolinkDualWindow
except (ImportError, ValueError):
    from gui.collapsible_card import CollapsibleCard
    from gui.styles import PRIMARY_BUTTON_STYLE, SECONDARY_BUTTON_STYLE, SUCCESS_BUTTON_STYLE
    from gui.geolink_canvas import GeolinkDualWindow


class GeolinkWidget(CollapsibleCard):
    """
    Formal GUI panel for launching and managing the Geo-Linked Dual-Pane Comparison Sub-Window.
    """
    def __init__(self, iface, parent=None):
        super().__init__(
            title="Geo-Linking (Dual View)",
            parent=parent,
            initially_expanded=False
        )
        self.iface = iface
        self.dual_window = None

        layout = self.contentLayout()
        layout.setSpacing(6)

        # 1. Main Action Button to open onscreen dual-pane window
        self.btn_toggle = QPushButton("Open Dual-Pane View", self)
        self.btn_toggle.setObjectName("PrimaryButton")
        self.btn_toggle.setStyleSheet(PRIMARY_BUTTON_STYLE)
        self.btn_toggle.setToolTip(
            "Opens a 2-pane comparison window with synchronized cursor tracking and pan/zoom across both panes."
        )
        self.btn_toggle.clicked.connect(self._on_toggle_clicked)
        layout.addWidget(self.btn_toggle)

    def _on_toggle_clicked(self):
        if not self.dual_window or not self.dual_window.isVisible():
            self.open_dual_window()
        else:
            self.dual_window.raise_()
            self.dual_window.activateWindow()

    def open_dual_window(self):
        """Creates or shows the onscreen 2-pane dual comparison window."""
        if not self.dual_window:
            self.dual_window = GeolinkDualWindow(self.iface, self.iface.mainWindow())
            self.dual_window.closed.connect(self._on_window_closed)

        self.dual_window.show()
        self.dual_window.raise_()
        self.dual_window.activateWindow()
        self.dual_window.sync_from_main_qgis_canvas()

        self.btn_toggle.setText("Show Dual-Pane View")
        self.btn_toggle.setStyleSheet(SUCCESS_BUTTON_STYLE)

    def _on_window_closed(self):
        self.btn_toggle.setText("Open Dual-Pane View")
        self.btn_toggle.setStyleSheet(PRIMARY_BUTTON_STYLE)

    def set_enabled(self, enabled):
        self.btn_toggle.setEnabled(enabled)

    def cleanup(self):
        if self.dual_window:
            try:
                self.dual_window.cleanup()
                self.dual_window.close()
                self.dual_window.deleteLater()
            except Exception:
                pass
            self.dual_window = None
