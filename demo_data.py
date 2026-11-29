"""
demo_data.py - realistic SYNTHETIC prices, news and social posts (DATA_MODE=demo).
Zero network, zero API calls: lets you run and test the whole dashboard offline.
Each asset gets a deterministic pattern (Leading / Echo / Contrarian / No link) so every feature shows up.
"""
import hashlib
import random
from datetime import datetime, timedelta, timezone

from config import WATCHLIST

NOW = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
DAYS = [NOW - timedelta(days=90 - i) for i in range(91)]
MODES = ["lead", "echo", "contra", "none"]
POS = ["{n} shares surge after strong demand", "{n} stock rallies as analysts upgrade",
       "{n} beats expectations, investors bullish", "{n} hits record on upbeat outlook"]
NEG = ["{n} stock plunges on weak outlook", "{n} shares tumble after downgrade",
       "{n} faces lawsuit, shares fall", "{n} misses estimates, investors worried"]


def _seed(s: str) -> int:
    return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)


def _returns(sym: str) -> list[float]:
    rnd = random.Random(_seed(sym))
    drift = rnd.uniform(-0.25, 0.35)
    return [rnd.gauss(drift, 1.8) for _ in DAYS]


def prices(sym: str) -> dict:
    closes = [100.0 + _seed(sym) % 400]
    for x in _returns(sym)[1:]:
        closes.append(closes[-1] * (1 + x / 100))
    closes = [round(c, 2) for c in closes]
    return {"dates": [d.date().isoformat() for d in DAYS], "closes": closes, "last": closes[-1],
            "prev_close": closes[-2], "source": "Demo data", "error": None}


def _symbol_for(query: str) -> str:
    for s, c in WATCHLIST.items():
        if query in (c["news"], c["social"]):
            return s
    return query


def items(query: str, kind: str) -> dict:
    sym = _symbol_for(query)
    cfg = WATCHLIST.get(sym, {"name": query, "type": "stock"})
    mode = MODES[_seed(sym) % 4]
    rnd = random.Random(_seed(sym + kind))
    r = _returns(sym if cfg["type"] != "private" else "AMZN")
    out = []
    for i in range(60, 91):
        x = r[min(i + 1, 90)] if mode in ("lead", "contra") else r[i]
        x = -x if mode == "contra" else rnd.gauss(0, 1.8) if mode == "none" else x
        for k in range(rnd.randint(2, 4) if kind == "news" else rnd.randint(1, 2)):
            tpl = rnd.choice(POS if x + rnd.gauss(0, 0.8) > 0 else NEG)
            out.append({"text": tpl.format(n=cfg["name"].split(" (")[0]),
                        "time": DAYS[i].replace(hour=8 + k).isoformat(),
                        "source": f"Demo {kind}", "url": ""})
    return {"items": out, "error": None}
