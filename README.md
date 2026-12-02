# ForestWatch

Satellite-based **vegetation-loss monitoring** for the Aravalli range (Delhi NCR). Free Sentinel-2 imagery
-> cloud-masked same-season composites -> NDVI baseline and a bi-temporal U-Net -> seasonal-persistence filter
-> candidate clearing polygons -> API + database -> interactive map with human review.

> Candidates are produced by an algorithm and need visual / field verification. Not an enforcement,
> legal or official forest-accounting tool. Results depend on your labels, region and dates.

## Architecture
    STAC search -> common 10 m grid -> cloud mask (SCL) -> median composites (before / after windows)
        -> [NDVI baseline | U-Net on 13-channel before/after/diff features]
        -> seasonal persistence filter -> small-blob removal -> polygons (GeoJSON, EPSG:4326)
    Next.js + MapLibre  <->  FastAPI  <->  PostgreSQL (Alembic)      jobs: Redis + RQ worker

## Layout
    configs/aravalli.yaml        all thresholds, windows, split, model settings
    src/forestwatch/             data/ preprocess/ change/ models/ eval/ labels/ pipeline.py synthetic.py
    scripts/                     demo_synthetic, search_scenes, build_stacks, make_labels,
                                 run_baseline, train_unet, evaluate, predict
    backend/app/                 FastAPI (main), SQLAlchemy models, RQ worker;  backend/alembic/ migrations
    frontend/                    Next.js (app router) + MapLibre
    tests/                       test_phase1, test_phase2 (numpy) | test_torch, test_api (skipped if deps missing)
    docker-compose.yml  Dockerfile.api  Makefile  .github/workflows/ci.yml

## 1. Install and verify (offline, ~10 min)
    python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
    pip install -e ".[dev]"
    pytest                                  # 20 pass (torch/api tests skip until you install those extras)
    python scripts/demo_synthetic.py        # writes outputs/phase1_demo.png

## 2. Real data
    pip install -e ".[geo]"
    # review the study-area bbox and date windows in configs/aravalli.yaml
    python scripts/search_scenes.py         # refresh catalogs with preserved STAC item properties
    # first run a one-scene trial in an isolated output folder
    python scripts/build_stacks.py --window before --date 2022-10-16 --limit 1 --out-root data/stacks_test
    # inspect the stack JSON sidecar and reflectance values before the full build
    python scripts/build_stacks.py          # stacks -> data/stacks/{before,after}/
    python scripts/run_baseline.py          # baseline change map (+ scores if labels exist)
    # prepare vegetation-loss polygons as GeoJSON with a Python geospatial workflow or annotation tool
    python scripts/make_labels.py data/labels/my_polygons.geojson
    python scripts/evaluate.py              # frozen TEST blocks: baseline +/- seasonal filter (+ U-Net)

### Independent annotation sampling
After the before/after stacks are built, create an auditable prediction run and preserve its rasters:

    python scripts/predict.py --method baseline

The command prints a unique run directory under `outputs/runs/<run_id>/`. Use that exact path to prepare a blinded review batch:

    python scripts/prepare_independent_review.py --run-dir outputs/runs/<run_id> --seed 42

The default targets are 30 detected components in each of three within-run NDVI-drop tertiles, plus 30 random valid pixels outside the final detector mask. A 300 m minimum spacing is enforced against the existing `review_v2.csv` locations and within the new batch. If the available population or spacing constraints prevent the full target, the script records the actual counts and warns; do not silently treat a shortfall as a full sample.

Outputs are written to `outputs/independent_review/<run_id>/`:

- `independent_review_blind.csv`: reviewer sheet with coordinates, location links, acquisition dates and evidence-chip paths; it omits the old verdicts, detector score and sampling stratum.
- `independent_annotation_protocol.md`: defines the vegetation-loss-specific `y` / `n` / `?` target, change types, confidence and evidence requirements.
- `independent_review_master.csv`: audit sheet with sampling strata, raw NDVI-drop values and pixel/component metadata.
- `sampling_manifest.json`: seed, input hash, sample counts, spatial-spacing rule and limitations.
- `evidence/*.png`: before/after Sentinel-2 false-colour chips (SWIR2/NIR/red) around each sampled location; the derived NDVI score is not shown to the reviewer.

