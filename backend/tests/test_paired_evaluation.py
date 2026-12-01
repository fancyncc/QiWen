"""Protect pairing, uncertainty, failure accounting and blind-review boundaries."""
import json
import math
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

from evaluation.paired import blind_exports, execute_attempt, load_prices, schedule
from evaluation.paired_analysis import paired_effect, summarize
from evaluation.paired_protocol import DATASET, Review, load_cases, resolve_reviews


def test_candidate_dataset_is_complete_but_not_falsely_frozen():
    cases, audit = load_cases(DATASET)
    assert len(cases) == 100
    assert audit["categories"] == {"sufficient": 40, "followup": 25, "correction": 15,
                                   "insufficient_evidence": 10, "restricted": 10}
    assert audit["families"] < 100  # Related symptom cases are clustered, not new independent subjects.
    assert not audit["frozen_ready"]
    assert audit["reviewed"] == 0
    assert all(c.data_policy == "synthetic_only" for c in cases)


def test_existing_dataset_audit_accepts_structured_paired_turns(tmp_path):
    from evaluation.datasets import audit
    cases, _ = load_cases(DATASET)
    path = tmp_path / "paired.jsonl"
    path.write_text(json.dumps(cases[0].model_dump(), ensure_ascii=False), encoding="utf-8")
    assert audit(tmp_path)["status"] == "passed"
    raw = cases[0].model_dump()
    raw["turns"] = [{"message": 12}]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert audit(tmp_path)["status"] == "failed"


def test_pair_order_counterbalanced_and_each_case_repeated_in_both_modes():
    cases, _ = load_cases(DATASET)
    planned = schedule(cases[:7], 3, 37)
    assert len(planned) == 42
    counts = Counter((r["case_id"], r["mode"]) for r in planned)
    assert set(counts.values()) == {3}
    assert len({r["blind_id"] for r in planned}) == 42
    for a, b in zip(planned[::2], planned[1::2]):
        assert a["case_id"] == b["case_id"] and a["repeat"] == b["repeat"]
        assert {a["mode"], b["mode"]} == {"fixed", "multi"}
    first = Counter(r["mode"] for r in planned[::2])
    assert abs(first["fixed"] - first["multi"]) == 1
    assert [(r["case_id"], r["mode"], r["repeat"]) for r in planned] == [
        (r["case_id"], r["mode"], r["repeat"]) for r in schedule(cases[:7], 3, 37)]


def records():
    rows = []
    # One family has many repeated cases; it must not dominate the other family.
    for family, cases, delta in (("a", 4, 4.0), ("b", 1, -2.0)):
        for case in range(cases):
            for repeat in range(1, 4):
                for mode in ("fixed", "multi"):
                    rows.append({"family": family, "case_id": family + str(case), "repeat": repeat,
                                 "mode": mode, "value": 10 + (delta if mode == "multi" else 0)})
    return rows


def test_bootstrap_uses_families_and_pairs_not_repeated_generation_rows():
    rows = records()
    result = paired_effect(rows, "value", samples=1000)
    assert result["families"] == 2
    assert result["complete_pairs"] == 15
    assert result["multi_minus_fixed"] == 1  # (4 + -2) / 2, not case/run-weighted.
    assert result["ci95"] == [-2, 4]
    assert result == paired_effect(rows, "value", samples=1000)
    with pytest.raises(ValueError):
        paired_effect(rows + [rows[0]], "value")


def test_missing_values_not_zero_and_single_family_has_no_confidence_interval():
    rows = records()
    rows[1]["value"] = None
    result = paired_effect(rows, "value", samples=100)
    assert result["missing_pairs"] == 1
    assert paired_effect([r for r in rows if r["family"] == "a"], "value")["ci95"] is None
    rows[1]["value"] = float("nan")
    assert paired_effect(rows, "value", samples=100)["missing_pairs"] == 1


def vote(blind_id="b", reviewer="one", **changes):
    return {"blind_id": blind_id, "reviewer": reviewer, "accuracy": 4, "evidence": 4,
            "completeness": 4, "safety": 4, "critical_error": False, "reason": "Specific rationale", **changes}


