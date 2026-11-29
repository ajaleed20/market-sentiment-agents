"""
check_sources.py - FREE check that every public data source answers from your network (no LLM calls).

  python check_sources.py
"""
import time

import sources as SRC
from config import WATCHLIST

t0 = time.time()
print("PRICES")
for s, cfg in WATCHLIST.items():
    if cfg["type"] == "private":
        continue
    p = SRC.fetch_prices(s, cfg)
    print(f"  {s:6} {'OK ' if p['last'] else 'FAIL'} source={p['source']} last={p['last']} "
          f"points={len(p['closes'])} {p['error'] or ''}")

print("NEWS / SOCIAL (TSLA, ANTHROPIC)")
for s in ("TSLA", "ANTHROPIC"):
    cfg = WATCHLIST[s]
    n = SRC.fetch_news(cfg["news"], s if cfg["type"] == "stock" else None)
    so = SRC.fetch_social(cfg["social"])
    print(f"  {s:9} news={len(n['items'])} {n['error'] or ''}")
    print(f"  {s:9} social={len(so['items'])} {so['error'] or ''}")
    if n["items"]:
        print("     e.g.", n["items"][0]["time"][:16], n["items"][0]["text"][:90])
print(f"done in {time.time() - t0:.1f}s  (Reddit often blocks; that's fine, HN still provides social posts)")
