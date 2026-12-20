"""
TIPS Radiometric Conversion
===========================

Converts a thermal image between processing levels, following the mission's
Advanced Processing Guide.

The panel fills in every parameter it can from the product metadata that sits
beside the image, and asks for only what is genuinely missing. Each parameter
shows where its value came from, because a conversion is only reproducible if
you know whether a number was measured for that scene or typed in by hand.
"""

from __future__ import annotations

import os
import re

from qgis.PyQt.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QWidget,
)
from qgis.core import QgsMapLayerProxyModel
from qgis.gui import QgsMapLayerComboBox

try:
    from .tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from . import theme
    from ..core import radiometry_engine as rad
    from ..core import radiometry_metadata as radmeta
    from ..core import emissivity_camel as camel
    from ..core.path_manager import PathManager
except (ImportError, ValueError):
    from gui.tool_base import ToolPage, RasterCombo, OutputRow, layer_path
    from gui import theme
    from core import radiometry_engine as rad
    from core import radiometry_metadata as radmeta
    from core import emissivity_camel as camel
    from core.path_manager import PathManager


#: Parameter -> (caption, decimals, minimum, maximum, tooltip)
try:
    from .qgis_compat import set_layer_filters
except (ImportError, ValueError):
    from gui.qgis_compat import set_layer_filters


_PARAM_SPEC = {
    "gain": ("Radiometric gain", 12, -1e6, 1e6,
             "G in L = G x DN + O, in W m-2 sr-1 um-1 per digital number. "
             "Read from the product's frame index when available."),
    "offset": ("Radiometric offset", 9, -1e6, 1e6,
               "O in L = G x DN + O, in W m-2 sr-1 um-1."),
    "tau": ("Atmospheric transmission", 9, 1e-6, 1.0,
            "Band-integrated atmospheric transmission. Between 0 and 1."),
    "l_up": ("Upwelling radiance", 9, -1e6, 1e6,
             "Band-integrated upwelling atmospheric radiance, W m-2 sr-1 um-1."),
    "l_down_tau": ("Downwelling radiance", 9, -1e6, 1e6,
                   "Band-integrated downwelling radiance already multiplied by "
                   "transmission, W m-2 sr-1 um-1, exactly as the metadata supplies it."),
}


