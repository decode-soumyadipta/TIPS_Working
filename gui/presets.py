"""Presets: save and reload a tool's settings.

A preset stores the options of one tool (drop-downs, numbers, switches and
the calculator expression) under a name, so a team can reuse the same values.
Layer choices and output paths are never stored. Presets live in the QGIS
profile and can be exported to / imported from a small JSON file to share.
"""
import json
import os

from qgis.PyQt.QtCore import QSettings, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractButton, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QInputDialog,
    QMenu, QMessageBox, QPlainTextEdit, QRadioButton, QSlider, QSpinBox, QToolButton, QWidget,
)
from qgis.gui import QgsMapLayerComboBox

try:
    from .icons import get_icon
    from . import theme
except ImportError:
    from gui.icons import get_icon
    from gui import theme

_ORG = "TIPS/presets/"
_KINDS = (QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox, QRadioButton, QSlider, QPlainTextEdit)


def _inside(w, card_bar):
    p = w
    while p is not None:
        if p is card_bar or p.__class__.__name__ in ("OutputRow", "RasterCombo", "PresetBar", "ConditionRow"):
            return True
        p = p.parentWidget()
    return False


def _controls(card):
    """Ordered, saveable option widgets of a tool page (no layers, no paths)."""
    out = []
    for w in card.findChildren(QWidget):
        if not isinstance(w, _KINDS) or isinstance(w, QgsMapLayerComboBox):
            continue
        if isinstance(w, QComboBox) and w.__class__.__name__ in ("RasterCombo",):
            continue
        if _inside(w, None):
            continue
        if isinstance(w, QAbstractButton) and w.isCheckable() is False:
            continue
        # spin boxes embed a line edit / combos can be editable: only the outer widget counts
        if w.objectName().startswith("qt_"):
            continue
        if isinstance(w, QComboBox) and (w.currentIndex() < 0 or w.isEditable() or w.itemText(0).lower().startswith("presets")):
            continue          # empty list (e.g. no layer yet): nothing to store
        out.append(w)
    return out


def collect(card):
    data = {}
    counts = {}
    for w in _controls(card):
        kind = w.__class__.__name__
        i = counts.get(kind, 0)
        counts[kind] = i + 1
        key = "{}#{}".format(kind, i)
        if isinstance(w, QComboBox):
            data[key] = {"data": _jsonable(w.currentData()), "text": w.currentText()}
        elif isinstance(w, (QSpinBox, QDoubleSpinBox, QSlider)):
            data[key] = w.value()
        elif isinstance(w, (QCheckBox, QRadioButton)):
            data[key] = bool(w.isChecked())
        elif isinstance(w, QPlainTextEdit):
            data[key] = w.toPlainText()
    return data


def _jsonable(v):
    try:
        json.dumps(v)
        return v
    except TypeError:
        return str(v)


def apply(card, data):
    """Apply what still fits this tool version; returns the number of options restored."""
    n = 0
    counts = {}
    for w in _controls(card):
        kind = w.__class__.__name__
        i = counts.get(kind, 0)
        counts[kind] = i + 1
        key = "{}#{}".format(kind, i)
        if key not in data:
            continue
        v = data[key]
        try:
            if isinstance(w, QComboBox):
                idx = -1
                for j in range(w.count()):
                    if _jsonable(w.itemData(j)) == v.get("data") and v.get("data") is not None:
                        idx = j
                        break
                if idx < 0:
                    idx = w.findText(v.get("text", ""))
                if idx < 0:
                    continue
                w.setCurrentIndex(idx)
                w.activated.emit(idx)
            elif isinstance(w, (QSpinBox, QDoubleSpinBox, QSlider)):
                w.setValue(v)
            elif isinstance(w, (QCheckBox, QRadioButton)):
                w.setChecked(bool(v))
            elif isinstance(w, QPlainTextEdit):
                w.setPlainText(str(v))
            n += 1
        except Exception:
            continue
    return n


