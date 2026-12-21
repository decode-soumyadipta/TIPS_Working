"""
TIPS Theme
==========

Single source of truth for the plugin's colours, type scale and stylesheet.

Design language: a minimal, dense analyst console. Near-black grey surfaces,
small normal-weight type, hairline separators instead of boxes, and one soft
purple accent for primary actions and selection. Semantic colours (green,
red, amber) are reserved for state -- success, destructive, warning -- and are
never used for decoration.

Every widget should use these tokens or the shared style strings rather than
hex literals, so a palette change lands everywhere at once.
"""

import os
import sys

# ── Surfaces (Dark Greyish Console) ─────────────────────────────────────────
BG_BASE = "#222327"        # panel ground - dark greyish
BG_SURFACE = "#292A30"     # pages, groups, cards
BG_ELEVATED = "#31333B"    # inputs, tables, buttons
BG_HOVER = "#3C3E48"       # hover
BG_INPUT = "#1C1D21"       # entry fields

# ── Text ────────────────────────────────────────────────────────────────────
TEXT = "#FFFFFF"           # primary copy - pure white
TEXT_DIM = "#FFFFFF"       # secondary copy, captions - pure white
TEXT_FAINT = "#A4A6B3"     # disabled
TEXT_HEADING = "#FFFFFF"

# ── Lines ───────────────────────────────────────────────────────────────────
BORDER = "#373943"
BORDER_STRONG = "#464956"

# ── Accent (soft purple / dark faded) ───────────────────────────────────────
ACCENT = "#B39DFF"         # text / indicator accent
ACCENT_DEEP = "#4D3D6E"    # primary button fill - dark faded matte purple, not shiny
ACCENT_PRESS = "#3F315B"
ACCENT_SOFT = "rgba(179, 157, 255, 0.14)"   # selection / hover wash

# ── Purple Banner (Collapsible Console Section: solid, bit lighter/brighter faded purple, hard sharp corners) ──
BANNER_PURPLE_BG = "#584275"       # solid, bit light bright faded purple
BANNER_PURPLE_BORDER = "#6F5494"   # clean sharp border
BANNER_PURPLE_HOVER = "#664C87"    # subtle hover
BANNER_PURPLE_TEXT = "#FFFFFF"

# ── Faded Red Go Back Button (hard sharp corners) ───────────────────────────
BACK_RED_BG = "#7E3232"            # faded red
BACK_RED_BORDER = "#9C4242"
BACK_RED_HOVER = "#933B3B"
BACK_RED_PRESS = "#662626"

# Backwards-compatible names: "BLUE" was the accent token before the purple
# palette, and many panels still reference it.
BLUE = ACCENT
BLUE_DEEP = ACCENT_DEEP
BLUE_PRESS = ACCENT_PRESS
VIOLET = ACCENT

# ── Semantic ────────────────────────────────────────────────────────────────
GREEN = "#4FC896"
GREEN_DEEP = "#2F9E72"
GREEN_PRESS = "#257E5B"
RED = "#EF6B67"
RED_DEEP = "#C94A46"
RED_PRESS = "#A63B38"
AMBER = "#E9B04E"
AMBER_DEEP = "#C9922F"
TEAL = "#5CC8CC"

# ── Type scale ──────────────────────────────────────────────────────────────
FONT_SIZE = 14
FONT_SIZE_SMALL = 12
FONT_SIZE_TITLE = 16
FONT_WEIGHT_STRONG = "600"

_UI_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "ui"
).replace("\\", "/")


def _asset(name):
    return "{}/{}".format(_UI_DIR, name)


# Heading colours per workflow group (API kept for existing callers).
SECTION_COLORS = {
    "blue": ("transparent", BORDER, ACCENT),
    "violet": ("transparent", BORDER, ACCENT),
    "green": ("transparent", BORDER, GREEN),
    "teal": ("transparent", BORDER, TEAL),
    "amber": ("transparent", BORDER, AMBER),
    "red": ("transparent", BORDER, RED),
}


def section_frame_style(color_key):
    return "QFrame#WorkflowSection { background: transparent; border: none; }"


def section_header_style(color_key):
    heading = SECTION_COLORS.get(color_key, SECTION_COLORS["blue"])[2]
    return ("font-size: {}px; font-weight: {}; color: {}; letter-spacing: 1px; "
            "background: transparent; border: none;").format(FONT_SIZE_SMALL, FONT_WEIGHT_STRONG, heading)


def _button(bg, hover, press, fg="#FFFFFF"):
    return """
QPushButton {{
    background-color: {bg}; color: {fg};
    font-weight: normal; font-size: {fs}px;
    border: none; border-radius: 0px;
    padding: 4px 10px; min-height: 20px;
}}
QPushButton:hover {{ background-color: {hover}; }}
QPushButton:pressed, QPushButton:checked {{ background-color: {press}; }}
QPushButton:disabled {{ background-color: {dis}; color: {dis_fg}; }}
""".format(bg=bg, fg=fg, fs=FONT_SIZE, hover=hover, press=press, dis=BG_ELEVATED, dis_fg=TEXT_FAINT)


