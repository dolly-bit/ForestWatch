"""Spatial block splits with symmetric buffers and frozen U-Net split artifacts.

Random patch splits leak information because neighbouring patches look alike.
Blocks are assigned to train / validation / test; blocks within the configured
buffer distance of a different split are excluded from every split.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy import ndimage

TRAIN, VAL, TEST, BUFFER = 0, 1, 2, -1
SPLIT_ARTIFACT_VERSION = 1


def block_shape(h: int, w: int, block: int):
    if h <= 0 or w <= 0 or block <= 0:
        raise ValueError("Image dimensions and block size must be positive")
    return math.ceil(h / block), math.ceil(w / block)


def assign_block_splits(n_rows: int, n_cols: int, fractions=(0.6, 0.2, 0.2), seed: int = 42,
                        buffer: int = 1, group: int = 1) -> np.ndarray:
    """Legacy Phase 1 manifest split: buffer training blocks from validation/test.

    Kept stable because the Phase 1 reference manifest depends on these exact
    assignments. New U-Net splits use assign_symmetric_block_splits instead.
    """
    if n_rows <= 0 or n_cols <= 0 or group <= 0 or buffer < 0:
        raise ValueError("Grid dimensions/group must be positive and buffer non-negative")
    if len(fractions) != 3 or any(float(x) < 0 for x in fractions):
        raise ValueError("fractions must contain three non-negative values")
    if not np.isclose(sum(fractions), 1.0):
        raise ValueError("train/validation/test fractions must sum to 1")
    g_rows, g_cols = -(-n_rows // group), -(-n_cols // group)
    n = g_rows * g_cols
    if n < 3:
        raise ValueError("Need at least 3 groups (train/val/test): use a smaller block_size_px or group_blocks")
    rng = np.random.default_rng(seed)
    order = rng.permutation(n)
    n_val = max(1, round(fractions[1] * n))
    n_test = max(1, round(fractions[2] * n))
    if n_val + n_test >= n:
        raise ValueError("Fractions leave no groups for training")
    labels = np.full(n, TRAIN, dtype=np.int8)
    labels[order[:n_test]] = TEST
    labels[order[n_test:n_test + n_val]] = VAL
    grid = np.kron(labels.reshape(g_rows, g_cols),
                   np.ones((group, group), dtype=np.int8))[:n_rows, :n_cols]
    if buffer > 0:
        non_train = grid != TRAIN
        near = ndimage.maximum_filter(non_train.astype(np.uint8), size=2 * buffer + 1) > 0
        grid = grid.copy()
        grid[(grid == TRAIN) & near] = BUFFER
    return grid


def assign_symmetric_block_splits(n_rows: int, n_cols: int, fractions=(0.6, 0.2, 0.2), seed: int = 42,
                                  buffer: int = 1, group: int = 1) -> np.ndarray:
    """Assign blocks and remove blocks within buffer distance of any other split."""
    raw = assign_block_splits(n_rows, n_cols, fractions, seed, buffer=0, group=group)
    if buffer == 0:
        return raw
    result = raw.copy()
    size = 2 * buffer + 1
    for split_id in (TRAIN, VAL, TEST):
        other = (raw != split_id).astype(np.uint8)
        near_other = ndimage.maximum_filter(other, size=size, mode="constant", cval=0) > 0
        result[(raw == split_id) & near_other] = BUFFER
    return result


def pixel_split_map(h: int, w: int, block: int, grid: np.ndarray) -> np.ndarray:
    """Expand the block grid to a per-pixel split map of shape (h, w)."""
    full = np.kron(grid, np.ones((block, block), dtype=np.int8))
    return full[:h, :w]


def block_id_map(h: int, w: int, block: int) -> np.ndarray:
    n_rows, n_cols = block_shape(h, w, block)
    rows = np.arange(h) // block
    cols = np.arange(w) // block
    return (rows[:, None] * n_cols + cols[None, :]).astype(np.int32)


def check_no_leakage(grid: np.ndarray, buffer: int = 1) -> bool:
    """Legacy Phase 1 check: no TRAIN block is within buffer distance of VAL/TEST."""
    if buffer < 0:
        raise ValueError("buffer must be non-negative")
    train = grid == TRAIN
    other = (grid == VAL) | (grid == TEST)
    near_other = ndimage.maximum_filter(other.astype(np.uint8), size=2 * buffer + 1,
                                        mode="constant", cval=0) > 0
    return not bool(np.any(train & near_other))


def check_all_splits_separated(grid: np.ndarray, buffer: int = 1) -> bool:
    """True only when every pair of distinct retained splits is separated."""
    if buffer < 0:
        raise ValueError("buffer must be non-negative")
    masks = {split_id: grid == split_id for split_id in (TRAIN, VAL, TEST)}
    size = 2 * buffer + 1
    for split_id, mask in masks.items():
        for other_id, other_mask in masks.items():
            if split_id == other_id or not mask.any() or not other_mask.any():
                continue
            near_other = ndimage.maximum_filter(other_mask.astype(np.uint8), size=size,
                                                mode="constant", cval=0) > 0
            if np.any(mask & near_other):
                return False
    return True


def _split_spec(cfg: dict, shape: tuple[int, int]) -> dict:
    s = cfg["split"]
    return {
        "artifact_version": SPLIT_ARTIFACT_VERSION,
        "shape": [int(shape[0]), int(shape[1])],
        "block_size_px": int(s["block_size_px"]),
        "group_blocks": int(s.get("group_blocks", 1)),
        "fractions": [float(x) for x in s["fractions"]],
        "buffer_blocks": int(s["buffer_blocks"]),
        "seed": int(s["seed"]),
        "buffer_policy": "symmetric_all_splits_chebyshev",
    }


def _sha256_array(array: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest()


def load_or_create_split_maps(root, cfg: dict, shape: tuple[int, int]):
    """Load the frozen U-Net split, or create it once and persist it under data/splits.

    Existing artifacts are never silently regenerated. A changed grid shape or
    split configuration raises an error; intentionally create a new dataset
    version by archiving/removing both artifact files yourself.
    """
    root = Path(root)
    out = root / "data" / "splits"
    out.mkdir(parents=True, exist_ok=True)
    npz_path = out / "unet_split_v1.npz"
    json_path = out / "unet_split_v1.json"
    spec = _split_spec(cfg, shape)
    spec_hash = hashlib.sha256(json.dumps(spec, sort_keys=True).encode("utf-8")).hexdigest()

    if npz_path.exists() != json_path.exists():
        raise RuntimeError("Incomplete frozen U-Net split artifact: both unet_split_v1.npz and .json must exist")
    if npz_path.exists():
        metadata = json.loads(json_path.read_text(encoding="utf-8"))
        if metadata.get("spec_sha256") != spec_hash or metadata.get("spec") != spec:
            raise RuntimeError(
                "Frozen U-Net split does not match the current image shape/config. "
                "Do not overwrite it silently; archive both unet_split_v1 files before creating a new dataset version."
            )
        with np.load(npz_path, allow_pickle=False) as data:
            split = data["split"]
            block_ids = data["block_ids"]
        if split.shape != tuple(shape) or block_ids.shape != tuple(shape):
            raise RuntimeError("Frozen U-Net split artifact has an unexpected array shape")
        if _sha256_array(split) != metadata.get("split_sha256"):
            raise RuntimeError("Frozen U-Net split checksum mismatch; artifact may be corrupted")
        if _sha256_array(block_ids) != metadata.get("block_ids_sha256"):
            raise RuntimeError("Frozen U-Net block-id checksum mismatch; artifact may be corrupted")
        return split, block_ids

    s = cfg["split"]
    grid = assign_symmetric_block_splits(*block_shape(*shape, s["block_size_px"]), tuple(s["fractions"]),
                                         s["seed"], s["buffer_blocks"], s.get("group_blocks", 1))
    if not check_all_splits_separated(grid, s["buffer_blocks"]):
        raise RuntimeError("Generated split failed the all-pairs spatial leakage check")
    missing = [name for split_id, name in ((TRAIN, "train"), (VAL, "validation"), (TEST, "test"))
               if not np.any(grid == split_id)]
    if missing:
        raise RuntimeError(
            "Spatial buffering removed every block from: " + ", ".join(missing) +
            ". Increase group_blocks, enlarge the study area, or reduce buffer_blocks; "
            "do not train/evaluate with an empty split."
        )
    split = pixel_split_map(*shape, s["block_size_px"], grid)
    block_ids = block_id_map(*shape, s["block_size_px"])
    metadata = {
        "spec": spec,
        "spec_sha256": spec_hash,
        "split_sha256": _sha256_array(split),
        "block_ids_sha256": _sha256_array(block_ids),
        "blocks_per_split": {str(k): int((grid == k).sum()) for k in (TRAIN, VAL, TEST, BUFFER)},
        "note": "This is the frozen U-Net pixel split. Keep both files with the dataset version.",
    }

    tmp_npz = npz_path.with_suffix(".npz.tmp")
    with tmp_npz.open("wb") as handle:
        np.savez_compressed(handle, split=split, block_ids=block_ids)
    tmp_json = json_path.with_suffix(".json.tmp")
    tmp_json.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp_npz.replace(npz_path)
    tmp_json.replace(json_path)
    return split, block_ids
