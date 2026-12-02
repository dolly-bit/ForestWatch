"""Prepare a blinded, spatially thinned independent-review sample from a prediction run.

The master file retains sampling strata and detector scores for audit. The blind
file deliberately omits them so reviewers cannot see model confidence or prior
review decisions.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from pyproj import CRS, Transformer
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REVIEW = ROOT / "data" / "labels" / "review_v2.csv"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pixel_to_map(row: float, col: float, transform: list[float]) -> tuple[float, float]:
    a, b, c, d, e, f = map(float, transform)
    col_c, row_c = col + 0.5, row + 0.5
    return a * col_c + b * row_c + c, d * col_c + e * row_c + f


def _map_to_pixel(x: float, y: float, transform: list[float]) -> tuple[float, float]:
    a, b, c, d, e, f = map(float, transform)
    col_c, row_c = np.linalg.solve(
        np.array([[a, b], [d, e]], dtype=float),
        np.array([x - c, y - f], dtype=float),
    )
    return float(row_c - 0.5), float(col_c - 0.5)


def _read_prior_points(path: Path, to_projected: Transformer) -> list[tuple[float, float]]:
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
    return bool(np.all((points[:, 0] - x) ** 2 + (points[:, 1] - y) ** 2
                       >= min_distance_m ** 2))


def _component_centres(mask: np.ndarray, ndvi_drop: np.ndarray) -> list[dict]:
    labels, count = ndimage.label(mask, structure=np.ones((3, 3), dtype=np.uint8))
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
        row = float(local_rows.mean() + slc[0].start)
        col = float(local_cols.mean() + slc[1].start)
        components.append({
            "component_id": component_id,
            "row": row,
            "col": col,
            "mean_ndvi_drop": float(values.mean()),
            "pixel_count": int(local.sum()),
        })
    return components


def prepare_samples(valid: np.ndarray, detected: np.ndarray, ndvi_drop: np.ndarray,
                    transform: list[float], crs: str, prior_points: list[tuple[float, float]],
                    n_per_detected_stratum: int = 30, n_nondetection: int = 30,
                    min_distance_m: float = 300.0, seed: int = 42) -> list[dict]:
    """Sample detected components by NDVI-drop tertile plus random valid non-detections.

    Sampling is at the component-centroid level for detections and at a valid
    pixel location for non-detections. Quotas are targets: shortfalls are
    recorded rather than silently replaced with spatially clustered points.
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
    stratum_names = ("detected_low_ndvi_drop", "detected_medium_ndvi_drop",
                     "detected_high_ndvi_drop")
    samples: list[dict] = []

    for name, group in zip(stratum_names, strata):
        if len(group) == 0:
            continue
        order = rng.permutation(len(group))
        accepted = 0
        for idx in order:
            component = group[int(idx)]
            x, y = _pixel_to_map(component["row"], component["col"], transform)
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

    # A non-detection is a valid pixel outside the final detector mask. Random
    # sampling is from the full eligible population, not from the old shortlist.
    eligible_rows, eligible_cols = np.nonzero(valid & ~detected & np.isfinite(ndvi_drop))
    if n_nondetection and len(eligible_rows):
        pool_size = min(len(eligible_rows), max(100_000, n_nondetection * 2_000))
        pool_idx = rng.choice(len(eligible_rows), size=pool_size, replace=False)
        rng.shuffle(pool_idx)
        accepted = 0
        for idx in pool_idx:
            row, col = int(eligible_rows[idx]), int(eligible_cols[idx])
            x, y = _pixel_to_map(row, col, transform)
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

    # Shuffle the reviewer sheet so rows do not reveal the sampling stratum.
    order = rng.permutation(len(samples))
    return [samples[int(i)] for i in order]


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True,
                        help="Prediction run directory under outputs/runs/")
    parser.add_argument("--existing-review", type=Path, default=DEFAULT_REVIEW)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--n-per-stratum", type=int, default=30)
    parser.add_argument("--n-nondetection", type=int, default=30)
    parser.add_argument("--min-distance-m", type=float, default=300.0)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    run_dir = Path(args.run_dir).resolve()
    if not run_dir.is_dir():
        parser.error(f"run directory does not exist: {run_dir}")
    required = ("change_mask.npy", "valid_mask.npy", "ndvi_drop.npy",
                "raster_metadata.json", "manifest.json")
    missing = [name for name in required if not (run_dir / name).is_file()]
    if missing:
        parser.error(f"run directory is missing {missing}; rerun scripts/predict.py after updating it")

    metadata = json.loads((run_dir / "raster_metadata.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    valid = np.load(run_dir / "valid_mask.npy").astype(bool)
    detected = np.load(run_dir / "change_mask.npy").astype(bool)
    ndvi_drop = np.load(run_dir / "ndvi_drop.npy")
    if valid.shape != tuple(metadata["shape"]):
        parser.error("valid-mask shape does not match raster_metadata.json")
    to_projected = Transformer.from_crs("EPSG:4326", metadata["crs"], always_xy=True)
    prior_points = _read_prior_points(args.existing_review, to_projected)
    samples = prepare_samples(
        valid, detected, ndvi_drop, metadata["transform"], metadata["crs"], prior_points,
        n_per_detected_stratum=args.n_per_stratum,
        n_nondetection=args.n_nondetection,
        min_distance_m=args.min_distance_m,
        seed=args.seed,
    )

    out_dir = args.out_dir or ROOT / "outputs" / "independent_review" / run_dir.name
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    master_path = out_dir / "independent_review_master.csv"
    blind_path = out_dir / "independent_review_blind.csv"
    manifest_path = out_dir / "sampling_manifest.json"
    if any(path.exists() for path in (master_path, blind_path, manifest_path)):
        parser.error(f"refusing to overwrite existing review outputs in {out_dir}")

    scenes = manifest.get("scenes", [])
    before_dates = ";".join(sorted({s.get("date", "") for s in scenes
                                    if s.get("window") == "before" and s.get("date")}))
    after_dates = ";".join(sorted({s.get("date", "") for s in scenes
                                   if s.get("window") == "after" and s.get("date")}))
    for index, sample in enumerate(samples, start=1):
        sample["sample_id"] = f"FW-{index:04d}"
        sample["maps_link"] = (
            f"https://www.google.com/maps?q={sample['lat']:.6f},{sample['lon']:.6f}&t=k&z=18"
        )
        sample["run_id"] = manifest.get("run_id", run_dir.name)
        sample["before_scene_dates"] = before_dates
        sample["after_scene_dates"] = after_dates

    master_fields = [
        "sample_id", "sampling_stratum", "sample_source", "component_id", "row", "col",
        "lat", "lon", "x_projected", "y_projected", "mean_ndvi_drop", "pixel_count",
        "maps_link", "run_id", "before_scene_dates", "after_scene_dates",
    ]
    blind_fields = [
        "sample_id", "lat", "lon", "maps_link", "before_scene_dates", "after_scene_dates",
        "reviewer", "review_date", "verdict", "change_type", "landcover_class",
        "confidence", "evidence_source", "evidence_date", "notes",
    ]
    _write_csv(master_path, samples, master_fields)
    _write_csv(blind_path, samples, blind_fields)

    counts: dict[str, int] = {}
    for sample in samples:
        counts[sample["sampling_stratum"]] = counts.get(sample["sampling_stratum"], 0) + 1
    sampling_manifest = {
        "run_id": manifest.get("run_id", run_dir.name),
        "run_directory": str(run_dir),
        "prediction_commit": manifest.get("git", {}).get("commit"),
        "seed": args.seed,
        "requested_per_detected_stratum": args.n_per_stratum,
        "requested_nondetections": args.n_nondetection,
        "minimum_distance_m": args.min_distance_m,
        "prior_review_file": str(args.existing_review.resolve()),
        "prior_review_sha256": _sha256(args.existing_review) if args.existing_review.exists() else None,
        "sampling_frame": "detected connected components plus finite, valid pixels outside the final detector mask",
        "detected_strata": "tertiles of component mean raw NDVI drop, ranked within this prediction run",
        "non_detection_definition": "valid pixel outside final change mask; not a verified negative label",
        "sample_counts": counts,
        "total_sampled": len(samples),
        "target_total": 3 * args.n_per_stratum + args.n_nondetection,
        "target_met": len(samples) == 3 * args.n_per_stratum + args.n_nondetection,
        "master_csv": master_path.name,
        "blind_csv": blind_path.name,
        "master_sha256": _sha256(master_path),
        "blind_sha256": _sha256(blind_path),
        "limitations": [
            "The three detected strata are relative tertiles of this run, not fixed NDVI thresholds.",
            "Non-detections are sampled valid pixels outside the final mask, not field-verified negatives.",
            "A reviewer must inspect the before/after evidence and may mark uncertain.",
            "Sampling is spatially thinned against existing reviewed coordinates and within this batch.",
        ],
    }
    manifest_path.write_text(json.dumps(sampling_manifest, indent=2, sort_keys=True), encoding="utf-8")
    print(f"Created {len(samples)} blinded review locations in {out_dir}")
    print("Strata: " + json.dumps(counts, sort_keys=True))
    if not sampling_manifest["target_met"]:
        print("WARNING: requested sample size was not reached; inspect sampling_manifest.json")
    print(f"Blind sheet: {blind_path}")
    print(f"Master audit: {master_path}")


if __name__ == "__main__":
    main()
