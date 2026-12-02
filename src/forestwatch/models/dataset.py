"""Patch sampling that respects the spatial split (numpy core + lazy torch Dataset)."""
from __future__ import annotations
import numpy as np


def _window_sums(ind: np.ndarray, patch: int, stride: int):
    H, W = ind.shape
    ii = np.pad(ind.astype("int64").cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    rows = np.arange(0, H - patch + 1, stride)
    cols = np.arange(0, W - patch + 1, stride)
    R, C = rows[:, None], cols[None, :]
    sums = ii[R + patch, C + patch] - ii[R, C + patch] - ii[R + patch, C] + ii[R, C]
    return rows, cols, sums


def valid_patch_origins(split_map: np.ndarray, split_label: int, patch: int, stride: int,
                        pixel_valid: np.ndarray | None = None):
    """Origins of patches wholly inside split_label and containing valid pixels."""
    rows, cols, sums = _window_sums(split_map == split_label, patch, stride)
    eligible = sums == patch * patch
    if pixel_valid is not None:
        if pixel_valid.shape != split_map.shape:
            raise ValueError("pixel_valid must have the same shape as split_map")
        _, _, valid_sums = _window_sums(pixel_valid.astype(bool), patch, stride)
        eligible &= valid_sums > 0
    rr, cc = np.nonzero(eligible)
    return [(int(rows[i]), int(cols[j])) for i, j in zip(rr, cc)]


def patch_positive_fraction(labels: np.ndarray, origins, patch: int,
                            pixel_valid: np.ndarray | None = None) -> np.ndarray:
    fractions = []
    for r, c in origins:
        target = labels[r:r + patch, c:c + patch].astype(bool)
        if pixel_valid is None:
            fractions.append(float(target.mean()))
        else:
            valid = pixel_valid[r:r + patch, c:c + patch].astype(bool)
            n_valid = int(valid.sum())
            fractions.append(float((target & valid).sum() / n_valid) if n_valid else 0.0)
    return np.asarray(fractions, dtype="float32")


def sampling_weights(pos_frac: np.ndarray, oversample: float = 4.0) -> np.ndarray:
    return 1.0 + oversample * (pos_frac > 0).astype("float32")


def make_torch_dataset(X, y, origins, patch, augment=True, seed=0):
    """Return (features, labels, valid_mask); validity is read from X's final channel."""
    import torch
    from torch.utils.data import Dataset

    class PatchDataset(Dataset):
        def __init__(self):
            self.rng = np.random.default_rng(seed)

        def __len__(self):
            return len(origins)

        def __getitem__(self, i):
            r, c = origins[i]
            xp = X[:, r:r + patch, c:c + patch]
            yp = y[r:r + patch, c:c + patch].astype("float32")
            vp = xp[-1] > 0.5
            if augment:
                k = int(self.rng.integers(0, 4))
                xp, yp, vp = np.rot90(xp, k, axes=(1, 2)), np.rot90(yp, k), np.rot90(vp, k)
                if self.rng.random() < 0.5:
                    xp, yp, vp = xp[:, :, ::-1], yp[:, ::-1], vp[:, ::-1]
            return (torch.from_numpy(np.ascontiguousarray(xp)),
                    torch.from_numpy(np.ascontiguousarray(yp)),
                    torch.from_numpy(np.ascontiguousarray(vp)))
    return PatchDataset()
