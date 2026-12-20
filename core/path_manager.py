"""
TIPS Centralized Output Path & Organization Manager
===================================================
Manages the user-configured default output directory, categorized activity
subfolders, datewise folder hierarchy (DD-MM-YYYY), scientific naming conventions,
and automatic progression aliases (_1, _2, _3...) to prevent file locking conflicts.
"""

import os
import re
import datetime
from typing import Optional, List

try:
    from qgis.PyQt.QtCore import QSettings
    HAS_QSETTINGS = True
except ImportError:
    HAS_QSETTINGS = False

SETTINGS_ORG = "TIPS"
SETTINGS_KEY = "default_output_dir"


class PathManager:
    """Centralized path management and collision-free output file resolver."""

    ACTIVITY_SUBFOLDERS = {
        "fusion": "Fusion_Output",
        "coregistration": "Coregistration_Output",
        "anomaly": "Anomaly_Detection_Output",
        "activity_mask": "Activity_Mask_Output",
        "kelvin": "Temperature_Conversion_Output",
        "radiometry": "Radiometric_Conversion_Output",
        "reporting": "Reporting_Output",
        "frame_composite": "Frame_Composite_Output",
        "super_resolution": "Super_Resolution_Output",
        "classification": "Classification_Output",
        "aggregate": "Aggregation_Output",
        "extract": "Extract_By_Mask_Output",
        "raster_to_point": "Raster_To_Point_Output",
        "extract_values": "Extract_Values_Output",
        "surface": "Thermal_Surface_Output",
        "advanced": "Advanced_Analysis_Output",
        "zonal": "Zonal_Statistics_Output",
        "calculator": "Raster_Calculator_Output",
        "timeseries": "Time_Series_Output",
        "vector": "Vector_Output",
        "radiometry": "Radiometric_Conversion_Output",
    }

    @staticmethod
    def stem(process, input_name, *params):
        """<Process>_<key parameters>_<input name>  (see core.naming)."""
        from .naming import stem
        return PathManager.sanitize_filename(stem(process, input_name, *params))

    @staticmethod
    def drop_words(name, words):
        from .naming import drop_words
        return drop_words(name, words)

    @staticmethod
    def num(v, digits=2):
        from .naming import num
        return num(v, digits)

    @classmethod
    def get_default_output_dir(cls) -> str:
        """Retrieves the user-configured output root directory or default."""
        fallback = os.path.join(os.path.expanduser("~"), "TIPS_Outputs")
        if HAS_QSETTINGS:
            settings = QSettings()
            val = settings.value(f"{SETTINGS_ORG}/{SETTINGS_KEY}", fallback)
            if val and str(val).strip():
                return os.path.normpath(str(val).strip())
        return os.path.normpath(fallback)

    @classmethod
    def set_default_output_dir(cls, path: str) -> None:
        """Persists the user-configured output root directory."""
        if not path or not str(path).strip():
            return
        clean_path = os.path.normpath(str(path).strip())
        os.makedirs(clean_path, exist_ok=True)
        if HAS_QSETTINGS:
            settings = QSettings()
            settings.setValue(f"{SETTINGS_ORG}/{SETTINGS_KEY}", clean_path)

    @classmethod
    def get_date_string(cls) -> str:
        """Returns today's date string in DD-MM-YYYY format."""
        now = datetime.datetime.now()
        return now.strftime("%d-%m-%Y")

    @classmethod
    def sanitize_filename(cls, name: str) -> str:
        """Sanitizes strings into safe filename components."""
        # Replace non-alphanumeric characters (spaces, punctuation, symbols) with underscores
        s = re.sub(r'[^a-zA-Z0-9_\-\.]+', '_', str(name))
        s = re.sub(r'_+', '_', s).strip('_.')
        return s or "layer"

    @classmethod
    def get_activity_dir(cls, activity_key: str, subfolder_name: Optional[str] = None) -> str:
        """
        Builds and creates the datewise subfolder for a given activity:
        <Default_Dir>/<Activity_Subfolder>/<DD-MM-YYYY>/[<Subfolder_Name>/]
        """
        root_dir = cls.get_default_output_dir()
        sub_name = cls.ACTIVITY_SUBFOLDERS.get(activity_key.lower(), f"{activity_key}_Output")
        date_str = cls.get_date_string()
        
        target_dir = os.path.join(root_dir, sub_name, date_str)
        if subfolder_name:
            clean_sub = cls.sanitize_filename(subfolder_name)
            target_dir = os.path.join(target_dir, clean_sub)
            
        os.makedirs(target_dir, exist_ok=True)
        return target_dir

    @classmethod
    def resolve_output_path(
        cls,
        activity_key: str,
        base_name: str,
        ext: str = ".tif",
        subfolder_name: Optional[str] = None
    ) -> str:
        """
        Resolves a non-conflicting, writable output path with automatic alias progression.
        If 'file.tif' exists or is locked by QGIS, it tries 'file_1.tif', 'file_2.tif', etc.
        """
        target_dir = cls.get_activity_dir(activity_key, subfolder_name=subfolder_name)
        clean_base = cls.sanitize_filename(base_name)
        if not ext.startswith("."):
            ext = "." + ext

        candidate = os.path.join(target_dir, f"{clean_base}{ext}")
        if not os.path.exists(candidate) and cls._is_writable(candidate):
            return candidate

        # Check for collision or file lock and auto-increment
        idx = 1
        while True:
            candidate = os.path.join(target_dir, f"{clean_base}_{idx}{ext}")
            if not os.path.exists(candidate):
                if cls._is_writable(candidate):
                    return candidate
            idx += 1
            if idx > 9999:
                # Emergency fallback with timestamp
                ts = datetime.datetime.now().strftime("%H%M%S")
                return os.path.join(target_dir, f"{clean_base}_{ts}{ext}")

    @classmethod
    def resolve_prefix(
        cls,
        activity_key: str,
        base_name: str,
        expected_suffixes: Optional[List[str]] = None,
        subfolder_name: Optional[str] = None,
        base_dir: Optional[str] = None
    ) -> str:
        """
        Resolves a non-conflicting base output prefix for multi-product workflows.
        If any candidate product file (e.g. prefix + suffix) exists and is locked,
        the entire prefix increments: base_1, base_2, etc.
        """
        target_dir = base_dir if base_dir else cls.get_activity_dir(activity_key, subfolder_name=subfolder_name)
        clean_base = cls.sanitize_filename(base_name)
        suffixes = expected_suffixes or [".tif"]

        idx = 0
        while True:
            prefix_name = clean_base if idx == 0 else f"{clean_base}_{idx}"
            full_prefix = os.path.join(target_dir, prefix_name)

            all_safe = True
            for suf in suffixes:
                # "@tag" entries are products named with the tag after the process
                if suf.startswith("@"):
                    from .naming import tagged
                    check_path = tagged(full_prefix, suf[1:]) + ".tif"
                else:
                    check_path = full_prefix + suf
                if os.path.exists(check_path) and not cls._is_writable(check_path):
                    all_safe = False
                    break

            if all_safe:
                return full_prefix

            idx += 1
            if idx > 9999:
                ts = datetime.datetime.now().strftime("%H%M%S")
                return os.path.join(target_dir, f"{clean_base}_{ts}")

    @classmethod
    def is_file_locked(cls, file_path: str) -> bool:
        """Returns True if the file exists and is locked by another process (e.g. QGIS canvas)."""
        if not os.path.exists(file_path):
            return False
        probe = file_path + f".probe_{os.getpid()}"
        try:
            os.rename(file_path, probe)
            os.rename(probe, file_path)
            return False
        except (PermissionError, OSError):
            return True

    @classmethod
    def is_path_writable(cls, file_path: str) -> bool:
        """Public check: can this path be created or opened for writing right now?"""
        return cls._is_writable(file_path)

    @classmethod
    def _is_writable(cls, file_path: str) -> bool:
        """Verifies if the file can be created or opened for writing without Windows lock error."""
        try:
            if not os.path.exists(file_path):
                with open(file_path, "a"):
                    pass
                try:
                    os.remove(file_path)
                except Exception:
                    pass
                return True
            else:
                return not cls.is_file_locked(file_path)
        except (PermissionError, OSError, IOError):
            return False
