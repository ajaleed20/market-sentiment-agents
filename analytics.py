"""
analytics.py - deterministic statistics the agents call as tools (pure Python, no numpy).

Core question: "Is the hype AHEAD of the price, or just ECHOING it?"
  * Echo        : sentiment matches SAME-day returns only -> news reacts to price, no timing value
  * Leading     : sentiment matches NEXT-day returns      -> early signal worth monitoring
  * Contrarian  : sentiment predicts the OPPOSITE next-day move -> hype is a fade signal
  * No link / Insufficient data
Plus: track record (hit rate), divergence / hype alerts, direction alignment, 1-month trend outlook.
"""
import math
import statistics as st

from config import FORECAST_DAYS


def _pct(a, b):
    return round((a / b - 1) * 100, 2) if a and b else None


def price_stats(p: dict) -> dict:
    c = p.get("closes") or []
    if len(c) < 2 or not p.get("last"):
        return {"available": False}
    rets = [c[i] / c[i - 1] - 1 for i in range(1, len(c))]
    ref7, ref30 = (c[-6] if len(c) >= 6 else c[0]), (c[-22] if len(c) >= 22 else c[0])
    return {
        "available": True, "last": round(p["last"], 2), "source": p.get("source"),
        "prev_close": round(p["prev_close"], 2), "ref_7d": round(ref7, 2), "ref_30d": round(ref30, 2),
        "change_24h_pct": _pct(p["last"], p["prev_close"]),
        "change_7d_pct": _pct(p["last"], ref7),
        "change_30d_pct": _pct(p["last"], ref30),
        "volatility_daily_pct": round(st.pstdev(rets) * 100, 2) if len(rets) > 1 else None,
    }


def daily_returns(dates: list, closes: list) -> dict:
    return {dates[i]: (closes[i] / closes[i - 1] - 1) * 100 for i in range(1, len(closes))}


def _corr(xs, ys):
    if len(xs) < 5 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    try:
        return round(st.correlation(xs, ys), 3)
    except st.StatisticsError:
        return None


def _pairs(sent_daily: dict, returns: dict, lag: int):
    days = sorted(returns)
    return [(sent_daily[d], returns[days[i + lag]]) for i, d in enumerate(days)
            if d in sent_daily and i + lag < len(days)]


def correlate(sent_daily: dict, returns: dict, lag: int = 0) -> dict:
    """lag=0 same day (echo test); lag=1 sentiment today vs next trading day's return (lead test)."""
    pr = _pairs(sent_daily, returns, lag)
    return {"r": _corr([p[0] for p in pr], [p[1] for p in pr]), "n": len(pr)}


def hit_rate(sent_daily: dict, returns: dict) -> dict:
    """Track record: on above-median-sentiment days, did the NEXT day rise (and vice versa)?"""
    pr = _pairs(sent_daily, returns, 1)
    if len(pr) < 5:
        return {"rate": None, "n": len(pr)}
    med = st.median(p[0] for p in pr)
    hits = [(s > med) == (r > 0) for s, r in pr if s != med and r != 0]
    return {"rate": round(100 * sum(hits) / len(hits), 1) if len(hits) >= 5 else None, "n": len(hits)}


def pattern(same: dict, nxt: dict) -> str:
    rs, rn = same.get("r"), nxt.get("r")
    if rs is None and rn is None:
        return "Insufficient data"
    a_s, a_n = abs(rs or 0), abs(rn or 0)
    if a_n >= 0.2 and a_n >= 0.8 * a_s:
        return "Leading" if rn > 0 else "Contrarian"
    if a_s >= 0.2:
        return "Echo"
    return "No link"


def _align(sent, price):
    if sent is None or price is None or abs(sent) < 0.02 or abs(price) < 0.1:
        return "unclear"
    return "direct" if (sent > 0) == (price > 0) else "inverse"


def alerts(p: dict, s: dict) -> list[str]:
    """Investor alerts from price vs sentiment divergence and extremes."""
    if s.get("count", 0) < 10:
        return []
    out, c7, c30 = [], p.get("change_7d_pct"), p.get("change_30d_pct")
    trend, l7 = s.get("trend_7d"), s.get("last7d_avg")
    if c7 is not None and trend is not None:
        if c7 > 2 and trend < -0.05:
            out.append("Bearish divergence: price up while sentiment fades")
        if c7 < -2 and trend > 0.05:
            out.append("Bullish divergence: price down while sentiment improves")
    if l7 is not None and c30 is not None:
        if l7 > 0.3 and c30 > 15:
            out.append("Hype risk: euphoric sentiment after a big run-up")
        if l7 < -0.2 and c30 < -15:
            out.append("Capitulation watch: very negative mood after a big drop")
    return out


TAKEAWAY = {
    "Leading": "Sentiment has moved BEFORE price: treat sharp sentiment shifts as an early signal to review the position.",
    "Contrarian": "Sentiment spikes preceded OPPOSITE moves: treat hype as a fade signal, avoid chasing headlines.",
    "Echo": "News mostly ECHOES price moves: headlines add little timing value; rely on trend and fundamentals.",
    "No link": "No reliable sentiment-price link recently: sentiment is not useful for timing this asset.",
    "Insufficient data": "Too little overlapping data to judge the sentiment-price link.",
}


def relationship(sent: dict, prices: dict, pstats: dict) -> dict:
    rets = daily_returns(prices.get("dates", []), prices.get("closes", []))
    daily = sent.get("daily", {})
    same, nxt = correlate(daily, rets, 0), correlate(daily, rets, 1)
    pat = pattern(same, nxt)
    return {
        "corr_same_day": same, "corr_next_day": nxt, "pattern": pat, "hit_rate": hit_rate(daily, rets),
        "alignment_24h": _align(sent.get("change_24h"), pstats.get("change_24h_pct")),
        "alignment_30d": _align(sent.get("avg"), pstats.get("change_30d_pct")),
        "alerts": alerts(pstats, sent), "takeaway": TAKEAWAY[pat],
    }


