from forestwatch.eval.candidate_metrics import (
    confusion_at_threshold,
    evaluate_candidate_rows,
    roc_auc,
)


def _row(candidate_id, score, verdict, change_type="unknown", confidence="high"):
    return {
        "id": str(candidate_id),
        "mean_ndvi_drop": str(score),
        "verdict_v2": verdict,
        "change_type": change_type,
        "confidence": confidence,
        "area_ha": "0.5",
    }


def test_roc_auc_uses_average_ranks_for_ties():
    rows = [
        {"_score": 1.0, "_accepted": True},
        {"_score": 1.0, "_accepted": False},
    ]
    assert roc_auc(rows) == 0.5


def test_threshold_confusion_metrics_are_correct():
    rows = [
        {"_score": 0.9, "_accepted": True},
        {"_score": 0.8, "_accepted": False},
        {"_score": 0.7, "_accepted": True},
        {"_score": 0.1, "_accepted": False},
    ]
    result = confusion_at_threshold(rows, 0.75)
    assert (result["tp"], result["fp"], result["tn"], result["fn"]) == (1, 1, 1, 1)
    assert result["precision"] == 0.5
    assert result["recall"] == 0.5
    assert result["f1"] == 0.5
    assert result["specificity"] == 0.5


def test_evaluation_excludes_uncertain_and_reports_top_k():
    rows = [
        _row(1, 0.9, "y"),
        _row(2, 0.8, "n"),
        _row(3, 0.7, "y"),
        _row(4, 0.1, "n"),
        _row(5, 0.5, "?"),
    ]
    result = evaluate_candidate_rows(rows, thresholds=(0.75,), top_ks=(2, 10))
    assert result["input_rows"] == 5
    assert result["evaluated_rows"] == 4
    assert result["excluded_uncertain"] == 1
    assert result["roc_auc"] == 0.75
    assert result["thresholds"][0]["tp"] == 1
    assert result["thresholds"][0]["fp"] == 1
    assert result["top_k"][0]["accepted"] == 1
    assert result["top_k"][0]["n_selected"] == 2
    assert result["top_k"][1]["n_selected"] == 4


def test_duplicate_candidate_ids_are_rejected():
    rows = [_row(1, 0.9, "y"), _row(1, 0.1, "n")]
    try:
        evaluate_candidate_rows(rows)
    except ValueError as exc:
        assert "Duplicate candidate ID" in str(exc)
    else:
        raise AssertionError("Expected duplicate IDs to fail")
