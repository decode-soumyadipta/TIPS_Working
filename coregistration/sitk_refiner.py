"""
SimpleITK Mutual Information Refiner
====================================
Fine sub-pixel affine co-registration using SimpleITK's Mattes Mutual Information
metric across a 4-level Gaussian image pyramid.

Takes pre-aligned diagnostic arrays (Reference and coarse-warped Target) and optimizes
residual sub-pixel shift, rotation, scale, and shear using a full 6-DOF AffineTransform.

Key improvements over previous version:
  - Accepts init_affine_3x3 to warm-start from RIFT-estimated affine (not identity).
  - 4-level Gaussian pyramid [8, 4, 2, 1] for robust large-displacement capture.
  - Widened sanity bounds: +/-15% scale, +/-8% anisotropy, 15% image-width translation.
  - Higher histogram resolution (64 bins) and spatial sampling (40%).
  - BSpline interpolator at the final pyramid level for sub-pixel accuracy.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Callable

import cv2
import numpy as np

try:
    import SimpleITK as sitk
except ImportError:
    sitk = None  # Handled with graceful fallback

logger = logging.getLogger(__name__)


def _invert_affine3x3(m: np.ndarray) -> np.ndarray:
    """Closed-form inverse of a 3x3 homogeneous affine matrix, avoiding np.linalg.inv (LAPACK)."""
    a, b, tx = m[0, 0], m[0, 1], m[0, 2]
    c, d, ty = m[1, 0], m[1, 1], m[1, 2]
    det = a * d - b * c
    inv = np.eye(3, dtype=np.float64)
    inv[0, 0] = d / det
    inv[0, 1] = -b / det
    inv[0, 2] = (b * ty - d * tx) / det
    inv[1, 0] = -c / det
    inv[1, 1] = a / det
    inv[1, 2] = (c * tx - a * ty) / det
    return inv


def _matmul3x3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Explicit 3x3 matrix multiplication avoiding BLAS GEMM (see estimate_robust_affine
    in rift_matcher.py for why: calling BLAS immediately after a native computer-vision
    library call has reproducibly deadlocked in this environment)."""
    c = np.zeros((3, 3), dtype=np.float64)
    for i in range(3):
        for j in range(3):
            c[i, j] = float(a[i, 0] * b[0, j] + a[i, 1] * b[1, j] + a[i, 2] * b[2, j])
    return c