def forecast(prices: dict, sent: dict, rel: dict, horizon: int = FORECAST_DAYS) -> dict:
    """1-month outlook: price trend always counts; sentiment only counts if it has LED price recently."""
    c = (prices.get("closes") or [])[-60:]
    if len(c) < 15:
        return {"available": False}
    slope, _ = st.linear_regression(list(range(len(c))), [math.log(v) for v in c])
    vol = st.pstdev([math.log(c[i] / c[i - 1]) for i in range(1, len(c))])
    trend_pct = (math.exp(slope * horizon) - 1) * 100
    band = (math.exp(vol * math.sqrt(horizon)) - 1) * 100

    pat = rel.get("pattern")
    shift = sent.get("trend_7d") or 0
    s_vote = (1 if shift > 0.03 else -1 if shift < -0.03 else 0) if pat in ("Leading", "Contrarian") else 0
    if pat == "Contrarian":
        s_vote = -s_vote
    votes = (1 if trend_pct > 1 else -1 if trend_pct < -1 else 0) + s_vote
    signal = {2: "Bullish", 1: "Mildly bullish", 0: "Neutral", -1: "Mildly bearish", -2: "Bearish"}[votes]
    if votes > 0 and any("Bearish" in a or "Hype" in a for a in rel.get("alerts", [])):
        signal += " (caution)"

    r_lead = abs((rel.get("corr_next_day") or {}).get("r") or 0)
    hr = (rel.get("hit_rate") or {}).get("rate") or 0
    conf = "Medium" if pat in ("Leading", "Contrarian") and r_lead >= 0.3 and hr >= 60 else "Low"
    last = prices.get("last") or c[-1]
    return {"available": True, "horizon_days": horizon, "trend_pct": round(trend_pct, 2),
            "range_pct": [round(trend_pct - band, 2), round(trend_pct + band, 2)],
            "projected_price": round(last * (1 + trend_pct / 100), 2), "signal": signal, "confidence": conf,
            "sentiment_used": s_vote != 0}


# ------------------------------------------------------------------ investor call-out
PERSISTENCE = 0.5      # assume only half of the recent trend persists (shrinks over-confident momentum)


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def pick_score(fc: dict, rel: dict, sent: dict) -> dict:
    """Model-implied probability that the price is HIGHER in 1 and 2 months.
    Base: P(return > 0) from the (shrunk) trend and volatility. Adjusted only by evidence:
    +/-5 pts if sentiment has LED price with hit rate >= 60%; -5 pts per bearish-divergence/hype alert,
    +3 pts for a bullish divergence. Clipped to 5-95%."""
    if not fc.get("available"):
        return {"available": False}
    mu1 = fc["trend_pct"] * PERSISTENCE
    sd1 = max((fc["range_pct"][1] - fc["range_pct"][0]) / 2, 0.5)
    p1, p2 = _phi(mu1 / sd1), _phi(2 * mu1 / (sd1 * math.sqrt(2)))
    reasons = [f"trend {fc['trend_pct']:+.1f}%/month, volatility ±{sd1:.1f}%"]

    adj, pat = 0.0, rel.get("pattern")
    hr, shift = (rel.get("hit_rate") or {}).get("rate"), sent.get("trend_7d")
    if pat in ("Leading", "Contrarian") and hr and hr >= 60 and shift and abs(shift) > 0.03:
        d = (1 if shift > 0 else -1) * (1 if pat == "Leading" else -1)
        adj += 0.05 * d
        reasons.append(f"sentiment {pat.lower()} (hit rate {hr:.0f}%) points {'up' if d > 0 else 'down'}")
    for a in rel.get("alerts", []):
        if a.startswith(("Bearish", "Hype")):
            adj -= 0.05
        elif a.startswith("Bullish"):
            adj += 0.03
        reasons.append(a.split(":")[0].lower())
    clip = lambda p: min(0.95, max(0.05, p + adj))  # noqa: E731
    p1, p2 = clip(p1), clip(p2)
    return {"available": True, "prob_up_1m": round(p1 * 100), "prob_up_2m": round(p2 * 100),
            "score": round((p1 + p2) * 50), "reasons": reasons}


def rank_picks(rows: list[dict], top_n: int = 3) -> dict:
    """rows: [{symbol, name, type, pick:{...}, fc_range, chg_30d}] -> top picks + caution list."""
    inv = [r for r in rows if r["type"] != "private" and r["pick"].get("available")]
    inv.sort(key=lambda r: r["pick"]["score"], reverse=True)
    top = [r for r in inv if r["pick"]["prob_up_1m"] >= 55][:top_n]
    caution = [r for r in inv if r["pick"]["prob_up_1m"] <= 45
               or any(a.startswith(("Bearish", "Hype")) for a in r.get("alerts", []))]
    slim = lambda r: {"symbol": r["symbol"], "name": r["name"], "prob_up_1m": r["pick"]["prob_up_1m"],  # noqa: E731
                      "prob_up_2m": r["pick"]["prob_up_2m"], "range_1m": r.get("fc_range"),
                      "pattern": r.get("pattern"), "reasons": r["pick"]["reasons"]}
    return {"top": [slim(r) for r in top], "caution": [slim(r) for r in caution[::-1][:4]],
            "ranking": [r["symbol"] for r in inv],
            "method": "Model-implied probability of a higher price in 1 and 2 months: recent trend (half assumed "
                      "to persist) vs volatility, adjusted only where sentiment has proven to lead price and for "
                      "divergence/hype alerts."}