The non-detection samples are valid pixels outside the final detector mask, not verified negative labels. The detected strata are relative tertiles for that prediction run, not fixed thresholds. False-colour chips are screening aids, not true-colour imagery or field truth; reviewers should inspect the dated source satellite imagery in GIS before assigning a vegetation-loss verdict. Preserve the blind sheet and master sheet separately, and do not expose the master sheet to the independent reviewer.

### Label quality
The label rasterizer accepts GeoJSON polygons. Keep annotation provenance documented,
do not derive ground-truth labels from the model's own predictions, and maintain the
spatial train/validation/test split.

## 3. Train the U-Net (needs reviewed labels)
    pip install -e ".[ml]"                  # torch; use a GPU or free Colab/Kaggle for speed
    python scripts/train_unet.py            # saves models/unet_change.pt + learning-curve CSV
    python scripts/evaluate.py              # now includes U-Net rows
    python scripts/predict.py --method unet # outputs/change_events.geojson

## 4. Backend + map
Quick local run, no Docker/Redis (jobs run inline):
    pip install -e ".[api]"
    export SYNC_JOBS=1 AUTO_CREATE_TABLES=1          # Windows: set VAR=1
    cd backend && uvicorn app.main:app --reload --port 8000     # docs at http://localhost:8000/docs
    cd frontend && cp .env.local.example .env.local && npm install && npm run dev   # http://localhost:3000

Full stack (Postgres + Redis + worker + web):
    docker compose up --build               # api runs `alembic upgrade head` on start
    # U-Net inside Docker needs torch:  docker compose build --build-arg INSTALL_TORCH=1 api worker
    # Needs data/stacks/{before,after}/*.npz on the host first.

## Method notes
- Same-season windows (e.g. Oct-Dec of two years) reduce seasonal leaf-drop confounding.
- Duplicate processing versions are filtered before download; the highest version is retained.
- Reflectance calibration preserves the Earth Search BOA flag and raster scale/offset metadata,
  then records the selected rule per band in each stack's JSON sidecar.
- In auto mode, only `earthsearch:boa_offset_applied=true` is accepted: the asset scale is
  applied with no additional offset. A false or missing flag is rejected as ambiguous; raster
  scale/offset and acquisition date alone are not treated as proof of the correct correction.
- For ambiguous scenes, validate the original Sentinel-2 product metadata independently before
  setting `reflectance.boa_add_offset` in the config or selecting an explicit non-auto mode.
  The explicit override is recorded in the stack sidecar; it is not an automatic fallback.
- Exact-zero red share is retained as a diagnostic only. It does not validate or select calibration.
- Split: contiguous groups of blocks (+ buffer) per train/val/test. Scattered random blocks plus a buffer
  left almost no training data (see tests/test_phase2.py).
- Baseline "confidence" is a heuristic NDVI-drop score; U-Net confidence is the mean model probability.
  Neither is a calibrated probability.
- Polygons ignore interior holes; contours follow pixel edges approximately (areas use pixel counts).

## Status: what has and has not been run
| Part | Status |
|---|---|
| Masking, composites, splits, baseline, seasonal filter, vectorizer, tiling, metrics, label rasteriser, end-to-end pipeline on synthetic stacks | Unit/integration tested (20 tests) |
| STAC search, scene download/reprojection (rasterio) | Written, NOT run (needs network) |
| U-Net, training loop, checkpoint loading | Written, NOT run (torch not installed where this was built); `tests/test_torch.py` will check it |
| FastAPI, SQLAlchemy, worker, Alembic migration | Written, NOT run; `tests/test_api.py` will check API + worker once deps are installed |
| Docker Compose, Dockerfile, Next.js frontend | Written, NOT built or run |
Run `pytest` after `pip install -e ".[dev,api,ml]"` to exercise the untested Python parts. Expect to fix small
issues on the first real run: paste errors and iterate.

## Verify before relying on
- Study-area bbox and whether it represents the intended Aravalli area.
- STAC catalog URL, asset names (red/nir/swir22/scl), processing metadata and reflectance calibration.
- Real imagery quality, acquisition coverage, label provenance and independent evaluation.
- Data licences and terms, basemap tile usage policy, and deployed package versions.

## Next steps
Before/after image slider, PostGIS geometry column, Sentinel-1 fusion (optional), model calibration,
comparison against public alert products, spatial cross-validation across more regions.
