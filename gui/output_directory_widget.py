"""
TIPS Centralized Output Directory Widget
========================================
Compact top-level widget allowing the user to select and save the global
default output directory for all processing tasks in TIPS.
Persists selection across QGIS sessions via QSettings.
"""

from __future__ import annotations

import os
from pathlib import Path

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QToolButton,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QFileDialog, QFrame, QSizePolicy
)

try:
    from ..core.path_manager import PathManager
    from .styles import SECONDARY_BUTTON_STYLE
    from .icons import get_icon
    from . import theme
except (ImportError, ValueError):
    from core.path_manager import PathManager
    from gui.styles import SECONDARY_BUTTON_STYLE
    from gui.icons import get_icon
    from gui import theme


class OutputDirectoryWidget(QFrame):
    """Top-level card to select and display the global output directory."""
    directory_changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("OutputDirRow")
        self.setStyleSheet("QFrame#OutputDirRow { background: transparent; border: none; }")

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)

        lbl = QLabel("Output", self)
        lbl.setStyleSheet(theme.field_label_style())
        row.addWidget(lbl)

        self.edit_dir = QLineEdit(self)
        self.edit_dir.setReadOnly(True)
        self.edit_dir.setText(PathManager.get_default_output_dir())
        self.edit_dir.setToolTip("All TIPS outputs are saved under this folder")
        row.addWidget(self.edit_dir, 1)

        self.btn_browse = QToolButton(self)
        self.btn_browse.setText("...")
        self.btn_browse.setToolTip("Change output folder")
        self.btn_browse.clicked.connect(self._browse_directory)
        row.addWidget(self.btn_browse)

        btn_open = QToolButton(self)
        btn_open.setIcon(get_icon("export", size=14))
        btn_open.setToolTip("Open output folder")
        btn_open.clicked.connect(self._open_in_explorer)
        row.addWidget(btn_open)

    def _browse_directory(self):
        curr = PathManager.get_default_output_dir()
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select TIPS Default Output Folder",
            curr
        )
        if folder:
            clean = os.path.normpath(folder)
            PathManager.set_default_output_dir(clean)
            self.edit_dir.setText(clean)
            self.directory_changed.emit(clean)

    def _open_in_explorer(self):
        curr = PathManager.get_default_output_dir()
        if os.path.isdir(curr):
            import subprocess
            if os.name == "nt":
                os.startfile(curr)
            else:
                subprocess.Popen(["xdg-open", curr])

    def get_output_dir(self) -> str:
        return self.edit_dir.text().strip()