PRIMARY_BUTTON = _button(ACCENT_DEEP, ACCENT, ACCENT_PRESS)
SUCCESS_BUTTON = _button(GREEN_DEEP, GREEN, GREEN_PRESS)
ACCENT_BUTTON = PRIMARY_BUTTON
DANGER_BUTTON = _button(RED_DEEP, RED, RED_PRESS)

SECONDARY_BUTTON = """
QPushButton {{
    background-color: {bg}; color: {fg};
    font-weight: normal; font-size: {fs}px;
    border: 1px solid {border}; border-radius: 0px;
    padding: 3px 10px; min-height: 20px;
}}
QPushButton:hover {{ background-color: {hover}; border-color: {accent}; }}
QPushButton:pressed, QPushButton:checked {{ background-color: {soft}; border-color: {accent}; color: #FFFFFF; }}
QPushButton:disabled {{ color: {faint}; border-color: {border_dim}; }}
""".format(bg=BG_ELEVATED, fg="#FFFFFF", fs=FONT_SIZE, border=BORDER_STRONG, hover=BG_HOVER,
           accent=ACCENT, soft=ACCENT_SOFT, faint=TEXT_FAINT, border_dim=BORDER)


# A plain Qt list popup instead of the macOS native menu (the native one drew white frame lines and
# could stay stuck open). macOS ONLY: on Windows, Qt 5.11 (QGIS 3.16) mishandles `combobox-popup`
# under the Fusion style that QGIS uses and corrupts memory, crashing QGIS while the dock is being
# built (reproduced: 6 of 8 starts crash with it, 0 of 8 without). Other platforms keep their default.
_COMBO_POPUP = "combobox-popup: 0;" if sys.platform == "darwin" else ""

