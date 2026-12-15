from qgis.core import QgsApplication, QgsProject, QgsVectorLayer, QgsLayerTreeModel
app = QgsApplication([], False)
app.initQgis()
proj = QgsProject.instance()
lyr = QgsVectorLayer('Polygon?crs=EPSG:4326', 'TIPS Polygons', 'memory')
proj.addMapLayer(lyr, True)
node = proj.layerTreeRoot().findLayer(lyr.id())
if node:
    node.setCustomProperty("nodeHidden", "true")
    model = QgsLayerTreeModel(proj.layerTreeRoot())
    # Test if node is hidden in model
    print("Layer added and nodeHidden property set successfully.")
    print("Node visible on canvas:", node.isVisible())
app.exitQgis()
print("DONE")