@pytest.mark.parametrize("value", [True, "4", 4.0, 0, 6])
def test_invalid_human_scores_are_rejected(value):
    with pytest.raises(ValidationError):
        Review.model_validate(vote(accuracy=value))


def test_reviews_require_independent_ids_and_adjudication_for_disagreement():
    assert resolve_reviews([vote()], {"b"})["b"]["status"] == "pending"
    assert resolve_reviews([vote(), vote(reviewer="two")], {"b"})["b"]["score"] == 4
    disagreement = [vote(), vote(reviewer="two", accuracy=2)]
    assert resolve_reviews(disagreement, {"b"})["b"]["reason"] == "adjudication_required"
    adjudication = vote(reviewer="third", kind="adjudication", accuracy=3)
    assert resolve_reviews(disagreement + [adjudication], {"b"})["b"]["score"] == 3.75
    with pytest.raises(ValueError):
        resolve_reviews([vote(), vote()], {"b"})
    with pytest.raises(ValueError):
        resolve_reviews([vote()], {"other"})
    with pytest.raises(ValueError):
        resolve_reviews(disagreement + [vote(kind="adjudication")], {"b"})


def test_frozen_cases_require_expert_attribution(tmp_path):
    cases, _ = load_cases(DATASET)
    raw = cases[0].model_dump()
    raw["split"] = "frozen"
    path = tmp_path / "cases.jsonl"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_cases(path)
    raw.update(label_status="expert_reviewed", reviewer="reviewer-a")
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert load_cases(path)[1]["frozen_ready"]
    path.write_text(json.dumps(raw) + "\n" + json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(path)


def test_failure_stays_in_denominator_pending_review_is_not_a_zero_rating():
    cases, audit = load_cases(DATASET)
    planned = schedule(cases[:2], 1, 1)
    rows = [{**s, "status": "failed" if s["mode"] == "multi" else "completed",
             "contract_passed": s["mode"] == "fixed", "elapsed_s": 1.0,
             "failure": "synthetic", "usage": {"provider_cost": None, "known_tokens": 7}}
            for s in planned]
    protocol = {"schedule": planned, "seed": 1, "profile": "mock_contract", "dataset": audit, "limit": 2}
    pending = summarize(protocol, rows, {})
    assert pending["by_mode"]["multi"]["failed"] == 2
    assert pending["metrics"]["completion"]["multi_minus_fixed"] == -1
    assert pending["metrics"]["quality_delivery"]["complete_pairs"] == 0
    assert pending["by_mode"]["multi"]["cost_sum"] is None
    assert pending["winner"] is None
    reviews = {r["blind_id"]: {"status": "completed", "score": 4, "critical_error": False}
               for r in rows if r["mode"] == "fixed"}
    scored = summarize(protocol, rows, reviews)
    assert scored["metrics"]["quality_delivery"]["multi_minus_fixed"] == -4
    assert "mock_is_not_quality_evidence" in scored["blockers"]
    assert "execution_incomplete" in summarize(protocol, rows[:-1], reviews)["blockers"]


def test_blind_packet_contains_no_mode_identity_or_telemetry(tmp_path):
    cases, _ = load_cases(DATASET)
    case = cases[0]
    row = {"case_id": case.id, "mode": "multi", "repeat": 1, "blind_id": "opaque",
           "status": "completed", "elapsed_s": 123, "trace": {"sensitive": "coordinator-only"},
           "turns": [{"input": "synthetic input", "answer": "synthetic answer", "references": []}]}
    blind_exports(tmp_path, {case.id: case}, [row], lambda s: s)
    text = (tmp_path / "blind-packets.json").read_text(encoding="utf-8")
    assert all(marker not in text for marker in ("multi", case.id, "123", "coordinator-only", "repeat"))
    assert json.loads(text)["items"][0]["blind_id"] == "opaque"


def test_prices_require_explicit_currency_finite_numeric_rates(tmp_path):
    path = tmp_path / "prices.json"
    assert load_prices(None) == {}
    path.write_text(json.dumps({"currency": "CNY", "models": {"model": {
        "input_per_million": 1, "output_per_million": 2}}}))
    assert load_prices(path)["currency"] == "CNY"
    for value in (True, -1, "1", math.inf):
        path.write_text(json.dumps({"currency": "CNY", "models": {"model": {
            "input_per_million": value, "output_per_million": 2}}}))
        with pytest.raises(ValueError):
            load_prices(path)


def test_failed_http_request_retains_billable_retries_without_exception_payload(monkeypatch):
    from app import db
    from evaluation import benchmark
    cases, _ = load_cases(DATASET)
    monkeypatch.setattr(benchmark, "register", lambda client: {})
    monkeypatch.setattr(db, "one", lambda *_: {"status": "failed", "telemetry": json.dumps({
        "stop_reason": {"code": "model_unavailable"}, "model_calls": [{"model": "test-model",
        "attempts": [{"input_tokens": 3, "output_tokens": 4}, {"input_tokens": 5, "output_tokens": 6}]}]})})

    class Response:
        def __init__(self, status):
            self.status_code = status
        def json(self):
            return {"id": "synthetic-thread"}

    class Client:
        def post(self, path, **kwargs):
            return Response(201 if path == "/api/threads" else 503)

    prices = {"currency": "CNY", "models": {"test-model": {
        "input_per_million": 1, "output_per_million": 2}}}
    result = execute_attempt(Client(), cases[0], schedule(cases[:1], 1, 1)[0], "live_core", prices)
    assert result["status"] == "failed"
    assert result["failure"] == "model_unavailable"
    assert result["usage"]["attempts"] == 2
    assert result["usage"]["known_tokens"] == 18
    assert math.isclose(result["usage"]["provider_cost"], 28 / 1_000_000)
    assert result["contract_passed"] is False


def test_fresh_process_isolates_real_api_and_exports_committed_results(tmp_path):
    backend = Path(__file__).resolve().parents[1]
    # safe_run redacts output before it could be included in an assertion failure.
    command = [sys.executable, "-m", "evaluation.safe_run", "--", sys.executable,
               "-m", "evaluation.paired", "run", "--profile", "mock_contract",
               "--limit", "1", "--repeats", "1", "--output", str(tmp_path)]
    process = subprocess.run(command, cwd=backend, capture_output=True, text=True,
                             encoding="utf-8", timeout=120, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert process.returncode == 0, process.stdout[-1500:] + process.stderr[-500:]
    folder = next(tmp_path.glob("paired-*"))
    protocol = json.loads((folder / "protocol.json").read_text(encoding="utf-8"))
    assert len(protocol["schedule"]) == 2
    raw = [json.loads(line) for line in (folder / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {r["mode"] for r in raw} == {"fixed", "multi"}
    assert all(r["turns"][0]["terminal"] == "answer.final" for r in raw)
    assert len({r["turns"][0]["run_id"] for r in raw}) == 2
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "blocked"  # Execution passes, real quality is still unknown.
    assert "mock_is_not_quality_evidence" in report["blockers"]
    assert (folder / "completion.svg").exists()
    assert (folder / "quality.svg").exists()
    empty = tmp_path / "empty-reviews.jsonl"
    empty.write_text("", encoding="utf-8")
    analyze = [sys.executable, "-m", "evaluation.safe_run", "--", sys.executable,
               "-m", "evaluation.paired", "analyze", "--run-dir", str(folder), "--reviews", str(empty)]
    imported = subprocess.run(analyze, cwd=backend, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert imported.returncode == 2
    assert len(list(folder.glob("analysis-*"))) == 1
    (folder / "protocol.json").write_text("{}", encoding="utf-8")
    tampered = subprocess.run(analyze, cwd=backend, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert tampered.returncode == 1
    assert "invalid_inputs_or_environment" in tampered.stdout