GLOBAL_QSS = """
QWidget {{ background-color: {bg}; color: #FFFFFF; font-size: {fs}px; font-weight: normal; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background-color: {bg}; border: none; }}
QLabel {{ background: transparent; color: #FFFFFF; }}
QLabel:disabled {{ color: {faint}; }}
QToolTip {{ background-color: {elev}; color: #FFFFFF; border: 1px solid {bstrong}; padding: 3px 5px; font-size: {fss}px; border-radius: 2px; }}

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit {{
    background-color: {inp}; color: #FFFFFF;
    border: 1px solid {bstrong}; border-radius: 2px;
    padding: 4px 7px; min-height: 20px; font-size: {fs}px;
    selection-background-color: {accent_deep}; selection-color: #FFFFFF;
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {faint}; background-color: {surface}; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border; subcontrol-position: top right; width: 18px;
    background: transparent; border: none; border-left: 1px solid {border};
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; subcontrol-position: bottom right; width: 18px;
    background: transparent; border: none; border-left: 1px solid {border};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({up}); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({down}); width: 10px; height: 10px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{ background: {hover}; }}

QComboBox {{
    background-color: {inp}; color: #FFFFFF;
    border: 1px solid {bstrong}; border-radius: 2px;
    padding: 4px 7px; min-height: 20px; font-size: {fs}px;
    {combo_popup}
}}
QComboBox:hover, QComboBox:focus {{ border-color: {accent}; }}
QComboBox:disabled {{ color: {faint}; background-color: {surface}; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right; width: 22px; border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url({down}); width: 11px; height: 11px; }}
QComboBox QAbstractItemView {{
    background-color: {elev}; color: #FFFFFF; border: 1px solid {bstrong};
    selection-background-color: {accent_deep}; selection-color: #FFFFFF; outline: 0px;
}}
QComboBox QAbstractItemView::item {{ padding: 4px 8px; min-height: 20px; }}
QComboBox QFrame {{ background-color: {elev}; border: 1px solid {bstrong}; }}

QCheckBox, QRadioButton {{ background: transparent; color: #FFFFFF; spacing: 8px; font-size: {fs}px; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {faint}; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 17px; height: 17px; border: 1px solid {bstrong}; background-color: {inp};
}}
QCheckBox::indicator {{ border-radius: 3px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {accent}; }}
QCheckBox::indicator:checked {{ background-color: {accent_deep}; border-color: {accent_deep}; image: url({check}); }}
QRadioButton::indicator:checked {{ background-color: {accent_deep}; border-color: {accent_deep}; image: url({radio}); }}

QTableWidget, QTableView, QListView, QListWidget {{
    background-color: {inp}; alternate-background-color: {surface}; color: #FFFFFF;
    border: 1px solid {border}; gridline-color: {border};
    outline: 0px; selection-background-color: {soft}; selection-color: #FFFFFF;
}}
QTableWidget::item, QTableView::item, QListWidget::item {{ padding: 3px 6px; }}
QListView::indicator, QTableView::indicator, QTreeView::indicator {{
    width: 15px; height: 15px; border: 1px solid {bstrong}; background-color: {inp}; border-radius: 3px;
}}
QListView::indicator:checked, QTableView::indicator:checked, QTreeView::indicator:checked {{
    background-color: {accent_deep}; border-color: {accent_deep}; image: url({check});
}}
QTableWidget::item:selected, QTableView::item:selected, QListWidget::item:selected {{ background-color: {soft}; color: #FFFFFF; }}
QHeaderView::section {{
    background-color: {surface}; color: #FFFFFF; border: none;
    border-right: 1px solid {border}; border-bottom: 1px solid {border};
    padding: 3px 6px; font-weight: bold; font-size: {fss}px;
}}
QTableCornerButton::section {{ background-color: {surface}; border: none; }}

QTreeWidget, QTreeView {{ border: none; background: {bg}; outline: 0px; color: #FFFFFF; }}
QTreeWidget::item, QTreeView::item {{ padding: 0px 3px; border: none; color: #FFFFFF; }}
QTreeWidget::item:hover, QTreeView::item:hover {{ background: {hover}; }}
QTreeWidget::item:selected, QTreeView::item:selected {{ background: {soft}; color: #FFFFFF; }}
QTreeView::branch {{ background: transparent; }}

QProgressBar {{
    background-color: {inp}; color: #FFFFFF; border: none; border-radius: 2px;
    text-align: center; font-size: {fss}px; max-height: 16px;
}}
QProgressBar::chunk {{ background-color: {accent_deep}; border-radius: 2px; }}

QSlider::groove:horizontal {{ background: {bstrong}; height: 3px; border-radius: 1px; }}
QSlider::sub-page:horizontal {{ background: {accent_deep}; border-radius: 1px; }}
QSlider::handle:horizontal {{ background: {accent}; border: none; width: 12px; margin: -5px 0; border-radius: 6px; }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{ background: {bstrong}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; border: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QTabWidget::pane {{ border: none; border-top: 1px solid {border}; }}
QTabBar::tab {{ background: transparent; color: #FFFFFF; border: none; padding: 6px 12px; margin-right: 2px; border-bottom: 2px solid transparent; font-size: {fs}px; }}
QTabBar::tab:selected {{ color: #FFFFFF; border-bottom: 2px solid {accent}; font-weight: bold; }}
QTabBar::tab:hover:!selected {{ color: {accent}; }}

QGroupBox {{
    background: transparent; border: none; border-top: 1px solid {border};
    margin-top: 14px; padding-top: 8px; font-weight: normal; color: #FFFFFF;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 0px; padding: 0 4px 0 0; color: #FFFFFF; font-size: {fss}px; font-weight: bold; }}

QSplitter::handle {{ background: {border}; }}
QMenu {{ background-color: {elev}; color: #FFFFFF; border: 1px solid {bstrong}; padding: 4px; }}
QMenu::item {{ padding: 5px 20px; border-radius: 2px; color: #FFFFFF; font-size: {fs}px; }}
QMenu::item:selected {{ background-color: {soft}; color: #FFFFFF; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 6px; }}
QToolButton {{ background: transparent; border: none; border-radius: 3px; padding: 4px; color: #FFFFFF; }}
QToolButton:hover {{ background: {hover}; }}
QToolButton:checked {{ background: {soft}; color: {accent}; }}
QDialog {{ background-color: {bg}; color: #FFFFFF; }}
""".format(
    bg=BG_BASE, surface=BG_SURFACE, elev=BG_ELEVATED, hover=BG_HOVER, inp=BG_INPUT,
    text="#FFFFFF", dim="#FFFFFF", faint=TEXT_FAINT, text_head=TEXT_HEADING,
    border=BORDER, bstrong=BORDER_STRONG,
    accent=ACCENT, accent_deep=ACCENT_DEEP, soft=ACCENT_SOFT,
    fs=FONT_SIZE, fss=FONT_SIZE_SMALL,
    check=_asset("check.svg"), radio=_asset("radio.svg"),
    up=_asset("arrow_up.svg"), down=_asset("arrow_down.svg"),
    combo_popup=_COMBO_POPUP,
)


CARD_QSS = """
QFrame#SectionCard {{ background-color: transparent; border: none; }}
QFrame#CardHeader {{ background-color: transparent; border: none; border-bottom: 1px solid {border}; }}
QFrame#CardHeader:hover {{ background-color: {hover}; }}
QLabel#CardTitle {{ font-size: {ft}px; font-weight: normal; color: #FFFFFF; background: transparent; }}
""".format(border=BORDER, hover=BG_HOVER, ft=FONT_SIZE_TITLE)


def label_style(size=FONT_SIZE, bold=False, color="#FFFFFF"):
    weight = FONT_WEIGHT_STRONG if bold else "normal"
    return "font-size: {}px; font-weight: {}; color: {}; background: transparent;".format(size, weight, color)


def field_label_style():
    return label_style(FONT_SIZE, False, "#FFFFFF")


def hint_style():
    return label_style(FONT_SIZE_SMALL, False, "#FFFFFF")
