"""
sources.py - free, key-less public data sources. Every fetch is fail-safe: returns data + error text,
never raises. Parsers are separate pure functions (unit-tested offline).

Prices : Yahoo Finance chart API -> fallback Stooq CSV        (stocks)
         Binance public market-data API -> fallback Yahoo     (crypto)
News   : Google News RSS + Yahoo Finance RSS
Social : Hacker News (Algolia API) + Reddit public JSON (best effort; often blocked from cloud IPs)
         X/Twitter and Facebook have NO free read API, so they are not used.
"""
import csv
import html
import os
import io
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

import demo_data
from config import HTTP_TIMEOUT, LOOKBACK_DAYS

DATA_MODE = os.getenv("DATA_MODE", "live").strip().lower()      # live | demo (synthetic, no network)

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}


def _get(url: str, params: dict | None = None) -> httpx.Response:
    r = httpx.get(url, params=params, headers=UA, timeout=HTTP_TIMEOUT, follow_redirects=True)
    r.raise_for_status()
    return r


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


# ------------------------------------------------------------------ parsers (pure)
def parse_yahoo(js: dict) -> dict:
    res = js["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    pts = [(_iso(t)[:10], float(c)) for t, c in zip(res["timestamp"], closes) if c is not None]
    if len(pts) < 2:
        raise ValueError("too few price points")
    meta = res.get("meta", {})
    last = float(meta.get("regularMarketPrice") or pts[-1][1])
    # if the latest bar already holds the current price, "previous" is the bar before it
    prev = pts[-2][1] if abs(last - pts[-1][1]) / pts[-1][1] < 0.0005 else pts[-1][1]
    return {"dates": [d for d, _ in pts], "closes": [c for _, c in pts], "last": last, "prev_close": prev}


def parse_stooq(text: str) -> dict:
    rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("Close") not in (None, "", "N/D")]
    rows = rows[-90:]
    if len(rows) < 2:
        raise ValueError("too few price points")
    closes = [float(r["Close"]) for r in rows]
    return {"dates": [r["Date"] for r in rows], "closes": closes, "last": closes[-1], "prev_close": closes[-2]}


def parse_binance(rows: list) -> dict:
    if len(rows) < 2:
        raise ValueError("too few price points")
    dates = [_iso(r[0] / 1000)[:10] for r in rows]
    closes = [float(r[4]) for r in rows]
    return {"dates": dates, "closes": closes, "last": closes[-1], "prev_close": closes[-2]}


def parse_rss(xml_text: str, source: str) -> list[dict]:
    out = []
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        title = _clean(it.findtext("title") or "")
        pub = it.findtext("pubDate")
        if not title or not pub:
            continue
        try:
            dt = parsedate_to_datetime(pub)
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        src = it.find("source")
        out.append({"text": title, "time": dt.astimezone(timezone.utc).isoformat(),
                    "source": (src.text if src is not None and src.text else source),
                    "url": it.findtext("link") or ""})
    return out


def parse_hn(js: dict) -> list[dict]:
    out = []
    for h in js.get("hits", []):
        text = _clean(h.get("title") or h.get("comment_text") or h.get("story_text") or "")
        if text and h.get("created_at_i"):
            out.append({"text": text[:400], "time": _iso(h["created_at_i"]), "source": "Hacker News",
                        "url": f"https://news.ycombinator.com/item?id={h.get('objectID', '')}"})
    return out


def parse_reddit(js: dict) -> list[dict]:
    out = []
    for c in js.get("data", {}).get("children", []):
        d = c.get("data", {})
        text = _clean(f"{d.get('title', '')}. {d.get('selftext', '')}")
        if d.get("created_utc") and text.strip(". "):
            out.append({"text": text[:400], "time": _iso(d["created_utc"]),
                        "source": f"Reddit r/{d.get('subreddit', '')}",
                        "url": "https://reddit.com" + d.get("permalink", "")})
    return out


