"""Reusable spatially thinned sampling for blinded ForestWatch review."""
from __future__ import annotations

import csv
import hashlib
from pathlib import Path

import numpy as np
from pyproj import CRS, Transformer
from scipy import ndimage


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pixel_to_map(row: float, col: float, transform: list[float]) -> tuple[float, float]:
    a, b, c, d, e, f = map(float, transform)
    col_c, row_c = col + 0.5, row + 0.5
    return a * col_c + b * row_c + c, d * col_c + e * row_c + f


def read_prior_points(path: Path, to_projected: Transformer) -> list[tuple[float, float]]:
    path = Path(path)
    if not path.exists():
        return []
    points = []
    with path.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            try:
                lat, lon = float(row["lat"]), float(row["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            if np.isfinite(lat) and np.isfinite(lon):
                x, y = to_projected.transform(lon, lat)
                points.append((float(x), float(y)))
    return points


def _far_enough(x: float, y: float, selected: list[tuple[float, float]],
                min_distance_m: float) -> bool:
    if not selected:
        return True
    points = np.asarray(selected, dtype=float)
    distances_squared = (points[:, 0] - x) ** 2 + (points[:, 1] - y) ** 2
    return bool(np.all(distances_squared >= min_distance_m ** 2))


def _component_centres(mask: np.ndarray, ndvi_drop: np.ndarray) -> list[dict]:
    labels, _ = ndimage.label(mask, structure=np.ones((3, 3), dtype=np.uint8))
    components = []
    for component_id, slc in enumerate(ndimage.find_objects(labels), start=1):
        if slc is None:
            continue
        local = labels[slc] == component_id
        values = ndvi_drop[slc][local]
        values = values[np.isfinite(values)]
        if values.size == 0:
            continue
        local_rows, local_cols = np.nonzero(local)
        components.append({
            "component_id": component_id,
            "row": float(local_rows.mean() + slc[0].start),
            "col": float(local_cols.mean() + slc[1].start),
            "mean_ndvi_drop": float(values.mean()),
            "pixel_count": int(local.sum()),
        })
    return components


def prepare_samples(valid: np.ndarray, detected: np.ndarray, ndvi_drop: np.ndarray,
                    transform: list[float], crs: str, prior_points: list[tuple[float, float]],
                    n_per_detected_stratum: int = 30, n_nondetection: int = 30,
                    min_distance_m: float = 300.0, seed: int = 42) -> list[dict]:
    """Sample detected components by NDVI-drop tertile plus random valid non-detections.

    Detected sample units are connected-component centroids. Non-detection
    sample units are valid pixels outside the final detector mask. Quotas are
    targets; spatial or population shortfalls are returned to the caller.
    """
    valid = np.asarray(valid, dtype=bool)
    detected = np.asarray(detected, dtype=bool)
    ndvi_drop = np.asarray(ndvi_drop, dtype=float)
    if valid.ndim != 2 or detected.shape != valid.shape or ndvi_drop.shape != valid.shape:
        raise ValueError("valid, detected and ndvi_drop must be same-shape 2-D arrays")
    if not np.any(valid):
        raise ValueError("The run contains no valid pixels")
    if np.any(detected & ~valid):
        raise ValueError("Detected pixels must be a subset of valid pixels")
    if n_per_detected_stratum < 0 or n_nondetection < 0 or min_distance_m < 0:
        raise ValueError("sample sizes and minimum distance must be non-negative")

    projected_crs = CRS.from_user_input(crs)
    if not projected_crs.is_projected:
        raise ValueError(f"Sampling CRS must be projected, got {crs}")
    unit_factors = [axis.unit_conversion_factor for axis in projected_crs.axis_info[:2]]
    if len(unit_factors) < 2 or not all(np.isclose(factor, 1.0) for factor in unit_factors):
        raise ValueError(f"Sampling CRS must use metres, got {crs}")

    to_wgs84 = Transformer.from_crs(projected_crs, "EPSG:4326", always_xy=True)
    selected_xy = list(prior_points)
    rng = np.random.default_rng(seed)
    components = _component_centres(detected, ndvi_drop)
    components.sort(key=lambda item: (item["mean_ndvi_drop"], item["component_id"]))
    strata = np.array_split(np.asarray(components, dtype=object), 3)
    stratum_names = (
        "detected_low_ndvi_drop",
        "detected_medium_ndvi_drop",
        "detected_high_ndvi_drop",
    )
    samples: list[dict] = []

    for name, group in zip(stratum_names, strata):
        if len(group) == 0 or n_per_detected_stratum == 0:
            continue
        accepted = 0
        for idx in rng.permutation(len(group)):
            component = group[int(idx)]
            x, y = pixel_to_map(component["row"], component["col"], transform)
            if not _far_enough(x, y, selected_xy, min_distance_m):
                continue
            lon, lat = to_wgs84.transform(x, y)
            samples.append({
                "sampling_stratum": name,
                "sample_source": "detected_component",
                "component_id": component["component_id"],
                "row": component["row"],
                "col": component["col"],
                "x_projected": x,
                "y_projected": y,
                "lat": float(lat),
                "lon": float(lon),
                "mean_ndvi_drop": component["mean_ndvi_drop"],
                "pixel_count": component["pixel_count"],
            })
            selected_xy.append((x, y))
            accepted += 1
            if accepted >= n_per_detected_stratum:
                break

    eligible_rows, eligible_cols = np.nonzero(valid & ~detected & np.isfinite(ndvi_drop))
    if n_nondetection and len(eligible_rows):
        pool_size = min(len(eligible_rows), max(100_000, n_nondetection * 2_000))
        pool_idx = rng.choice(len(eligible_rows), size=pool_size, replace=False)
        rng.shuffle(pool_idx)
        accepted = 0
        for idx in pool_idx:
            row, col = int(eligible_rows[idx]), int(eligible_cols[idx])
            x, y = pixel_to_map(row, col, transform)
            if not _far_enough(x, y, selected_xy, min_distance_m):
                continue
            lon, lat = to_wgs84.transform(x, y)
            samples.append({
                "sampling_stratum": "valid_non_detection_random",
                "sample_source": "valid_pixel_outside_final_mask",
                "component_id": "",
                "row": row,
                "col": col,
                "x_projected": x,
                "y_projected": y,
                "lat": float(lat),
                "lon": float(lon),
                "mean_ndvi_drop": float(ndvi_drop[row, col]),
                "pixel_count": 1,
            })
            selected_xy.append((x, y))
            accepted += 1
            if accepted >= n_nondetection:
                break

    order = rng.permutation(len(samples))
    return [samples[int(i)] for i in order]
