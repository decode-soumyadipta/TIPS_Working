"""
TIPS EO-Thermal Fusion Background Task
Runs the EO-Thermal Fusion pipeline asynchronously via QgsTask.
"""

import os
import sys
import traceback
from pathlib import Path

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

try:
    from qgis.core import QgsTask
except ImportError:
    class QgsTask:
        CanCancel = 1
        def __init__(self, *args, **kwargs): pass
        def setProgress(self, *args): pass
        def isCanceled(self): return False

try:
    from .fusion_engine import run_eo_thermal_fusion
except (ImportError, ValueError):
    from core.fusion_engine import run_eo_thermal_fusion


class EOThermalFusionTask(QgsTask):
    """
    Background worker for EO-Thermal Fusion.
    Executes the spatial reprojection and dual-method fusion asynchronously.
    """

    def __init__(
        self,
        description: str,
        eo_path: str,
        thermal_path: str,
        output_path: str,
        method: str = "activity_heatmap",
        blend_weight: float = 0.60,
        colormap_name: str = "turbo",
        enhance_contrast: bool = True,
        target_grid: str = "eo",
        guided_sharpen: bool = True,
        on_success=None,
        on_error=None,
        signaler=None,
    ):
        super().__init__(description, QgsTask.CanCancel)
        self.eo_path = eo_path
        self.thermal_path = thermal_path
        self.output_path = output_path
        self.method = method
        self.blend_weight = blend_weight
        self.colormap_name = colormap_name
        self.enhance_contrast = enhance_contrast
        self.target_grid = target_grid
        self.guided_sharpen = guided_sharpen
        self.on_success = on_success
        self.on_error = on_error
        self.signaler = signaler

        self.result_payload = None
        self.exception = None

    def run(self):
        try:
            def progress_cb(pct, msg):
                if pct is not None:
                    self.setProgress(float(pct))
                if self.signaler:
                    self.signaler.progress_updated.emit(int(pct or 0), str(msg))

            self.result_payload = run_eo_thermal_fusion(
                eo_path=self.eo_path,
                thermal_path=self.thermal_path,
                output_path=self.output_path,
                method=self.method,
                blend_weight=self.blend_weight,
                colormap_name=self.colormap_name,
                enhance_contrast=self.enhance_contrast,
                target_grid=self.target_grid,
                guided_sharpen=self.guided_sharpen,
                progress_callback=progress_cb,
                is_cancelled=lambda: self.isCanceled(),
            )
            return True

        except Exception as e:
            self.exception = e
            traceback.print_exc()
            return False

    def finished(self, result):
        if result and self.result_payload is not None:
            if self.on_success:
                self.on_success(self.result_payload)
        else:
            if not self.isCanceled():
                if self.on_error:
                    self.on_error(self.exception or RuntimeError("EO-Thermal Fusion failed unexpectedly."))
