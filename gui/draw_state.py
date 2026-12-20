"""Shared behaviour for every TIPS drawing / picking map tool.

* Esc cancels the tool from anywhere in QGIS (the map canvas does not need
  keyboard focus) and returns to Pan.
* The button that started the tool is shown as "active" (tinted, dashed
  outline, faded) until the tool ends, so it is obvious a draw tool is live.

One manager per QGIS session; it recognises TIPS tools by their module, so no
individual tool or button has to opt in.
"""
from qgis.PyQt.QtCore import QObject, QEvent, Qt
from qgis.PyQt.QtWidgets import QAbstractButton, QApplication, QLineEdit, QAbstractSpinBox, QComboBox, QDialog, QTextEdit

ACTIVE_QSS = ("\n/*tips-draw*/ QAbstractButton { background-color: rgba(6,182,212,0.20); "
              "border: 1px dashed #06b6d4; color: rgba(190,240,250,0.85); }")
_PKG = __name__.split(".")[0]


def is_tips_tool(tool):
    return tool is not None and type(tool).__module__.split(".")[0] == _PKG


class DrawStateManager(QObject):
    _instance = None

    @classmethod
    def install(cls, iface):
        if cls._instance is None:
            cls._instance = cls(iface)
        return cls._instance

    @classmethod
    def uninstall(cls):
        inst, cls._instance = cls._instance, None
        if inst is not None:
            inst.shutdown()

    def __init__(self, iface):
        super().__init__(iface.mainWindow())
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self._last_button = None
        self._button = None
        self._saved_style = ""
        self._tool = None
        QApplication.instance().installEventFilter(self)
        self.canvas.mapToolSet.connect(self._on_tool_set)

    def shutdown(self):
        self._clear_button()
        try:
            QApplication.instance().removeEventFilter(self)
            self.canvas.mapToolSet.disconnect(self._on_tool_set)
        except Exception:
            pass

    # ── button state ────────────────────────────────────────────────────────
    def _clear_button(self):
        b, self._button = self._button, None
        if b is not None:
            try:
                b.setStyleSheet(self._saved_style)
                b.setProperty("tipsDrawing", False)
            except RuntimeError:
                pass

    def _mark_button(self, b):
        self._clear_button()
        try:
            self._saved_style = b.styleSheet()
            b.setStyleSheet(self._saved_style + ACTIVE_QSS)
            b.setProperty("tipsDrawing", True)
            self._button = b
        except RuntimeError:
            pass

    def active_button(self):
        return self._button

    def _on_tool_set(self, new, _old=None):
        self._tool = new if is_tips_tool(new) else None
        if self._tool is None:
            self._clear_button()
        elif self._last_button is not None:
            self._mark_button(self._last_button)

    # ── events ──────────────────────────────────────────────────────────────
    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.MouseButtonRelease and isinstance(obj, QAbstractButton) and ev.button() == Qt.LeftButton:
            self._last_button = obj
            # A button that starts a tool does so synchronously from its click,
            # i.e. after this release; _on_tool_set then picks _last_button up.
        elif t == QEvent.KeyPress and ev.key() == Qt.Key_Escape and self._tool is not None:
            if self._escape_applies():
                self.cancel()
                return True
        return False

    def _escape_applies(self):
        app = QApplication.instance()
        if app.activeModalWidget() is not None or app.activePopupWidget() is not None:
            return False
        win = app.activeWindow()
        if isinstance(win, QDialog):
            return False
        fw = app.focusWidget()
        return not isinstance(fw, (QLineEdit, QAbstractSpinBox, QTextEdit)) and \
            not (isinstance(fw, QComboBox) and fw.isEditable())

    def cancel(self):
        """Esc: let the tool drop any half-drawn shape, then leave the tool."""
        tool = self._tool
        if tool is None:
            return
        try:
            from qgis.PyQt.QtGui import QKeyEvent
            tool.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        except Exception:
            pass
        if self.canvas.mapTool() is tool:
            self.canvas.unsetMapTool(tool)
            try:
                self.iface.actionPan().trigger()
            except Exception:
                pass
        self._clear_button()
