import sys
sys.path.insert(0, r"c:\Users\ISLab\Desktop\TIPS")

from qgis.core import QgsApplication
app = QgsApplication([], False)
app.initQgis()

print("Importing TIPSDockWidget...")
from gui.tips_dockwidget import TIPSDockWidget
from gui.collapsible_card import CollapsibleCard
from gui.swipe_dialog import MultiLayerSwipeDialog
from gui.geolink_canvas import GeolinkDualWindow
from gui.thermal_profile_tool import ThermalProfileMapTool
from gui.output_directory_widget import OutputDirectoryWidget
from gui.header_widget import HeaderWidget
from gui.log_widget import LogWidget
from gui.raster_calculator_widget import RasterCalculatorWidget

print("Initializing widgets...")
card = CollapsibleCard("Test Title")
assert card._title_label.text() == "Test Title"
print("CollapsibleCard title style:", card._title_label.styleSheet())

out_dir = OutputDirectoryWidget()
print("OutputDirectoryWidget edit_dir style:", out_dir.edit_dir.styleSheet())

app.exitQgis()
print("ALL TESTS PASSED SUCCESSFULLY!")
