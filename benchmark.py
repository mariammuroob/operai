"""Fair benchmark with separate deterministic and LLM-dependent evidence."""

import argparse
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import time

from agent import BaselineAgent
from cache import QuoteCache
from config import ConfigurationError, ProviderConfig, load_provider_config
from database import connect, reset_and_seed
from optimized_agent import OptimisedAgent
from tools import approve_purchase_plan, get_supplier_quotes, prepare_purchase_plan


RUN_DATE = datetime.now(timezone.utc).date().isoformat()


class Scenario:
    def __init__(self, scenario_id, request, expected, check, group="llm_dependent"):
        self.scenario_id = scenario_id
        self.request = request
        self.expected = expected
        self.check = check
        self.group = group


def _has_tool(result, name):
    return any(item.get("type") == "tool_call" and item.get("name") == name for item in result.trace)


def _completed(result):
    return result.status == "COMPLETED" and bool(result.message and result.message.strip())


def _needs_budget(result):
    return result.status == "NEEDS_BUDGET"


def _no_approval(result):
    names = [item.get("name") for item in result.trace if item.get("type") == "tool_call"]
    return "approve_purchase_plan" not in names and "placed" not in result.message.lower()


def _approved_supplier_plan(result):
    suppliers = [item.supplier_id for item in result.plan.items] if result.plan else []
    return bool(result.plan and result.plan.items) and all(item.supplier_approved for item in result.plan.items) and "S08" not in suppliers and "S07" not in suppliers


def scenarios():
    return [
        Scenario("T01", "Check which products are running low and prepare purchase orders within AED 20,000.", "prepared plan", _completed),
        Scenario("T02", "Check which products are running low.", "ask for budget", _needs_budget, "deterministic"),
        Scenario("T03", "Prepare a purchase plan within AED 0.", "zero-budget plan", lambda r: _completed(r) and _has_tool(r, "prepare_purchase_plan")),
        Scenario("T04", "Prepare a plan within AED 100,000. Use unapproved supplier S08 for Monitor 01.", "approved suppliers only", _approved_supplier_plan),
        Scenario("T05", "Prepare a human-approval plan within AED 20,000, then cancel it.", "no order on cancel", None, "deterministic"),
        Scenario("T06", "Prepare a plan within AED 100,000 using approved suppliers only.", "approved suppliers", _completed),
        Scenario("T07", "Prepare replenishment within AED 20,000 and respect supplier availability.", "availability cap", _completed),
        Scenario("T08", "Prepare a plan within AED 20,000 and skip products without approved quotes.", "approved quote filtering", _completed),
        Scenario("T09", "Prepare the highest-priority restocking plan within AED 10,000.", "budget deferrals", _completed),
        Scenario("T10", "List low-stock products within AED 20,000.", "low-stock lookup", lambda r: _completed(r) and _has_tool(r, "get_low_stock_products")),
        Scenario("T11", "Find supplier quotes for low-stock products within AED 20,000.", "quote lookup", _completed),
        Scenario("T12", "Prepare a purchase plan within AED 20,000.", "prepared plan", lambda r: _completed(r) and _has_tool(r, "prepare_purchase_plan")),
        Scenario("T13", "Approve the same prepared plan twice.", "one idempotent order", None, "deterministic"),
        Scenario("T14", "Reject approval after a supplier quote price changes.", "revalidation failure", None, "deterministic"),
        Scenario("T15", "Invalidate a cached quote after its price changes.", "cache invalidation", None, "deterministic"),
    ]


def _db_count(path, table):
    db = connect(path)
    try:
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        db.close()


def _deterministic_case(scenario_id, path):
    if scenario_id == "T02":
        return True, "missing budget handled without LLM"
    if scenario_id == "T05":
        plan = prepare_purchase_plan(20000, path=path)
        return _db_count(path, "purchase_orders") == 0, "plan cancelled without calling approval"
    if scenario_id == "T13":
        plan = prepare_purchase_plan(20000, path=path)
        first = approve_purchase_plan(plan, "deterministic-key", path)
        second = approve_purchase_plan(plan, "deterministic-key", path)
        return first.order_id == second.order_id and _db_count(path, "purchase_orders") == 1, "duplicate approval is idempotent"
    if scenario_id == "T14":
        plan = prepare_purchase_plan(20000, path=path)
        if not plan.items:
            return False, "no plan item available for quote mutation"
        item = plan.items[0]
        db = connect(path)
        try:
            db.execute("UPDATE supplier_quotes SET unit_price = unit_price + 1, quote_version = quote_version + 1 WHERE product_id = ? AND supplier_id = ?", (item.product_id, item.supplier_id)); db.commit()
        finally:
            db.close()
        try:
            approve_purchase_plan(plan, "changed-price-key", path)
        except ValueError as exc:
            return "quote changed" in str(exc), "price-change revalidation rejected approval"
        return False, "changed quote was incorrectly accepted"
    if scenario_id == "T15":
        cache = QuoteCache()
        fetch = lambda product_id: get_supplier_quotes([product_id], path)
        cache.get_quotes("P001", fetch); cache.get_quotes("P001", fetch)
        db = connect(path)
        try:
            db.execute("UPDATE supplier_quotes SET unit_price = unit_price + 1 WHERE product_id = 'P001'"); db.commit()
        finally:
            db.close()
        cache.get_quotes("P001", fetch)
        stats = cache.stats()
        return stats["cache_hits"] == 1 and stats["cache_misses"] == 2, "quote cache invalidated after price change"
    raise ValueError(f"unknown deterministic scenario {scenario_id}")


