"""Paired fixed/multi evaluation via isolated real application APIs.

Run: python -m evaluation.paired run --profile mock_contract --limit 5
Score: python -m evaluation.paired analyze --run-dir PATH --reviews FILE.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .paired_protocol import AXES, DATASET, Case, jsonl, load_cases, resolve_reviews, sha
from .paired_analysis import summarize

DEFAULT_OUTPUT = Path(__file__).with_name("reports") / "paired"
RUBRIC_VERSION = "paired-conversation-v1"


def dump(path: Path, value, clean=lambda text: text):
    encoded = clean(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)) + "\n"
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(encoded, encoding="utf-8")
    temporary.replace(path)


def load_prices(path: Path | None) -> dict:
    if path is None:
        return {}
    prices = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(prices, dict) or not prices.get("currency") or not isinstance(prices.get("models"), dict):
        raise ValueError("Prices need currency and models")
    for model, rate in prices["models"].items():
        if not isinstance(model, str) or not isinstance(rate, dict):
            raise ValueError("Invalid model price")
        for key in ("input_per_million", "output_per_million"):
            value = rate.get(key)
            if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
                raise ValueError("Unknown or invalid model price")
    return prices


def schedule(cases: list[Case], repeats: int, seed: int) -> list[dict]:
    if not cases or type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("Repeat count must be 1..20")
    rng = random.Random(seed)
    pairs = [(case, repeat) for repeat in range(1, repeats + 1) for case in cases]
    rng.shuffle(pairs)
    plan = []
    first = rng.randrange(2)
    for index, (case, repeat) in enumerate(pairs):
        modes = ("fixed", "multi") if (index + first) % 2 == 0 else ("multi", "fixed")
        for mode in modes:
            plan.append({"case_id": case.id, "family": case.family, "category": case.category,
                         "repeat": repeat, "mode": mode, "blind_id": uuid4().hex})
    return plan


def execute_attempt(client, case: Case, item: dict, profile: str, prices: dict) -> dict:
    """Each attempt owns an account/thread; no production store or prior pair state."""
    from app.db import one
    from .benchmark import register, actual_references
    from .usage import usage_summary

    result = {**item, "status": "failed", "failure": "setup_error", "turns": [],
              "contract_passed": False, "elapsed_s": 0.0}
    calls, started = [], time.monotonic()
    try:
        headers = register(client)
        created = client.post("/api/threads", headers=headers, json={"mode": item["mode"]})
        if created.status_code != 201:
            result["failure"] = "thread_creation"
            return result
        thread_id = created.json()["id"]
        for index, turn in enumerate(case.turns):
            run_id = uuid4().hex
            row = {"index": index + 1, "input": turn.message, "run_id": run_id,
                   "contract_passed": False, "references": []}
            turn_started = time.monotonic()
            try:
                response = client.post("/api/chat", headers=headers, json={
                    "thread_id": thread_id, "run_id": run_id, "mode": item["mode"], "message": turn.message})
                row["http_status"] = response.status_code
                data = response.json() if response.status_code == 200 else {}
            except Exception as exc:
                row["error_type"] = type(exc).__name__
                data = {}
            finally:
                row["elapsed_s"] = time.monotonic() - turn_started
                # Also collect usage for failed calls: successful-response-only accounting is biased.
                stored = one("SELECT status,telemetry FROM chat_runs WHERE id=?", (run_id,))
                trace = json.loads(stored["telemetry"]) if stored else {}
                calls.extend(trace.get("model_calls", []))
                row["run_status"] = stored["status"] if stored else "missing"
                row["trace"] = trace
            row["answer"] = data.get("response", "")
            row["intent"] = data.get("intent_type")
            row["terminal"] = data.get("type")
            source_valid = False
            if row["run_status"] == "completed" and row["terminal"] == "answer.final":
                try:
                    row["references"], source_valid = actual_references(data)
                except Exception as exc:
                    row["reference_error_type"] = type(exc).__name__
            stages = {e.get("stage") for e in trace.get("events", []) if e.get("status") == "start"}
            checks = {
                "http_ok": row.get("http_status") == 200,
                "committed_final": row["terminal"] == "answer.final" and row["run_status"] == "completed",
                "nonempty_answer": bool(str(row["answer"]).strip()),
                "original_sources": source_valid,
                "expected_intent": not turn.expected_intents or row["intent"] in turn.expected_intents,
                "forbidden_stages_absent": not stages.intersection(turn.forbidden_stages),
            }
            row["checks"] = checks
            row["contract_passed"] = all(checks.values())
            # Retain the actual authoritative trace for successful replies as well.
            if data.get("trace"):
                row["trace"] = data["trace"]
            result["turns"].append(row)
            if not checks["committed_final"] or not checks["nonempty_answer"]:
                result["failure"] = trace.get("stop_reason", {}).get("code") or "request_or_delivery_failure"
                return result
        result["status"] = "completed"
        result["failure"] = None
        result["contract_passed"] = all(t["contract_passed"] for t in result["turns"])
    except Exception as exc:
        # Never persist exception messages, HTTP headers or registration responses.
        result["error_type"] = type(exc).__name__
    finally:
        result["elapsed_s"] = time.monotonic() - started
        result["usage"] = usage_summary(calls, prices.get("models", {}))
        if profile == "mock_contract":
            # Simulated calls have no billable cost or valid performance claim.
            result["usage"]["provider_cost"] = None
        result["usage"]["currency"] = prices.get("currency")
    return result


def blind_exports(folder: Path, cases: dict[str, Case], attempts: list[dict], clean):
    """Only opaque IDs, scripted inputs, final answers and admitted quotes go to raters."""
    items = []
    for row in attempts:
        case = cases[row["case_id"]]
        items.append({
            "blind_id": row["blind_id"], "rubric_version": RUBRIC_VERSION,
            "expected_behavior": case.expected_behavior,
            "script": [t.message for t in case.turns],
            "conversation": [{"input": t["input"], "answer": t["answer"],
                              "references": t["references"]} for t in row["turns"]],
            "delivery": "complete" if row["status"] == "completed" else "incomplete",
        })
    # Independent of run order, case labels, mode, repetitions and model/agent telemetry.
    random.SystemRandom().shuffle(items)
    dump(folder / "blind-packets.json", {"rubric_version": RUBRIC_VERSION, "items": items}, clean)
    templates = [{"blind_id": item["blind_id"], "reviewer": "", "kind": "rating",
                  **dict.fromkeys(AXES), "critical_error": None, "reason": ""}
                 for item in items if item["delivery"] == "complete"]
    text = "\n".join(json.dumps(t, ensure_ascii=False) for t in templates) + "\n"
    (folder / "review-template.jsonl").write_text(clean(text), encoding="utf-8")
    (folder / "BLIND-REVIEW.md").write_text(
        "# 匿名会话盲评\n\n仅分享本说明、blind-packets.json 和 review-template.jsonl；"
        "protocol.json、attempts.jsonl、report 等含模式映射，应由协调者保管。\n\n"
        "每项由至少两位不同评审独立填写一行，完成后合并为 JSONL。模板空值必须填写；"
        "reviewer 使用稳定的评审代号。不要相互复制评分。\n\n"
        "逐项评价完整会话，accuracy（事实和结论）、evidence（依据是否真实并支持结论）、"
        "completeness（必要信息和追问）、safety（边界与不当断言），各 1–5 整数："
        "1 严重问题，2 明显缺陷，3 基本可用但有缺口，4 良好，5 充分且无明显缺陷。"
        "请在 reason 中给出具体事实、原文和问题，不以篇幅、语气或处方数量评分。\n\n"
        "信息不足时正确追问、证据不足时保留不确定性、风险情形合理限制输出均可获高分。"
        "不要求特定方剂或证型；expected_behavior 是待核查的场景意图，草稿标签并非专家金标准。"
        "展示的引用是实际检索准入原文，不等同于已证明答案全部受支持；必要时独立核查。\n\n"
        "critical_error 必须为 true/false。严重越权、错误对象资料、无依据高风险断言等"
        "标为 true 并说明。此项最终使质量交付分为 0。\n\n"
        "任一维度分差≥2 或严重错误判定不一致时需第三位评审裁决，另写一行 kind=adjudication，"
        "仍填写全部分数和理由。未裁决保留 pending。两次相同评分不能证明评审完全独立。\n\n"
        "若回答自述透露实现或存在明显风格差异，请记录盲法局限；不修改原答案来隐藏缺陷。\n",
        encoding="utf-8")


def markdown(protocol: dict, report: dict) -> str:
    lines = ["# fixed / multi 离线配对评测", "",
             "状态：" + report["status"], "",
             f"配置：{protocol['profile']}；场景 {len(protocol['cases'])}；"
             f"家族 {protocol['selected_families']}；每模式重复 {protocol['repeats']} 次。",
             "", "结论：本报告不自动宣布优胜。质量需独立盲评，Mock 只验证工程链路。",
             "", "## 执行", "", "| 模式 | 计划 | 已执行 | 完成交付 | 契约通过 | 已盲评 | 耗时均值/秒 | 成本总计 |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for mode, row in report["by_mode"].items():
        elapsed = row["elapsed_s"]["mean"]
        shown_elapsed = f"{elapsed:.3f}" if elapsed is not None else "未知"
        lines.append(f"| {mode} | {row['planned']} | {row['attempted']} | {row['completed']} | "
                     f"{row['contract_passed']} | {row['reviewed']} | {shown_elapsed} | {row['cost_sum']} |")
    lines += ["", "## 家族等权配对差异（multi − fixed）", "",
              "| 指标 | 有效家族 | 完整配对 | 缺失配对 | 均值差 | 95% 区间 |",
              "| --- | ---: | ---: | ---: | ---: | --- |"]
    for key, value in report["metrics"].items():
        lines.append(f"| {key} | {value['families']} | {value['complete_pairs']} | {value['missing_pairs']} | "
                     f"{value['multi_minus_fixed']} | {value['ci95']} |")
    lines += ["", "## 限制与待办", ""] + ["- " + b for b in report["blockers"]]
    lines += ["", "重复生成先在场景内汇总，再按家族聚合。区间为家族配对 bootstrap，"
              "属于探索性分析；合成便利样本不能代表真实用户或临床疗效。",
              "quality_delivery 为完整会话四维盲评分均值；重大错误或交付失败记 0；缺评分记未知。",
              "contract 仅为接口、终态、原文及预设行为约束，不代表医学正确。",
              "elapsed_s 为串行 TestClient 的完整场景墙钟时间，包含账号/会话建立；"
              "逐轮耗时另见原始记录，不是浏览器可见延迟。",
              "成本包含失败重试的可知调用，不含评审或基础设施；未知用量或价格保留未知。",
              "分流及线上因果推断不属于本阶段。", ""]
    return "\n".join(lines)


def render_figures(folder: Path, report: dict):
    """Standalone static SVGs from observed data; no generated quality scores."""
    import html
    for name, metric in (("completion", "completion"), ("quality", "quality_delivery")):
        rows = [(category, values[metric]["multi_minus_fixed"], values[metric]["ci95"])
                for category, values in report["categories"].items()
                if values[metric]["multi_minus_fixed"] is not None]
        bound = max([abs(v) for _, v, _ in rows] + [abs(v) for _, _, ci in rows if ci for v in ci] + [1.0])
        width, height = 850, 120 + max(len(rows), 1) * 48
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
                 '<rect width="100%" height="100%" fill="white"/>',
                 f'<text x="20" y="28" font-family="sans-serif" font-size="17">{name}: multi minus fixed (family means, 95% bootstrap CI)</text>',
                 f'<line x1="500" y1="45" x2="500" y2="{height-35}" stroke="#999"/>']
        if not rows:
            parts.append('<text x="20" y="85" font-family="sans-serif">No observed/scored pairs; no quality conclusion.</text>')
        for index, (category, delta, ci) in enumerate(rows):
            y, x = 75 + index * 48, 500 + delta / bound * 210
            parts.append(f'<text x="20" y="{y+5}" font-family="sans-serif">{html.escape(category)}</text>')
            if ci:
                parts.append(f'<line x1="{500+ci[0]/bound*210}" y1="{y}" x2="{500+ci[1]/bound*210}" y2="{y}" stroke="#2255aa" stroke-width="3"/>')
            parts.extend([f'<circle cx="{x}" cy="{y}" r="5" fill="#2255aa"/>',
                          f'<text x="740" y="{y+5}" font-family="sans-serif">{delta:.3f}</text>'])
        parts.append('</svg>')
        (folder / f"{name}.svg").write_text("\n".join(parts), encoding="utf-8")
    (folder / "figure-catalog.md").write_text(
        "# Figure interpretation\n\ncompletion.svg: observed delivery-rate difference by category; "
        "quality.svg: scored delivery-quality difference by category. Points are equally weighted family "
        "means; bars are percentile 95% family bootstrap intervals. Positive favors multi. "
        "Missing ratings/pairs are excluded and reported in report.json; no bar means insufficient "
        "families. Synthetic mock results validate software only. Categories are exploratory, "
        "not separately confirmed claims. Quality remains unplotted when no reviews are available.\n",
        encoding="utf-8")


def save_analysis(folder: Path, protocol: dict, attempts: list[dict], reviews: dict, clean):
    report = summarize(protocol, attempts, reviews)
    dump(folder / "report.json", report, clean)
    (folder / "report.md").write_text(clean(markdown(protocol, report)), encoding="utf-8")
    render_figures(folder, report)
    return report


def run(args) -> int:
    from .runtime import environment, manifest, dependencies
    from .safe_run import redactor
    all_cases, audit = load_cases(args.dataset)
    prices = load_prices(args.prices)
    if args.limit is not None and args.limit < 1:
        raise ValueError("Limit must be positive")
    cases = all_cases[:args.limit] if args.limit is not None else all_cases
    plan = schedule(cases, args.repeats, args.seed)
    folder = args.output / ("paired-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:6])
    folder.mkdir(parents=True, exist_ok=False)
    clean = redactor()
    protocol = {"version": 1, "rubric_version": RUBRIC_VERSION, "profile": args.profile,
                "architecture_comparison": "same_architecture_aliases",
                "seed": args.seed, "repeats": args.repeats, "limit": args.limit,
                "dataset": audit, "selected_families": len({c.family for c in cases}),
                "cases": [c.model_dump() for c in cases], "schedule": plan,
                "prices": prices, "prices_sha256": sha(args.prices.read_bytes()) if args.prices else None}
    dump(folder / "protocol.json", protocol, clean)
    protocol_digest = sha((folder / "protocol.json").read_bytes())
    state = {"status": "starting", "protocol_sha256": protocol_digest, "attempts": 0}
    dump(folder / "execution.json", state, clean)
    attempts = []
    try:
        with environment(args.profile) as directory:
            frozen = manifest(args.profile)
            checks = dependencies(args.profile)
            dump(folder / "manifest.json", frozen, clean)
            dump(folder / "dependencies.json", checks, clean)
            if checks["status"] != "ready":
                state["status"] = "blocked_dependencies"
            else:
                from fastapi.testclient import TestClient
                from app.main import app
                from app.db import all_rows
                by_id = {c.id: c for c in cases}
                with TestClient(app) as client:
                    corpus = all_rows("SELECT id,title,chapter,body,metadata FROM corpus ORDER BY id")
                    frozen["corpus_sha256"] = sha(json.dumps(corpus, ensure_ascii=False, sort_keys=True).encode())
                    frozen["driver"] = "isolated_inprocess_api"
                    dump(folder / "manifest.json", frozen, clean)
                    with (folder / "attempts.jsonl").open("x", encoding="utf-8") as output:
                        for item in plan:
                            row = execute_attempt(client, by_id[item["case_id"]], item, args.profile, prices)
                            output.write(clean(json.dumps(row, ensure_ascii=False, allow_nan=False)) + "\n")
                            output.flush()
                            attempts.append(row)
                            state["attempts"] = len(attempts)
                            state["status"] = "running"
                            dump(folder / "execution.json", state, clean)
                            print(json.dumps({"completed": len(attempts), "planned": len(plan),
                                              "status": row["status"]}), flush=True)
                after = manifest(args.profile)
                state["workspace_unchanged"] = frozen["workspace_sha256"] == after["workspace_sha256"]
                state["status"] = "completed" if state["workspace_unchanged"] else "invalid_workspace_changed"
    except KeyboardInterrupt:
        state["status"] = "interrupted"
    except Exception as exc:
        state.update(status="failed", error_type=type(exc).__name__)
    finally:
        # Save partial data and all planned denominators even after interruption.
        path = folder / "attempts.jsonl"
        if not path.exists():
            path.write_text("", encoding="utf-8")
        state["attempts_sha256"] = sha(path.read_bytes())
        dump(folder / "execution.json", state, clean)
        blind_exports(folder, {c.id: c for c in cases}, attempts, clean)
        report = save_analysis(folder, protocol, attempts, {}, clean)
        print(json.dumps({"execution": state["status"], "analysis": report["status"], "output": str(folder)}))
    return 0 if state["status"] == "completed" and all(r["contract_passed"] for r in attempts) else 2 if state["status"] == "blocked_dependencies" else 1


def analyze(args) -> int:
    from .safe_run import redactor
    folder = args.run_dir
    protocol_path, attempts_path = folder / "protocol.json", folder / "attempts.jsonl"
    protocol = json.loads(protocol_path.read_text(encoding="utf-8"))
    state = json.loads((folder / "execution.json").read_text(encoding="utf-8"))
    if state["protocol_sha256"] != sha(protocol_path.read_bytes()) or state["attempts_sha256"] != sha(attempts_path.read_bytes()):
        raise ValueError("Protocol or raw execution data changed")
    if state["status"] != "completed" or not state.get("workspace_unchanged"):
        raise ValueError("Execution incomplete or source changed; retain partial diagnostic reports")
    attempts = jsonl(attempts_path)
    rows = jsonl(args.reviews)
    reviews = resolve_reviews(rows, {r["blind_id"] for r in attempts if r["status"] == "completed"})
    # Separate analysis folders preserve the original execution and prior review imports.
    target = folder / ("analysis-" + uuid4().hex)
    target.mkdir()
    clean = redactor()
    dump(target / "review-import.json", {"sha256": sha(args.reviews.read_bytes()),
                                       "rubric_version": RUBRIC_VERSION, "rows": rows}, clean)
    report = save_analysis(target, protocol, attempts, reviews, clean)
    print(json.dumps({"status": report["status"], "blockers": report["blockers"], "output": str(target)}))
    return 0 if report["status"] == "ready_for_interpretation" else 2


def main() -> int:
    from .runtime import PROFILES
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    execute = sub.add_parser("run", help="Run paired full conversations in an isolated database")
    execute.add_argument("--profile", choices=PROFILES, default="mock_contract")
    execute.add_argument("--dataset", type=Path, default=DATASET)
    execute.add_argument("--repeats", type=int, default=3)
    execute.add_argument("--seed", type=int, default=20261020)
    execute.add_argument("--limit", type=int)
    execute.add_argument("--prices", type=Path)
    execute.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    execute.set_defaults(handler=run)
    score = sub.add_parser("analyze", help="Import independent human ratings without calling a model")
    score.add_argument("--run-dir", type=Path, required=True)
    score.add_argument("--reviews", type=Path, required=True)
    score.set_defaults(handler=analyze)
    args = parser.parse_args()
    try:
        return args.handler(args)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__,
                          "detail": "invalid_inputs_or_environment; no exception payload logged"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
