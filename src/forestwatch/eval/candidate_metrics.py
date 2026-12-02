"""Candidate-level evaluation for the human-reviewed ForestWatch shortlist.

Uses only the Python standard library. Labels are read as supplied; this module
never edits annotation files or infers pixel-level ground truth.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import isfinite
from statistics import mean, median


def _safe_float(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def _counts_by(rows, field):
    result = defaultdict(Counter)
    for row in rows:
        key = (row.get(field) or "").strip() or "(missing)"
        verdict = (row.get("verdict_v2") or "").strip().lower() or "(missing)"
        result[key][verdict] += 1
    return {key: dict(counts) for key, counts in sorted(result.items())}


def _score_summary(candidates):
    result = {}
    for label, accepted in (("accepted", True), ("rejected", False)):
        values = [r["_score"] for r in candidates if r["_accepted"] is accepted]
        result[label] = {
            "count": len(values),
            "mean": mean(values) if values else None,
            "median": median(values) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }
    return result


def roc_auc(candidates):
    """Rank-based ROC-AUC with average ranks for tied scores."""
    positives = sum(bool(row["_accepted"]) for row in candidates)
    negatives = len(candidates) - positives
    if not positives or not negatives:
        return None

    ordered = sorted(candidates, key=lambda row: row["_score"])
    positive_rank_sum = 0.0
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end]["_score"] == ordered[index]["_score"]:
            end += 1
        # Ranks are 1-based; all tied observations receive their average rank.
        average_rank = ((index + 1) + end) / 2.0
        positive_rank_sum += average_rank * sum(
            bool(row["_accepted"]) for row in ordered[index:end]
        )
        index = end

    return (positive_rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)


def confusion_at_threshold(candidates, threshold):
    tp = fp = tn = fn = 0
    for row in candidates:
        predicted = row["_score"] >= threshold
        actual = row["_accepted"]
        if predicted and actual:
            tp += 1
        elif predicted and not actual:
            fp += 1
        elif not predicted and actual:
            fn += 1
        else:
            tn += 1

    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    specificity = tn / (tn + fp) if tn + fp else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    accuracy = (tp + tn) / len(candidates) if candidates else 0.0
    return {
        "threshold": float(threshold),
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "predicted_positive": tp + fp,
        "precision": precision, "recall": recall,
        "specificity": specificity, "f1": f1, "accuracy": accuracy,
    }


def top_k_acceptance(candidates, requested_ks):
    # ID is a deterministic tie-break only; tie_count_at_cutoff makes boundary
    # ties visible so users do not mistake the exact K ordering for evidence.
    ordered = sorted(candidates, key=lambda row: (-row["_score"], str(row.get("id", ""))))
    output = []
    for requested_k in requested_ks:
        k = min(int(requested_k), len(ordered))
        if k <= 0:
            continue
        selected = ordered[:k]
        cutoff = selected[-1]["_score"]
        output.append({
            "requested_k": int(requested_k),
            "n_selected": k,
            "accepted": sum(bool(row["_accepted"]) for row in selected),
            "rejected": sum(not row["_accepted"] for row in selected),
            "acceptance_rate": sum(bool(row["_accepted"]) for row in selected) / k,
            "cutoff_ndvi_drop": cutoff,
            "tie_count_at_cutoff": sum(row["_score"] == cutoff for row in ordered),
        })
    return output


def evaluate_candidate_rows(rows, thresholds=(0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65),
                            top_ks=(10, 20, 30, 40, 50, 59)):
    """Evaluate candidate scores against verdict_v2 without changing source rows."""
    rows = list(rows)
    if not rows:
        raise ValueError("The input CSV contains no candidate rows.")

    required = {"id", "mean_ndvi_drop", "verdict_v2"}
    missing = sorted(required - set(rows[0].keys()))
    if missing:
        raise ValueError("Missing required CSV columns: " + ", ".join(missing))

    seen_ids = set()
    candidates = []
    excluded_uncertain = 0
    excluded_missing_score = 0
    excluded_other_verdict = 0
    for row in rows:
        candidate_id = (row.get("id") or "").strip()
        if candidate_id:
            if candidate_id in seen_ids:
                raise ValueError(f"Duplicate candidate ID: {candidate_id}")
            seen_ids.add(candidate_id)

        verdict = (row.get("verdict_v2") or "").strip().lower()
        if verdict == "?":
            excluded_uncertain += 1
            continue
        if verdict not in {"y", "n"}:
            excluded_other_verdict += 1
            continue

        score = _safe_float(row.get("mean_ndvi_drop"))
        if score is None:
            excluded_missing_score += 1
            continue

        candidates.append({
            **row,
            "_score": score,
            "_accepted": verdict == "y",
        })

    positives = sum(row["_accepted"] for row in candidates)
    negatives = len(candidates) - positives
    if not candidates or not positives or not negatives:
        raise ValueError("Evaluation requires at least one decided positive and one decided negative candidate.")

    threshold_results = [
        confusion_at_threshold(candidates, threshold) for threshold in thresholds
    ]
    best_f1 = max(threshold_results, key=lambda item: item["f1"]) if threshold_results else None

    area_by_verdict = {}
    for label, accepted in (("accepted", True), ("rejected", False)):
        values = [
            value for row in candidates if row["_accepted"] is accepted
            if (value := _safe_float(row.get("area_ha"))) is not None
        ]
        area_by_verdict[label] = {
            "count": len(values),
            "mean": mean(values) if values else None,
            "median": median(values) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }

    return {
        "input_rows": len(rows),
        "evaluated_rows": len(candidates),
        "accepted": positives,
        "rejected": negatives,
        "excluded_uncertain": excluded_uncertain,
        "excluded_missing_score": excluded_missing_score,
        "excluded_other_verdict": excluded_other_verdict,
        "roc_auc": roc_auc(candidates),
        "score_summary_by_verdict": _score_summary(candidates),
        "area_summary_by_verdict": area_by_verdict,
        "change_type_by_verdict": _counts_by(rows, "change_type"),
        "confidence_by_verdict": _counts_by(rows, "confidence"),
        "thresholds": threshold_results,
        "best_f1_on_evaluated_sample": best_f1,
        "top_k": top_k_acceptance(candidates, top_ks),
        "methodology": {
            "score": "mean_ndvi_drop; higher scores rank first",
            "positive_label": "verdict_v2 == y",
            "negative_label": "verdict_v2 == n",
            "uncertain_label": "verdict_v2 == ?; excluded from binary metrics",
            "sampling": "The supplied shortlist was selected from top NDVI-drop candidates.",
            "review": "The same reviewer performed both rounds; second-round labels are not independent adjudication.",
            "evidence": "Google Maps visual interpretation; not field-verified ground truth.",
            "interpretation": "Metrics describe agreement with verdict_v2 on this selected candidate sample, not regional detection accuracy or natural-vegetation-loss accuracy.",
            "threshold_selection": "The best F1 threshold is selected and scored on the same sample; treat it as exploratory, not a validated operating point.",
        },
    }
