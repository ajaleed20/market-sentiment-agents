"""
sentiment.py - VADER + TextBlob ensemble with a finance word list (generic lexicons score
"stock soars" as neutral). Score range -1..+1.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from textblob import TextBlob
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

FIN_LEXICON = {
    "soar": 2.5, "soars": 2.5, "soared": 2.5, "surge": 2.3, "surges": 2.3, "surged": 2.3,
    "rally": 2.0, "rallies": 2.0, "rallied": 2.0, "jump": 1.6, "jumps": 1.6, "jumped": 1.6,
    "gain": 1.5, "gains": 1.5, "beat": 1.8, "beats": 1.8, "upgrade": 2.0, "upgraded": 2.0,
    "bullish": 2.5, "outperform": 2.0, "record": 1.2, "boom": 2.0, "booming": 2.0, "rebound": 1.6,
    "plunge": -2.8, "plunges": -2.8, "plunged": -2.8, "slump": -2.3, "slumps": -2.3, "tumble": -2.3,
    "tumbles": -2.3, "sink": -1.8, "sinks": -1.8, "fall": -1.5, "falls": -1.5, "drop": -1.5,
    "drops": -1.5, "miss": -1.8, "misses": -1.8, "downgrade": -2.2, "downgraded": -2.2,
    "bearish": -2.5, "underperform": -2.0, "layoffs": -2.0, "lawsuit": -1.8, "probe": -1.5,
    "recall": -1.8, "selloff": -2.3, "sell-off": -2.3, "crash": -3.0, "crashes": -3.0, "loss": -1.6,
    "losses": -1.6, "weak": -1.5, "volatile": -0.8, "bubble": -1.5,
}

_vader = SentimentIntensityAnalyzer()
_vader.lexicon.update(FIN_LEXICON)


W_VADER, W_TEXTBLOB, THRESHOLD = 0.65, 0.35, 0.05


def score_detail(text: str) -> dict:
    """score = 0.65 x VADER compound (with finance words) + 0.35 x TextBlob polarity, range -1..+1."""
    if not text or not text.strip():
        return {"vader": 0.0, "textblob": 0.0, "score": 0.0}
    v = _vader.polarity_scores(text)["compound"]
    t = TextBlob(text).sentiment.polarity
    return {"vader": round(v, 3), "textblob": round(t, 3), "score": round(W_VADER * v + W_TEXTBLOB * t, 4)}


def score(text: str) -> float:
    return score_detail(text)["score"]


def label(s: float) -> str:
    return "positive" if s > THRESHOLD else "negative" if s < -THRESHOLD else "neutral"


def summarize(items: list[dict], now: datetime | None = None) -> dict:
    """Aggregate scored items: overall stats, daily series, last-24h vs previous-24h change."""
    now = now or datetime.now(timezone.utc)
    scored = []
    for it in items:
        try:
            t = datetime.fromisoformat(it["time"])
        except (KeyError, ValueError):
            continue
        scored.append({**it, "dt": t, **score_detail(it.get("text", ""))})

    n = len(scored)
    if n == 0:
        return {"count": 0, "avg": 0.0, "pos_pct": 0, "neg_pct": 0, "neu_pct": 0, "daily": {},
                "last24h_avg": None, "prev24h_avg": None, "change_24h": None, "last24h_count": 0,
                "last7d_avg": None, "prior_avg": None, "trend_7d": None, "daily_counts": {},
                "examples": [], "top_positive": [], "top_negative": []}

    labels = [label(s["score"]) for s in scored]
    daily = defaultdict(list)
    for s in scored:
        daily[s["dt"].date().isoformat()].append(s["score"])

    def window_avg(start_h, end_h):
        vals = [s["score"] for s in scored if now - timedelta(hours=end_h) <= s["dt"] < now - timedelta(hours=start_h)]
        return (round(sum(vals) / len(vals), 4), len(vals)) if vals else (None, 0)

    l24, c24 = window_avg(0, 24)
    p24, _ = window_avg(24, 48)
    l7, _ = window_avg(0, 24 * 7)
    pr, _ = window_avg(24 * 7, 24 * 31)
    ranked = sorted(scored, key=lambda s: s["score"])
    neutral = [s for s in scored if label(s["score"]) == "neutral"]
    picks = ranked[::-1][:3] + ranked[:3] + neutral[:2]
    seen, examples = set(), []
    for s in picks:                                   # strongest positive, strongest negative, some neutral
        if s["text"] not in seen:
            seen.add(s["text"])
            examples.append({"text": s["text"][:140], "time": s["time"][:16], "source": s.get("source", ""),
                             "vader": s["vader"], "textblob": s["textblob"], "score": s["score"],
                             "label": label(s["score"])})
    return {
        "count": n,
        "avg": round(sum(s["score"] for s in scored) / n, 4),
        "pos_pct": round(100 * labels.count("positive") / n, 1),
        "neg_pct": round(100 * labels.count("negative") / n, 1),
        "neu_pct": round(100 * labels.count("neutral") / n, 1),
        "daily": {d: round(sum(v) / len(v), 4) for d, v in sorted(daily.items())},
        "daily_counts": {d: len(v) for d, v in sorted(daily.items())}, "examples": examples,
        "last24h_avg": l24, "prev24h_avg": p24, "last24h_count": c24,
        "change_24h": round(l24 - p24, 4) if l24 is not None and p24 is not None else None,
        "last7d_avg": l7, "prior_avg": pr,
        "trend_7d": round(l7 - pr, 4) if l7 is not None and pr is not None else None,
        "top_positive": [s["text"][:110] for s in ranked[::-1][:2] if s["score"] > 0.05],
        "top_negative": [s["text"][:110] for s in ranked[:2] if s["score"] < -0.05],
    }
