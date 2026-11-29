"""
scheduler.py - LOCAL periodic pulls (Vercel's free plan only allows daily cron, so scheduling runs here).

  python scheduler.py              # one run -> snapshot/latest.json + a row per symbol in data/history.csv
  python scheduler.py --every 15   # repeat every 15 minutes (Ctrl+C to stop); use 60 after testing

snapshot/latest.json is committed to GitHub: the live app shows it instantly (no AI cost) and falls back
to it if live data sources are down. data/history.csv is the change record of every pull.
"""
import csv
import sys
import time
from pathlib import Path

import sources as SRC
from agents import SNAPSHOT, _save_json, run_pipeline
from config import WATCHLIST
from llm_client import usd

HISTORY = Path(__file__).resolve().parent / "data" / "history.csv"
FIELDS = ["generated_at", "symbol", "price", "chg_24h", "chg_30d", "sent_avg", "sent_24h_chg", "items",
          "align_24h", "align_30d", "pattern", "r_next", "r_same", "hit_rate", "fc_1m", "prob_up_1m", "prob_up_2m", "signal"]


def run_once():
    rep = run_pipeline(list(WATCHLIST))
    if not rep["has_data"]:
        print("No data retrieved (network?). Snapshot not updated.")
        return
    if SRC.DATA_MODE == "demo":
        print("DEMO data: results printed only; snapshot and history NOT saved (use DATA_MODE=live).")
        _print(rep)
        return
    _save_json(SNAPSHOT, rep)
    HISTORY.parent.mkdir(exist_ok=True)
    new = not HISTORY.exists()
    with open(HISTORY, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rep["rows"]:
            w.writerow({"generated_at": rep["generated_at"], **r, "prob_up_1m": r["pick"].get("prob_up_1m"),
                        "prob_up_2m": r["pick"].get("prob_up_2m")})
    print(f"[{rep['generated_at']}] snapshot saved")
    _print(rep)


def _print(rep):
    print(f"  AI calls {rep['llm']['calls']} "
          f"(cached {rep['llm']['cache_hits']}) cost {usd(rep['llm']['cost_usd'])}")
    for r in rep["rows"]:
        print(f"  {r['symbol']:9} price {r['price']}  24h {r['chg_24h']}%  sent {r['sent_avg']}  "
              f"pattern {r['pattern']:10} alerts {len(r['alerts'])} signal {r['signal']}")
    print("  TOP PICKS (1-2 months):", ", ".join(f"{p['symbol']} {p['prob_up_1m']}%" for p in rep["picks"]["top"]) or "none")
    if rep["issues"]:
        print("  notes:", "; ".join(rep["issues"])[:500])


if __name__ == "__main__":
    every = int(sys.argv[sys.argv.index("--every") + 1]) if "--every" in sys.argv else 0
    while True:
        try:
            run_once()
        except Exception as e:  # noqa: BLE001 - keep the loop alive
            print("Run failed:", type(e).__name__, e)
        if not every:
            break
        time.sleep(every * 60)
