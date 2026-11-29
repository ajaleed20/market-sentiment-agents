"""
cost_report.py - exactly what the AI has cost so far, what the cache saved, and how many runs you have left.
FREE: reads the local usage log + asks the gateway for the key's total spend (no tokens used).

  python cost_report.py
"""
import json
import os
from collections import defaultdict
from datetime import datetime

import llm_client as L

RUN_CALLS = 6                                       # AI calls in one full analysis run (4 Haiku + 2 Sonnet)
RESERVE = float(os.getenv("JUDGING_RESERVE_USD", "20"))
PRICE = L.PRICE


def tier(model: str) -> str:
    return "smart" if model == L.MODEL_SMART else "fast"


def main():
    log = L.CACHE_DIR / "usage.jsonl"
    rows = []
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass

    per = defaultdict(lambda: {"calls": 0, "hits": 0, "in": 0, "out": 0, "cost": 0.0, "est": 0.0})
    days = defaultdict(float)
    for r in rows:
        m = per[r.get("model", "?")]
        if r.get("cache"):
            m["hits"] += 1
            continue
        t = tier(r.get("model", ""))
        tin, tout = r.get("in") or 0, r.get("out") or 0
        est = tin / 1e6 * PRICE["in"][t] + tout / 1e6 * PRICE["out"][t]
        cost = r.get("cost_usd") or est
        m["calls"] += 1
        m["in"] += tin
        m["out"] += tout
        m["cost"] += cost
        m["est"] += est
        days[datetime.fromtimestamp(r.get("ts", 0)).date().isoformat()] += cost

    print("=" * 66)
    print(" AI COST REPORT (this computer's usage log)")
    print("=" * 66)
    if not rows:
        print(" No AI calls logged yet on this computer.")
    tot_calls = tot_hits = 0
    tot_cost = saved = 0.0
    for model, m in per.items():
        avg = m["cost"] / m["calls"] if m["calls"] else 0
        tot_calls += m["calls"]
        tot_hits += m["hits"]
        tot_cost += m["cost"]
        saved += avg * m["hits"]
        print(f" {model:20} live calls {m['calls']:4}  cache hits {m['hits']:4}  tokens in {m['in']:8,} "
              f"out {m['out']:7,}  cost {L.usd(m['cost'])}  (avg {L.usd(avg)}/call)")
    if rows:
        print("-" * 66)
        print(f" TOTAL live calls {tot_calls}, cache hits {tot_hits} "
              f"({100 * tot_hits / max(1, tot_calls + tot_hits):.0f}% served free), cost ${tot_cost:.4f}")
        print(f" Cache saved about {L.usd(saved)}")
        for d, c in sorted(days.items()):
            print(f"   {d}: ${c:.4f}")
    avg = {tier(k): v["cost"] / v["calls"] for k, v in per.items() if v["calls"]}
    per_run = (4 * avg.get("fast", avg.get("smart", 0)) + 2 * avg.get("smart", avg.get("fast", 0))) if avg else None

    print("=" * 66)
    print(" BUDGET (whole key: local runs + Vercel + judges)")
    print("=" * 66)
    spent, src = L.current_spend(force=True)
    if src != "gateway":
        print(" Gateway spend not available; using this computer's log only (Vercel usage NOT included!).")
    left = L.BUDGET_TOTAL - spent
    print(f" Spent ${spent:.4f} of ${L.BUDGET_TOTAL:.2f} (source: {src})  ->  left ${left:.4f}")
    print(f" Budget guard (LLM_BUDGET_STOP_USD) pauses AI at ${L.BUDGET_STOP:.2f}  ->  "
          f"${max(0, L.BUDGET_STOP - spent):.4f} of AI spending left before it stops")
    print(f" Judging reserve (JUDGING_RESERVE_USD): ${RESERVE:.2f}  ->  testing allowance "
          f"${L.BUDGET_TOTAL - RESERVE - 2:.2f} (keeping a $2 safety margin)")
    if per_run:
        print(f" Average full run ≈ {L.usd(per_run)}  ({RUN_CALLS} calls)")
        print(f" Runs left before the guard:          {max(0, int((L.BUDGET_STOP - spent) / per_run))}")
        print(f" Runs you can still use for testing (keeping ${RESERVE:.0f} for judging): "
              f"{max(0, int((min(L.BUDGET_STOP, L.BUDGET_TOTAL - RESERVE - 2) - spent) / per_run))}")
    else:
        print(" Run one live analysis first to measure the cost per run.")
    runs_file = L.CACHE_DIR / "runs.jsonl"
    if runs_file.exists():
        runs = [json.loads(x) for x in runs_file.read_text(encoding="utf-8").splitlines()[-8:] if x.strip()]
        print("=" * 66)
        print(" RECENT RUNS (newest last)")
        print("=" * 66)
        for r in runs:
            print(f" {r['at'][:16]}  {r['data_mode']:4}  {r['secs']:5}s  AI calls {r['llm']['calls']} "
                  f"(cached {r['llm']['cache_hits']})  {L.usd(r['llm']['cost_usd'])}  data API ok {r['api_ok']}, failed {r['api_failed']}")
    if left < RESERVE:
        print(f" WARNING: less than ${RESERVE:.0f} left. Stop testing live; keep the rest for judging.")


if __name__ == "__main__":
    main()
