"""Family-level paired statistics; retries and repeated generations are not subjects."""
from __future__ import annotations

import math
import random
import statistics
from collections import Counter, defaultdict


def describe(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "sd": None, "p50": None, "p95": None}
    ordered = sorted(values)
    def quantile(p):
        index = (len(ordered) - 1) * p
        low = math.floor(index)
        high = math.ceil(index)
        return ordered[low] + (ordered[high] - ordered[low]) * (index - low)
    return {"n": len(values), "mean": statistics.mean(values),
            "sd": statistics.stdev(values) if len(values) > 1 else None,
            "p50": quantile(.5), "p95": quantile(.95)}


def paired_effect(rows: list[dict], field: str, *, seed: int = 20261020, samples: int = 4000) -> dict:
    """Average repetitions, then cases within family, then weight families equally.

    Only complete mode pairs contribute. Report omitted pairs explicitly. Percentile
    bootstrap CI assumes independent family clusters and representative case sampling.
    No normality or symmetric-difference assumption is required by this bootstrap.
    """
    cells = defaultdict(dict)
    for row in rows:
        key = (row["family"], row["case_id"], row["repeat"])
        if row["mode"] in cells[key]:
            raise ValueError("Duplicate paired cell")
        cells[key][row["mode"]] = row.get(field)
    complete = 0
    for (family, _, _), pair in cells.items():
        if any(type(pair.get(mode)) not in (int, float) or not math.isfinite(pair[mode])
               for mode in ("fixed", "multi")):
            continue
        complete += 1
    # Balance cases even if repetitions differ; missing cells are a validity blocker.
    case_means = defaultdict(list)
    for (family, case, _), pair in cells.items():
        if all(type(pair.get(m)) in (int, float) and math.isfinite(pair[m]) for m in ("fixed", "multi")):
            case_means[(family, case)].append((pair["fixed"], pair["multi"]))
    grouped = defaultdict(list)
    for (family, _), pairs in case_means.items():
        grouped[family].append(tuple(statistics.mean(p[i] for p in pairs) for i in (0, 1)))
    means = [tuple(statistics.mean(p[i] for p in cases) for i in (0, 1))
             for cases in grouped.values()]
    differences = [b - a for a, b in means]
    effect = statistics.mean(differences) if differences else None
    interval = None
    if len(differences) >= 2:
        rng = random.Random(seed)
        boot = sorted(statistics.mean(rng.choices(differences, k=len(differences))) for _ in range(samples))
        interval = [boot[int((samples - 1) * .025)], boot[int((samples - 1) * .975)]]
    return {"unit": "scenario_family", "families": len(means), "complete_pairs": complete,
            "missing_pairs": len(cells) - complete, "fixed": describe([p[0] for p in means]),
            "multi": describe([p[1] for p in means]), "multi_minus_fixed": effect,
            "difference_sd": statistics.stdev(differences) if len(differences) > 1 else None,
            "ci95": interval, "method": "paired family percentile bootstrap",
            "bootstrap_samples": samples if interval else 0,
            "interpretation": "descriptive_exploration; incomplete pairs may introduce selection bias"}


def summarize(protocol: dict, attempts: list[dict], reviews: dict) -> dict:
    expected = {(s["case_id"], s["repeat"], s["mode"]) for s in protocol["schedule"]}
    actual = {(r["case_id"], r["repeat"], r["mode"]) for r in attempts}
    if len(actual) != len(attempts) or actual - expected:
        raise ValueError("Duplicate or unexpected execution rows")
    scored = []
    for row in attempts:
        vote = reviews.get(row["blind_id"], {})
        quality = (0.0 if row["status"] != "completed" else
                   (0.0 if vote.get("critical_error") else vote.get("score"))
                   if vote.get("status") == "completed" else None)
        scored.append({**row, "quality_delivery": quality,
                       "completion": float(row["status"] == "completed"),
                       "contract": float(row.get("contract_passed", False)),
                       "reviewed_quality": vote.get("score") if vote.get("status") == "completed" else None,
                       "cost": row.get("usage", {}).get("provider_cost")})
    metrics = {key: paired_effect(scored, key, seed=protocol["seed"]) for key in
               ("completion", "contract", "elapsed_s", "cost", "quality_delivery", "reviewed_quality")}
    by_mode = {}
    for mode in ("fixed", "multi"):
        rows = [r for r in scored if r["mode"] == mode]
        by_mode[mode] = {
            "planned": sum(s["mode"] == mode for s in protocol["schedule"]),
            "attempted": len(rows), "completed": sum(r["status"] == "completed" for r in rows),
            "failed": sum(r["status"] != "completed" for r in rows),
            "contract_passed": sum(r["contract_passed"] for r in rows),
            "reviewed": sum(reviews.get(r["blind_id"], {}).get("status") == "completed" for r in rows),
            "elapsed_s": describe([r["elapsed_s"] for r in rows]),
            "known_tokens": sum(r.get("usage", {}).get("known_tokens", 0) for r in rows),
            "priced_attempts": sum(r.get("usage", {}).get("provider_cost") is not None for r in rows),
            "cost_sum": (sum(r["usage"]["provider_cost"] for r in rows)
                         if rows and all(r["usage"]["provider_cost"] is not None for r in rows) else None),
            "failure_reasons": dict(Counter(r.get("failure", "unknown") for r in rows if r["status"] != "completed")),
        }
    pending = [r["blind_id"] for r in attempts if r["status"] == "completed"
               and reviews.get(r["blind_id"], {}).get("status") != "completed"]
    blockers = []
    aliases = protocol.get("architecture_comparison") == "same_architecture_aliases"
    if aliases:
        blockers.append("same_architecture_aliases_not_an_architecture_comparison")
        for metric in metrics.values():
            metric.update(multi_minus_fixed=None, ci95=None,
                          interpretation="compatibility_alias_runs_only; no architecture effect")
    if actual != expected:
        blockers.append("execution_incomplete")
    if pending:
        blockers.append("human_reviews_pending")
    if protocol["profile"] == "mock_contract":
        blockers.append("mock_is_not_quality_evidence")
    if not protocol["dataset"]["frozen_ready"]:
        blockers.append("dataset_not_expert_frozen")
    if protocol.get("limit") is not None:
        blockers.append("subset_run")
    if any(r.get("contract_passed") is not True for r in attempts):
        blockers.append("execution_or_contract_failures")
    if any(reviews.get(r["blind_id"], {}).get("critical_error") for r in attempts):
        blockers.append("human_review_critical_errors")
    if any(m["missing_pairs"] for m in metrics.values()):
        blockers.append("some_metrics_have_missing_pairs")
    if len({r["family"] for r in attempts}) < 2:
        blockers.append("insufficient_independent_families")
    categories = {category: {key: paired_effect([r for r in scored if r["category"] == category], key,
                                       seed=protocol["seed"]) for key in ("completion", "quality_delivery")}
                  for category in sorted({r["category"] for r in scored})}
    if aliases:
        for group in categories.values():
            for metric in group.values():
                metric.update(multi_minus_fixed=None, ci95=None,
                              interpretation="compatibility_alias_runs_only; no architecture effect")
    return {"status": "blocked" if blockers else "ready_for_interpretation",
            "blockers": blockers, "pending_reviews": pending, "by_mode": by_mode, "metrics": metrics,
            "categories": categories,
            "scope": "offline_whole_workflow_comparison_not_online_causal_or_clinical_validation",
            "primary": "quality_delivery: full-conversation four-axis blind mean; critical error or failed delivery=0",
            "p_values": "not_computed; exploratory intervals for a synthetic convenience sample",
            "winner": None}
