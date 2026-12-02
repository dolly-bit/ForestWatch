"""Run a method on the stacks and export GeoJSON candidate clearings (EPSG:4326).
Each run gets its own folder outputs/runs/<run_id>/ with the config used and a manifest (nothing is overwritten).
The run also preserves score, raw NDVI-drop and validity rasters for reproducible review sampling."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np

from forestwatch.config import load_config
from forestwatch.pipeline import run_pipeline
from forestwatch.audit import new_run_id, write_run_manifest

ROOT = Path(__file__).resolve().parents[1]
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--method", choices=["baseline", "unet"], default="baseline")
ap.add_argument("--no-seasonal", action="store_true")
args = ap.parse_args()

cfg_path = ROOT / "configs" / "aravalli.yaml"
cfg = load_config(cfg_path)
res = run_pipeline(
    cfg,
    ROOT,
    args.method,
    seasonal=False if args.no_seasonal else None,
    return_windows=True,
)
run_id = new_run_id(cfg_path)
before, after = res["windows"]
valid = np.asarray(res["valid"], dtype=bool)
ndvi_drop = np.where(valid, before["ndvi"] - after["ndvi"], np.nan).astype("float32")

out = write_run_manifest(
    ROOT,
    cfg_path,
    run_id,
    {
        "method": args.method,
        "seasonal": res["seasonal"],
        "n_candidates": len(res["features"]),
        "saved_rasters": [
            "change_mask.npy",
            "valid_mask.npy",
            "ndvi_drop.npy",
            "model_score.npy",
            "before_ndvi.npy",
            "after_ndvi.npy",
            "before_red.npy",
            "before_nir.npy",
            "before_swir22.npy",
            "after_red.npy",
            "after_nir.npy",
            "after_swir22.npy",
        ],
    },
)
(out / "change_events.geojson").write_text(
    json.dumps({"type": "FeatureCollection", "features": res["features"]}),
    encoding="utf-8",
)
np.save(out / "change_mask.npy", np.asarray(res["mask"], dtype=bool))
np.save(out / "valid_mask.npy", valid)
np.save(out / "ndvi_drop.npy", ndvi_drop)
np.save(out / "model_score.npy", np.asarray(res["score"], dtype="float32"))
np.save(out / "before_ndvi.npy", np.asarray(before["ndvi"], dtype="float32"))
np.save(out / "after_ndvi.npy", np.asarray(after["ndvi"], dtype="float32"))
for window_name, window in (("before", before), ("after", after)):
    for band in ("red", "nir", "swir22"):
        np.save(out / f"{window_name}_{band}.npy", np.asarray(window[band], dtype="float32"))

meta = res["meta"]
raster_metadata = {
    "crs": meta["crs"],
    "transform": [float(value) for value in meta["transform"]],
    "width": int(meta["width"]),
    "height": int(meta["height"]),
    "shape": [int(valid.shape[0]), int(valid.shape[1])],
    "resolution_m": float(cfg["region"]["resolution_m"]),
    "ndvi_drop_definition": "median before-window NDVI minus median after-window NDVI",
    "validity_definition": "jointly valid before and after median composites",
    "mask_definition": "final detector mask after seasonal filtering and configured exclusions",
}
(out / "raster_metadata.json").write_text(
    json.dumps(raster_metadata, indent=2, sort_keys=True),
    encoding="utf-8",
)

print(
    f"{len(res['features'])} candidate clearings, "
    f"{sum(f['properties']['area_ha'] for f in res['features']):.1f} ha "
    f"(method={res['method']}, seasonal={res['seasonal']})\n"
    f"Run {run_id} saved in {out}"
)
