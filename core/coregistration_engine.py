"""
Production-Ready Thermal-to-Optical Coregistration Engine
=========================================================
Three-Stage Hierarchical Registration Backend for Satellite Thermal Imagery
(e.g., HotSat ~3.5m GSD) to Optical Reference Imagery (e.g., Sentinel-2 L2A Band 8 NIR 10m GSD).

Architecture:
  - Stage 1 (Coarse): Multi-scale rotational edge phase correlation over a small
    (+/-6 deg) angle range, solving translation and a small yaw correction to bring
    residual motion within RIFT's spatial matching radius.
  - Stage 2 (RIFT): Log-Gabor Phase Congruency + Maximum Index Maps + RIFT descriptors
    + mutual nearest-neighbor matching + USAC_MAGSAC robust affine estimation
    (coregistration/rift_matcher.py). Solves the true 6-DOF residual -- rotation beyond
    Stage 1's small-angle search, anisotropic scale, and shear -- from genuine tie
    points, and reports real inlier counts rather than an assumed-good result. Falls
    back to identity (Stage 1 alignment only) when too few robust tie points are found
    (e.g. a low-texture scene).
  - Stage 3 (Fine): SimpleITK Mattes Mutual Information over a 4-level Gaussian pyramid
    to pull structural boundaries into sub-pixel alignment.
  - Stage 4 (Transform Composition & Single-Pass Georeferencing):
    Composes transforms: A_total = A_fine x A_rift x A_coarse.
    Updates the native spatial geotransform: Transform_new = Transform_orig * Affine(A_total).
    Saves the original, un-normalized, un-interpolated raw radiometric thermal values
    (16-bit / float32) into the destination GeoTIFF with zero double-resampling artifacts.

Confidence reporting: independent structural RMSE (patch cross-correlation on physical
landmarks, unrelated to the feature matching/MI optimization used to derive the
transform) is computed both pre- and post-correction. If it cannot find any reliable
landmark, or if RIFT/SimpleITK did not converge, or if the "corrected" RMSE is worse
than the pre-correction baseline, the result is reported as LOW_CONFIDENCE rather than
a blanket CORRECTED -- see `confidence_issues` in the returned report.
"""

from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import numpy as np

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import rasterio
    from rasterio.transform import Affine
    from rasterio.warp import Resampling, reproject
except ImportError:
    rasterio = None
    Affine = None

try:
    from coregistration.rift_matcher import (
        LogGaborFilterBank,
        compute_structural_phase_correlation,
        detect_dense_tiled_tiepoints,
        detect_fast_keypoints,
        estimate_coarse_affine,
        estimate_robust_affine,
        extract_rift_descriptors,
        match_rift_features,
    )
except ImportError:
    LogGaborFilterBank = None
    detect_dense_tiled_tiepoints = None

try:
    import SimpleITK as sitk
except ImportError:
    sitk = None

try:
    from coregistration.sitk_refiner import refine_affine_mutual_information
except ImportError:
    refine_affine_mutual_information = None

try:
    from .device_utils import get_conda_python_path, close_process
except (ImportError, ValueError):
    from core.device_utils import get_conda_python_path, close_process

logger = logging.getLogger(__name__)

def _matmul3x3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Explicit 3x3 matrix multiplication avoiding BLAS DLL symbol collision."""
    c = np.zeros((3, 3), dtype=np.float64)
    for i in range(3):
        for j in range(3):
            c[i, j] = float(a[i, 0] * b[0, j] + a[i, 1] * b[1, j] + a[i, 2] * b[2, j])
    return c


def preprocess_matching_array(
    raw_band: np.ndarray,
    clip_percentiles: tuple[float, float] = (2.0, 98.0),
) -> np.ndarray:
    """Clip percentiles, normalize to uint8 [0, 255], and apply CLAHE enhancement.

    Args:
        raw_band: 2D array of image pixels.
        clip_percentiles: Lower and upper percentiles for dynamic range scaling.

    Returns:
        Enhanced uint8 2D image array.
    """
    valid_mask = np.isfinite(raw_band)
    valid_vals = raw_band[valid_mask]

    if len(valid_vals) == 0:
        return np.zeros_like(raw_band, dtype=np.uint8)

    p_low, p_high = np.percentile(valid_vals, clip_percentiles)
    denom = max(p_high - p_low, 1e-6)

    norm_f = np.zeros_like(raw_band, dtype=np.float32)
    norm_f[valid_mask] = np.clip(
        (raw_band[valid_mask].astype(np.float32) - p_low) / denom * 255.0, 0.0, 255.0
    )
    norm_u8 = norm_f.astype(np.uint8)

    # Apply CLAHE with adaptive tile grid sizing for high-res imagery
    h_b, w_b = raw_band.shape
    grid_y = max(8, min(h_b // 32, 32))
    grid_x = max(8, min(w_b // 32, 32))
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(grid_x, grid_y))
    enhanced = clahe.apply(norm_u8)
    return enhanced


def prepare_diagnostic_pair(
    thermal_path: Path | str,
    eo_base_path: Path | str,
    ref_band_idx: int = 8,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Open optical and thermal rasters and prepare co-aligned diagnostic uint8 arrays.

    Reprojects an optical reference slice covering the thermal bounds into the thermal
    pixel grid using cubic interpolation strictly for feature matching.

    Args:
        thermal_path: Path to input thermal GeoTIFF.
        eo_base_path: Path to optical reference GeoTIFF.
        ref_band_idx: 1-indexed optical band to extract (default 8 NIR).

    Returns:
        Tuple of:
          - ref_diag_u8: Diagnostic optical matching array [H, W]
          - th_diag_u8: Diagnostic thermal matching array [H, W]
          - metadata: Contextual raster metadata dictionary
    """
    th_path = Path(thermal_path)
    eo_path = Path(eo_base_path)

    with rasterio.open(th_path) as th_src:
        th_raw = th_src.read(1)
        th_meta = th_src.meta.copy()
        th_crs = th_src.crs
        th_transform = th_src.transform
        th_h, th_w = th_src.height, th_src.width

    if th_crs is None:
        raise ValueError(
            f"Thermal raster '{th_path}' has no coordinate reference system defined. "
            "Assign a CRS to the raster before coregistration; a fallback CRS cannot be "
            "assumed without silently mis-georeferencing the output."
        )

    with rasterio.open(eo_path) as eo_src:
        eo_crs = eo_src.crs
        eo_transform = eo_src.transform
        total_bands = eo_src.count

        eo_shape = (eo_src.height, eo_src.width)
        eo_matching_slice = np.zeros((th_h, th_w), dtype=np.float32)

        # High-resolution 3-band RGB Maxar base layer or 3-band imagery:
        # If 3 bands, or if ref_band_idx exceeds band count and raster is 3-band RGB:
        # Reproject R, G, B channels directly into the thermal pixel grid and blend high-contrast luminance
        if total_bands == 3 or (ref_band_idx > total_bands and total_bands in (3, 4)):
            actual_band = "RGB_Luminance"
            r = np.zeros((th_h, th_w), dtype=np.float32)
            g = np.zeros((th_h, th_w), dtype=np.float32)
            b = np.zeros((th_h, th_w), dtype=np.float32)
            reproject(
                source=rasterio.band(eo_src, 1),
                destination=r,
                dst_transform=th_transform,
                dst_crs=th_crs,
                resampling=Resampling.cubic,
            )
            reproject(
                source=rasterio.band(eo_src, 2),
                destination=g,
                dst_transform=th_transform,
                dst_crs=th_crs,
                resampling=Resampling.cubic,
            )
            reproject(
                source=rasterio.band(eo_src, 3),
                destination=b,
                dst_transform=th_transform,
                dst_crs=th_crs,
                resampling=Resampling.cubic,
            )
            eo_matching_slice = 0.299 * r + 0.587 * g + 0.114 * b
        else:
            # Multi-band (e.g. Sentinel-2 6-band or 12-band) or 1-band
            if ref_band_idx > total_bands or ref_band_idx <= 0:
                actual_band = 4 if total_bands >= 4 else 1
            else:
                actual_band = ref_band_idx

            reproject(
                source=rasterio.band(eo_src, actual_band),
                destination=eo_matching_slice,
                dst_transform=th_transform,
                dst_crs=th_crs,
                resampling=Resampling.cubic,
            )

    ref_diag_u8 = preprocess_matching_array(eo_matching_slice)
    th_diag_u8 = preprocess_matching_array(th_raw)

    meta_info = {
        "th_shape": (th_h, th_w),
        "th_crs": th_crs,
        "th_transform": th_transform,
        "th_meta": th_meta,
        "eo_shape": (eo_src.height, eo_src.width),
        "eo_crs": eo_crs,
        "eo_transform": eo_transform,
        "selected_band": actual_band,
    }

    return ref_diag_u8, th_diag_u8, meta_info


