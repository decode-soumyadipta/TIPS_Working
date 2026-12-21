"""Guard: the Inventory panel must not set a stylesheet on itself.

In QGIS 3.16 (Qt 5.11, QGIS's proxy style) a stylesheet on the InventoryPanel widget, which contains
QDateEdit / QTimeEdit, crashed QGIS with an access violation every time the panel was added to the
dock (verified: 6 of 6 real launches crashed; 0 of 8 once the panel's own stylesheet was removed).
Stand-alone Qt tests do not reproduce it, so this checks the source instead. The 12 px text is applied
to the filter box and to individual footer controls.
"""
import ast
import os

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gui", "inventory_widget.py")


def _panel_init():
    tree = ast.parse(open(SRC, encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "InventoryPanel":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    return item
    raise AssertionError("InventoryPanel.__init__ not found")


def test_panel_does_not_style_itself():
    for call in ast.walk(_panel_init()):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "setStyleSheet"
                and isinstance(call.func.value, ast.Name) and call.func.value.id == "self"):
            raise AssertionError("InventoryPanel must not call self.setStyleSheet (line %d): it crashes QGIS 3.16 "
                                 "at start-up. Style child widgets instead." % call.lineno)


def test_panel_text_size_is_still_applied():
    text = open(SRC, encoding="utf-8").read()
    assert "FILTER_FONT_QSS" in text and "SMALL_TEXT_QSS" in text
