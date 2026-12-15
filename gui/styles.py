"""
TIPS GUI Design System
======================

Backwards-compatible style constants. The actual colour definitions live in
:mod:`gui.theme`; this module only re-exports them under the names the existing
widgets already import, so the whole panel picks up the dark console palette
without every widget needing to be rewritten to a new import path.

New code should import from :mod:`gui.theme` directly -- it exposes the colour
tokens and helpers, not just the pre-baked button strings.
"""

try:
    from .theme import (
        ACCENT_BUTTON,
        CARD_QSS,
        DANGER_BUTTON,
        GLOBAL_QSS,
        PRIMARY_BUTTON,
        SECONDARY_BUTTON,
        SUCCESS_BUTTON,
        BG_ELEVATED,
        BG_INPUT,
        BLUE,
        BLUE_DEEP,
        BORDER,
        BORDER_STRONG,
        TEXT,
        TEXT_DIM,
    )
except (ImportError, ValueError):
    from gui.theme import (
        ACCENT_BUTTON,
        CARD_QSS,
        DANGER_BUTTON,
        GLOBAL_QSS,
        PRIMARY_BUTTON,
        SECONDARY_BUTTON,
        SUCCESS_BUTTON,
        BG_ELEVATED,
        BG_INPUT,
        BLUE,
        BLUE_DEEP,
        BORDER,
        BORDER_STRONG,
        TEXT,
        TEXT_DIM,
    )

# ── Names used by the existing widgets ──────────────────────────────────────
TIPS_CARD_STYLE = CARD_QSS
CARD_STYLE = CARD_QSS

PRIMARY_BUTTON_STYLE = PRIMARY_BUTTON
SUCCESS_BUTTON_STYLE = SUCCESS_BUTTON
ACCENT_BUTTON_STYLE = ACCENT_BUTTON
DANGER_BUTTON_STYLE = DANGER_BUTTON
SECONDARY_BUTTON_STYLE = SECONDARY_BUTTON

# Combo boxes and list widgets are themed globally by GLOBAL_QSS. These two
# constants stay defined (and empty) because several widgets still apply them
# explicitly; re-declaring light colours here would override the dark theme on
# exactly those widgets.
COMBOBOX_STYLE = ""
LIST_WIDGET_STYLE = ""

__all__ = [
    "TIPS_CARD_STYLE", "CARD_STYLE", "GLOBAL_QSS",
    "PRIMARY_BUTTON_STYLE", "SUCCESS_BUTTON_STYLE", "ACCENT_BUTTON_STYLE",
    "DANGER_BUTTON_STYLE", "SECONDARY_BUTTON_STYLE",
    "COMBOBOX_STYLE", "LIST_WIDGET_STYLE",
    "BG_ELEVATED", "BG_INPUT", "BLUE", "BLUE_DEEP",
    "BORDER", "BORDER_STRONG", "TEXT", "TEXT_DIM",
]