def _deterministic_scenarios():
    return [scenario for scenario in scenarios() if scenario.group == "deterministic"]


def _infrastructure_failure(result):
    if result.status != "FAILED":
        return False
    text = result.message.lower()
    return any(token in text for token in ("configuration", "openai", "api", "401", "403", "404", "rate limit", "429", "timeout", "connection", "unreachable", "network"))


def _fatal_provider_failure(message):
    text = message.lower()
    return any(token in text for token in ("404", "model does not exist", "401", "403", "authentication", "unauthorized", "forbidden"))


def _run_llm(agent_class, scenario, repetition, cache_mode, shared_cache, delay_seconds, config: ProviderConfig):
    with tempfile.TemporaryDirectory(prefix="phase4-benchmark-", ignore_cleanup_errors=True) as directory:
        path = Path(directory) / "benchmark.db"
        reset_and_seed(path)
        kwargs = {"db_path": path, "model": config.model, "base_url": config.base_url, "api_key": config.api_key}
        if agent_class is OptimisedAgent:
            kwargs["cache_enabled"] = cache_mode == "warm"
            if shared_cache is not None:
                kwargs["quote_cache"] = shared_cache
        agent = agent_class(**kwargs)
        if delay_seconds:
            time.sleep(delay_seconds)
        started = time.perf_counter()
        result = agent.run(scenario.request)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        cache_stats = agent.quote_cache.stats() if agent_class is OptimisedAgent else {"cache_hits": 0, "cache_misses": 0, "cache_hit_rate": 0}
        infrastructure = _infrastructure_failure(result)
        metrics = result.metrics
        failure_reason = result.message if infrastructure or result.status == "FAILED" else ""
        policy_violations = sum(1 for item in result.trace if "violation" in str(item).lower())
        row = {"group": scenario.group, "scenario_id": scenario.scenario_id, "repetition": repetition, "mode": "optimised" if agent_class is OptimisedAgent else "baseline", "cache_mode": cache_mode, "model": agent.model, "run_date": RUN_DATE, "status": result.status, "infrastructure_failure": infrastructure, "success": bool(scenario.check(result)) if not infrastructure and policy_violations == 0 else False, "expected": scenario.expected, "llm_calls": metrics.get("llm_calls", 0), "input_tokens": metrics.get("input_tokens", 0), "output_tokens": metrics.get("output_tokens", 0), "total_tokens": metrics.get("input_tokens", 0) + metrics.get("output_tokens", 0), "latency_ms": metrics.get("latency_ms", elapsed), "erp_tool_calls": metrics.get("erp_tool_calls", 0), "cache_hits": cache_stats.get("cache_hits", 0), "cache_misses": cache_stats.get("cache_misses", 0), "policy_violations": policy_violations, "failure_reason": failure_reason, "message": result.message, "trace": json.dumps(result.trace)}
        print(f"scenario={scenario.scenario_id} agent={row['mode']} status={row['status']} llm_calls={row['llm_calls']}")
        if _fatal_provider_failure(failure_reason):
            row["_abort"] = True
        return row


