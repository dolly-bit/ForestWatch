"""Prepare a blinded, spatially thinned independent-review sample from a prediction run."""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from forestwatch.sampling.independent_review import (  # noqa: E402
    prepare_samples,
    read_prior_points,
    sha256_file,
)

DEFAULT_REVIEW = ROOT / "data" / "labels" / "review_v2.csv"


def _write_evidence_chip(path: Path, row: float, col: float, valid: np.ndarray,
                         before_bands: dict[str, np.ndarray],
                         after_bands: dict[str, np.ndarray],
                         half_size: int = 32) -> None:
    center_row, center_col = int(round(row)), int(round(col))
    r0, r1 = max(0, center_row - half_size), min(valid.shape[0], center_row + half_size)
    c0, c1 = max(0, center_col - half_size), min(valid.shape[1], center_col + half_size)

    # Sentinel-2 false colour composite: SWIR2, NIR, red (B12, B8, B4).
    # This shows source reflectance bands rather than the derived NDVI score.
    fig, axes = plt.subplots(1, 2, figsize=(8, 4), constrained_layout=True)
    for axis, bands, title in (
        (axes[0], before_bands, "Before period — SWIR2 / NIR / red"),
        (axes[1], after_bands, "After period — SWIR2 / NIR / red"),
    ):
        rgb = np.stack([
            bands["swir22"][r0:r1, c0:c1],
            bands["nir"][r0:r1, c0:c1],
            bands["red"][r0:r1, c0:c1],
        ], axis=-1)
        rgb = np.clip(np.nan_to_num(rgb, nan=0.0, posinf=0.0, neginf=0.0) / 0.35, 0, 1)
        rgb[~valid[r0:r1, c0:c1]] = 0
        axis.imshow(rgb)
        axis.set_title(title, fontsize=9)
        axis.set_axis_off()
    fig.suptitle(
        "Sentinel-2 false-colour composite — verify with dated source imagery in GIS",
        fontsize=10,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=120)
    plt.close(fig)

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
    required = (
        "change_mask.npy", "valid_mask.npy", "ndvi_drop.npy",
        "before_ndvi.npy", "after_ndvi.npy", "raster_metadata.json", "manifest.json",
        "before_red.npy", "before_nir.npy", "before_swir22.npy",
        "after_red.npy", "after_nir.npy", "after_swir22.npy",
    )
    missing = [name for name in required if not (run_dir / name).is_file()]
    if missing:
        parser.error(
            f"run directory is missing {missing}; rerun scripts/predict.py "
            "after updating it"
        )

    metadata = json.loads((run_dir / "raster_metadata.json").read_text(encoding="utf-8"))
    run_manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    valid = np.load(run_dir / "valid_mask.npy").astype(bool)
    detected = np.load(run_dir / "change_mask.npy").astype(bool)
    ndvi_drop = np.load(run_dir / "ndvi_drop.npy")
    before_ndvi = np.load(run_dir / "before_ndvi.npy")
    after_ndvi = np.load(run_dir / "after_ndvi.npy")
    before_bands = {band: np.load(run_dir / f"before_{band}.npy") for band in ("red", "nir", "swir22")}
    after_bands = {band: np.load(run_dir / f"after_{band}.npy") for band in ("red", "nir", "swir22")}
    if valid.shape != tuple(metadata["shape"]):
        parser.error("valid-mask shape does not match raster_metadata.json")
    if any(array.shape != valid.shape for array in
           (detected, ndvi_drop, before_ndvi, after_ndvi, *before_bands.values(), *after_bands.values())):
        parser.error("prediction rasters do not share the declared grid")

    to_projected = Transformer.from_crs("EPSG:4326", metadata["crs"], always_xy=True)
    prior_points = read_prior_points(args.existing_review, to_projected)
    samples = prepare_samples(
        valid,
        detected,
        ndvi_drop,
        metadata["transform"],
        metadata["crs"],
        prior_points,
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
    protocol_path = out_dir / "independent_annotation_protocol.md"
    if any(path.exists() for path in (master_path, blind_path, manifest_path, protocol_path)):
        parser.error(f"refusing to overwrite existing review outputs in {out_dir}")

    scenes = run_manifest.get("scenes", [])
    before_dates = ";".join(sorted({
        scene.get("date", "") for scene in scenes
        if scene.get("window") == "before" and scene.get("date")
    }))
    after_dates = ";".join(sorted({
        scene.get("date", "") for scene in scenes
        if scene.get("window") == "after" and scene.get("date")
    }))
    evidence_dir = out_dir / "evidence"
    for index, sample in enumerate(samples, start=1):
        sample["sample_id"] = f"FW-{index:04d}"
        sample["maps_link"] = (
            f"https://www.google.com/maps?q={sample['lat']:.6f},"
            f"{sample['lon']:.6f}&t=k&z=18"
        )
        sample["run_id"] = run_manifest.get("run_id", run_dir.name)
        sample["before_scene_dates"] = before_dates
        sample["after_scene_dates"] = after_dates
        evidence_path = evidence_dir / f"{sample['sample_id']}.png"
        _write_evidence_chip(
            evidence_path, sample["row"], sample["col"], valid,
            before_bands, after_bands,
        )
        sample["evidence_file"] = str(evidence_path.relative_to(out_dir)).replace("\\", "/")

    master_fields = [
        "sample_id", "sampling_stratum", "sample_source", "component_id",
        "row", "col", "lat", "lon", "x_projected", "y_projected",
        "mean_ndvi_drop", "pixel_count", "maps_link", "run_id",
        "before_scene_dates", "after_scene_dates", "evidence_file",
    ]
    blind_fields = [
        "sample_id", "lat", "lon", "maps_link", "before_scene_dates",
        "after_scene_dates", "evidence_file", "reviewer", "review_date",
        "verdict", "change_type", "landcover_class", "confidence",
        "evidence_source", "evidence_date", "notes",
    ]
    _write_csv(master_path, samples, master_fields)
    _write_csv(blind_path, samples, blind_fields)
    shutil.copyfile(ROOT / "docs" / "independent_annotation_protocol.md", protocol_path)

    counts: dict[str, int] = {}
    for sample in samples:
        counts[sample["sampling_stratum"]] = counts.get(sample["sampling_stratum"], 0) + 1
    sampling_manifest = {
        "run_id": run_manifest.get("run_id", run_dir.name),
        "run_directory": str(run_dir),
        "prediction_commit": run_manifest.get("git", {}).get("commit"),
        "seed": args.seed,
        "requested_per_detected_stratum": args.n_per_stratum,
        "requested_nondetections": args.n_nondetection,
        "minimum_distance_m": args.min_distance_m,
        "prior_review_file": str(args.existing_review.resolve()),
        "prior_review_sha256": (
            sha256_file(args.existing_review) if args.existing_review.exists() else None
        ),
        "sampling_frame": (
            "detected connected components plus finite, valid pixels "
            "outside the final detector mask"
        ),
        "detected_strata": (
            "tertiles of component mean raw NDVI drop, ranked within this prediction run"
        ),
        "non_detection_definition": (
            "valid pixel outside final change mask; not a verified negative label"
        ),
        "sample_counts": counts,
        "total_sampled": len(samples),
        "target_total": 3 * args.n_per_stratum + args.n_nondetection,
        "target_met": len(samples) == 3 * args.n_per_stratum + args.n_nondetection,
        "master_csv": master_path.name,
        "blind_csv": blind_path.name,
        "annotation_protocol": protocol_path.name,
        "master_sha256": sha256_file(master_path),
        "blind_sha256": sha256_file(blind_path),
        "limitations": [
            "Detected strata are relative tertiles of this run, not fixed NDVI thresholds.",
            "Non-detections are sampled valid pixels outside the final mask, not field-verified negatives.",
            "False-colour chips are screening aids, not true-colour imagery or field-verified evidence.",
            "Reviewers should inspect original dated satellite imagery in GIS before assigning a vegetation-loss verdict.",
            "Sampling is spatially thinned against existing reviewed coordinates and within this batch.",
        ],
    }
    manifest_path.write_text(
        json.dumps(sampling_manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    print(f"Created {len(samples)} blinded review locations in {out_dir}")
    print("Strata: " + json.dumps(counts, sort_keys=True))
    if not sampling_manifest["target_met"]:
        print("WARNING: requested sample size was not reached; inspect sampling_manifest.json")
    print(f"Blind sheet: {blind_path}")
    print(f"Master audit: {master_path}")
    print(f"Sentinel-2 false-colour chips: {evidence_dir}")
    print(f"Reviewer protocol: {protocol_path}")


if __name__ == "__main__":
    main()
