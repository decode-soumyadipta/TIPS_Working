"""
TIPS Background Task Workers
Implements QgsTask subclasses for asynchronous, non-blocking AI inference in QGIS.
"""

import sys
import os
import traceback

plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if plugin_dir not in sys.path:
    sys.path.insert(0, plugin_dir)

from qgis.core import QgsTask
from qgis.PyQt.QtCore import pyqtSignal, QObject

try:
    from .sr_engine import run_super_resolution
    from .kelvin_converter import convert_kelvin_to_celsius, convert_temperature
    from .activity_mask_engine import run_activity_mask_extraction
except (ImportError, ValueError):
    from core.sr_engine import run_super_resolution
    from core.kelvin_converter import convert_kelvin_to_celsius, convert_temperature
    from core.activity_mask_engine import run_activity_mask_extraction


class TaskSignaler(QObject):
    """Bridge for cross-thread signals."""
    progress_updated = pyqtSignal(int, str)


class FunctionTask(QgsTask):
    """Runs any long operation off the GUI thread with progress and cancellation.

    The wrapped callable receives two keyword arguments, ``progress_callback``
    and ``is_cancelled``, and its return value is handed to ``on_success``.
    Both completion callbacks run in ``finished()``, which QGIS invokes on the
    main thread, so they may safely touch widgets and the layer registry.

    This replaces a separate near-identical QgsTask subclass per tool: the
    cancellation, progress and error plumbing is written, and tested, once.
    """

    def __init__(self, description, func, kwargs=None, on_success=None,
                 on_error=None, signaler=None):
        super().__init__(description, QgsTask.CanCancel)
        self.func = func
        self.kwargs = dict(kwargs or {})
        self.on_success = on_success
        self.on_error = on_error
        self.signaler = signaler
        self.result_value = None
        self.exception = None

    def run(self):
        def progress_cb(pct, msg=""):
            try:
                self.setProgress(float(pct))
            except Exception:
                pass
            if self.signaler:
                self.signaler.progress_updated.emit(int(pct), str(msg))

        try:
            self.result_value = self.func(
                progress_callback=progress_cb,
                is_cancelled=self.isCanceled,
                **self.kwargs
            )
            return not self.isCanceled()
        except Exception as e:
            self.exception = e
            traceback.print_exc()
            return False

    def finished(self, result):
        if result:
            if self.on_success:
                self.on_success(self.result_value)
        elif not self.isCanceled() and self.on_error:
            self.on_error(self.exception or RuntimeError(
                "{} failed unexpectedly.".format(self.description())))


class KelvinToCelsiusTask(QgsTask):
    """
    Background worker for Kelvin to Celsius temperature conversion.
    Formula: Celsius = Kelvin - 273.15
    """
    def __init__(
        self,
        description,
        input_path,
        output_path=None,
        on_success=None,
        on_error=None,
        signaler=None
    ):
        super().__init__(description, QgsTask.CanCancel)
        self.input_path = input_path
        self.output_path = output_path
        self.on_success = on_success
        self.on_error = on_error
        self.signaler = signaler

        self.output_file = None
        self.exception = None

    def run(self):
        try:
            def progress_cb(pct, msg):
                self.setProgress(float(pct))
                if self.signaler:
                    self.signaler.progress_updated.emit(int(pct), str(msg))

            self.output_file = convert_kelvin_to_celsius(
                input_path=self.input_path,
                output_path=self.output_path,
                progress_callback=progress_cb,
                is_cancelled=lambda: self.isCanceled()
            )
            return True
        except Exception as e:
            self.exception = e
            traceback.print_exc()
            return False

    def finished(self, result):
        if result and self.output_file:
            if self.on_success:
                self.on_success(self.output_file)
        else:
            if not self.isCanceled():
                if self.on_error:
                    self.on_error(self.exception or RuntimeError("Kelvin conversion failed unexpectedly."))


class SuperResolutionTask(QgsTask):
    """
    Background worker for AnyTSR++ Super-Resolution.
    """
    def __init__(
        self,
        description,
        input_path,
        output_path,
        checkpoint_path,
        scale,
        device_choice,
        patch_size,
        overlap,
        restore_range,
        on_success=None,
        on_error=None,
        signaler=None
    ):
        super().__init__(description, QgsTask.CanCancel)
        self.input_path = input_path
        self.output_path = output_path
        self.checkpoint_path = checkpoint_path
        self.scale = scale
        self.device_choice = device_choice
        self.patch_size = patch_size
        self.overlap = overlap
        self.restore_range = restore_range
        self.on_success = on_success
        self.on_error = on_error
        self.signaler = signaler

        self.output_file = None
        self.exception = None

    def run(self):
        try:
            def progress_cb(pct, msg):
                self.setProgress(float(pct))
                if self.signaler:
                    self.signaler.progress_updated.emit(int(pct), str(msg))

            self.output_file = run_super_resolution(
                input_path=self.input_path,
                output_path=self.output_path,
                checkpoint_path=self.checkpoint_path,
                scale=self.scale,
                device_choice=self.device_choice,
                patch_size=self.patch_size,
                overlap=self.overlap,
                restore_range=self.restore_range,
                progress_callback=progress_cb,
                is_cancelled=lambda: self.isCanceled()
            )
            return True
        except Exception as e:
            self.exception = e
            traceback.print_exc()
            return False

    def finished(self, result):
        if result and self.output_file:
            if self.on_success:
                self.on_success(self.output_file)
        else:
            if not self.isCanceled():
                if self.on_error:
                    self.on_error(self.exception or RuntimeError("Super-resolution task failed unexpectedly."))


class ActivityMaskTask(QgsTask):
    """
    Background worker for Thermal Activity Mask Extraction & Vectorization.
    """
    def __init__(
        self,
        description,
        input_path,
        output_raster_path,
        output_vector_path,
        output_type,
        method,
        k_sigma,
        window_size,
        abs_temp_thresh,
        min_temp_floor=None,
        min_delta_t=0.0,
        min_area_pixels=4,
        roi_bbox=None,
        on_success=None,
        on_error=None,
        signaler=None
    ):
        super().__init__(description, QgsTask.CanCancel)
        self.input_path = input_path
        self.output_raster_path = output_raster_path
        self.output_vector_path = output_vector_path
        self.output_type = output_type
        self.method = method
        self.k_sigma = k_sigma
        self.window_size = window_size
        self.abs_temp_thresh = abs_temp_thresh
        self.min_temp_floor = min_temp_floor
        self.min_delta_t = min_delta_t
        self.min_area_pixels = min_area_pixels
        self.roi_bbox = roi_bbox
        self.on_success = on_success
        self.on_error = on_error
        self.signaler = signaler

        self.result_payload = None
        self.exception = None

    def run(self):
        try:
            def progress_cb(pct, msg):
                self.setProgress(float(pct))
                if self.signaler:
                    self.signaler.progress_updated.emit(int(pct), str(msg))

            self.result_payload = run_activity_mask_extraction(
                input_path=self.input_path,
                output_raster_path=self.output_raster_path,
                output_vector_path=self.output_vector_path,
                output_type=self.output_type,
                method=self.method,
                k_sigma=self.k_sigma,
                window_size=self.window_size,
                abs_temp_thresh=self.abs_temp_thresh,
                min_temp_floor=self.min_temp_floor,
                min_delta_t=self.min_delta_t,
                min_area_pixels=self.min_area_pixels,
                roi_bbox=self.roi_bbox,
                progress_callback=progress_cb,
                is_cancelled=lambda: self.isCanceled()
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
                    self.on_error(self.exception or RuntimeError("Activity mask extraction failed unexpectedly."))
