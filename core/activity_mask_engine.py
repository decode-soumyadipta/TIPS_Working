"""
TIPS Activity Mask Extraction Engine
Extracts high-activity thermal hotspots, structures, industrial chimneys, active buildings,
and vehicles from satellite and aerial thermal imagery using adaptive statistical thresholding
(local moving window μ + k*σ, global baseline, or absolute cutoff) with noise filtering and vectorization.
"""

import os
import sys
import logging
import numpy as np

logger = logging.getLogger(__name__)

try:
    import rasterio
    from rasterio.features import shapes
    HAS_RASTERIO = True
except ImportError:
    rasterio = None
    HAS_RASTERIO = False
except Exception as e:
    logger.warning("rasterio import failed unexpectedly (not simply missing): %s", e)
    rasterio = None
    HAS_RASTERIO = False

try:
    from shapely.geometry import shape, mapping, Polygon
    HAS_SHAPELY = True
except ImportError:
    HAS_SHAPELY = False
except Exception as e:
    logger.warning("shapely import failed unexpectedly (not simply missing): %s", e)
    HAS_SHAPELY = False

try:
    from scipy.ndimage import uniform_filter, binary_opening, binary_closing, binary_fill_holes, label, find_objects
    HAS_SCIPY = True
except ImportError:
    HAS_SCIPY = False

try:
    from osgeo import gdal, ogr, osr
    HAS_GDAL = True
except ImportError:
    HAS_GDAL = False


