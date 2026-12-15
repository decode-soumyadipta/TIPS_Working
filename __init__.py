"""
TIPS - Thermal Image Processing Suite
QGIS 3 Plugin Entry Point
"""

import sys
import os

plugin_dir = os.path.dirname(os.path.abspath(__file__))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)


def classFactory(iface):
    """
    Load TIPSPlugin class from file tips_plugin.

    :param iface: A QGIS interface instance.
    :type iface: QgsInterface
    """
    from .tips_plugin import TIPSPlugin
    return TIPSPlugin(iface)