def solve_rotational_phase_correlation(
    ref_diag: np.ndarray,
    th_diag: np.ndarray,
    angle_min: float = -6.0,
    angle_max: float = 6.0,
    coarse_step: float = 0.25,
    fine_step: float = 0.02,
    progress_cb: Callable[[float, str], None] | None = None,
) -> tuple[np.ndarray, float, tuple[float, float], float]:
    """Finds global rotation and translation via multi-scale rotational edge phase correlation.

    Harmonizes cross-modal gradient structures with Gaussian smoothing and Hann windowing,
    then executes a robust rotational sweep that is immune to periodic agricultural patterns
    and false sparse keypoint matches.
    """
    h, w = ref_diag.shape
    center = (w / 2.0, h / 2.0)

    # Gaussian smoothing to harmonize cross-modal resolution differences
    ref_blur = cv2.GaussianBlur(ref_diag, (5, 5), 1.5)
    th_blur = cv2.GaussianBlur(th_diag, (5, 5), 1.5)

    ref_gx = cv2.Sobel(ref_blur, cv2.CV_32F, 1, 0, ksize=3)
    ref_gy = cv2.Sobel(ref_blur, cv2.CV_32F, 0, 1, ksize=3)
    ref_edge = np.hypot(ref_gx, ref_gy)
    ref_edge = cv2.normalize(ref_edge, None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)

    th_gx = cv2.Sobel(th_blur, cv2.CV_32F, 1, 0, ksize=3)
    th_gy = cv2.Sobel(th_blur, cv2.CV_32F, 0, 1, ksize=3)
    th_edge = np.hypot(th_gx, th_gy)
    th_edge = cv2.normalize(th_edge, None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)

    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    ref_win = ref_edge * win

    best_ang = 0.0
    best_resp = -1.0
    best_shift = (0.0, 0.0)

    angles = np.arange(angle_min, angle_max + coarse_step * 0.5, coarse_step)
    total_steps = len(angles)
    for i, ang in enumerate(angles):
        R = cv2.getRotationMatrix2D(center, float(ang), 1.0)
        th_rot = cv2.warpAffine(th_edge, R, (w, h), flags=cv2.INTER_LINEAR)
        (dx, dy), resp = cv2.phaseCorrelate(th_rot * win, ref_win)
        if resp > best_resp:
            best_resp = resp
            best_ang = float(ang)
            best_shift = (float(dx), float(dy))
        if progress_cb and i % 6 == 0:
            progress_cb(float(i) / total_steps * 0.7, f"Scanning orientation {ang:+.2f} deg (peak resp: {best_resp:.3f})")

    # Fine zoom search around best coarse angle
    fine_range = coarse_step * 1.5
    fine_angles = np.arange(best_ang - fine_range, best_ang + fine_range + fine_step * 0.5, fine_step)
    for ang in fine_angles:
        R = cv2.getRotationMatrix2D(center, float(ang), 1.0)
        th_rot = cv2.warpAffine(th_edge, R, (w, h), flags=cv2.INTER_LINEAR)
        (dx, dy), resp = cv2.phaseCorrelate(th_rot * win, ref_win)
        if resp > best_resp:
            best_resp = resp
            best_ang = float(ang)
            best_shift = (float(dx), float(dy))

    if progress_cb:
        progress_cb(1.0, f"Solved global rotation {best_ang:+.2f} deg, shift ({best_shift[0]:.1f}, {best_shift[1]:.1f})")

    # Build 3x3 affine matrix: T * R_center
    R_2x3 = cv2.getRotationMatrix2D(center, best_ang, 1.0)
    R_3x3 = np.eye(3, dtype=np.float64)
    R_3x3[:2, :] = R_2x3

    T_3x3 = np.eye(3, dtype=np.float64)
    T_3x3[0, 2] = best_shift[0]
    T_3x3[1, 2] = best_shift[1]

    A_coarse = _matmul3x3(T_3x3, R_3x3)
    return A_coarse, best_ang, best_shift, best_resp