def compute_adaptive_mask(
    data: np.ndarray,
    valid_mask: np.ndarray,
    method: str = "local_stat",
    k_sigma: float = 2.5,
    window_size: int = 51,
    abs_temp_thresh: float = 300.0,
    min_temp_floor: float = None,
    min_delta_t: float = 0.0,
    min_area_pixels: int = 4
) -> np.ndarray:
    """
    Computes a binary thermal activity mask from 2D thermal data.
    
    Methods:
      - 'local_stat': Local moving window T(x,y) = μ_local(x,y) + k * σ_local(x,y)
      - 'global_stat': Global robust statistical baseline T = μ_bg + k * σ_bg
      - 'abs_temp': Absolute temperature cutoff T >= abs_temp_thresh
      - 'otsu': Otsu's automatic optimal threshold

    Dual-Condition Anti-False-Alarm Gating:
      - min_temp_floor: Hard minimum absolute temperature threshold (e.g. 281.0 K)
      - min_delta_t: Minimum temperature contrast required above regional background (e.g. +3.5 K)
    """
    H, W = data.shape
    binary_mask = np.zeros((H, W), dtype=bool)

    if not np.any(valid_mask):
        return binary_mask

    # Replace invalid/nodata with local or global median for filtering
    valid_vals = data[valid_mask]
    bg_median = float(np.median(valid_vals))
    bg_mean = float(np.mean(valid_vals))
    clean_data = np.where(valid_mask, data, bg_median).astype(np.float32)

    if method == "local_stat":
        # Fast O(1) box filter via uniform_filter
        ws = max(3, int(window_size) | 1)  # ensure odd integer >= 3
        if HAS_SCIPY:
            local_mean = uniform_filter(clean_data, size=ws, mode='reflect')
            local_sq_mean = uniform_filter(clean_data ** 2, size=ws, mode='reflect')
            local_var = np.maximum(0.0, local_sq_mean - (local_mean ** 2))
            local_std = np.sqrt(local_var)
        else:
            logger.warning(
                "SciPy is not available: 'local_stat' cannot compute a true local moving-window "
                "mean/std and is falling back to a single global mean/std for the whole image "
                "(equivalent to 'global_stat', not a local analysis)."
            )
            local_mean = float(np.mean(valid_vals))
            local_std = float(np.std(valid_vals))

        local_thresh = local_mean + (float(k_sigma) * local_std)
        binary_mask = (clean_data > local_thresh) & valid_mask

    elif method == "global_stat":
        # Robust trimmed mean & std to eliminate hotspot bias on the background baseline
        p10, p90 = np.percentile(valid_vals, [10.0, 90.0])
        bg_subset = valid_vals[(valid_vals >= p10) & (valid_vals <= p90)]
        if len(bg_subset) < 10:
            bg_subset = valid_vals

        mu_bg = float(np.mean(bg_subset))
        sigma_bg = float(np.std(bg_subset))
        global_thresh = mu_bg + (float(k_sigma) * sigma_bg)
        binary_mask = (clean_data > global_thresh) & valid_mask

    elif method == "abs_temp":
        binary_mask = (clean_data >= float(abs_temp_thresh)) & valid_mask

    elif method == "otsu":
        # Otsu's thresholding on normalized valid values
        p_min, p_max = float(np.min(valid_vals)), float(np.max(valid_vals))
        if p_max > p_min:
            norm_uint8 = np.clip((valid_vals - p_min) / (p_max - p_min) * 255.0, 0, 255).astype(np.uint8)
            hist, _ = np.histogram(norm_uint8, bins=256, range=(0, 256))
            total = len(norm_uint8)
            current_max, threshold_otsu = 0.0, 128
            sum_total = int(np.sum(np.arange(256) * hist))
            sum_b, w_b = 0.0, 0
            for t in range(256):
                w_b += hist[t]
                if w_b == 0:
                    continue
                w_f = total - w_b
                if w_f == 0:
                    break
                sum_b += t * hist[t]
                m_b = sum_b / w_b
                m_f = (sum_total - sum_b) / w_f
                var_between = float(w_b) * float(w_f) * ((m_b - m_f) ** 2)
                if var_between > current_max:
                    current_max = var_between
                    threshold_otsu = t
            otsu_val = p_min + (threshold_otsu / 255.0) * (p_max - p_min)
            binary_mask = (clean_data >= otsu_val) & valid_mask
        else:
            binary_mask = np.zeros((H, W), dtype=bool)
    else:
        mu = float(np.mean(valid_vals))
        std = float(np.std(valid_vals))
        binary_mask = (clean_data > (mu + float(k_sigma) * std)) & valid_mask

    # ── Scientific Contrast Gating (Anti-False-Alarm Filter) ───────────────
    # In uniform flat terrain, local standard deviation is tiny, causing minor
    # background noise to trigger false alarms. We gate by minimum delta-T or floor.
    if min_delta_t > 0:
        binary_mask = binary_mask & ((clean_data - bg_mean) >= float(min_delta_t))

    if min_temp_floor is not None and min_temp_floor > -9000:
        binary_mask = binary_mask & (clean_data >= float(min_temp_floor))

    # ── Morphological Cleanup & Spatial Noise Filtering ─────────────────────
    if HAS_SCIPY and np.any(binary_mask):
        struct = np.ones((3, 3), dtype=bool)
        binary_mask = binary_closing(binary_mask, structure=struct)
        binary_mask = binary_fill_holes(binary_mask)

        if min_area_pixels > 1:
            labeled_arr, num_features = label(binary_mask)
            if num_features > 0:
                sizes = np.bincount(labeled_arr.ravel())
                mask_sizes = sizes >= min_area_pixels
                mask_sizes[0] = False
                binary_mask = mask_sizes[labeled_arr]

    return binary_mask


