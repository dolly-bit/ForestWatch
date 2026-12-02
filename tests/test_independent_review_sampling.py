import numpy as np
import pytest

from forestwatch.sampling.independent_review import prepare_samples


TRANSFORM = [10.0, 0.0, 500000.0, 0.0, -10.0, 3000000.0]


def test_sampling_is_reproducible_and_stratifies_detected_components():
    valid = np.ones((40, 40), dtype=bool)
    detected = np.zeros_like(valid)
    ndvi_drop = np.linspace(0.0, 0.8, valid.size, dtype=np.float32).reshape(valid.shape)

    # Isolated detections become separate connected components.
    for row in (2, 8, 14, 20, 26, 32):
        for col in (2, 8, 14, 20, 26, 32):
            detected[row, col] = True

    kwargs = dict(
        valid=valid,
        detected=detected,
        ndvi_drop=ndvi_drop,
        transform=TRANSFORM,
        crs="EPSG:32643",
        prior_points=[],
        n_per_detected_stratum=2,
        n_nondetection=3,
        min_distance_m=0,
        seed=123,
    )
    first = prepare_samples(**kwargs)
    second = prepare_samples(**kwargs)

    assert first == second
    assert len(first) == 9
    strata = [sample["sampling_stratum"] for sample in first]
    assert strata.count("detected_low_ndvi_drop") == 2
    assert strata.count("detected_medium_ndvi_drop") == 2
    assert strata.count("detected_high_ndvi_drop") == 2
    assert strata.count("valid_non_detection_random") == 3
    assert all("mean_ndvi_drop" in sample for sample in first)


def test_sampling_excludes_prior_locations_within_minimum_distance():
    valid = np.ones((20, 20), dtype=bool)
    detected = np.zeros_like(valid)
    detected[5, 5] = True
    detected[5, 10] = True
    detected[10, 5] = True
    detected[10, 10] = True
    drop = np.ones(valid.shape, dtype=np.float32) * 0.4

    # The first prior point is exactly the map coordinate of pixel (5, 5).
    a, b, c, d, e, f = TRANSFORM
    prior_x = a * (5.5) + b * (5.5) + c
    prior_y = d * (5.5) + e * (5.5) + f

    samples = prepare_samples(
        valid, detected, drop, TRANSFORM, "EPSG:32643",
        [(prior_x, prior_y)], n_per_detected_stratum=1,
        n_nondetection=0, min_distance_m=20, seed=7,
    )
    assert all(
        (sample["x_projected"] - prior_x) ** 2
        + (sample["y_projected"] - prior_y) ** 2
        >= 20 ** 2
        for sample in samples
    )


def test_sampling_rejects_shape_mismatch_and_invalid_detections():
    valid = np.ones((5, 5), dtype=bool)
    detected = np.zeros((4, 5), dtype=bool)
    drop = np.zeros((5, 5), dtype=np.float32)

    with pytest.raises(ValueError, match="same-shape"):
        prepare_samples(valid, detected, drop, TRANSFORM, "EPSG:32643", [])

    detected = np.zeros_like(valid)
    detected[0, 0] = True
    valid[0, 0] = False
    with pytest.raises(ValueError, match="subset"):
        prepare_samples(valid, detected, drop, TRANSFORM, "EPSG:32643", [])


def test_sampling_requires_projected_metre_crs():
    valid = np.ones((5, 5), dtype=bool)
    with pytest.raises(ValueError, match="projected"):
        prepare_samples(
            valid, np.zeros_like(valid), np.zeros(valid.shape),
            [0, 1, 0, 1, 0, 0], "EPSG:4326", [],
            n_per_detected_stratum=0, n_nondetection=0,
        )