class RadiometricConversionWidget(ToolPage):
    TITLE = "Radiometric Conversion"

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self._params = None
        self._response_path = None
        # Exact values as read from metadata. A spin box can only show a dozen
        # digits, and the radiometric gain needs more than that, so the reading
        # is kept at full precision and the box is only a display and an
        # override -- rounding it into the calculation would be a silent error.
        self._exact = {}
        self._edited = set()

        self.combo = self.add_row("Thermal image", RasterCombo(self))
        self.combo.layerChanged.connect(lambda _l: self._reload_metadata())

        self.lbl_meta = QLabel("Select an image to read its metadata.", self)
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_meta)

        self.combo_path = QComboBox(self)
        self._populate_pathways(None)
        self.combo_path.currentIndexChanged.connect(self._sync_pathway)
        self.combo_path.setToolTip(
            "Which conversion to apply. The panel enables only the parameters "
            "that conversion actually needs.")
        self.add_row("Conversion", self.combo_path)

        # ── Spectral response ────────────────────────────────────────────────
        self.add_section("Spectral response")
        self.combo_filter = QComboBox(self)
        self.combo_filter.addItem("From metadata", "auto")
        self.combo_filter.addItem("Night filter (3.7 to 5.0 um)", "night")
        self.combo_filter.addItem("Day filter (4.2 to 5.0 um)", "day")
        self.combo_filter.addItem("Load a response file...", "file")
        self.combo_filter.currentIndexChanged.connect(self._sync_filter)
        self.combo_filter.setToolTip(
            "The response function used to integrate the Planck curve. The stated "
            "passbands are treated as a uniform response; load the instrument's "
            "measured response for the most accurate conversion.")
        self.add_row("Response", self.combo_filter)

        self.lbl_response = QLabel("", self)
        self.lbl_response.setWordWrap(True)
        self.lbl_response.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_response)

        # ── Parameters ───────────────────────────────────────────────────────
        self.lbl_params = self.add_section("Parameters")
        self.spins = {}
        self.sources = {}
        self._param_rows = {}
        for key, (caption, dec, lo, hi, tip) in _PARAM_SPEC.items():
            spin = QDoubleSpinBox(self)
            spin.setDecimals(dec)
            spin.setRange(lo, hi)
            spin.setToolTip(tip)
            src = QLabel("", self)
            src.setStyleSheet(theme.hint_style())
            src.setMinimumWidth(96)
            row = QWidget(self)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(6)
            rl.addWidget(spin, 1)
            rl.addWidget(src)
            spin.valueChanged.connect(lambda _v, k=key: self._edited.add(k))
            self.spins[key] = spin
            self.sources[key] = src
            self._param_rows[key] = row
            self.add_row(caption, row)

        # ── Emissivity ───────────────────────────────────────────────────────
        self.spin_eps = QDoubleSpinBox(self)
        self.spin_eps.setDecimals(4)
        self.spin_eps.setRange(0.0001, 1.0)
        self.spin_eps.setSingleStep(0.01)
        self.spin_eps.setValue(0.97)
        self.spin_eps.setToolTip(
            "Surface emissivity in the mid-wave infrared. This is not supplied with "
            "the product and must come from your own knowledge of the surface. "
            "Mid-wave values differ from the long-wave ones usually quoted.")
        self.add_row("Emissivity", self.spin_eps)

        self.combo_eps_source = QComboBox(self)
        self.combo_eps_source.addItem("Constant value", "constant")
        self.combo_eps_source.addItem("CAMEL 4.3 um library (offline)", "camel")
        self.combo_eps_source.addItem("Raster layer", "raster")
        self.combo_eps_source.currentIndexChanged.connect(self._sync_pathway)
        self.combo_eps_source.setToolTip(
            "Where emissivity comes from. CAMEL gives emissivity measured at "
            "4.3 um, the band this instrument observes; a long-wave product "
            "describes a different part of the spectrum and biases the result.")
        self.add_row("Emissivity source", self.combo_eps_source)

        lib_row = QWidget(self)
        ll = QHBoxLayout(lib_row)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(6)
        self.edit_camel = QLineEdit(camel.DEFAULT_LIBRARY, self)
        self.edit_camel.setToolTip(
            "Folder holding the monthly CAMEL files. Nothing is downloaded: the "
            "files are read from disk, so this works with no network. See "
            "docs/EMISSIVITY_SETUP.md.")
        self.edit_camel.textChanged.connect(self._sync_camel_status)
        btn_camel = QPushButton("Browse", self)
        btn_camel.clicked.connect(self._browse_camel)
        ll.addWidget(self.edit_camel, 1)
        ll.addWidget(btn_camel)
        self.add_row("CAMEL library", lib_row)
        self.row_camel = lib_row

        self.lbl_camel = QLabel("", self)
        self.lbl_camel.setWordWrap(True)
        self.lbl_camel.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_camel)

        self.combo_eps_raster = QgsMapLayerComboBox(self)
        set_layer_filters(self.combo_eps_raster, "RasterLayer")
        self.combo_eps_raster.setAllowEmptyLayer(True)
        self.combo_eps_raster.setLayer(None)
        self.combo_eps_raster.setToolTip(
            "Optional per-pixel emissivity, aligned onto this image's grid. "
            "Overrides the single value above when set.")
        self.add_row("Emissivity raster", self.combo_eps_raster)

        self.lbl_illum = QLabel("", self)
        self.lbl_illum.setWordWrap(True)
        self.lbl_illum.setStyleSheet(theme.hint_style())
        self.add_widget(self.lbl_illum)

        self.out = OutputRow("radiometry", parent=self)
        self.add_row("Output", self.out)
        self.add_run_button("Convert", self._run, "play")
        # Drop-downs size to a sensible minimum rather than their longest
        # entry, so a long conversion name never widens the page past the
        # panel and clips the text beneath it; the open list shows it in full.
        for combo in (self.combo_path, self.combo_filter, self.combo_eps_source):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(16)
        self._sync_filter()
        self._sync_pathway()
        self._sync_camel_status()

    # ── Pathways ────────────────────────────────────────────────────────────

    #: Which conversions start from each level. Radiance at the aperture can
    #: also be turned straight into a brightness temperature.
    _LEVEL_SOURCES = {
        radmeta.LEVEL_PRIMARY: ("Primary (DN)",),
        radmeta.LEVEL_BT: ("Brightness temperature (K)",),
        radmeta.LEVEL_TOA: ("TOA radiance (L1C)", "Radiance"),
        radmeta.LEVEL_RADIANCE: ("Radiance",),
    }

    def _populate_pathways(self, level):
        """Offers only the conversions that start from this image's level.

        When the level cannot be read with certainty from the metadata, every
        conversion is offered rather than guessing.
        """
        current = self.combo_path.currentData() if self.combo_path.count() else None
        sources = self._LEVEL_SOURCES.get(level)
        self.combo_path.blockSignals(True)
        self.combo_path.clear()
        for key, (label, src, _d, _n) in rad.PATHWAYS.items():
            if sources is None or src in sources:
                self.combo_path.addItem(label, key)
        idx = self.combo_path.findData(current) if current else -1
        self.combo_path.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_path.blockSignals(False)

    # ── Metadata ────────────────────────────────────────────────────────────

    def _reload_metadata(self):
        layer = self.combo.currentLayer()
        if layer is None:
            self._params = None
            self._populate_pathways(None)
            self.lbl_meta.setText("Select an image to read its metadata.")
            self._apply_sources()
            return
        try:
            self._params = radmeta.read_radiometric_params(layer_path(layer))
        except Exception as exc:
            self._params = None
            self.lbl_meta.setText("Could not read the metadata: {}".format(exc))
            self._apply_sources()
            return

        self._sync_illumination()
        self._populate_pathways(self._params.get("level"))
        text = radmeta.summarise(self._params)
        if self._params.get("level"):
            text += " Image is {}; only conversions from it are listed.".format(
                self._params["level"])
        for note in self._params.get("notes", []):
            text += " " + note
        self.lbl_meta.setText(text)

        # Fill every value the metadata supplied; leave the rest for the user.
        self._exact = {}
        self._edited = set()
        for key, spin in self.spins.items():
            val = self._params["values"].get(key)
            if val is not None:
                self._exact[key] = float(val)
                spin.blockSignals(True)
                spin.setValue(float(val))
                spin.blockSignals(False)
        self._apply_sources()
        self._sync_pathway()

    def _sync_illumination(self):
        """States whether the scene will be treated as day or night.

        In the mid-wave band this is not cosmetic: a daytime scene carries
        reflected sunlight that must be removed before the Planck inversion, and
        treating it as night overstates the temperature.
        """
        p = self._params or {}
        sun = p.get("sun_elevation")
        filt = p.get("filter")
        try:
            day = rad.is_daylight(sun, filt)
        except Exception:
            day = False
        if sun is None and not filt:
            self.lbl_illum.setText(
                "Illumination unknown; a mid-wave retrieval will assume night "
                "and add no solar term.")
        elif day:
            self.lbl_illum.setText(
                "Daylight ({} filter, sun {:.2f} deg above the horizon). Reflected "
                "sunlight will be removed before inversion.".format(filt or "day", sun))
        else:
            self.lbl_illum.setText(
                "Night ({} filter, sun {:.2f} deg). No solar term is applied.".format(
                    filt or "night", sun if sun is not None else float("nan")))

    def _apply_sources(self):
        for key, lbl in self.sources.items():
            src = (self._params or {}).get("sources", {}).get(key)
            if not self._params:
                lbl.setText("")
            elif self._params["values"].get(key) is not None:
                lbl.setText("from metadata")
                lbl.setToolTip(str(src))
            else:
                lbl.setText("enter value")
                lbl.setToolTip(str(src or "not found in the metadata"))

    # ── Response ────────────────────────────────────────────────────────────

    def _resolved_filter(self):
        choice = self.combo_filter.currentData()
        if choice != "auto":
            return choice
        name = (self._params or {}).get("filter")
        return str(name).strip().lower() if name else None

    def _response(self):
        choice = self.combo_filter.currentData()
        if choice == "file":
            if not self._response_path:
                raise ValueError("Choose a spectral response file, or pick a filter instead.")
            return rad.load_response_csv(self._response_path)
        name = self._resolved_filter()
        if not name:
            raise ValueError(
                "The metadata does not say which filter was used. Choose the night or "
                "day filter explicitly.")
        return rad.box_response(name)

    def _sync_filter(self):
        if self.combo_filter.currentData() == "file" and not self._response_path:
            path, _ = QFileDialog.getOpenFileName(
                self, "Spectral response (wavelength, response)", "",
                "Response files (*.csv *.txt);;All files (*)")
            if path:
                self._response_path = path
            else:
                self.combo_filter.setCurrentIndex(0)
        try:
            self.lbl_response.setText("Using " + self._response().describe() + ".")
        except Exception as exc:
            self.lbl_response.setText(str(exc))

    # ── Pathway ─────────────────────────────────────────────────────────────

    def _show_row(self, field, visible):
        """Shows or hides a form row, its label included."""
        field.setVisible(visible)
        label = self.form.labelForField(field)
        if label is not None:
            label.setVisible(visible)

    def _sync_pathway(self):
        """Shows only what the chosen conversion needs."""
        key = self.combo_path.currentData()
        if key is None:
            return
        needed = set(rad.required_parameters(key))
        for name, spin in self.spins.items():
            self._show_row(self._param_rows[name], name in needed)
        self.lbl_params.setVisible(bool(needed - {"emissivity"}))
        eps = "emissivity" in needed
        source = self.combo_eps_source.currentData()
        self._show_row(self.combo_eps_source, eps)
        # The typed value stays live under CAMEL: it fills the pixels the
        # climatology does not cover, such as open water.
        self._show_row(self.spin_eps, eps and source in ("constant", "camel"))
        self._show_row(self.combo_eps_raster, eps and source == "raster")
        self._show_row(self.row_camel, eps and source == "camel")
        self.lbl_camel.setVisible(eps and source == "camel")
        # Day or night only changes the mid-wave retrievals.
        self.lbl_illum.setVisible(key.endswith("_mwir"))
        self._sync_filter()

    def _browse_camel(self):
        folder = QFileDialog.getExistingDirectory(
            self, "CAMEL library folder", self.edit_camel.text() or "")
        if folder:
            self.edit_camel.setText(folder)

    def _sync_camel_status(self):
        """Reports what the local library actually holds, before a run starts."""
        try:
            st = camel.library_status(self.edit_camel.text().strip() or None)
        except Exception as exc:
            return self.lbl_camel.setText("Could not read the library: {}".format(exc))
        if not st["exists"]:
            self.lbl_camel.setText(
                "No folder at that path. Download the CAMEL monthly files once "
                "(docs/EMISSIVITY_SETUP.md); nothing is fetched at run time.")
        elif not st["files"]:
            self.lbl_camel.setText("The folder is empty; no CAMEL files to read.")
        else:
            self.lbl_camel.setText(
                "{} file(s), months {}. Emissivity is taken from the {:.1f} um hinge "
                "(band {}), the wavelength this instrument observes.".format(
                    st["files"], ", ".join(st["months"]) or "unlabelled",
                    st["hinge_um"], st["hinge_band"]))

    def _acquisition_ym(self):
        """Year and month of acquisition, from the metadata, for the monthly file."""
        stamp = str((self._params or {}).get("datetime") or "")
        m = re.match(r"(\d{4})-(\d{2})", stamp)
        if m:
            return int(m.group(1)), int(m.group(2))
        return None, None

    def _value_of(self, name):
        """The parameter to compute with: the metadata's exact figure unless
        the analyst has typed over it."""
        if name not in self._edited and name in self._exact:
            return self._exact[name]
        return self.spins[name].value()

    # ── Run ─────────────────────────────────────────────────────────────────

    def _run(self):
        layer = self.combo.currentLayer()
        if layer is None:
            return self.warn("Select a thermal image.")
        key = self.combo_path.currentData()
        try:
            response = self._response()
        except Exception as exc:
            return self.warn(str(exc))

        needed = rad.required_parameters(key)
        kwargs = {}
        for name in needed:
            if name == "emissivity":
                continue
            kwargs[name] = self._value_of(name)
        if "tau" in needed and kwargs.get("tau", 0) <= 0:
            return self.warn("Atmospheric transmission must be greater than zero.")
        if "gain" in needed and kwargs.get("gain", 0) == 0:
            return self.warn("The radiometric gain cannot be zero.")

        if "emissivity" in needed:
            source = self.combo_eps_source.currentData()
            kwargs["emissivity"] = self.spin_eps.value()
            kwargs["emissivity_source"] = source
            if source == "raster":
                eps_layer = self.combo_eps_raster.currentLayer()
                if eps_layer is None:
                    return self.warn("Choose the emissivity raster, or another source.")
                kwargs["emissivity_raster"] = layer_path(eps_layer)
            elif source == "camel":
                year, month = self._acquisition_ym()
                if month is None:
                    return self.warn(
                        "The acquisition date is not in the metadata, so the right "
                        "monthly CAMEL file cannot be chosen. Use a constant value "
                        "or an emissivity raster instead.")
                lib = self.edit_camel.text().strip() or None
                st = camel.library_status(lib)
                if not st["ready"]:
                    return self.warn(
                        "No CAMEL files in '{}'. See docs/EMISSIVITY_SETUP.md for the "
                        "one-time download.".format(st["library"]))
                kwargs["camel_library"] = lib
                kwargs["camel_year"] = year
                kwargs["camel_month"] = month

        # A raw sensor frame is always placed on the ground with its own sensor
        # model; an already-georeferenced image keeps its grid untouched.
        kwargs["georeference"] = "auto"
        kwargs["source_params"] = self._params

        if key.endswith("_mwir"):
            # Day and night are physically different retrievals in this band, so
            # the scene's own illumination goes to the engine rather than a guess.
            kwargs["sun_elevation_deg"] = (self._params or {}).get("sun_elevation")
            kwargs["filter_name"] = (self._params or {}).get("filter")

        stem = PathManager.sanitize_filename(layer.name())
        suffix = {"TOA radiance": "L1C_TOA", "BOA radiance": "L2A_BOA",
                  "LST": "L2B_LST", "Brightness temperature": "BT",
                  "Radiance": "RADIANCE"}.get(rad.PATHWAYS[key][2], "CONVERTED")
        out_path = self.out.resolve(PathManager.stem("Radiometric", stem, suffix.lower()))

        def done(res):
            self.loader.add_raster(res["output_path"])
            msg = ("{}: {:,} pixels, {:.5g} to {:.5g} {} (mean {:.5g}). {}").format(
                res["label"], res["valid_pixels"], res["min"], res["max"],
                res["unit"], res["mean"], res["response"])
            if res.get("georeferenced"):
                msg += " Placed on the ground in EPSG:4326."
            elif res.get("georeference_note"):
                msg += " Note: {}.".format(res["georeference_note"])
            if "emissivity" in needed and res.get("emissivity_source"):
                msg += " Emissivity: {}.".format(res["emissivity_source"])
            if res.get("metadata_path"):
                msg += " Saved with metadata.json in {}.".format(
                    os.path.basename(os.path.dirname(res["metadata_path"])))
            if res.get("outside_table"):
                msg += (" {:,} pixels fell outside the {:.0f}-{:.0f} K table and are "
                        "NoData.".format(res["outside_table"], *res["lut_kelvin"]))
            self.set_status(msg)

        self.submit("Radiometric conversion", rad.run_conversion, dict(
            input_path=layer_path(layer), output_path=out_path, pathway=key,
            response=response, **kwargs), done)
