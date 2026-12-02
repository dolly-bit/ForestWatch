"""Model tests (need torch). Skipped when torch is missing."""
import numpy as np
import pytest

torch = pytest.importorskip("torch")

from forestwatch.models.unet import UNet, dice_bce_loss          # noqa: E402
from forestwatch.models.train import train_model                  # noqa: E402
from forestwatch.models.dataset import make_torch_dataset, patch_positive_fraction, valid_patch_origins  # noqa: E402
from forestwatch.models.infer import load_checkpoint, predict_full  # noqa: E402
from forestwatch.pipeline import N_CHANNELS                       # noqa: E402
from forestwatch.preprocess.splits import assign_block_splits, pixel_split_map, TRAIN  # noqa: E402


def test_unet_output_shape_and_loss_decreases():
    torch.manual_seed(0)
    m = UNet(N_CHANNELS, base=8)
    x = torch.randn(4, N_CHANNELS, 64, 64)
    y = (x[:, 0] > 0).float()
    assert m(x).shape == (4, 64, 64)
    opt = torch.optim.Adam(m.parameters(), lr=1e-2)
    first = None
    for _ in range(25):
        opt.zero_grad(); loss = dice_bce_loss(m(x), y); loss.backward(); opt.step()
        first = first or float(loss)
    assert float(loss) < first


def test_masked_loss_ignores_invalid_pixels_and_their_gradients():
    logits = torch.tensor([[[0.2, -0.4], [0.7, -0.1]]], requires_grad=True)
    target = torch.tensor([[[1.0, 0.0], [0.0, 1.0]]])
    valid = torch.tensor([[[True, False], [True, False]]])
    loss = dice_bce_loss(logits, target, valid_mask=valid)
    loss.backward()
    assert torch.all(logits.grad[~valid] == 0)

    changed_logits = logits.detach().clone()
    changed_target = target.clone()
    changed_logits[~valid] = torch.tensor([100.0, -100.0])
    changed_target[~valid] = 1.0 - changed_target[~valid]
    changed_loss = dice_bce_loss(changed_logits, changed_target, valid_mask=valid)
    assert torch.isclose(loss.detach(), changed_loss)


def test_patch_sampling_and_dataset_carry_validity_mask():
    split = np.full((4, 4), TRAIN, dtype=np.uint8)
    valid = np.zeros((4, 4), dtype=bool)
    valid[0, 0] = valid[0, 1] = True
    labels = np.zeros((4, 4), dtype=bool)
    labels[0, 0] = True
    origins = valid_patch_origins(split, TRAIN, 4, 4, pixel_valid=valid)
    assert origins == [(0, 0)]
    assert patch_positive_fraction(labels, origins, 4, pixel_valid=valid).tolist() == [0.5]

    X = np.zeros((2, 4, 4), dtype="float32")
    X[-1] = valid.astype("float32")
    features, target, mask = make_torch_dataset(X, labels, origins, 4, augment=False)[0]
    assert features.shape == (2, 4, 4)
    assert target.shape == mask.shape == (4, 4)
    assert torch.equal(mask, torch.from_numpy(valid))


def test_training_smoke_and_checkpoint_roundtrip(tmp_path):
    rng = np.random.default_rng(0)
    H = W = 256
    X = rng.standard_normal((N_CHANNELS, H, W)).astype("float32")
    y = X[0] > 1.0                                    # learnable rule: easy synthetic target
    grid = assign_block_splits(8, 8, seed=1, buffer=1, group=2)
    split = pixel_split_map(H, W, 32, grid)
    cfg = {"patch_size": 32, "stride": 16, "base_channels": 8, "epochs": 2, "batch_size": 8, "lr": 1e-2,
           "positive_oversample": 4.0, "eval_every": 1, "threshold_grid": [0.5], "seed": 0}
    ck = tmp_path / "m.pt"
    hist = train_model(X, y, split, cfg, ck, device="cpu")
    assert ck.exists() and len(hist) == 2
    fn, meta = load_checkpoint(ck, device="cpu")
    probs = predict_full(fn, X, 32, 16)
    assert probs.shape == (H, W) and 0.0 <= probs.min() and probs.max() <= 1.0
