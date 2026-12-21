"""The global stylesheet must not carry platform-specific rules onto platforms that mishandle them.

`combobox-popup: 0` (added for macOS) corrupts memory in Qt 5.11 under the Fusion style on Windows
and crashed QGIS 3.16 while the TIPS dock was built (6 of 8 starts). It is macOS-only.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gui import theme


def test_combobox_popup_rule_is_macos_only():
    assert ("combobox-popup" in theme.GLOBAL_QSS) == (sys.platform == "darwin")


def test_stylesheet_is_fully_formatted():
    # an unformatted placeholder or an unbalanced brace would make Qt ignore the whole sheet
    assert "{combo_popup}" not in theme.GLOBAL_QSS and "{{" not in theme.GLOBAL_QSS
    assert theme.GLOBAL_QSS.count("{") == theme.GLOBAL_QSS.count("}")
