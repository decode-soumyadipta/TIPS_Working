"""
TIPS - Thermal Image Processing Suite
Main QGIS 3 Plugin Controller
"""

import os
import sys

plugin_dir = os.path.dirname(os.path.abspath(__file__))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAction, QMenu
from qgis.PyQt.QtGui import QIcon

try:
    from .gui.tips_dockwidget import TIPSDockWidget
except (ImportError, ValueError):
    try:
        from gui.tips_dockwidget import TIPSDockWidget
    except (ImportError, ValueError):
        from TIPS.gui.tips_dockwidget import TIPSDockWidget


class TIPSPlugin:
    """
    QGIS Plugin implementation for Thermal Image Processing Suite (TIPS).
    """
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = plugin_dir
        self.dockwidget = None
        self.action = None
        self.menu = None

    def initGui(self):
        """Creates the top-level TIPS menu, the toolbar button and the panel."""
        icon_path = os.path.join(self.plugin_dir, "resources", "icon.png")
        if not os.path.exists(icon_path):
            icon_path = os.path.join(self.plugin_dir, "assets", "tips_logo.png")

        icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()

        self.action = QAction(icon, "Open TIPS Panel", self.iface.mainWindow())
        self.action.setStatusTip("Open the Thermal Image Processing Suite panel")
        self.action.setToolTip("Thermal Image Processing Suite")
        self.action.triggered.connect(self.run)

        self._install_menu()
        self.iface.addRasterToolBarIcon(self.action)

        # Initialize Dock Widget
        self.dockwidget = TIPSDockWidget(self.iface, self.iface.mainWindow())
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dockwidget)
        self.dockwidget.show()

    def _install_menu(self):
        """Adds TIPS as its own menu bar entry, immediately before Help.

        QGIS's ``addPluginToMenu`` family can only nest an entry under an
        existing menu, so the menu is created directly on the main window's menu
        bar and inserted ahead of Help. If anything about the host's menu bar is
        unexpected the entry is appended instead, and if even that fails the
        plugin still works from its toolbar button -- menu placement is never
        allowed to prevent the plugin from loading.
        """
        try:
            menu_bar = self.iface.mainWindow().menuBar()
            self.menu = QMenu("TI&PS", menu_bar)
            self.menu.setObjectName("mTipsMenu")
            self.menu.addAction(self.action)

            before = None
            for act in menu_bar.actions():
                name = (act.objectName() or "")
                text = (act.text() or "").replace("&", "").strip().lower()
                if name == "mHelpMenu" or text == "help":
                    before = act
                    break
            if before is not None:
                menu_bar.insertMenu(before, self.menu)
            else:
                menu_bar.addMenu(self.menu)
        except Exception:
            self.menu = None
            try:
                self.iface.addPluginToRasterMenu("&TIPS", self.action)
            except Exception:
                pass

    def unload(self):
        """Cleans up GUI elements on plugin unload."""
        if self.action:
            if self.menu is not None:
                try:
                    self.iface.mainWindow().menuBar().removeAction(self.menu.menuAction())
                    self.menu.deleteLater()
                except Exception:
                    pass
                self.menu = None
            else:
                try:
                    self.iface.removePluginRasterMenu("&TIPS", self.action)
                except Exception:
                    pass
            self.iface.removeRasterToolBarIcon(self.action)

        try:
            from .gui.draw_state import DrawStateManager
            DrawStateManager.uninstall()
        except Exception:
            pass
        if self.dockwidget:
            if hasattr(self.dockwidget, "cleanup"):
                self.dockwidget.cleanup()
            self.iface.removeDockWidget(self.dockwidget)
            self.dockwidget.deleteLater()
            self.dockwidget = None

    def run(self):
        """Toggles or shows the dock widget."""
        if self.dockwidget:
            self.dockwidget.show()
            self.dockwidget.raise_()
            self.dockwidget.activateWindow()