def refine_affine_mutual_information(
    fixed_arr: np.ndarray,
    moving_arr: np.ndarray,
    learning_rate: float = 1.0,
    min_step: float = 5e-5,
    num_iterations: int = 300,
    relaxation_factor: float = 0.6,
    num_bins: int = 64,
    sampling_percentage: float = 0.40,
    init_affine_3x3: np.ndarray | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
) -> tuple[np.ndarray, float, bool]:
    """Refine 2D affine registration using SimpleITK Mattes Mutual Information.

    Args:
        fixed_arr: Reference 2D image array (Optical), uint8 or float32.
        moving_arr: Coarse-aligned 2D image array (Thermal), same shape.
        learning_rate: Gradient descent step size.
        min_step: Convergence threshold (smaller = more precise).
        num_iterations: Max iterations per pyramid level.
        relaxation_factor: Step decay factor when gradient flips sign.
        num_bins: Histogram bins for joint probability density estimation.
        sampling_percentage: Fraction of spatial domain to sample (0..1).
        init_affine_3x3: Optional 3x3 homogeneous affine matrix to initialize
            the optimizer. If None, starts from identity. Pass the RIFT-estimated
            affine here for much faster and more reliable convergence.
        progress_cb: Optional progress reporting callback (pct 0..1, message).

    Returns:
        Tuple of:
          - A2_3x3: 3x3 homogeneous residual affine correction matrix.
            The caller composes A_total = A2_3x3 @ A_rift @ A_coarse.
          - final_metric: Final Mutual Information metric value (negative).
          - success: True if optimization converged without triggering sanity fallback.
    """
    identity_3x3 = np.eye(3, dtype=np.float64)

    if sitk is None:
        logger.warning("SimpleITK is not available. Skipping fine mutual information refinement.")
        return identity_3x3, 0.0, False

    h, w = fixed_arr.shape
    if moving_arr.shape != (h, w):
        logger.warning("Input array shape mismatch in sitk_refiner.")
        return identity_3x3, 0.0, False

    # Normalize to float32 [0, 1]
    fixed_norm = (fixed_arr.astype(np.float32) / 255.0) if fixed_arr.dtype == np.uint8 else (
        np.clip(fixed_arr.astype(np.float32), 0.0, 1.0)
    )
    moving_norm = (moving_arr.astype(np.float32) / 255.0) if moving_arr.dtype == np.uint8 else (
        np.clip(moving_arr.astype(np.float32), 0.0, 1.0)
    )

    # Convert numpy 2D arrays to SimpleITK float32 images
    fixed_im = sitk.GetImageFromArray(fixed_norm)
    moving_im = sitk.GetImageFromArray(moving_norm)

    # --- Build AffineTransform, optionally warm-started from initial estimate ---
    init_tf = sitk.AffineTransform(2)

    if init_affine_3x3 is not None:
        try:
            # init_affine_3x3 maps moving (thermal) -> fixed (reference).
            # SimpleITK's AffineTransform maps fixed (reference) -> moving (thermal).
            # Therefore, the ITK initial transform is inv(init_affine_3x3).
            M_init_inv = _invert_affine3x3(init_affine_3x3)
            matrix_flat = [
                float(M_init_inv[0, 0]), float(M_init_inv[0, 1]),
                float(M_init_inv[1, 0]), float(M_init_inv[1, 1]),
            ]
            translation = [float(M_init_inv[0, 2]), float(M_init_inv[1, 2])]
            init_tf.SetMatrix(matrix_flat)
            init_tf.SetTranslation(translation)
            logger.debug(
                f"sitk_refiner: init from affine "
                f"det={M_init_inv[0,0]*M_init_inv[1,1]-M_init_inv[0,1]*M_init_inv[1,0]:.4f}, "
                f"shift=({translation[0]:.2f},{translation[1]:.2f})"
            )
        except Exception as e:
            logger.warning(f"Failed to set init_affine_3x3: {e}. Using identity.")
            init_tf = sitk.AffineTransform(2)

    # --- Registration Method Setup ---
    reg = sitk.ImageRegistrationMethod()
    reg.SetMetricAsMattesMutualInformation(numberOfHistogramBins=num_bins)
    reg.SetMetricSamplingStrategy(sitk.ImageRegistrationMethod.RANDOM)
    reg.SetMetricSamplingPercentage(sampling_percentage)

    # Physical shift scales so matrix DOFs and translation DOFs step proportionally
    reg.SetOptimizerScalesFromPhysicalShift()
    reg.SetOptimizerAsRegularStepGradientDescent(
        learningRate=float(learning_rate),
        minStep=float(min_step),
        numberOfIterations=int(num_iterations),
        relaxationFactor=float(relaxation_factor),
    )

    # 4-level Gaussian pyramid: coarse to fine
    # Level 0 (1/8 scale): captures large residuals left after coarse alignment
    # Level 3 (1/1 full): sub-pixel fine tuning
    reg.SetShrinkFactorsPerLevel([8, 4, 2, 1])
    reg.SetSmoothingSigmasPerLevel([4.0, 2.0, 1.0, 0.0])
    reg.SetSmoothingSigmasAreSpecifiedInPhysicalUnits(False)

    # BSpline interpolator for sub-pixel accuracy in the final level
    reg.SetInterpolator(sitk.sitkBSpline)

    reg.SetInitialTransform(init_tf, inPlace=True)

    if progress_cb is not None:
        progress_cb(0.70, "Executing 4-level Mattes Mutual Information registration...")

    try:
        reg.Execute(fixed_im, moving_im)
        final_metric = float(reg.GetMetricValue())

        # Extract optimized matrix and translation from the in-place modified init_tf
        # ITK transform maps: x_moving = M_2x2 * x_fixed + translation
        M_flat = list(init_tf.GetMatrix())     # [a, b, c, d] row-major
        t = list(init_tf.GetTranslation())     # [tx, ty]

        a, b = float(M_flat[0]), float(M_flat[1])
        c, d = float(M_flat[2]), float(M_flat[3])
        det = a * d - b * c

        if det <= 1e-4 or math.isnan(det) or math.isinf(det):
            logger.warning("SimpleITK affine matrix is singular or non-positive determinant.")
            return (init_affine_3x3 if init_affine_3x3 is not None else identity_3x3), final_metric, False

        # Invert to obtain the forward affine mapping moving (thermal) -> fixed (reference):
        #   x_fixed = M_inv * (x_moving - t) = M_inv * x_moving - M_inv * t
        inv_det = 1.0 / det
        M_inv = np.array([
            [d * inv_det, -b * inv_det],
            [-c * inv_det, a * inv_det],
        ], dtype=np.float64)
        tx_val, ty_val = float(t[0]), float(t[1])
        shift_inv = np.array([
            -(M_inv[0, 0] * tx_val + M_inv[0, 1] * ty_val),
            -(M_inv[1, 0] * tx_val + M_inv[1, 1] * ty_val),
        ], dtype=np.float64)

        A2_3x3 = np.eye(3, dtype=np.float64)
        A2_3x3[:2, :2] = M_inv
        A2_3x3[:2, 2] = shift_inv

        # --- Sanity check: verify that the residual adjustment from init is well-behaved ---
        if init_affine_3x3 is not None:
            try:
                A_res = _matmul3x3(A2_3x3, _invert_affine3x3(init_affine_3x3))
            except Exception:
                A_res = A2_3x3
        else:
            A_res = A2_3x3

        sx = float(np.hypot(A_res[0, 0], A_res[0, 1]))
        sy = float(np.hypot(A_res[1, 0], A_res[1, 1]))
        anisotropy = abs(sx / max(sy, 1e-6) - 1.0)
        shift_norm = float(np.hypot(A_res[0, 2], A_res[1, 2]))
        max_translation = max(w, h) * 0.15

        if (abs(sx - 1.0) > 0.15 or abs(sy - 1.0) > 0.15
                or anisotropy > 0.08 or shift_norm > max_translation):
            logger.warning(
                f"SimpleITK fine refiner exceeded sanity bounds "
                f"(sx={sx:.3f}, sy={sy:.3f}, anisotropy={anisotropy:.3f}, "
                f"shift={shift_norm:.1f}px > max {max_translation:.1f}px). "
                f"Returning initial affine."
            )
            return (init_affine_3x3 if init_affine_3x3 is not None else identity_3x3), final_metric, False

        if progress_cb is not None:
            progress_cb(0.95, f"MI refinement converged: metric={final_metric:.6f}, det={det:.4f}")

        return A2_3x3, final_metric, True

    except Exception as e:
        logger.warning(f"SimpleITK optimization exception: {e}. Returning identity residual.")
        return identity_3x3, 0.0, False


