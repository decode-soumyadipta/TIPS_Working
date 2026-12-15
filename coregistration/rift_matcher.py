"""
RIFT Matcher (Radiation-Invariant Feature Transform)
===================================================
A high-performance, strictly native Python/NumPy/SciPy/OpenCV implementation of
the RIFT (Radiation-Variation Insensitive Feature Transform) algorithm for
cross-modal (Thermal-to-Optical) satellite image co-registration.

Features:
- Frequency-space Log-Gabor filter bank (multi-scale, multi-orientation)
- 2D Butterworth low-pass filter to prevent boundary FFT leakage
- Local Phase Congruency (PC) and Maximum Index Map (MIM) extraction
- Canonical keypoint orientation estimation from local PC gradients
- Multi-channel integral-map accelerated RIFT descriptor calculation
- Mutual nearest-neighbor matching with Lowe's ratio test
- USAC_MAGSAC robust 2D affine transformation estimation
"""

from __future__ import annotations

import math
from typing import Any, Callable, Sequence

import cv2
import numpy as np
from scipy import fft


class LogGaborFilterBank:
    """Constructs and applies a multi-scale, multi-orientation Log-Gabor filter bank."""

    def __init__(
        self,
        norient: int = 6,
        nscale: int = 4,
        min_wave_length: float = 3.0,
        mult: float = 1.6,
        sigma_onf: float = 0.75,
    ) -> None:
        self.norient = int(norient)
        self.nscale = int(nscale)
        self.min_wave_length = float(min_wave_length)
        self.mult = float(mult)
        self.sigma_onf = float(sigma_onf)

    def compute_pc_and_mim(
        self,
        image: np.ndarray,
        progress_cb: Callable[[float, str], None] | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Compute Phase Congruency (PC) and Maximum Index Map (MIM).

        Args:
            image: 2D uint8 or float32 image array.
            progress_cb: Optional progress reporting callback.

        Returns:
            Tuple of (pc_map, mim_map), where pc_map is float32 [0.0, 1.0]
            and mim_map is uint8 [0, norient-1].
        """
        rows, cols = image.shape
        img_f = image.astype(np.float32)

        # 2D Frequency grid
        u = np.fft.fftfreq(cols)
        v = np.fft.fftfreq(rows)
        u_grid, v_grid = np.meshgrid(u, v)
        radius = np.sqrt(u_grid**2 + v_grid**2)
        theta = np.arctan2(v_grid, u_grid)
        radius[0, 0] = 1.0  # Avoid division by zero at DC

        # 2D Butterworth low-pass filter (order 4, cutoff 0.45)
        cutoff = 0.45
        butterworth = 1.0 / (1.0 + (radius / cutoff) ** 8)

        img_fft = fft.fft2(img_f)

        eo_amplitude_sum = np.zeros((self.norient, rows, cols), dtype=np.float32)
        eo_real_sum = np.zeros((self.norient, rows, cols), dtype=np.float32)
        eo_imag_sum = np.zeros((self.norient, rows, cols), dtype=np.float32)

        total_steps = self.nscale * self.norient
        step_idx = 0

        for s in range(self.nscale):
            wavelength = self.min_wave_length * (self.mult**s)
            fo = 1.0 / wavelength
            # Radial Log-Gabor component
            log_radial = np.exp(
                -((np.log(radius / fo)) ** 2) / (2.0 * (np.log(self.sigma_onf)) ** 2)
            ) * butterworth
            log_radial[0, 0] = 0.0

            for o in range(self.norient):
                ang = o * np.pi / self.norient
                dtheta = np.abs(theta - ang)
                dtheta = np.where(dtheta > np.pi, 2.0 * np.pi - dtheta, dtheta)

                # Angular Gaussian spread
                theta_sigma = (np.pi / self.norient) / 1.2
                spread = np.exp(-(dtheta**2) / (2.0 * (theta_sigma**2)))
                filter_so = log_radial * spread

                res = fft.ifft2(img_fft * filter_so)
                real_part = np.real(res).astype(np.float32)
                imag_part = np.imag(res).astype(np.float32)
                amp = np.sqrt(real_part**2 + imag_part**2)

                eo_amplitude_sum[o] += amp
                eo_real_sum[o] += real_part
                eo_imag_sum[o] += imag_part

                step_idx += 1
                if progress_cb is not None and step_idx % 4 == 0:
                    progress_cb(step_idx / total_steps, "Computing Log-Gabor Phase Congruency...")

        # Phase Congruency across scales
        energy = np.sqrt(eo_real_sum**2 + eo_imag_sum**2)
        epsilon = 1e-6
        pc_orient = energy / (eo_amplitude_sum + epsilon)
        pc = np.mean(pc_orient, axis=0)

        # Normalize PC to [0.0, 1.0]
        pc_min, pc_max = float(pc.min()), float(pc.max())
        if pc_max > pc_min:
            pc = (pc - pc_min) / (pc_max - pc_min)
        else:
            pc = np.zeros_like(pc, dtype=np.float32)

        # Maximum Index Map (dominant orientation index)
        mim = np.argmax(eo_amplitude_sum, axis=0).astype(np.uint8)

        return pc.astype(np.float32), mim


def detect_fast_keypoints(
    pc: np.ndarray,
    max_keypoints: int = 6000,
    margin: int = 36,
    grid_size: int = 48,
    per_cell: int = 3,
) -> list[cv2.KeyPoint]:
    """Detect spatially well-distributed FAST/corner keypoints on the PC map.

    Args:
        pc: Normalized Phase Congruency map [0.0, 1.0].
        max_keypoints: Maximum number of keypoints to return.
        margin: Boundary pixel margin.
        grid_size: Number of spatial bins per axis for uniform coverage.
        per_cell: Keypoints retained per grid cell. Keeping more than one is
            important for cross-modal (thermal/optical) matching, where a large
            fraction of individually strong keypoints have no counterpart in the
            other modality; a single-survivor grid throws away the redundancy
            the mutual-nearest-neighbour test needs to find any match at all.

    Returns:
        List of cv2.KeyPoint objects.
    """
    h, w = pc.shape
    pc_u8 = np.clip(pc * 255.0, 0, 255).astype(np.uint8)

    # Adaptive FAST detector
    raw_kps: tuple[cv2.KeyPoint, ...] = ()
    for thresh in (15, 10, 6, 4):
        detector = cv2.FastFeatureDetector_create(threshold=thresh, nonmaxSuppression=True)
        raw_kps = detector.detect(pc_u8, None)
        if len(raw_kps) >= 200:
            break

    # Also detect Shi-Tomasi corners to ensure strong structural coverage
    corners = cv2.goodFeaturesToTrack(pc_u8, maxCorners=max_keypoints, qualityLevel=0.01, minDistance=8)
    shi_kps: list[cv2.KeyPoint] = []
    if corners is not None:
        for pt in corners.reshape(-1, 2):
            shi_kps.append(cv2.KeyPoint(float(pt[0]), float(pt[1]), 7.0, -1.0, 1.0))

    all_kps = list(raw_kps) + shi_kps

    # Filter boundary margin
    valid_kps = [
        kp
        for kp in all_kps
        if margin <= kp.pt[0] < w - margin and margin <= kp.pt[1] < h - margin
    ]

    if not valid_kps:
        return []

    # Grid-based non-maximum suppression for uniform spatial distribution across all quadrants
    cell_h = h / grid_size
    cell_w = w / grid_size
    grid: dict[tuple[int, int], list[cv2.KeyPoint]] = {}

    for kp in valid_kps:
        r = int(kp.pt[1] // cell_h)
        c = int(kp.pt[0] // cell_w)
        grid.setdefault((r, c), []).append(kp)

    selected: list[cv2.KeyPoint] = []
    for bucket in grid.values():
        bucket.sort(key=lambda k: k.response, reverse=True)
        selected.extend(bucket[:per_cell])

    selected.sort(key=lambda k: k.response, reverse=True)
    return selected[:max_keypoints]


def compute_canonical_orientations(
    pc: np.ndarray,
    keypoints: list[cv2.KeyPoint],
    radius: int = 16,
) -> list[float]:
    """Compute canonical orientation for each keypoint from local PC gradients.

    Args:
        pc: Normalized Phase Congruency map.
        keypoints: List of keypoint locations.
        radius: Window radius around keypoint.

    Returns:
        List of orientation angles in radians.
    """
    gx = cv2.Sobel(pc, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(pc, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.sqrt(gx**2 + gy**2)
    ang = np.arctan2(gy, gx)  # [-pi, pi]

    h, w = pc.shape
    nbins = 36
    orientations: list[float] = []

    for kp in keypoints:
        x, y = int(round(kp.pt[0])), int(round(kp.pt[1]))
        x0, x1 = max(0, x - radius), min(w, x + radius + 1)
        y0, y1 = max(0, y - radius), min(h, y + radius + 1)

        sub_mag = mag[y0:y1, x0:x1]
        sub_ang = ang[y0:y1, x0:x1]

        # 36-bin histogram
        bins = np.zeros(nbins, dtype=np.float32)
        ang_idx = np.floor((sub_ang + np.pi) / (2.0 * np.pi) * nbins).astype(int) % nbins
        for b in range(nbins):
            bins[b] = float(np.sum(sub_mag[ang_idx == b]))

        best_bin = int(np.argmax(bins))
        best_angle = float(best_bin * (2.0 * np.pi / nbins) - np.pi)
        orientations.append(best_angle)

    return orientations


def extract_rift_descriptors(
    mim: np.ndarray,
    pc: np.ndarray,
    keypoints: list[cv2.KeyPoint],
    patch_size: int = 72,
    subgrid: int = 6,
    use_orientations: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    """Extract rotation-invariant RIFT descriptors from MIM and PC maps.

    Constructs 6x6 spatial sub-grids over a 72x72 patch centered on each keypoint,
    building local histograms of MIM values normalized by the L2 norm.

    Args:
        mim: Maximum Index Map (uint8 [0, 5]).
        pc: Phase Congruency map (float32 [0.0, 1.0]).
        keypoints: List of cv2.KeyPoint locations.
        patch_size: Square patch size in pixels (default 72).
        subgrid: Number of cells per axis (default 6).
        use_orientations: Align patch along canonical keypoint orientation.

    Returns:
        Tuple of (valid_coordinates [N, 2], descriptors [N, subgrid*subgrid*6]).
    """
    h, w = mim.shape
    cell_size = patch_size // subgrid
    half_patch = patch_size // 2

    if not keypoints:
        return np.empty((0, 2), dtype=np.float32), np.empty((0, subgrid * subgrid * 6), dtype=np.float32)

    orientations = compute_canonical_orientations(pc, keypoints) if use_orientations else [0.0] * len(keypoints)

    # 6-layer MIM weight maps for accelerated integral lookup
    one_hot = np.zeros((6, h, w), dtype=np.float32)
    for o in range(6):
        one_hot[o] = (mim == o).astype(np.float32) * pc

    integral_maps = [cv2.integral(one_hot[o]) for o in range(6)]

    valid_pts: list[tuple[float, float]] = []
    descriptors: list[list[float]] = []

    for kp, ang in zip(keypoints, orientations):
        x, y = int(round(kp.pt[0])), int(round(kp.pt[1]))
        if (
            x - half_patch < 0
            or x + half_patch >= w
            or y - half_patch < 0
            or y + half_patch >= h
        ):
            continue

        valid_pts.append((float(x), float(y)))
        x0 = x - half_patch
        y0 = y - half_patch

        # Circular shift index based on canonical orientation
        circ_shift = int(round(ang / (np.pi / 6.0))) % 6

        desc_vec: list[float] = []
        for r in range(subgrid):
            cy0 = y0 + r * cell_size
            cy1 = cy0 + cell_size
            for c in range(subgrid):
                cx0 = x0 + c * cell_size
                cx1 = cx0 + cell_size
                # Compute cell orientation histogram with circular shift
                cell_hist = [0.0] * 6
                for o in range(6):
                    integ = integral_maps[o]
                    val = float(integ[cy1, cx1] - integ[cy0, cx1] - integ[cy1, cx0] + integ[cy0, cx0])
                    cell_hist[(o - circ_shift) % 6] = val
                desc_vec.extend(cell_hist)

        descriptors.append(desc_vec)

    if not descriptors:
        return np.empty((0, 2), dtype=np.float32), np.empty((0, subgrid * subgrid * 6), dtype=np.float32)

    desc_arr = np.array(descriptors, dtype=np.float32)

    # Two-stage L2 normalization with clipping at 0.2
    norms = np.linalg.norm(desc_arr, axis=1, keepdims=True) + 1e-7
    desc_arr /= norms
    desc_arr = np.clip(desc_arr, 0.0, 0.2)
    norms = np.linalg.norm(desc_arr, axis=1, keepdims=True) + 1e-7
    desc_arr /= norms

    return np.array(valid_pts, dtype=np.float32), desc_arr


def compute_structural_phase_correlation(
    ref_img: np.ndarray,
    moving_img: np.ndarray,
) -> tuple[float, float, float]:
    """Compute translation via Fourier phase correlation on structural gradient magnitude maps."""
    if cv2 is None:
        return 0.0, 0.0, 0.0
    try:
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        c_ref = clahe.apply(ref_img)
        c_mov = clahe.apply(moving_img)

        grad_ref = cv2.magnitude(cv2.Sobel(c_ref, cv2.CV_32F, 1, 0), cv2.Sobel(c_ref, cv2.CV_32F, 0, 1))
        grad_mov = cv2.magnitude(cv2.Sobel(c_mov, cv2.CV_32F, 1, 0), cv2.Sobel(c_mov, cv2.CV_32F, 0, 1))

        (dx, dy), resp = cv2.phaseCorrelate(grad_mov, grad_ref)
        h, w = ref_img.shape
        if resp < 0.03 or np.hypot(dx, dy) > max(h, w) * 0.25:
            return 0.0, 0.0, float(resp)
        return float(dx), float(dy), float(resp)
    except Exception:
        return 0.0, 0.0, 0.0


def match_rift_features(
    pts_ref: np.ndarray,
    desc_ref: np.ndarray,
    pts_moving: np.ndarray,
    desc_moving: np.ndarray,
    ratio_thresh: float = 0.88,
    search_radius_px: float = 140.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Perform TRUE bidirectional mutual nearest-neighbor matching with Lowe's ratio test.

    Args:
        pts_ref: Reference keypoints [N, 2].
        desc_ref: Reference descriptors [N, D].
        pts_moving: Moving keypoints [M, 2].
        desc_moving: Moving descriptors [M, D].
        ratio_thresh: Lowe's ratio test threshold (default 0.88).
        search_radius_px: Spatial search radius in pixels (default 140.0).

    Returns:
        Tuple of matched coordinate arrays (matched_ref_pts, matched_moving_pts).
    """
    if len(desc_ref) < 2 or len(desc_moving) < 2:
        return np.empty((0, 2), dtype=np.float32), np.empty((0, 2), dtype=np.float32)

    # 1. Forward match: moving (thermal) -> reference (optical)
    fwd_matches: dict[int, tuple[int, float]] = {}
    for m_idx, (p_m, d_m) in enumerate(zip(pts_moving, desc_moving)):
        dists_spatial = np.hypot(pts_ref[:, 0] - p_m[0], pts_ref[:, 1] - p_m[1])
        cands = np.where(dists_spatial <= search_radius_px)[0]
        if len(cands) < 2:
            continue
        feat_dists = np.linalg.norm(desc_ref[cands] - d_m, axis=1)
        sort_idx = np.argsort(feat_dists)
        d1 = float(feat_dists[sort_idx[0]])
        d2 = float(feat_dists[sort_idx[1]])
        if d1 < ratio_thresh * d2:
            fwd_matches[m_idx] = (int(cands[sort_idx[0]]), d1)

    # 2. Backward match: reference (optical) -> moving (thermal)
    bwd_matches: dict[int, tuple[int, float]] = {}
    for r_idx, (p_r, d_r) in enumerate(zip(pts_ref, desc_ref)):
        dists_spatial = np.hypot(pts_moving[:, 0] - p_r[0], pts_moving[:, 1] - p_r[1])
        cands = np.where(dists_spatial <= search_radius_px)[0]
        if len(cands) < 2:
            continue
        feat_dists = np.linalg.norm(desc_moving[cands] - d_r, axis=1)
        sort_idx = np.argsort(feat_dists)
        d1 = float(feat_dists[sort_idx[0]])
        d2 = float(feat_dists[sort_idx[1]])
        if d1 < ratio_thresh * d2:
            bwd_matches[r_idx] = (int(cands[sort_idx[0]]), d1)

    # 3. Mutual cross-check & 1-to-1 uniqueness
    matched_pairs: list[tuple[int, int, float]] = []
    for m_idx, (r_idx, dist) in fwd_matches.items():
        if r_idx in bwd_matches and bwd_matches[r_idx][0] == m_idx:
            matched_pairs.append((m_idx, r_idx, dist))

    matched_pairs.sort(key=lambda x: x[2])

    used_movs: set[int] = set()
    used_refs: set[int] = set()
    unique_mov: list[np.ndarray] = []
    unique_ref: list[np.ndarray] = []

    for m_idx, r_idx, _ in matched_pairs:
        if m_idx not in used_movs and r_idx not in used_refs:
            used_movs.add(m_idx)
            used_refs.add(r_idx)
            unique_mov.append(pts_moving[m_idx])
            unique_ref.append(pts_ref[r_idx])

    if not unique_mov:
        return np.empty((0, 2), dtype=np.float32), np.empty((0, 2), dtype=np.float32)

    return np.array(unique_ref, dtype=np.float32), np.array(unique_mov, dtype=np.float32)


def estimate_robust_affine(
    ref_pts: np.ndarray,
    moving_pts: np.ndarray,
    reproj_threshold: float = 2.0,
    fallback_shift: tuple[float, float] = (0.0, 0.0),
) -> tuple[np.ndarray, np.ndarray, int, float]:
    """Estimate a full 6-DOF affine transformation from RIFT tie points.

    Uses USAC_MAGSAC for maximum robustness to outliers. Handles arbitrary
    rotation, anisotropic scale, shear, and translation. Returns per-inlier
    residuals so the caller can compute a genuine post-correction RMSE.

    Args:
        ref_pts: Reference (optical) keypoint coordinates [N, 2].
        moving_pts: Moving (thermal) keypoint coordinates [N, 2].
        reproj_threshold: MAGSAC inlier threshold in pixels (default 2.0).
        fallback_shift: Translation-only fallback if estimation fails.

    Returns:
        Tuple of:
          - A_3x3: 3x3 homogeneous affine matrix (moving -> reference)
          - inlier_mask: Boolean mask of inliers [N]
          - n_inliers: Number of inliers
          - rmse_px: RMS reprojection error of inliers in pixels
    """
    fallback_A = np.array([
        [1.0, 0.0, float(fallback_shift[0])],
        [0.0, 1.0, float(fallback_shift[1])],
        [0.0, 0.0, 1.0],
    ], dtype=np.float64)

    if len(ref_pts) < 4 or len(moving_pts) < 4:
        return fallback_A, np.zeros(len(ref_pts), dtype=bool), 0, float("inf")

    mov_arr = moving_pts.reshape(-1, 1, 2).astype(np.float32)
    ref_arr = ref_pts.reshape(-1, 1, 2).astype(np.float32)

    # Stage A: Full 6-DOF affine via USAC_MAGSAC (handles rotation, shear, scale)
    M6, inliers6 = cv2.estimateAffine2D(
        mov_arr,
        ref_arr,
        method=cv2.USAC_MAGSAC,
        ransacReprojThreshold=reproj_threshold,
        maxIters=10000,
        confidence=0.999,
        refineIters=15,
    )

    # Stage B: Fallback to partial affine if full-affine failed
    if M6 is None or (inliers6 is not None and int(inliers6.sum()) < 4):
        M6, inliers6 = cv2.estimateAffinePartial2D(
            mov_arr,
            ref_arr,
            method=cv2.RANSAC,
            ransacReprojThreshold=reproj_threshold,
            maxIters=10000,
            confidence=0.999,
        )

    if M6 is None:
        return fallback_A, np.zeros(len(ref_pts), dtype=bool), 0, float("inf")

    inlier_mask = (inliers6.ravel().astype(bool) if inliers6 is not None
                   else np.zeros(len(ref_pts), dtype=bool))
    n_inliers = int(np.sum(inlier_mask))

    if n_inliers < 4:
        return fallback_A, inlier_mask, n_inliers, float("inf")

    det = float(M6[0, 0] * M6[1, 1] - M6[0, 1] * M6[1, 0])
    if det <= 0.0 or math.isnan(det):
        return fallback_A, inlier_mask, n_inliers, float("inf")

    # Compute per-inlier reprojection residuals for real RMSE
    A3 = np.eye(3, dtype=np.float64)
    A3[:2, :] = M6.astype(np.float64)

    inlier_ref = ref_pts[inlier_mask]
    inlier_mov = moving_pts[inlier_mask]
    ones = np.ones((len(inlier_mov), 1), dtype=np.float64)
    hom_mov = np.hstack([inlier_mov.astype(np.float64), ones])   # [K, 3]

    # NOTE: deliberately NOT using np.matmul/@ (BLAS GEMM) here. Calling BLAS
    # immediately after cv2's RANSAC estimator (which just ran its own internal
    # parallel_for_ thread pool) reproducibly deadlocked in this environment --
    # the call never returned and never released the GIL, so even a background
    # thread watchdog could not recover it. core/coregistration_engine.py's
    # `_matmul3x3` already works around the identical class of bug ("explicit
    # 3x3 matrix multiplication avoiding BLAS DLL symbol collision"); the fix
    # here is the same idea applied to this 3x3-by-Nx3 projection via plain
    # elementwise NumPy ufuncs, which never touch the BLAS threading layer.
    proj_x = A3[0, 0] * hom_mov[:, 0] + A3[0, 1] * hom_mov[:, 1] + A3[0, 2] * hom_mov[:, 2]
    proj_y = A3[1, 0] * hom_mov[:, 0] + A3[1, 1] * hom_mov[:, 1] + A3[1, 2] * hom_mov[:, 2]
    proj_w = A3[2, 0] * hom_mov[:, 0] + A3[2, 1] * hom_mov[:, 1] + A3[2, 2] * hom_mov[:, 2]
    proj_xy = np.stack([proj_x / proj_w, proj_y / proj_w], axis=1)
    residuals = np.linalg.norm(proj_xy - inlier_ref.astype(np.float64), axis=1)
    rmse_px = float(np.sqrt(np.mean(residuals ** 2)))

    return A3, inlier_mask, n_inliers, rmse_px


def estimate_coarse_affine(
    ref_pts: np.ndarray,
    moving_pts: np.ndarray,
    reproj_threshold: float = 4.0,
    fallback_shift: tuple[float, float] = (0.0, 0.0),
) -> tuple[np.ndarray, np.ndarray, int]:
    """Backward-compatible wrapper around estimate_robust_affine.

    Maps coordinates in the moving raster (Thermal) to the reference frame (Optical).
    """
    A, mask, n, _ = estimate_robust_affine(ref_pts, moving_pts, reproj_threshold, fallback_shift)
    return A, mask, n



def detect_dense_tiled_tiepoints(
    ref: np.ndarray,
    moving: np.ndarray,
    tile: int = 128,
    step_frac: float = 0.5,
    min_response: float = 0.045,
    max_shift_frac: float = 0.35,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Derive tie points by phase-correlating a dense grid of image tiles.

    This is the modality-robust complement to RIFT descriptor matching. RIFT
    depends on *distinctive* local structure surviving the thermal-to-optical
    modality gap; on scenes dominated by agriculture, water, haze or uniform
    urban fabric, too few descriptors survive the mutual-nearest-neighbour and
    Lowe-ratio tests and the stage starves (the classic "only 3/17 robust tie
    points" failure).

    Phase correlation does not need distinctive keypoints. It estimates the
    translation between two tiles from the cross-power spectrum, which depends
    on edge *phase* rather than intensity, so it survives the radiometric
    inversion between thermal and optical imagery. Run per tile over a grid, it
    yields a dense, spatially uniform tie-point field from which a full 6-DOF
    affine can be fitted robustly.

    The caller is expected to have already applied a coarse alignment, so the
    residual per-tile shift is small; tiles whose solved shift exceeds
    ``max_shift_frac * tile`` are rejected as spurious correlation peaks.

    Args:
        ref: Reference (fixed) uint8 image.
        moving: Moving image, coarsely pre-aligned to ``ref``, same shape.
        tile: Square tile side in pixels.
        step_frac: Grid stride as a fraction of ``tile`` (0.5 = 50% overlap).
        min_response: Minimum phase-correlation peak response to accept a tile.
        max_shift_frac: Maximum accepted |shift| as a fraction of ``tile``.

    Returns:
        (ref_pts, moving_pts, median_response) where the point arrays are
        [N, 2] float32 tie-point coordinates in image pixel space.
    """
    if ref.shape != moving.shape:
        return (np.empty((0, 2), dtype=np.float32),
                np.empty((0, 2), dtype=np.float32), 0.0)

    h, w = ref.shape
    if h < tile * 2 or w < tile * 2:
        tile = max(32, min(h, w) // 4)

    # Gradient magnitude suppresses the DC/illumination difference between the
    # two modalities and leaves the shared structural edges the correlation
    # actually keys on.
    def _edges(img: np.ndarray) -> np.ndarray:
        blur = cv2.GaussianBlur(img, (0, 0), 1.2)
        gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)
        return cv2.normalize(mag, None, 0.0, 1.0, cv2.NORM_MINMAX).astype(np.float32)

    ref_e = _edges(ref)
    mov_e = _edges(moving)

    # A Hann window removes the spectral leakage that an abrupt tile border
    # would otherwise inject into the cross-power spectrum.
    window = cv2.createHanningWindow((tile, tile), cv2.CV_32F)

    step = max(8, int(tile * step_frac))
    max_shift = tile * max_shift_frac

    ref_pts: list[tuple[float, float]] = []
    mov_pts: list[tuple[float, float]] = []
    responses: list[float] = []

    for y0 in range(0, h - tile + 1, step):
        for x0 in range(0, w - tile + 1, step):
            t_ref = ref_e[y0:y0 + tile, x0:x0 + tile]
            t_mov = mov_e[y0:y0 + tile, x0:x0 + tile]

            # Featureless tiles (flat water, saturated cloud, nodata fill)
            # produce a meaningless peak; skip them before correlating.
            if float(t_ref.std()) < 1e-3 or float(t_mov.std()) < 1e-3:
                continue

            try:
                (dx, dy), resp = cv2.phaseCorrelate(
                    np.ascontiguousarray(t_ref, dtype=np.float32),
                    np.ascontiguousarray(t_mov, dtype=np.float32),
                    window,
                )
            except cv2.error:
                continue

            if not math.isfinite(dx) or not math.isfinite(dy):
                continue
            if resp < min_response:
                continue
            if math.hypot(dx, dy) > max_shift:
                continue

            cx = x0 + tile / 2.0
            cy = y0 + tile / 2.0
            # phaseCorrelate returns the shift that maps t_ref onto t_mov, so
            # the moving-image counterpart of the reference tile centre sits at
            # (cx + dx, cy + dy).
            ref_pts.append((cx, cy))
            mov_pts.append((cx + dx, cy + dy))
            responses.append(float(resp))

    if not ref_pts:
        return (np.empty((0, 2), dtype=np.float32),
                np.empty((0, 2), dtype=np.float32), 0.0)

    return (np.array(ref_pts, dtype=np.float32),
            np.array(mov_pts, dtype=np.float32),
            float(np.median(responses)))