def run_dense_tiled_stage(
    ref_diag: np.ndarray,
    moving_diag: np.ndarray,
    min_inliers: int = 8,
    progress_cb: Callable[[float, str], None] | None = None,
) -> tuple[np.ndarray, int, int, float]:
    """Solves a 6-DOF affine from a dense grid of per-tile phase correlations.

    Used when RIFT descriptor matching starves on a low-distinctiveness scene.
    Unlike feature matching, this needs no repeatable keypoints -- only shared
    structural edges -- so it recovers alignment on agricultural, coastal and
    uniform-urban scenes where cross-modal descriptors do not survive.

    Returns:
        (A_3x3, n_tiles_used, n_inliers, rmse_px). Identity + zeros when the
        scene yields too few usable tiles.
    """
    identity = np.eye(3, dtype=np.float64)
    if detect_dense_tiled_tiepoints is None:
        return identity, 0, 0, float("inf")

    # Scale the tile to the image so small scenes still get a usable grid, and
    # large scenes are not over-sampled into a needlessly slow search.
    h, w = ref_diag.shape
    tile = int(max(64, min(192, min(h, w) // 8)))

    if progress_cb:
        progress_cb(0.1, f"Correlating dense {tile}px tile grid (modality-robust fallback)...")

    ref_pts, mov_pts, med_resp = detect_dense_tiled_tiepoints(
        ref_diag, moving_diag, tile=tile, step_frac=0.5,
    )

    if len(ref_pts) < 4:
        if progress_cb:
            progress_cb(1.0, f"Dense tile correlation found only {len(ref_pts)} usable tiles.")
        return identity, len(ref_pts), 0, float("inf")

    if progress_cb:
        progress_cb(0.7, f"Fitting affine from {len(ref_pts)} correlated tiles (median peak {med_resp:.3f})...")

    # A looser reprojection threshold than RIFT's: a tile centroid localises the
    # shift to roughly a pixel, not to sub-pixel descriptor accuracy, so a 2px
    # gate would reject genuine inliers.
    A, _mask, n_inliers, rmse_px = estimate_robust_affine(
        ref_pts, mov_pts, reproj_threshold=3.0,
    )

    if n_inliers < min_inliers:
        if progress_cb:
            progress_cb(1.0, f"Dense tile correlation: only {n_inliers} consistent tiles; unavailable.")
        return identity, len(ref_pts), n_inliers, rmse_px

    if progress_cb:
        progress_cb(1.0, f"Dense tile correlation solved: {n_inliers}/{len(ref_pts)} tiles, fit RMSE={rmse_px:.2f}px.")
    return A, len(ref_pts), n_inliers, rmse_px


def run_rift_stage(
    ref_diag: np.ndarray,
    moving_diag: np.ndarray,
    min_inliers: int = 8,
    progress_cb: Callable[[float, str], None] | None = None,
) -> tuple[np.ndarray, int, int, float]:
    """Runs the full RIFT (Log-Gabor phase congruency + RANSAC affine) feature matcher.

    Finds a robust 6-DOF affine mapping `moving_diag` onto `ref_diag`, tolerant of
    cross-modal (thermal vs. optical) radiometric differences, rotation, and
    anisotropic scale beyond what the coarse phase-correlation stage can solve.
    Produces genuine tie-point counts reflecting real matching confidence, rather
    than a fixed guess.

    Returns:
        (A_rift_3x3, n_matched, n_inliers, rmse_px). If fewer than `min_inliers`
        robust inliers are found (e.g. a low-texture scene with no distinct
        structure), A_rift_3x3 is the identity matrix and the caller should treat
        the RIFT stage as unavailable for this image pair.
    """
    identity = np.eye(3, dtype=np.float64)
    if LogGaborFilterBank is None:
        return identity, 0, 0, float("inf")

    bank = LogGaborFilterBank()
    if progress_cb:
        progress_cb(0.05, "Computing Log-Gabor phase congruency (reference)...")
    ref_pc, ref_mim = bank.compute_pc_and_mim(ref_diag)
    if progress_cb:
        progress_cb(0.35, "Computing Log-Gabor phase congruency (thermal)...")
    mov_pc, mov_mim = bank.compute_pc_and_mim(moving_diag)

    if progress_cb:
        progress_cb(0.55, "Detecting keypoints on phase congruency maps...")
    ref_kps = detect_fast_keypoints(ref_pc)
    mov_kps = detect_fast_keypoints(mov_pc)

    if progress_cb:
        progress_cb(0.65, "Extracting RIFT descriptors...")
    ref_pts, ref_desc = extract_rift_descriptors(ref_mim, ref_pc, ref_kps)
    mov_pts, mov_desc = extract_rift_descriptors(mov_mim, mov_pc, mov_kps)

    if len(ref_pts) < 4 or len(mov_pts) < 4:
        if progress_cb:
            progress_cb(1.0, "Too few keypoints detected; RIFT correction unavailable for this pair.")
        return identity, 0, 0, float("inf")

    # Matching is retried with progressively looser gates. The descriptors are
    # already computed, so each extra pass is cheap relative to the Log-Gabor
    # stage -- and on hard cross-modal pairs the difference between a starved
    # 3-inlier result and a usable 40-inlier result is exactly these thresholds.
    match_passes = (
        (0.88, 140.0),   # strict: high-precision matches on well-textured scenes
        (0.94, 220.0),   # relaxed ratio, wider spatial gate
        (0.98, 320.0),   # last resort: let MAGSAC do the outlier rejection
    )

    best: tuple[np.ndarray, int, int, float] | None = None
    for attempt, (ratio, radius) in enumerate(match_passes, start=1):
        if progress_cb:
            progress_cb(
                0.8,
                f"Matching features (mutual NN + Lowe ratio {ratio:.2f}, "
                f"radius {radius:.0f}px, pass {attempt}/{len(match_passes)})...",
            )
        matched_ref, matched_mov = match_rift_features(
            ref_pts, ref_desc, mov_pts, mov_desc,
            ratio_thresh=ratio, search_radius_px=radius,
        )

        if len(matched_ref) < 4:
            continue

        if progress_cb:
            progress_cb(0.9, f"Estimating robust affine from {len(matched_ref)} candidate tie points (USAC_MAGSAC)...")
        A_try, _mask, n_try, rmse_try = estimate_robust_affine(matched_ref, matched_mov)

        if best is None or n_try > best[2]:
            best = (A_try, len(matched_ref), n_try, rmse_try)

        if n_try >= min_inliers:
            break

    if best is None:
        if progress_cb:
            progress_cb(1.0, "No candidate tie points survived matching; RIFT correction unavailable.")
        return identity, 0, 0, float("inf")

    A_rift, n_matched, n_inliers, rmse_px = best

    if n_inliers < min_inliers:
        if progress_cb:
            progress_cb(1.0, f"Only {n_inliers} robust inliers (< {min_inliers} required); RIFT correction unavailable.")
        return identity, n_matched, n_inliers, rmse_px

    if progress_cb:
        progress_cb(1.0, f"RIFT solved: {n_inliers}/{n_matched} inlier tie points, fit RMSE={rmse_px:.2f}px.")
    return A_rift, n_matched, n_inliers, rmse_px


def compute_independent_structural_rmse(
    fixed_img: np.ndarray,
    moving_img: np.ndarray,
    warp_matrix: np.ndarray | None = None,
    patch_size: int = 128,
    pad: int = 40,
) -> tuple[float | None, int, list[dict[str, Any]]]:
    """Evaluates genuine spatial RMSE by cross-correlating structural patches across the scene.

    Computes independent post-correction or pre-correction residual errors across
    distinct physical landmarks (canals, facilities, roads, parcel boundaries)
    distributed throughout all four quadrants of the imagery.

    Returns (rmse_px, n_verified_patches, verified_landmarks). If no structural patch
    passes the correlation threshold, rmse_px is None (not a fabricated placeholder) and
    n_verified_patches is 0 — callers MUST treat that as "alignment could not be
    independently verified", not as a good result.
    """
    h, w = fixed_img.shape
    if warp_matrix is not None:
        warped_moving = cv2.warpAffine(moving_img, warp_matrix[:2, :], (w, h), flags=cv2.INTER_CUBIC)
    else:
        warped_moving = moving_img.copy()

    fix_blur = cv2.GaussianBlur(fixed_img, (5, 5), 1.2)
    mov_blur = cv2.GaussianBlur(warped_moving, (5, 5), 1.2)

    fix_edge = cv2.normalize(np.hypot(cv2.Sobel(fix_blur, cv2.CV_32F, 1, 0), cv2.Sobel(fix_blur, cv2.CV_32F, 0, 1)), None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)
    mov_edge = cv2.normalize(np.hypot(cv2.Sobel(mov_blur, cv2.CV_32F, 1, 0), cv2.Sobel(mov_blur, cv2.CV_32F, 0, 1)), None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)

    # Patch grid stride scales with the scene so small rasters still get a
    # statistically meaningful number of landmarks instead of two or three.
    usable_h = max(1, h - patch_size - pad - 60)
    usable_w = max(1, w - patch_size - pad - 60)
    step_y = int(max(48, min(120, usable_h // 10)))
    step_x = int(max(48, min(140, usable_w // 10)))

    verified = []
    dists = []

    for y in range(60, h - patch_size - pad, step_y):
        for x in range(60, w - patch_size - pad, step_x):
            fix_p = fix_edge[y:y+patch_size, x:x+patch_size]
            mov_search = mov_edge[y-pad:y+patch_size+pad, x-pad:x+patch_size+pad]

            if fix_p.std() < 4.0 or mov_search.std() < 4.0:
                continue

            res = cv2.matchTemplate(mov_search, fix_p, cv2.TM_CCOEFF_NORMED)
            _, max_v, _, max_l = cv2.minMaxLoc(res)

            # Sub-pixel peak localisation by 1-D parabolic fits through the
            # correlation maximum and its immediate neighbours on each axis.
            #
            # minMaxLoc returns an integer cell, so the residual it reports is
            # quantised to whole pixels; that quantisation alone contributes
            # ~0.5px RMS and puts a hard floor under the measurable alignment
            # error, well above the sub-pixel accuracy the pipeline actually
            # achieves. Refining the peak removes that artefact so the reported
            # RMSE reflects real misalignment rather than measurement grid.
            px_off, py_off = 0.0, 0.0
            rh, rw = res.shape
            cx_i, cy_i = int(max_l[0]), int(max_l[1])
            if 0 < cx_i < rw - 1:
                cl, cc, cr = float(res[cy_i, cx_i - 1]), float(res[cy_i, cx_i]), float(res[cy_i, cx_i + 1])
                den = cl - 2.0 * cc + cr
                if abs(den) > 1e-9:
                    px_off = float(np.clip(0.5 * (cl - cr) / den, -1.0, 1.0))
            if 0 < cy_i < rh - 1:
                cu, cc, cd = float(res[cy_i - 1, cx_i]), float(res[cy_i, cx_i]), float(res[cy_i + 1, cx_i])
                den = cu - 2.0 * cc + cd
                if abs(den) > 1e-9:
                    py_off = float(np.clip(0.5 * (cu - cd) / den, -1.0, 1.0))

            dx = float(cx_i + px_off - pad)
            dy = float(cy_i + py_off - pad)
            dist = float(np.hypot(dx, dy))

            # Peak-to-sidelobe ratio, not raw correlation magnitude.
            #
            # An absolute NCC gate (the previous code required > 0.40) is a
            # same-modality criterion: co-registering a thermal band against an
            # *optical* reference routinely peaks at 0.15-0.30 even when the
            # landmark is matched perfectly, because the two sensors respond to
            # different physics and their edges differ in sign and amplitude.
            # That gate is why real thermal/optical pairs reported only a
            # handful of "verified" landmarks -- and a None pre-correction RMSE
            # -- while a synthetic self-pair (NCC ~ 1.0) passed easily.
            #
            # PSR measures how far the peak stands above the response surface's
            # own noise floor, so it is invariant to the absolute correlation
            # level and stays valid across modalities.
            res_mean = float(np.mean(res))
            res_std = float(np.std(res))
            psr = (float(max_v) - res_mean) / res_std if res_std > 1e-6 else 0.0

            if psr >= 5.0 and max_v > 0.15:
                dists.append(dist)
                verified.append({
                    "x": int(x + patch_size // 2),
                    "y": int(y + patch_size // 2),
                    "dx": round(dx, 2),
                    "dy": round(dy, 2),
                    "dist": round(dist, 2),
                    "correlation": round(float(max_v), 3),
                    "psr": round(psr, 2),
                })

    if not dists:
        return None, 0, []

    # Reject landmarks whose residual is a gross outlier (a mismatched patch on
    # a repetitive structure such as a field boundary or building row) so one
    # bad correspondence cannot dominate the reported RMSE.
    dist_arr = np.array(dists, dtype=np.float64)
    if len(dist_arr) >= 8:
        med = float(np.median(dist_arr))
        mad = float(np.median(np.abs(dist_arr - med)))
        if mad > 1e-6:
            keep = np.abs(dist_arr - med) <= 4.0 * 1.4826 * mad
            if int(keep.sum()) >= 4:
                dist_arr = dist_arr[keep]
                verified = [v for v, k in zip(verified, keep) if k]

    rmse = float(np.sqrt(np.mean(dist_arr ** 2)))
    return round(rmse, 3), len(verified), verified


def run_thermal_eo_coregistration(
    thermal_path: str | Path,
    eo_base_path: str | Path,
    output_dir: str | Path,
    resample_method: str = "nearest",
    order: int = 1,
    ref_band: int = 8,
    is_thermal: bool = True,
    progress_callback: Callable[[float, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Execute complete production-ready Thermal-to-Optical co-registration.

    Args:
        thermal_path: Path to target thermal GeoTIFF.
        eo_base_path: Path to reference optical GeoTIFF.
        output_dir: Output directory for corrected GeoTIFF and reports.
        resample_method: Interpolation method (used if warping is requested).
        order: Polynomial order (1 = Affine).
        ref_band: Reference optical band (auto-selected if 0/default).
        is_thermal: Flag indicating thermal workflow.
        progress_callback: Callable emitting (progress_pct: float 0..100, message: str).
        is_cancelled: Optional cancellation check.

    Returns:
        Structured result dictionary with coregistration status, paths, and accuracy metrics.
    """
    def _emit(p: float, m: str) -> None:
        if progress_callback:
            progress_callback(p, m)
        logger.info(f"[{p:.1f}%] {m}")

    _emit(0.0, "Starting Thermal-to-Optical Coregistration Pipeline...")

    # Check if we should execute directly or delegate to TIPS_env
    has_deps = (
        cv2 is not None
        and rasterio is not None
        and LogGaborFilterBank is not None
        and refine_affine_mutual_information is not None
    )
    try:
        import SimpleITK  # noqa: F401
    except ImportError:
        has_deps = False

    py_exe = get_conda_python_path()

    # If any backend dependency is missing and we have a valid external TIPS_env python, run via subprocess
    if not has_deps and os.path.exists(py_exe) and Path(py_exe).resolve() != Path(sys.executable).resolve():
        _emit(5.0, "Launching Coregistration worker in TIPS_env...")
        cmd = [
            py_exe,
            "-u",
            "-m",
            "core.coregistration_engine",
            "--thermal", str(thermal_path),
            "--reference", str(eo_base_path),
            "--outdir", str(output_dir),
            "--band", str(ref_band),
            "--resample", str(resample_method),
            "--order", str(order),
        ]
        env = os.environ.copy()
        for k in ["PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE"]:
            env.pop(k, None)
        env["PYTHONPATH"] = str(_REPO_ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        py_dir = str(Path(py_exe).parent)
        env["PATH"] = f"{py_dir};{py_dir}\\Scripts;{py_dir}\\Library\\bin;" + env.get("PATH", "")

        creationflags = 0
        startupinfo = None
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NO_WINDOW
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(_REPO_ROOT),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
            startupinfo=startupinfo,
        )
        final_json = None
        for line in proc.stdout:
            line_str = line.strip()
            if not line_str:
                continue
            if line_str.startswith("PROGRESS:"):
                parts = line_str.split(":", 2)
                if len(parts) == 3:
                    try:
                        p_val = float(parts[1])
                        _emit(p_val, parts[2])
                    except ValueError:
                        pass
            elif line_str.startswith("RESULT_JSON:"):
                final_json = line_str[len("RESULT_JSON:"):]
            else:
                print(f"[Worker] {line_str}", flush=True)

        proc.wait()
        # Release the pipe rather than leaving it for the collector.
        close_process(proc)
        if proc.returncode == 0 and final_json:
            try:
                return json.loads(final_json)
            except Exception as e:
                logger.error(f"Failed to parse worker output: {e}")

        # Fallback to direct execution if subprocess failed
        print(f"Subprocess worker finished with returncode {proc.returncode}; payload present: {bool(final_json)}", flush=True)

    _emit(10.0, "Loading rasters and preparing diagnostic matching slices...")
    th_p = Path(thermal_path)
    eo_p = Path(eo_base_path)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    ref_diag, th_diag, meta = prepare_diagnostic_pair(th_p, eo_p, ref_band_idx=ref_band)

    # ─────────────────────────────────────────────────────────────────────────
    # Stage 1: Global Multi-Scale Rotational Edge Phase Correlation
    # ─────────────────────────────────────────────────────────────────────────
    _emit(20.0, "Stage 1: Scanning rotational edge phase correlation across candidate yaw angles...")
    h, w = ref_diag.shape

    A1_3x3, coarse_ang, coarse_shift, coarse_resp = solve_rotational_phase_correlation(
        ref_diag, th_diag,
        angle_min=-6.0, angle_max=6.0, coarse_step=0.25, fine_step=0.02,
        progress_cb=lambda p, m: _emit(20.0 + p * 22.0, f"Stage 1: {m}"),
    )
    _emit(42.0, f"Stage 1 Coarse Solved: angle={coarse_ang:+.2f} deg, shift=({coarse_shift[0]:.1f}, {coarse_shift[1]:.1f}) px (peak response={coarse_resp:.3f})")

    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    # Pre-warp thermal diagnostic slice by A1 to bring residual motion within RIFT's
    # spatial matching radius, then let RIFT solve the true 6-DOF residual (rotation
    # beyond A1's small-angle search, anisotropic scale, shear) via robust feature
    # matching rather than assuming translation/rotation-only motion.
    th_coarse_warped = cv2.warpAffine(th_diag, A1_3x3[:2, :], (w, h), flags=cv2.INTER_LINEAR)

    # ─────────────────────────────────────────────────────────────────────────
    # Stage 2: RIFT Robust Feature Matching (Log-Gabor Phase Congruency + USAC_MAGSAC)
    # ─────────────────────────────────────────────────────────────────────────
    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    _emit(44.0, "Stage 2: RIFT robust feature matching (Log-Gabor phase congruency)...")
    A_rift_3x3, n_rift_matched, n_rift_inliers, rift_fit_rmse = run_rift_stage(
        ref_diag, th_coarse_warped,
        progress_cb=lambda p, m: _emit(44.0 + p * 9.0, f"Stage 2: {m}"),
    )
    rift_available = n_rift_inliers >= 8
    stage2_method = "rift" if rift_available else "none"

    # Dense tiled phase-correlation fallback.
    #
    # RIFT needs distinctive local structure to survive the thermal/optical
    # modality gap. On agricultural, coastal, hazy or uniform-urban scenes too
    # few descriptors survive and the stage starves. Phase correlation keys on
    # edge phase rather than descriptor distinctiveness, so a dense tile grid
    # still recovers a well-conditioned tie-point field on exactly those scenes.
    n_dense_tiles = 0
    n_dense_inliers = 0
    dense_fit_rmse = float("inf")
    if not rift_available:
        _emit(
            53.0,
            f"Stage 2: RIFT found only {n_rift_inliers}/{n_rift_matched} robust tie points; "
            f"falling back to dense tiled phase correlation...",
        )
        A_dense_3x3, n_dense_tiles, n_dense_inliers, dense_fit_rmse = run_dense_tiled_stage(
            ref_diag, th_coarse_warped,
            progress_cb=lambda p, m: _emit(53.0 + p * 3.0, f"Stage 2b: {m}"),
        )
        if n_dense_inliers >= 8:
            A_rift_3x3 = A_dense_3x3
            rift_fit_rmse = dense_fit_rmse
            rift_available = True
            stage2_method = "dense_tiled_phase_correlation"

    if stage2_method == "rift":
        _emit(56.0, f"Stage 2 RIFT Solved: {n_rift_inliers}/{n_rift_matched} inlier tie points, fit RMSE={rift_fit_rmse:.2f}px")
    elif stage2_method == "dense_tiled_phase_correlation":
        _emit(56.0, f"Stage 2b Dense Tile Correlation Solved: {n_dense_inliers}/{n_dense_tiles} tiles, fit RMSE={dense_fit_rmse:.2f}px")
    else:
        _emit(
            56.0,
            f"Stage 2: insufficient robust tie points (RIFT {n_rift_inliers}/{n_rift_matched}, "
            f"dense tiles {n_dense_inliers}/{n_dense_tiles}); proceeding with coarse alignment only",
        )

    th_rift_warped = cv2.warpAffine(th_coarse_warped, A_rift_3x3[:2, :], (w, h), flags=cv2.INTER_LINEAR)

    # ─────────────────────────────────────────────────────────────────────────
    # Stage 3: Fine Sub-Pixel Registration via SimpleITK Mattes Mutual Information
    # ─────────────────────────────────────────────────────────────────────────
    if is_cancelled and is_cancelled():
        return {"status": "CANCELLED", "reason": "Cancelled by operator"}

    _emit(60.0, "Stage 3: Executing multi-resolution Mattes Mutual Information refinement...")
    A2_3x3, mi_metric, sitk_success = refine_affine_mutual_information(
        fixed_arr=ref_diag,
        moving_arr=th_rift_warped,
        learning_rate=0.2,
        min_step=1e-4,
        num_iterations=100,
        progress_cb=lambda p, m: _emit(60.0 + p * 20.0, m),
    )

    # ─────────────────────────────────────────────────────────────────────────
    # Stage 4: Transform Composition & Robust Conditioning
    # ─────────────────────────────────────────────────────────────────────────
    _emit(82.0, "Composing transformations: A_total = A_fine x A_rift x A_coarse...")
    A_total = _matmul3x3(A2_3x3, _matmul3x3(A_rift_3x3, A1_3x3))

    # Validate condition of A_total
    a_tot, b_tot = float(A_total[0, 0]), float(A_total[0, 1])
    c_tot, d_tot = float(A_total[1, 0]), float(A_total[1, 1])
    det_total = a_tot * d_tot - b_tot * c_tot

    degenerate_transform = det_total <= 1e-4 or math.isnan(det_total)
    if degenerate_transform:
        logger.warning("Degenerate composed transformation. Clamping to coarse affine A1.")
        A_total = A1_3x3

    # Build forward rasterio Affine from A_total
    A_total_affine = Affine(
        float(A_total[0, 0]), float(A_total[0, 1]), float(A_total[0, 2]),
        float(A_total[1, 0]), float(A_total[1, 1]), float(A_total[1, 2]),
    )

    orig_transform: Affine = meta["th_transform"]
    new_transform = orig_transform * A_total_affine

    # ─────────────────────────────────────────────────────────────────────────
    # Stage 5: Georeferenced Outputs (Warped and Native Raster)
    # ─────────────────────────────────────────────────────────────────────────
    _emit(86.0, f"Generating coregistered output GeoTIFFs (Model Order {order})...")
    out_filename = th_p.stem + "_coreg.tif"
    out_path = out_dir / out_filename

    # Read original thermal data
    with rasterio.open(th_p) as th_src:
        raw_data = th_src.read()
        th_nodata = th_src.nodata
        th_meta = th_src.meta.copy()
        th_bounds = th_src.bounds

    cv_resample_map = {
        "nearest": cv2.INTER_NEAREST,
        "bilinear": cv2.INTER_LINEAR,
        "cubic": cv2.INTER_CUBIC,
    }
    chosen_cv_resample = cv_resample_map.get(str(resample_method).lower(), cv2.INTER_CUBIC)

    if order == 2:
        # Order 2: Quadratic Polynomial Warping via GDAL Warp with dense GCP grid
        from osgeo import gdal
        gdal_gcps = []
        gx = np.linspace(30, w - 30, 8)
        gy = np.linspace(30, h - 30, 8)
        for y_pt in gy:
            for x_pt in gx:
                # Avoid np.matmul/@ (BLAS GEMM) here -- see _matmul3x3 above; this
                # runs after cv2's RANSAC estimator has already used its own
                # thread pool, and chaining a BLAS call afterward has reproducibly
                # hung/crashed this environment. Plain elementwise arithmetic only.
                px = A_total[0, 0] * x_pt + A_total[0, 1] * y_pt + A_total[0, 2]
                py = A_total[1, 0] * x_pt + A_total[1, 1] * y_pt + A_total[1, 2]
                geo_x = orig_transform.c + orig_transform.a * px + orig_transform.b * py
                geo_y = orig_transform.f + orig_transform.d * px + orig_transform.e * py
                gdal_gcps.append(gdal.GCP(geo_x, geo_y, 0, x_pt, y_pt))

        ds_src = gdal.Open(str(th_p))
        ds_src.SetGCPs(gdal_gcps, meta["th_crs"].to_wkt())

        gdal_resample_map = {
            "nearest": gdal.GRA_NearestNeighbour,
            "bilinear": gdal.GRA_Bilinear,
            "cubic": gdal.GRA_Cubic,
        }
        g_resamp = gdal_resample_map.get(str(resample_method).lower(), gdal.GRA_Cubic)

        warp_opts = gdal.WarpOptions(
            format="GTiff",
            polynomialOrder=2,
            dstSRS=meta["th_crs"].to_wkt(),
            outputBounds=[th_bounds.left, th_bounds.bottom, th_bounds.right, th_bounds.top],
            width=w,
            height=h,
            resampleAlg=g_resamp,
            srcNodata=th_nodata,
            dstNodata=th_nodata,
        )
        gdal.Warp(str(out_path), ds_src, options=warp_opts)
        ds_src = None
    else:
        # Order 1: High-precision sub-pixel Affine Warp
        is_int_dtype = np.issubdtype(raw_data.dtype, np.integer)

        def _cast_back(arr_f32: np.ndarray) -> np.ndarray:
            # Round rather than truncate toward zero when casting back to an integer
            # dtype, to avoid a systematic negative bias across the whole image.
            if is_int_dtype:
                return np.round(arr_f32).astype(raw_data.dtype)
            return arr_f32.astype(raw_data.dtype)

        warped_data = np.zeros_like(raw_data)
        for b_idx in range(raw_data.shape[0]):
            band_raw = raw_data[b_idx]
            if th_nodata is not None:
                valid_mask = (band_raw != th_nodata).astype(np.uint8)
                warped_b = cv2.warpAffine(
                    band_raw.astype(np.float32), A_total[:2, :], (w, h),
                    flags=chosen_cv_resample, borderMode=cv2.BORDER_CONSTANT, borderValue=float(th_nodata)
                )
                warped_m = cv2.warpAffine(
                    valid_mask, A_total[:2, :], (w, h),
                    flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0
                )
                warped_b[warped_m == 0] = th_nodata
                warped_data[b_idx] = _cast_back(warped_b)
            else:
                warped_f32 = cv2.warpAffine(
                    band_raw.astype(np.float32), A_total[:2, :], (w, h),
                    flags=chosen_cv_resample, borderMode=cv2.BORDER_CONSTANT, borderValue=0
                )
                warped_data[b_idx] = _cast_back(warped_f32)

        out_meta = th_meta.copy()
        out_meta.update({
            "driver": "GTiff",
            "height": h,
            "width": w,
            "count": raw_data.shape[0],
            "dtype": raw_data.dtype,
            "crs": meta["th_crs"],
            "transform": orig_transform,
            "nodata": th_nodata,
        })
        with rasterio.open(out_path, "w", **out_meta) as dst:
            dst.write(warped_data)

    # Save native un-warped raster with updated geotransform as [basename]_coreg_native.tif
    # Preserves exact raw radiometry with zero resampling
    native_out_path = out_dir / (th_p.stem + "_coreg_native.tif")
    native_meta = th_meta.copy()
    native_meta.update({
        "transform": new_transform,
        "crs": meta["th_crs"],
    })
    with rasterio.open(native_out_path, "w", **native_meta) as dst_native:
        dst_native.write(raw_data)

    # ─────────────────────────────────────────────────────────────────────────
    # Post-Correction Accuracy & Genuine Structural Ground-Truth RMSE
    # ─────────────────────────────────────────────────────────────────────────
    _emit(90.0, "Measuring genuine structural alignment RMSE across physical landmarks (pre-correction baseline)...")
    pre_rmse, n_verified_pre, _ = compute_independent_structural_rmse(
        ref_diag, th_diag, warp_matrix=None
    )

    _emit(92.0, "Measuring genuine structural alignment RMSE across physical landmarks (post-correction)...")
    post_rmse, n_verified_patches, verified_landmarks = compute_independent_structural_rmse(
        ref_diag, th_diag, warp_matrix=A_total
    )

    rot_degrees = float(np.degrees(np.arctan2(A_total[1, 0], A_total[0, 0])))
    scale_x = float(np.hypot(A_total[0, 0], A_total[1, 0]))
    scale_y = float(np.hypot(A_total[0, 1], A_total[1, 1]))
    tot_tx = float(A_total[0, 2])
    tot_ty = float(A_total[1, 2])

    px_size_m = float(meta["th_transform"].a)
    pre_rmse_m = (pre_rmse * px_size_m) if pre_rmse is not None else None
    post_rmse_m = (post_rmse * px_size_m) if post_rmse is not None else None

    # ── Honest confidence assessment ────────────────────────────────────────
    # A transform is always produced, but it is only reported as "CORRECTED"
    # (high confidence) when independently verified. Any of these conditions
    # downgrades the result to LOW_CONFIDENCE instead of silently reporting
    # a falsely reassuring success.
    confidence_issues: list[str] = []
    if n_verified_patches == 0:
        confidence_issues.append(
            "independent structural verification found zero reliable landmark matches "
            "post-correction (post_rmse could not be measured)"
        )
    if degenerate_transform:
        confidence_issues.append("the fine + RIFT transform was degenerate and the coarse-only transform was used instead")
    if not sitk_success:
        confidence_issues.append("SimpleITK mutual-information refinement did not converge within sanity bounds")
    if not rift_available:
        confidence_issues.append(
            f"neither matcher reached 8 robust tie points "
            f"(RIFT {n_rift_inliers}/{n_rift_matched}; dense tiles {n_dense_inliers}/{n_dense_tiles})"
        )
    if post_rmse is not None and pre_rmse is not None and post_rmse > pre_rmse:
        confidence_issues.append(
            f"post-correction RMSE ({post_rmse:.2f}px) is worse than the pre-correction baseline ({pre_rmse:.2f}px)"
        )

    is_low_confidence = len(confidence_issues) > 0
    final_status = "LOW_CONFIDENCE" if is_low_confidence else "CORRECTED"

    report_data = {
        "status": "LOW_CONFIDENCE" if is_low_confidence else "PASS",
        "confidence_issues": confidence_issues,
        "thermal_input": str(th_p),
        "reference_optical": str(eo_p),
        "output_path": str(out_path),
        "native_output_path": str(native_out_path),
        "optical_band_used": meta["selected_band"],
        "coarse_rotation_deg": round(coarse_ang, 3),
        "coarse_shift_px": [round(coarse_shift[0], 2), round(coarse_shift[1], 2)],
        "coarse_phase_response": round(coarse_resp, 4),
        "stage2_method": stage2_method,
        "rift_available": rift_available,
        "rift_n_matched": n_rift_matched,
        "rift_n_inliers": n_rift_inliers,
        "dense_tiles_total": n_dense_tiles,
        "dense_tiles_inliers": n_dense_inliers,
        "rift_fit_rmse_px": None if math.isinf(rift_fit_rmse) else round(rift_fit_rmse, 3),
        "sitk_mutual_info_metric": float(mi_metric),
        "sitk_converged": sitk_success,
        "n_verified_landmarks_pre": n_verified_pre,
        "n_verified_landmarks": n_verified_patches,
        "pre_rmse_px": round(pre_rmse, 3) if pre_rmse is not None else None,
        "post_rmse_px": round(post_rmse, 3) if post_rmse is not None else None,
        "pre_rmse_m": round(pre_rmse_m, 3) if pre_rmse_m is not None else None,
        "post_rmse_m": round(post_rmse_m, 3) if post_rmse_m is not None else None,
        "rotation_deg": round(rot_degrees, 3),
        "scale_x": round(scale_x, 4),
        "scale_y": round(scale_y, 4),
        "translation_px": [round(tot_tx, 2), round(tot_ty, 2)],
        "A1_coarse": A1_3x3.tolist(),
        "A_rift": A_rift_3x3.tolist(),
        "A2_fine": A2_3x3.tolist(),
        "A_total": A_total.tolist(),
        "new_geotransform": [
            new_transform.c, new_transform.a, new_transform.b,
            new_transform.f, new_transform.d, new_transform.e,
        ],
    }

    report_path = out_dir / (th_p.stem + "_coreg_report.json")
    with open(report_path, "w") as f:
        json.dump(report_data, f, indent=2)

    # Generate quick visual preview PNG
    preview_path = out_dir / (th_p.stem + "_coreg_preview.png")
    try:
        th_final_warped = cv2.warpAffine(th_diag, A_total[:2, :], (w, h), flags=cv2.INTER_CUBIC)
        blend = cv2.addWeighted(ref_diag, 0.5, th_final_warped, 0.5, 0.0)
        cv2.imwrite(str(preview_path), blend)
    except Exception as e:
        logger.warning(f"Could not write preview image: {e}")

    post_rmse_str = f"{post_rmse:.3f} px / {post_rmse_m:.2f} m" if post_rmse is not None else "unverified"
    if is_low_confidence:
        _emit(100.0, f"Coregistration completed with LOW CONFIDENCE (RMSE: {post_rmse_str}): {'; '.join(confidence_issues)}")
    else:
        _emit(100.0, f"Thermal-to-Optical coregistration completed (RMSE: {post_rmse_str}).")

    return {
        "status": final_status,
        "reason": (
            f"Coregistration completed with reduced confidence: {'; '.join(confidence_issues)} "
            f"(Post-correction RMSE: {post_rmse_str}, Rot: {rot_degrees:.2f} deg)"
            if is_low_confidence else
            f"Coregistration succeeded (Post-correction RMSE: {post_rmse_str}, Rot: {rot_degrees:.2f} deg)"
        ),
        "pre_rmse_px": round(pre_rmse, 3) if pre_rmse is not None else None,
        "post_rmse_px": round(post_rmse, 3) if post_rmse is not None else None,
        "pre_rmse_m": round(pre_rmse_m, 3) if pre_rmse_m is not None else None,
        "post_rmse_m": round(post_rmse_m, 3) if post_rmse_m is not None else None,
        "rotation_deg": round(rot_degrees, 3),
        "n_tie_points": n_verified_patches,
        "rift_n_inliers": n_rift_inliers,
        "stage2_method": stage2_method,
        "confidence_issues": confidence_issues,
        "corrected_path": str(out_path),
        "native_corrected_path": str(native_out_path),
        "report_path": str(report_path),
        "preview_path": str(preview_path) if preview_path.exists() else "",
        "report": report_data,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="TIPS Thermal-to-Optical Coregistration Engine CLI")
    parser.add_argument("--thermal", required=True, help="Path to thermal GeoTIFF")
    parser.add_argument("--reference", required=True, help="Path to optical reference GeoTIFF")
    parser.add_argument("--outdir", required=True, help="Output destination directory")
    parser.add_argument("--band", type=int, default=8, help="Optical band index (default 8)")
    parser.add_argument("--resample", default="nearest", help="Resampling method")
    parser.add_argument("--order", type=int, default=1, help="Transformation model order (1: Affine, 2: Quadratic)")

    args = parser.parse_args()

    def _cli_progress(pct: float, msg: str) -> None:
        print(f"PROGRESS:{pct:.1f}:{msg}", flush=True)

    res = run_thermal_eo_coregistration(
        thermal_path=args.thermal,
        eo_base_path=args.reference,
        output_dir=args.outdir,
        ref_band=args.band,
        resample_method=args.resample,
        order=args.order,
        progress_callback=_cli_progress,
    )

    print(f"RESULT_JSON:{json.dumps(res)}", flush=True)
