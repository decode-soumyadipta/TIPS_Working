"""
QGIS Processing Algorithm: Thermal-to-Optical Coregistration
===========================================================
A standard QgsProcessingAlgorithm plugin backend enabling automated
co-registration of thermal satellite imagery (e.g., HotSat ~3.5 m GSD)
to optical reference imagery (e.g., Sentinel-2 L2A Band 8 NIR 10 m GSD)
directly within the QGIS Processing Toolbox.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingFeedback,
    QgsProcessingParameterBand,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterRasterLayer,
    QgsRasterLayer,
)

# Ensure project modules are importable
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.coregistration_engine import run_thermal_eo_coregistration


class ThermalOpticalCoregistrationAlgorithm(QgsProcessingAlgorithm):
    """QGIS Processing Algorithm for cross-modal Thermal to Optical Co-registration."""

    REF_RASTER = "REF_RASTER"
    REF_BAND = "REF_BAND"
    THERMAL_RASTER = "THERMAL_RASTER"
    OUTPUT = "OUTPUT"

    def initAlgorithm(self, config: dict[str, Any] | None = None) -> None:
        """Define algorithm parameters and UI input controls."""
        self.addParameter(
            QgsProcessingParameterRasterLayer(
                self.REF_RASTER,
                self.tr("Optical Reference Raster (e.g. Maxar High-Res Base Layer or Sentinel-2)"),
            )
        )

        self.addParameter(
            QgsProcessingParameterBand(
                self.REF_BAND,
                self.tr("Reference Optical Band (Default: 1/Auto for RGB Maxar, Band 8 NIR for Sentinel-2)"),
                defaultValue=1,
                parentLayerParameterName=self.REF_RASTER,
            )
        )

        self.addParameter(
            QgsProcessingParameterRasterLayer(
                self.THERMAL_RASTER,
                self.tr("Target Thermal Raster (e.g. HotSat-1 SBT)"),
            )
        )

        self.addParameter(
            QgsProcessingParameterRasterDestination(
                self.OUTPUT,
                self.tr("Coregistered Output GeoTIFF"),
                fileFilter="GeoTIFF (*.tif *.tiff)",
            )
        )

    def name(self) -> str:
        return "thermal_optical_coregistration"

    def displayName(self) -> str:
        return self.tr("Thermal to Optical Coregistration (Phase Correlation + RIFT + SimpleITK)")

    def group(self) -> str:
        return self.tr("TIPS Coregistration")

    def groupId(self) -> str:
        return "tips_coregistration"

    def shortHelpString(self) -> str:
        return self.tr(
            "Automatically co-registers a thermal satellite raster to an optical satellite reference raster.\n\n"
            "Architecture:\n"
            "  - Stage 1: Multi-scale rotational edge phase correlation (coarse translation/yaw)\n"
            "  - Stage 2: RIFT -- Log-Gabor Phase Congruency + Maximum Index Maps + USAC_MAGSAC robust affine\n"
            "  - Stage 3: SimpleITK Mattes Mutual Information over a 4-level Gaussian pyramid (sub-pixel refinement)\n"
            "  - Stage 4: Composed geotransform update preserving exact native 16-bit/float32 radiometric data.\n\n"
            "Results are independently verified via structural landmark cross-correlation; if verification "
            "cannot confirm alignment, the run is reported as LOW_CONFIDENCE rather than a blanket success."
        )

    def createInstance(self) -> QgsProcessingAlgorithm:
        return ThermalOpticalCoregistrationAlgorithm()

    def processAlgorithm(
        self,
        parameters: dict[str, Any],
        context: Any,
        feedback: QgsProcessingFeedback,
    ) -> dict[str, Any]:
        """Execute the two-stage hierarchical coregistration workflow."""
        ref_layer = self.parameterAsRasterLayer(parameters, self.REF_RASTER, context)
        if not ref_layer or not ref_layer.isValid():
            raise QgsProcessingException(self.tr("Invalid reference optical raster layer."))

        thermal_layer = self.parameterAsRasterLayer(parameters, self.THERMAL_RASTER, context)
        if not thermal_layer or not thermal_layer.isValid():
            raise QgsProcessingException(self.tr("Invalid target thermal raster layer."))

        ref_band = self.parameterAsInt(parameters, self.REF_BAND, context)
        output_dest = self.parameterAsOutputLayer(parameters, self.OUTPUT, context)

        eo_path = ref_layer.source()
        th_path = thermal_layer.source()
        out_dir = str(Path(output_dest).parent)

        feedback.pushInfo(f"Reference Optical Raster: {eo_path} (Band {ref_band})")
        feedback.pushInfo(f"Target Thermal Raster: {th_path}")
        feedback.pushInfo(f"Destination Path: {output_dest}")

        def _on_progress(pct: float, msg: str) -> None:
            feedback.setProgress(int(pct))
            feedback.setProgressText(msg)

        # Execute backend coregistration engine
        result = run_thermal_eo_coregistration(
            thermal_path=th_path,
            eo_base_path=eo_path,
            output_dir=out_dir,
            ref_band=ref_band,
            progress_callback=_on_progress,
            is_cancelled=lambda: feedback.isCanceled(),
        )

        if feedback.isCanceled():
            raise QgsProcessingException(self.tr("Co-registration was cancelled by operator."))

        status = result.get("status")
        if status not in ("CORRECTED", "LOW_CONFIDENCE"):
            raise QgsProcessingException(
                self.tr(f"Co-registration failed: {result.get('reason', 'Unknown error')}")
            )

        if status == "LOW_CONFIDENCE":
            feedback.reportError(
                self.tr(
                    "Co-registration completed with LOW CONFIDENCE -- inspect the output before use: "
                    f"{'; '.join(result.get('confidence_issues', []))}"
                ),
                fatalError=False,
            )

        # Move or ensure the output file matches the exact QGIS requested destination path
        generated_path = result.get("corrected_path", "")
        if generated_path and os.path.exists(generated_path) and generated_path != output_dest:
            import shutil
            shutil.copy2(generated_path, output_dest)

        pre_rmse = result.get("pre_rmse_px")
        post_rmse = result.get("post_rmse_px")
        feedback.pushInfo(f"Pre-correction RMSE: {pre_rmse:.3f} px" if pre_rmse is not None else "Pre-correction RMSE: unverified")
        feedback.pushInfo(f"Post-correction RMSE: {post_rmse:.3f} px" if post_rmse is not None else "Post-correction RMSE: unverified")
        feedback.pushInfo(f"Independently verified tie points: {result.get('n_tie_points', 0)}")
        feedback.pushInfo(f"RIFT robust inliers: {result.get('rift_n_inliers', 0)}")
        feedback.setProgress(100)

        return {self.OUTPUT: output_dest}
