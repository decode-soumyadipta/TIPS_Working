"""
TIPS Co-registration Background Task
Runs the Thermal-to-EO co-registration pipeline asynchronously via QgsTask.
"""

import os
import sys
import traceback
from pathlib import Path

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.core import QgsTask
from qgis.PyQt.QtCore import pyqtSignal, QObject

try:
    from .coregistration_engine import run_thermal_eo_coregistration
except (ImportError, ValueError):
    from core.coregistration_engine import run_thermal_eo_coregistration


class CoregistrationTask(QgsTask):
    """
    Background worker for Thermal-to-EO Co-registration.
    Runs the full RIFT feature-matching + SimpleITK mutual-information refinement
    pipeline (see core/coregistration_engine.py) on a QGIS background thread so the
    UI stays responsive; this is a pure-CPU pipeline (OpenCV/SimpleITK/NumPy).
    """

    def __init__(
        self,
        description,
        thermal_path,
        eo_base_path,
        output_dir,
        resample_method="bilinear",
        order=1,
        ref_band=8,
        on_success=None,
        on_error=None,
        signaler=None,
    ):
        super().__init__(description, QgsTask.CanCancel)
        self.thermal_path = thermal_path
        self.eo_base_path = eo_base_path
        self.output_dir = output_dir
        self.resample_method = resample_method
        self.order = order
        self.ref_band = ref_band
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

            self.result_payload = run_thermal_eo_coregistration(
                thermal_path=self.thermal_path,
                eo_base_path=self.eo_base_path,
                output_dir=self.output_dir,
                resample_method=self.resample_method,
                order=self.order,
                ref_band=self.ref_band,
                is_thermal=True,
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
                    self.on_error(self.exception or RuntimeError("Co-registration task failed unexpectedly."))