class PresetBar(QToolButton):
    """'Presets' menu button placed at the top of a tool page."""

    def __init__(self, card, tool_key, parent=None):
        super().__init__(parent or card)
        self.card = card
        self.tool_key = tool_key
        self.setText("Presets")
        self.setIcon(get_icon("sliders", color="#FFFFFF", size=14))
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.setPopupMode(QToolButton.InstantPopup)
        self.setToolTip("Save these settings under a name and reload them later, or share them with a team.")
        self.setStyleSheet(
            "QToolButton{background:transparent;color:%s;border:1px solid #3a3d48;border-radius:0px;"
            "padding:3px 8px;font-size:12px;} QToolButton:hover{border-color:%s;}"
            "QToolButton::menu-indicator{image:none;}" % ("#FFFFFF", theme.ACCENT))
        self._menu = QMenu(self)
        self._menu.aboutToShow.connect(self._rebuild)
        self.setMenu(self._menu)

    # -- storage ------------------------------------------------------------
    def _load(self):
        try:
            return json.loads(QSettings().value(_ORG + self.tool_key, "{}") or "{}")
        except Exception:
            return {}

    def _store(self, d):
        QSettings().setValue(_ORG + self.tool_key, json.dumps(d))

    def _say(self, text):
        if hasattr(self.card, "set_status"):
            self.card.set_status(text)

    # -- menu ---------------------------------------------------------------
    def _rebuild(self):
        m = self._menu
        m.clear()
        presets = self._load()
        m.addAction("Save current settings as...", self._save)
        if presets:
            m.addSeparator()
            for name in sorted(presets, key=str.lower):
                m.addAction(name, lambda _=False, n=name: self._use(n))
            m.addSeparator()
            dm = m.addMenu("Delete preset")
            for name in sorted(presets, key=str.lower):
                dm.addAction(name, lambda _=False, n=name: self._delete(n))
        m.addSeparator()
        m.addAction("Export presets to file...", self._export)
        m.addAction("Import presets from file...", self._import)

    def _save(self):
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name:")
        name = (name or "").strip()
        if not ok or not name:
            return
        d = self._load()
        if name in d and QMessageBox.question(self, "Save preset", "Replace preset '{}'?".format(name)) != QMessageBox.Yes:
            return
        d[name] = collect(self.card)
        self._store(d)
        self._say("Preset '{}' saved.".format(name))

    def _use(self, name):
        d = self._load().get(name)
        if d is None:
            return
        n = apply(self.card, d)
        self._say("Preset '{}' applied ({} options).".format(name, n))

    def _delete(self, name):
        d = self._load()
        d.pop(name, None)
        self._store(d)
        self._say("Preset '{}' deleted.".format(name))

    def _export(self):
        d = self._load()
        if not d:
            return self._say("No presets to export yet.")
        path, _ = QFileDialog.getSaveFileName(self, "Export presets", self.tool_key.replace(" ", "_") + "_presets.json", "JSON (*.json)")
        if path:
            with open(path, "w") as f:
                json.dump({"tool": self.tool_key, "presets": d}, f, indent=2)
            self._say("Exported {} preset(s).".format(len(d)))

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import presets", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path) as f:
                blob = json.load(f)
            incoming = blob.get("presets", {})
            if blob.get("tool") not in (None, self.tool_key):
                return self._say("That file holds presets for '{}', not this tool.".format(blob.get("tool")))
            d = self._load()
            d.update({str(k): v for k, v in incoming.items() if isinstance(v, dict)})
            self._store(d)
            self._say("Imported {} preset(s).".format(len(incoming)))
        except Exception as exc:
            self._say("Could not read the file: {}".format(exc))


def attach_presets(card, tool_key=None):
    """Put a Presets button at the top of a tool card."""
    key = tool_key or getattr(card, "TITLE", card.__class__.__name__)
    bar = PresetBar(card, str(key))
    row = QWidget(card)
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 2)
    lay.addStretch(1)
    lay.addWidget(bar)
    card.contentLayout().insertWidget(0, row)
    card.preset_bar = bar
    return bar