# ------------------------------------------------------------------ fetchers (fail-safe)
# Every network call is timed and recorded in "calls": [{source, ok, ms, n, error}] so the app can show
# exactly which online resource each agent called, how long it took and how much data came back.
def _call(calls: list, source: str, fn, count):
    t0 = time.time()
    try:
        out = fn()
        calls.append({"source": source, "ok": True, "ms": int((time.time() - t0) * 1000), "n": count(out), "error": None})
        return out
    except Exception as e:  # noqa: BLE001
        err = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
        calls.append({"source": source, "ok": False, "ms": int((time.time() - t0) * 1000), "n": 0, "error": err})
        return None


def _demo_calls(source: str, n: int) -> list:
    return [{"source": f"{source} (demo)", "ok": True, "ms": 0, "n": n, "error": None}]


def fetch_prices(symbol: str, cfg: dict) -> dict:
    if DATA_MODE == "demo":
        d = demo_data.prices(symbol)
        return {**d, "calls": _demo_calls("Prices", len(d["closes"]))}
    calls = []
    if cfg["type"] == "crypto":
        attempts = [("Binance", lambda: parse_binance(_get(
                        "https://data-api.binance.vision/api/v3/klines",
                        {"symbol": cfg["binance"], "interval": "1d", "limit": 90}).json())),
                    ("Yahoo Finance", lambda: parse_yahoo(_get(
                        f"https://query1.finance.yahoo.com/v8/finance/chart/{cfg['yahoo']}",
                        {"range": "3mo", "interval": "1d"}).json()))]
    else:
        attempts = [("Yahoo Finance", lambda h=h: parse_yahoo(_get(
                        f"https://{h}.finance.yahoo.com/v8/finance/chart/{symbol}",
                        {"range": "3mo", "interval": "1d"}).json())) for h in ("query1", "query2")]
        attempts.append(("Stooq", lambda: parse_stooq(_get(
                        "https://stooq.com/q/d/l/", {"s": f"{symbol.lower()}.us", "i": "d"}).text)))
    for name, fn in attempts:
        data = _call(calls, name, fn, lambda d: len(d["closes"]))
        if data:
            return {**data, "source": name, "error": None, "calls": calls}
    return {"dates": [], "closes": [], "last": None, "prev_close": None, "source": None, "calls": calls,
            "error": "; ".join(f"{c['source']}: {c['error']}" for c in calls)}


def fetch_news(query: str, ticker: str | None = None) -> dict:
    if DATA_MODE == "demo":
        d = demo_data.items(query, "news")
        return {**d, "calls": _demo_calls("News", len(d["items"]))}
    items, calls = [], []
    items += _call(calls, "Google News", lambda: parse_rss(_get(
        "https://news.google.com/rss/search",
        {"q": f"{query} when:{LOOKBACK_DAYS}d", "hl": "en-US", "gl": "US", "ceid": "US:en"}).text, "Google News"),
        len) or []
    if ticker:
        items += _call(calls, "Yahoo Finance RSS", lambda: parse_rss(_get(
            "https://feeds.finance.yahoo.com/rss/2.0/headline",
            {"s": ticker, "region": "US", "lang": "en-US"}).text, "Yahoo Finance"), len) or []
    errs = [f"{c['source']}: {c['error']}" for c in calls if not c["ok"]]
    return {"items": _dedupe(items), "error": "; ".join(errs) or None, "calls": calls}


def fetch_social(query: str) -> dict:
    if DATA_MODE == "demo":
        d = demo_data.items(query, "social")
        return {**d, "calls": _demo_calls("Social", len(d["items"]))}
    items, calls = [], []
    since = int(time.time()) - LOOKBACK_DAYS * 86400
    items += _call(calls, "Hacker News", lambda: parse_hn(_get(
        "https://hn.algolia.com/api/v1/search_by_date",
        {"query": query, "tags": "(story,comment)", "hitsPerPage": 150,
         "numericFilters": f"created_at_i>{since}"}).json()), len) or []
    items += _call(calls, "Reddit", lambda: parse_reddit(_get(
        "https://www.reddit.com/r/stocks+investing+wallstreetbets/search.json",
        {"q": query, "restrict_sr": 1, "sort": "new", "t": "month", "limit": 100}).json()), len) or []
    errs = [f"{c['source']}: {c['error']}" for c in calls if not c["ok"]]
    return {"items": _dedupe(items), "error": "; ".join(errs) or None, "calls": calls}


def _dedupe(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for it in items:
        k = it["text"][:80].lower()
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out