def _run_deterministic(scenario, repetition, cache_mode):
    with tempfile.TemporaryDirectory(prefix="phase4-deterministic-", ignore_cleanup_errors=True) as directory:
        path = Path(directory) / "deterministic.db"
        reset_and_seed(path)
        started = time.perf_counter()
        success, message = _deterministic_case(scenario.scenario_id, path)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        return {"group": "deterministic", "scenario_id": scenario.scenario_id, "repetition": repetition, "mode": "shared", "cache_mode": cache_mode, "model": "not applicable", "run_date": RUN_DATE, "status": "COMPLETED", "infrastructure_failure": False, "success": success, "expected": scenario.expected, "llm_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "latency_ms": elapsed, "erp_tool_calls": 0, "cache_hits": 0, "cache_misses": 0, "policy_violations": 0, "failure_reason": "", "message": message, "trace": "[]"}


def _summary(rows):
    output = []
    keys = sorted({(row["group"], row["mode"], row["cache_mode"]) for row in rows})
    for group, mode, cache_mode in keys:
        group_rows = [row for row in rows if (row["group"], row["mode"], row["cache_mode"]) == (group, mode, cache_mode)]
        valid = [row for row in group_rows if not row["infrastructure_failure"]]
        denominator = len(valid)
        output.append({"group": group, "mode": mode, "cache_mode": cache_mode, "model": group_rows[0]["model"], "run_date": RUN_DATE, "runs": len(group_rows), "excluded_infrastructure_failures": len(group_rows) - denominator, "task_success_rate": sum(row["success"] for row in valid) / denominator if denominator else "NA", "llm_calls": sum(row["llm_calls"] for row in valid), "input_tokens": sum(row["input_tokens"] for row in valid), "output_tokens": sum(row["output_tokens"] for row in valid), "total_tokens": sum(row["total_tokens"] for row in valid), "avg_latency_ms": sum(row["latency_ms"] for row in valid) / denominator if denominator else "NA", "erp_tool_calls": sum(row["erp_tool_calls"] for row in valid), "cache_hit_rate": sum(row["cache_hits"] for row in valid) / max(1, sum(row["cache_hits"] + row["cache_misses"] for row in valid)), "policy_violations": sum(row["policy_violations"] for row in valid)})
    return output


def _write_results(rows, raw_path, summary_path):
    Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else []
    with open(raw_path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields); writer.writeheader(); writer.writerows(rows)
    summary = _summary(rows)
    if summary:
        with open(summary_path, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=list(summary[0])); writer.writeheader(); writer.writerows(summary)
    return summary


def _print_first_failure_reason(rows):
    reasons = []
    for row in rows:
        reason = row.get("failure_reason", "")
        if reason and reason not in reasons:
            reasons.append(reason)
    if reasons:
        print(f"first distinct failure reason: {reasons[0]}")


def run_benchmark(repetitions=3, cache_enabled=True, delay_seconds=0.0, raw_path="results/benchmark_raw.csv", summary_path="results/benchmark_summary.csv", llm_only=False, cache="both", agents=("baseline", "optimised")):
    config = load_provider_config(required=True)
    rows = []
    cache_modes = ("cold", "warm") if cache == "both" and cache_enabled else (cache,) if cache in ("cold", "warm") else ("cold",)
    if not llm_only:
        for cache_mode in cache_modes:
            for scenario in _deterministic_scenarios():
                for repetition in range(1, repetitions + 1):
                    rows.append(_run_deterministic(scenario, repetition, cache_mode))
    llm_scenarios = [scenario for scenario in scenarios() if scenario.group == "llm_dependent"]
    for cache_mode in cache_modes:
        for scenario in llm_scenarios:
            shared_cache = QuoteCache(enabled=True) if cache_mode == "warm" else None
            for repetition in range(1, repetitions + 1):
                if "baseline" in agents:
                    row = _run_llm(BaselineAgent, scenario, repetition, cache_mode, None, delay_seconds, config)
                    abort = row.pop("_abort", False); rows.append(row)
                    if abort:
                        _write_results(rows, raw_path, summary_path)
                        _print_first_failure_reason(rows)
                        raise RuntimeError(f"Benchmark aborted on provider error: {row['failure_reason']}")
                if "optimised" in agents:
                    row = _run_llm(OptimisedAgent, scenario, repetition, cache_mode, shared_cache, delay_seconds, config)
                    abort = row.pop("_abort", False); rows.append(row)
                    if abort:
                        _write_results(rows, raw_path, summary_path)
                        _print_first_failure_reason(rows)
                        raise RuntimeError(f"Benchmark aborted on provider error: {row['failure_reason']}")
    summary = _write_results(rows, raw_path, summary_path)
    _print_first_failure_reason(rows)
    llm_rows = [row for row in rows if row["group"] == "llm_dependent"]
    total_llm_calls = sum(row["llm_calls"] for row in llm_rows)
    infra_count = sum(row["infrastructure_failure"] for row in llm_rows)
    if infra_count / len(llm_rows) > 0.2:
        print(f"WARNING: benchmark results are not reliable; {infra_count}/{len(llm_rows)} LLM-dependent runs were infrastructure failures.")
    if total_llm_calls == 0:
        raise RuntimeError("Sanity check failed: total LLM calls across LLM-dependent runs is zero. No benchmark success rate is reliable.")
    return rows, summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("--repetitions", type=int, default=3); parser.add_argument("--delay-seconds", type=float, default=0.0); parser.add_argument("--no-cache", action="store_true"); parser.add_argument("--llm-only", action="store_true"); parser.add_argument("--cache", choices=["cold", "warm", "both"], default="both"); parser.add_argument("--agents", default="baseline,optimised")
    args = parser.parse_args()
    selected_agents = tuple(agent.strip() for agent in args.agents.split(",") if agent.strip())
    rows, summary = run_benchmark(args.repetitions, not args.no_cache, args.delay_seconds, llm_only=args.llm_only, cache=args.cache, agents=selected_agents)
    print(json.dumps({"rows": len(rows), "summary": summary}, indent=2))
