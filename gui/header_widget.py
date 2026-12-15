"""
TIPS Header Widget
Formal, compact header with logo and dynamic GPU/CPU device switcher.
"""

import os
import sys

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QLabel,
    QFrame,
    QComboBox,
    QToolButton
)
from qgis.PyQt.QtGui import QPixmap

try:
    from ..core.device_utils import (
        get_hardware_status,
        get_available_devices,
        set_active_device,
        get_active_device
    )
    from .icons import get_icon
except (ImportError, ValueError):
    from core.device_utils import (
        get_hardware_status,
        get_available_devices,
        set_active_device,
        get_active_device
    )
    from gui.icons import get_icon


class HeaderWidget(QFrame):
    """
    Compact formal header containing TIPS logo and dynamic GPU/CPU device selector.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TipsHeader")
        self.setStyleSheet("QFrame#TipsHeader { border: none; background: transparent; }")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # 1. Transparent Header Logo (Top Left)
        plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        logo_paths = [
            os.path.join(plugin_root, "assets", "tips_logo.png"),
            os.path.join(plugin_root, "resources", "main_logo.png"),
            os.path.join(plugin_root, "assets", "main_logo.png"),
        ]

        logo_path = None
        for path in logo_paths:
            if os.path.exists(path):
                logo_path = path
                break

        if logo_path:
            self.logo_label = QLabel(self)
            pix = QPixmap(logo_path)
            scaled_pix = pix.scaledToHeight(20, Qt.SmoothTransformation)
            self.logo_label.setPixmap(scaled_pix)
            self.logo_label.setStyleSheet("background: transparent; padding: 0px; margin: 0px;")
            layout.addWidget(self.logo_label)

        layout.addStretch(1)

        # 2. Device Label (Formal text, native font)

        # 3. Dynamic Device Selector (Dropdown)
        self.combo_device = QComboBox(self)
        self.combo_device.setMaximumWidth(210)
        self.combo_device.setToolTip("Processing device")
        self.combo_device.currentIndexChanged.connect(self._on_device_changed)
        layout.addWidget(self.combo_device)

        # 4. Refresh Hardware Status Button
        self.btn_refresh = QToolButton(self)
        self.btn_refresh.setIcon(get_icon("refresh"))
        self.btn_refresh.setToolTip("Refresh Hardware Devices")
        self.btn_refresh.setStyleSheet("border: none; background: transparent; padding: 2px;")
        self.btn_refresh.clicked.connect(self.populate_devices)
        layout.addWidget(self.btn_refresh)

        # Populate devices
        self.populate_devices()

    def populate_devices(self):
        """
        Populates available devices (with real GPU model name when detected)
        and selects GPU by default if available.
        """
        self.combo_device.blockSignals(True)
        self.combo_device.clear()

        devices = get_available_devices()
        gpu_info = devices.get("cuda", {})
        cpu_info = devices.get("cpu", {"name": "CPU"})

        if gpu_info.get("available"):
            self.combo_device.addItem(gpu_info.get("name", "GPU"), "cuda")
            self.combo_device.addItem(cpu_info.get("name", "CPU"), "cpu")
            active = get_active_device()
            if active == "cpu":
                self.combo_device.setCurrentIndex(1)
            else:
                self.combo_device.setCurrentIndex(0)
                set_active_device("cuda")
        else:
            self.combo_device.addItem(cpu_info.get("name", "CPU"), "cpu")
            self.combo_device.setCurrentIndex(0)
            set_active_device("cpu")

        status = get_hardware_status()
        self.combo_device.setToolTip(status.get("details", ""))
        self.combo_device.blockSignals(False)

    def _on_device_changed(self):
        dev_code = self.combo_device.currentData()
        if dev_code:
            set_active_device(dev_code)