def run_activity_mask_extraction(
    input_path: str,
    output_raster_path: str = None,
    output_vector_path: str = None,
    output_type: str = "both",  # "raster", "vector", "both"
    method: str = "local_stat",
    k_sigma: float = 2.8,
    window_size: int = 51,
    abs_temp_thresh: float = 300.0,
    min_temp_floor: float = None,
    min_delta_t: float = 0.0,
    min_area_pixels: int = 4,
    roi_bbox: list = None,  # [min_x, min_y, max_x, max_y] in Layer CRS coordinates
    progress_callback=None,
    is_cancelled=None
) -> dict:
    """
    Full pipeline to extract activity mask and optional vector polygons.
    Supports interactive ROI bounding box cropping to process only within user-defined areas.
    """
    try:
        from .resources import require_memory as _rq
    except ImportError:
        from core.resources import require_memory as _rq
    _rq(input_path, "activity", "Activity Mask")
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input thermal image not found: {input_path}")

    base_dir = os.path.dirname(input_path)
    base_name, _ = os.path.splitext(os.path.basename(input_path))

    suffix = "_roi" if roi_bbox else ""
    if not output_raster_path:
        output_raster_path = os.path.join(base_dir, f"{base_name}_activity_mask{suffix}.tif")
    if not output_vector_path:
        output_vector_path = os.path.join(base_dir, f"{base_name}_activity_hotspots{suffix}.gpkg")

    if progress_callback:
        progress_callback(10, "Opening thermal raster dataset...")

    if is_cancelled and is_cancelled():
        return None

    # 1. Read Raster Data & Geospatial Metadata (with optional ROI windowing)
    if HAS_RASTERIO:
        with rasterio.open(input_path) as src:
            profile = src.profile.copy()
            nodata_val = None
            crs = src.crs
            
            if roi_bbox:
                min_x, min_y, max_x, max_y = roi_bbox
                from rasterio.windows import from_bounds
                win = from_bounds(min_x, min_y, max_x, max_y, transform=src.transform)
                # Clamp to full raster bounds
                full_win = rasterio.windows.Window(0, 0, src.width, src.height)
                win = win.intersection(full_win)
                # Round window coordinates to integers
                win = win.round_offsets().round_lengths()
                data = src.read(1, window=win, masked=True).astype(np.float64).filled(np.nan)
                transform = rasterio.windows.transform(win, src.transform)
                profile['height'] = data.shape[0]
                profile['width'] = data.shape[1]
                profile['transform'] = transform
            else:
                transform = src.transform
                data = src.read(1, masked=True).astype(np.float64).filled(np.nan)

            data = data * src.scales[0] + src.offsets[0]

            res_x = abs(transform[0]) if transform else 1.0
            res_y = abs(transform[4]) if transform else 1.0
            pixel_area_sqm = res_x * res_y
    else:
        ds = gdal.Open(input_path, gdal.GA_ReadOnly)
        if ds is None:
            raise IOError(f"Failed to open raster: {input_path}")
        band = ds.GetRasterBand(1)
        try:
            from . import raster_io as rio
        except ImportError:
            from core import raster_io as rio
        nodata_val = None
        full_transform = ds.GetGeoTransform()
        crs_wkt = ds.GetProjection()
        crs = osr.SpatialReference()
        if crs_wkt:
            crs.ImportFromWkt(crs_wkt)

        if roi_bbox and full_transform:
            min_x, min_y, max_x, max_y = roi_bbox
            gt = full_transform
            px_start = int(max(0, (min_x - gt[0]) / gt[1]))
            py_start = int(max(0, (max_y - gt[3]) / gt[5]))
            px_end = int(min(ds.RasterXSize, (max_x - gt[0]) / gt[1]))
            py_end = int(min(ds.RasterYSize, (min_y - gt[3]) / gt[5]))
            win_w = max(1, px_end - px_start)
            win_h = max(1, py_end - py_start)
            data = rio.read_block(ds,px_start,py_start,win_w,win_h)
            transform = (
                gt[0] + px_start * gt[1], gt[1], gt[2],
                gt[3] + py_start * gt[5], gt[4], gt[5]
            )
        else:
            data = rio.read_block(ds,0,0,ds.RasterXSize,ds.RasterYSize)
            transform = full_transform

        res_x = abs(transform[1]) if transform else 1.0
        res_y = abs(transform[5]) if transform else 1.0
        pixel_area_sqm = res_x * res_y
        ds = None

    if progress_callback:
        progress_callback(30, f"Running adaptive {method.replace('_', ' ')} hotspot segmentation...")

    if is_cancelled and is_cancelled():
        return None

    valid_mask = np.isfinite(data)
    if nodata_val is not None and np.isfinite(nodata_val):
        valid_mask = valid_mask & (data != nodata_val)

    # 2. Compute Binary Activity Mask
    mask_bool = compute_adaptive_mask(
        data=data,
        valid_mask=valid_mask,
        method=method,
        k_sigma=k_sigma,
        window_size=window_size,
        abs_temp_thresh=abs_temp_thresh,
        min_temp_floor=min_temp_floor,
        min_delta_t=min_delta_t,
        min_area_pixels=min_area_pixels
    )

    mask_uint8 = mask_bool.astype(np.uint8) * 255
    total_hotspots = int(np.count_nonzero(mask_bool))

    result_payload = {
        "status": "SUCCESS",
        "input_path": input_path,
        "output_raster": None,
        "output_vector": None,
        "hotspot_pixel_count": total_hotspots,
        "polygon_count": 0,
        "method": method,
        "k_sigma": k_sigma
    }

    # 3. Write Output Raster Mask (if requested)
    if output_type in ("raster", "both"):
        if progress_callback:
            progress_callback(60, "Writing georeferenced activity mask GeoTIFF...")

        if is_cancelled and is_cancelled():
            return None

        if HAS_RASTERIO:
            out_profile = profile.copy()
            out_profile.update(
                dtype="uint8",
                count=1,
                nodata=0,
                compress="lzw"
            )
            with rasterio.open(output_raster_path, "w", **out_profile) as dst:
                dst.write(mask_uint8, 1)
        else:
            driver = gdal.GetDriverByName("GTiff")
            out_ds = driver.Create(
                output_raster_path,
                data.shape[1],
                data.shape[0],
                1,
                gdal.GDT_Byte,
                options=["COMPRESS=LZW"]
            )
            if transform:
                out_ds.SetGeoTransform(transform)
            if crs_wkt:
                out_ds.SetProjection(crs_wkt)
            out_b = out_ds.GetRasterBand(1)
            out_b.SetNoDataValue(0)
            out_b.WriteArray(mask_uint8)
            out_b.FlushCache()
            out_ds = None

        result_payload["output_raster"] = os.path.abspath(output_raster_path)

    # 4. Vectorize Mask to Polygons with Zonal Statistics (if requested)
    if output_type in ("vector", "both"):
        if progress_callback:
            progress_callback(80, "Vectorizing active structures and computing zonal statistics...")

        if is_cancelled and is_cancelled():
            return None

        polygons_list = []
        if HAS_RASTERIO and HAS_SCIPY and total_hotspots > 0:
            # Extract labeled connected components for precise zonal stats
            labeled_arr, num_features = label(mask_bool)
            objects = find_objects(labeled_arr)

            # Background statistics are invariant across all objects; compute once.
            bg_mean_all = float(np.mean(data[valid_mask]))
            bg_std_all = float(np.std(data[valid_mask]))

            for idx, slice_obj in enumerate(objects, start=1):
                if slice_obj is None:
                    continue
                sub_mask = (labeled_arr[slice_obj] == idx)
                sub_data = data[slice_obj]
                sub_vals = sub_data[sub_mask]
                if len(sub_vals) < min_area_pixels:
                    continue

                mean_val = float(np.mean(sub_vals))
                max_val = float(np.max(sub_vals))
                pixel_cnt = int(len(sub_vals))
                area_sqm = float(pixel_cnt * pixel_area_sqm)

                # Classify activity level
                if max_val > (bg_mean_all + 4 * bg_std_all):
                    activity_str = "Extreme"
                elif max_val > (bg_mean_all + 3 * bg_std_all):
                    activity_str = "Severe"
                elif max_val > (bg_mean_all + 2 * bg_std_all):
                    activity_str = "High"
                else:
                    activity_str = "Moderate"

                # Extract geometry using rasterio shapes on bounding slice
                sub_uint8 = sub_mask.astype(np.uint8)
                # Compute slice transform offset
                y_offset, x_offset = slice_obj[0].start, slice_obj[1].start
                slice_transform = rasterio.Affine(
                    transform.a, transform.b, transform.c + x_offset * transform.a + y_offset * transform.b,
                    transform.d, transform.e, transform.f + x_offset * transform.d + y_offset * transform.e
                )

                for geom_dict, val in shapes(sub_uint8, mask=sub_mask, transform=slice_transform):
                    if val == 1:
                        polygons_list.append({
                            "id": idx,
                            "geometry": geom_dict,
                            "mean_temp": round(mean_val, 2),
                            "max_temp": round(max_val, 2),
                            "area_sqm": round(area_sqm, 2),
                            "pixel_cnt": pixel_cnt,
                            "activity": activity_str
                        })

        result_payload["polygon_count"] = len(polygons_list)
        result_payload["polygons"] = polygons_list
        result_payload["output_vector"] = output_vector_path
        result_payload["crs_str"] = crs.to_string() if hasattr(crs, "to_string") else (crs.to_wkt() if hasattr(crs, "to_wkt") else "EPSG:4326")

    if progress_callback:
        progress_callback(100, f"Activity mask completed: {total_hotspots} active pixels ({result_payload.get('polygon_count', 0)} structures).")

    return result_payload
