"""
agents.py - three single-purpose agents + orchestrator.

  Orchestrator
    ├─(parallel)─ Agent 1  Market Data Agent   (Haiku)  tool: get_market_data
    ├─(parallel)─ Agent 2  Sentiment Agent     (Haiku)  tools: get_news_sentiment, get_social_sentiment
    └─ Agent 3  Investment Strategist          (Sonnet) tools: analyze_relationship, request_more_sentiment
                 receives both agents' hand-off messages; can send work BACK to Agent 2.

Every agent: LLM plans + calls tools + writes a summary. If the LLM is unavailable (mock mode,
budget gone, gateway down) the same tools run deterministically, so the app never breaks.
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import analytics as A
import sentiment as S
import sources as SRC
from config import WATCHLIST
from llm_client import CACHE_DIR, MODEL_FAST, MODEL_SMART, LLMClient, LLMError, usd

ROOT = Path(__file__).resolve().parent
LAST_PULL = CACHE_DIR / "last_market.json"
RUN_LOG = CACHE_DIR / "runs.jsonl"                  # one line per run: duration, AI calls, cost, API calls ok/failed

log = logging.getLogger("agents")
if not logging.getLogger().handlers:                # terminal locally, "Logs" tab on Vercel
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
SNAPSHOT = ROOT / "snapshot" / "latest.json"


def _n(v, d=2, sign=True, suf=""):
    if v is None:
        return "n/a"
    return f"{v:+.{d}f}{suf}" if sign else f"{v:.{d}f}{suf}"


def _j(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), default=str)


class Context:
    """Shared blackboard for one run: data, agent messages, and the visible step trace."""

    def __init__(self, symbols: list[str], listener=None):
        self.symbols = symbols
        self.listener = listener                    # called with every event -> live stream to the browser
        self.priced = [s for s in symbols if WATCHLIST[s]["type"] != "private"]
        self.prices, self.market = {}, {}
        self.raw_news, self.raw_social, self.sentiment = {}, {}, {}
        self.analysis, self.issues = {}, []
        self.trace, self.messages, self.llm, self.api_calls = [], [], [], []
        self.t0 = time.time()
        self._lock = threading.Lock()

    def log(self, agent: str, kind: str, text: str, data=None):
        ev = {"t": round(time.time() - self.t0, 2), "agent": agent, "kind": kind,
              "text": str(text)[:400], "data": (str(data)[:400] if data else None)}
        with self._lock:
            self.trace.append(ev)
        log.info("%6.2fs %-22s %-8s %s", ev["t"], agent, kind, ev["text"][:160])
        if self.listener:
            try:
                self.listener(ev)
            except Exception:  # noqa: BLE001 - a broken listener must never stop the run
                self.listener = None

    def log_calls(self, agent: str, symbol: str, calls: list):
        """Record every online-resource request (source, status, latency, records returned)."""
        for c in calls or []:
            self.api_calls.append({**c, "agent": agent, "symbol": symbol})
            status = f"OK {c['ms']} ms, {c['n']} records" if c["ok"] else f"FAILED ({c['error']}) {c['ms']} ms"
            self.log(agent, "api", f"{c['source']} → {symbol}: {status}")

    def send(self, sender: str, receiver: str, content: str):
        with self._lock:
            self.messages.append({"from": sender, "to": receiver, "content": content})
        self.log(sender, "handoff", f"→ {receiver}: {content[:250]}")


class BaseAgent:
    name = role = system = ""
    model, max_tokens = MODEL_FAST, 700   # room for Haiku's tool call + summary (only used tokens are billed)
    max_rounds = 2              # tool rounds before the agent must answer
    # AI call budget = tool rounds + the final answer + 1 spare (retry of the final call) -> never blocks the answer
    @property
    def max_calls(self):
        return self.max_rounds + 2

    def tools(self, ctx: Context) -> dict: ...
    def ensure(self, ctx: Context): ...
    def fallback(self, ctx: Context) -> str: ...
    def prompt(self, ctx: Context) -> str: ...

    def run(self, ctx: Context) -> str:
        if not getattr(self, "_started", False):
            ctx.log(self.name, "start", self.role)
        summary, reason = None, None
        try:
            client = LLMClient(max_live_calls=self.max_calls)
            if client.mode == "mock":
                raise LLMError("mock mode")
            ctx.log(self.name, "llm", f"Asking Claude ({self.model}) to plan and call tools")
            try:
                summary = client.run_with_tools(
                    self.system, self.prompt(ctx), self.tools(ctx), model=self.model,
                    max_tokens=self.max_tokens, max_rounds=self.max_rounds,
                    on_step=lambda s: ctx.log(self.name, "tool", f"{s['tool']}({s['args']})", s["result"]))
            finally:
                st = client.stats()
                ctx.llm.append(st)
                ctx.log(self.name, "llm", f"Claude finished: {st['live_calls']} paid call(s), "
                                          f"{st['cache_hits']} from cache, {usd(st['cost_usd'])}")
        except LLMError as e:
            reason = str(e)
        except Exception as e:  # noqa: BLE001 - an agent must never crash the run
            reason = f"{type(e).__name__}: {e}"
        try:
            self.ensure(ctx)                       # tools run deterministically if the LLM skipped them
        except Exception as e:  # noqa: BLE001
            ctx.issues.append(f"{self.name}: {type(e).__name__}")
        if not summary:
            ctx.log(self.name, "note", f"AI narrative unavailable ({reason}); computed summary used")
            summary = self.fallback(ctx)
        ctx.log(self.name, "done", summary)
        return summary


# =============================================================== Agent 1
class MarketAgent(BaseAgent):
    name, role = "Market Data Agent", "Pull prices (Yahoo Finance / Binance), compute 24h/7d/30d change vs previous pull"
    system = ("You are the Market Data Agent. Call get_market_data exactly once (never again), then report in at most 70 words: "
              "biggest 24h movers (with %), 30-day trend leaders/laggards, and any data-source problems. Numbers only from the tool.")

    def prompt(self, ctx):
        return f"Symbols: {', '.join(ctx.priced)}. Fetch and summarise."

    def tools(self, ctx):
        def get_market_data(symbols: list | None = None) -> str:
            """Fetch latest price + 3 months of daily closes for the watchlist; returns 24h/7d/30d % change,
            daily volatility and change since the previous pull."""
            self._fetch(ctx)
            return _j([{"sym": s, **({k: v for k, v in ctx.market[s].items() if k != "available"}
                                     if ctx.market[s].get("available") else {"error": ctx.prices[s].get("error")})}
                       for s in ctx.priced])
        return {"get_market_data": ({"type": "object", "properties": {
            "symbols": {"type": "array", "items": {"type": "string"}}}}, get_market_data)}

    def _fetch(self, ctx):
        if ctx.market or not ctx.priced:
            return
        with ThreadPoolExecutor(12) as ex:
            for s, p in zip(ctx.priced, ex.map(lambda s: SRC.fetch_prices(s, WATCHLIST[s]), ctx.priced)):
                ctx.prices[s] = p
                ctx.log_calls(self.name, s, p.get("calls"))
        prev = _load_json(LAST_PULL) or {}
        for s in ctx.priced:
            st = A.price_stats(ctx.prices[s])
            if st.get("available") and prev.get(s):
                st["since_last_pull_pct"] = A._pct(st["last"], prev[s]["last"])
                st["last_pull_at"] = prev[s]["at"]
            if not st.get("available"):
                ctx.issues.append(f"{s} price: {ctx.prices[s].get('error')}")
            else:
                ctx.log(self.name, "calc",
                        f"{s}: last {st['last']} vs prev close {st['prev_close']} → 24h {_n(st['change_24h_pct'], suf='%')} · "
                        f"vs 5 sessions ago {st['ref_7d']} → 7d {_n(st['change_7d_pct'], suf='%')} · "
                        f"vs 21 sessions ago {st['ref_30d']} → 30d {_n(st['change_30d_pct'], suf='%')} · "
                        f"daily volatility {_n(st['volatility_daily_pct'], sign=False, suf='%')}"
                        + (f" · since last pull {_n(st['since_last_pull_pct'], suf='%')}" if "since_last_pull_pct" in st else ""))
            ctx.market[s] = st
        now = datetime.now(timezone.utc).isoformat(timespec="minutes")
        _save_json(LAST_PULL, {s: {"last": m["last"], "at": now} for s, m in ctx.market.items() if m.get("available")})

    def ensure(self, ctx):
        self._fetch(ctx)

    def fallback(self, ctx):
        ok = {s: m for s, m in ctx.market.items() if m.get("available")}
        if not ok:
            return "No market data could be retrieved."
        mv = sorted(ok, key=lambda s: ok[s]["change_24h_pct"] or 0)
        up, dn = mv[-1], mv[0]
        return (f"Prices pulled for {len(ok)}/{len(ctx.priced)} symbols. Top 24h gainer {up} "
                f"({ok[up]['change_24h_pct']}%), weakest {dn} ({ok[dn]['change_24h_pct']}%).")


# =============================================================== Agent 2
class SentimentAgent(BaseAgent):
    name, role = "Sentiment Agent", "Collect 30 days of news + social posts, score with VADER+TextBlob, track 24h sentiment change"
    system = ("You are the Sentiment Agent. Call get_news_sentiment and get_social_sentiment exactly once each (both in the "
              "same turn if you can), then report in at most 90 words: "
              "most positive and most negative symbols, biggest 7-day and 24h sentiment shifts, and thin-data warnings. Numbers only from tools.")

    def prompt(self, ctx):
        return f"Entities: {', '.join(ctx.symbols)}. Analyse news and social sentiment."

    def tools(self, ctx):
        def get_news_sentiment() -> str:
            """Fetch last-30-day news headlines (Google News, Yahoo Finance RSS) for every entity and score sentiment."""
            self._fetch(ctx, "news")
            return self._view(ctx, "news")

        def get_social_sentiment() -> str:
            """Fetch last-30-day social posts (Hacker News, Reddit) for every entity and score sentiment."""
            self._fetch(ctx, "social")
            return self._view(ctx, "social")
        empty = {"type": "object", "properties": {}}
        return {"get_news_sentiment": (empty, get_news_sentiment), "get_social_sentiment": (empty, get_social_sentiment)}

    def _fetch(self, ctx, kind):
        store = ctx.raw_news if kind == "news" else ctx.raw_social
        if store:
            return

        def one(s):
            cfg = WATCHLIST[s]
            if kind == "news":
                return SRC.fetch_news(cfg["news"], s if cfg["type"] == "stock" else None)
            return SRC.fetch_social(cfg["social"])
        with ThreadPoolExecutor(12) as ex:
            for s, res in zip(ctx.symbols, ex.map(one, ctx.symbols)):
                store[s] = res["items"]
                ctx.log_calls(self.name, s, res.get("calls"))
                if res["error"] and not res["items"]:
                    ctx.issues.append(f"{s} {kind}: {res['error']}")
        self._combine(ctx)
        for s in ctx.symbols:
            v = ctx.sentiment[s][kind]
            ctx.log(self.name, "calc",
                    f"{s} {kind}: {v['count']} posts scored → avg {_n(v['avg'], 3)} · {v['pos_pct']}% positive / "
                    f"{v['neg_pct']}% negative / {v['neu_pct']}% neutral · last 24h {_n(v['last24h_avg'], 3)} vs previous 24h "
                    f"{_n(v['prev24h_avg'], 3)} → Δ24h {_n(v['change_24h'], 3)} · last 7d {_n(v['last7d_avg'], 3)} vs days 8-31 "
                    f"{_n(v['prior_avg'], 3)} → 7d trend {_n(v['trend_7d'], 3)}")

    def _combine(self, ctx):
        for s in ctx.symbols:
            news, social = ctx.raw_news.get(s, []), ctx.raw_social.get(s, [])
            ctx.sentiment[s] = {"news": S.summarize(news), "social": S.summarize(social),
                                "combined": S.summarize(news + social)}

    def _view(self, ctx, kind):
        out = []
        for s in ctx.symbols:
            v = ctx.sentiment[s][kind]
            out.append({"sym": s, "n": v["count"], "avg": v["avg"], "pos%": v["pos_pct"], "neg%": v["neg_pct"],
                        "24h_avg": v["last24h_avg"], "24h_change": v["change_24h"], "7d_trend": v["trend_7d"],
                        "top+": v["top_positive"][:1], "top-": v["top_negative"][:1]})
        return _j(out)

    def broaden(self, ctx, symbol: str, query: str) -> dict:
        """Called by the Strategist: fetch extra news with a broader query and recompute."""
        res = SRC.fetch_news(query)
        ctx.log_calls(self.name, symbol, res.get("calls"))
        extra = res["items"]
        ctx.raw_news[symbol] = SRC._dedupe(ctx.raw_news.get(symbol, []) + extra)
        self._combine(ctx)
        return {"added": len(extra), "now": ctx.sentiment[symbol]["combined"]["count"]}

    def ensure(self, ctx):
        self._fetch(ctx, "news")
        self._fetch(ctx, "social")

    def fallback(self, ctx):
        c = {s: v["combined"] for s, v in ctx.sentiment.items() if v["combined"]["count"]}
        if not c:
            return "No news or social posts could be retrieved."
        hi = max(c, key=lambda s: c[s]["avg"])
        lo = min(c, key=lambda s: c[s]["avg"])
        return (f"Scored {sum(v['count'] for v in c.values())} news/social items. Most positive: {hi} "
                f"(avg {c[hi]['avg']}), least positive: {lo} (avg {c[lo]['avg']}).")


# =============================================================== Agent 3
class StrategistAgent(BaseAgent):
    name, role = "Investment Strategist", "Correlate sentiment with price moves, project 1 month, write the investor report"
    model, max_tokens, max_rounds = MODEL_SMART, 1800, 3   # analyze + up to 2 data requests
    system = (
        "You are the Investment Strategist agent in a decision-support system for investors and strategists. "
        "Core question: is sentiment AHEAD of the price (Leading/Contrarian: useful early signal) or just ECHOING it "
        "(news reacting to price: no timing value)? You receive hand-off messages from the Market Data Agent and the "
        "Sentiment Agent. Steps: 1) call analyze_relationship once. 2) If a symbol has n_items < 15, you MAY call "
        "request_more_sentiment once with a broader query. 3) Write the report in Markdown, max 450 words, terse (tables/bullets, no filler):\n"
        "## Bottom line (3 bullets: where sentiment is a real signal, where it is noise, the most important alert)\n"
        "## Hype ahead of price or echoing it? (one line per symbol: pattern, lead r vs same-day r, hit rate, "
        "24h/30d direct-or-inverse)\n## Alerts (divergence / hype / capitulation; say 'None' if empty)\n"
        "## Investor call-out: top picks for the next 1-2 months (use pick_rank 1-3 with p_up_1m >= 55 exactly as "
        "ranked by the tool; for each: p_up_1m/p_up_2m, 1M range, why; then 'Handle with caution' for p_up_1m <= 45 or "
        "bearish/hype alerts; if no symbol has p_up_1m >= 55 say there are no strong candidates)\n"
        "## 1-month outlook (table: Symbol | Signal | 1M trend % | Range % | Confidence | Sentiment used?)\n"
        "## Strategist actions, 3-6 months (one line per symbol, decision-support wording such as 'monitor "
        "sentiment shifts', 'avoid chasing headlines', 'review on divergence'; never 'buy'/'sell' orders)\n"
        "## Caveats (sample size, reactive headlines, public free data)\n"
        "Use only numbers from the tools. ANTHROPIC is private: discuss it via its proxies AMZN/GOOGL. "
        "End with: _Decision support only, not financial advice._")

    def __init__(self, sentiment_agent: SentimentAgent, inbox: dict):
        self.sentiment_agent, self.inbox, self.requests = sentiment_agent, inbox, 0

    MIN_ITEMS = 15

    def run(self, ctx: Context) -> str:
        self._started = True
        ctx.log(self.name, "start", self.role)
        ctx.log(self.name, "step", f"Read hand-offs from {', '.join(self.inbox)}")
        self.quality_gate(ctx)
        ctx.log(self.name, "step", "Computing correlations, patterns, alerts, outlook and probabilities for every asset")
        self._analyze(ctx)
        summary = super().run(ctx)
        ctx.log(self.name, "step", "Investor report written" + ("" if ctx.llm and ctx.llm[-1]["live_calls"] +
                                                                  ctx.llm[-1]["cache_hits"] else " (computed version)"))
        return summary

    def quality_gate(self, ctx: Context):
        """Check sample sizes; ask the Sentiment Agent for more data where it is too thin (max 2 requests)."""
        thin = [s for s in ctx.symbols if ctx.sentiment.get(s, {}).get("combined", {}).get("count", 0) < self.MIN_ITEMS]
        if not thin:
            ctx.log(self.name, "step", f"Data quality check passed: every asset has ≥ {self.MIN_ITEMS} news/social posts")
            return
        ctx.log(self.name, "step", f"Data quality check: thin data for {', '.join(thin)} (< {self.MIN_ITEMS} posts)")
        for s in thin[:2]:
            if self.requests >= 2:
                break
            self.requests += 1
            q = f"{WATCHLIST[s]['name'].split(' (')[0]} company news"
            ctx.send(self.name, self.sentiment_agent.name, f"Need more data on {s}; please search '{q}'")
            res = self.sentiment_agent.broaden(ctx, s, q)
            ctx.send(self.sentiment_agent.name, self.name, f"Added {res['added']} items for {s} (total {res['now']})")
            if ctx.analysis:
                self._analyze_one(ctx, s)
                self._rank(ctx)

    def prompt(self, ctx):
        return "\n".join(f"Message from {k}: {v}" for k, v in self.inbox.items()) + \
            f"\nEntities: {', '.join(ctx.symbols)}. Produce the report."

    def tools(self, ctx):
        def analyze_relationship() -> str:
            """For every entity: is sentiment AHEAD of price (next-day correlation, hit rate) or ECHOING it
            (same-day only)? Plus 24h/30d direct-vs-inverse alignment, divergence/hype alerts and a 1-month outlook."""
            self._analyze(ctx)
            return self._view(ctx)

        def request_more_sentiment(symbol: str, query: str) -> str:
            """Ask the Sentiment Agent to gather more news for one symbol using a broader search query."""
            symbol = str(symbol).upper()
            if symbol not in ctx.symbols:
                return "ERROR: unknown symbol"
            if self.requests >= 2:
                return "ERROR: request limit reached"
            self.requests += 1
            ctx.send(self.name, self.sentiment_agent.name, f"Need more data on {symbol}; search '{query}'")
            res = self.sentiment_agent.broaden(ctx, symbol, str(query)[:80])
            ctx.send(self.sentiment_agent.name, self.name, f"Added {res['added']} items for {symbol} (total {res['now']})")
            self._analyze_one(ctx, symbol)
            self._rank(ctx)
            return _j({"sym": symbol, **res})
        return {"analyze_relationship": ({"type": "object", "properties": {}}, analyze_relationship),
                "request_more_sentiment": ({"type": "object", "properties": {
                    "symbol": {"type": "string"}, "query": {"type": "string"}}, "required": ["symbol", "query"]},
                    request_more_sentiment)}

    def _analyze(self, ctx, force=False):
        if ctx.analysis and not force:
            return
        for s in ctx.symbols:
            self._analyze_one(ctx, s)
        self._rank(ctx)

    def _rank(self, ctx):
        order = sorted([s for s in ctx.symbols if WATCHLIST[s]["type"] != "private"
                        and ctx.analysis[s]["pick"].get("available")],
                       key=lambda s: ctx.analysis[s]["pick"]["score"], reverse=True)
        for i, s in enumerate(order, 1):
            ctx.analysis[s]["pick"]["rank"] = i
        top = [s for s in order if ctx.analysis[s]["pick"]["prob_up_1m"] >= 55][:3]
        ctx.log(self.name, "decision", f"Ranked {len(order)} investable assets by P(higher price): {' › '.join(order)}")
        ctx.log(self.name, "decision", "Investor call-out: " + (", ".join(
            f"{s} {ctx.analysis[s]['pick']['prob_up_1m']}%" for s in top) or "no asset above 55% → no strong candidates"))

    def _analyze_one(self, ctx, s):
        sent = ctx.sentiment.get(s, {}).get("combined") or S.summarize([])
        if WATCHLIST[s]["type"] == "private":
            prices, pst = _proxy_prices(ctx, WATCHLIST[s]["proxies"])
        else:
            prices, pst = ctx.prices.get(s, {}), ctx.market.get(s, {})
        rel = A.relationship(sent, prices, pst)
        fc = A.forecast(prices, sent, rel)
        pk = A.pick_score(fc, rel, sent)
        ctx.analysis[s] = {"relationship": rel, "forecast": fc, "pstats": pst, "pick": pk}
        hr = rel["hit_rate"]
        ctx.log(self.name, "calc",
                f"{s}: same-day r={_n(rel['corr_same_day']['r'])} (n={rel['corr_same_day']['n']}), next-day r="
                f"{_n(rel['corr_next_day']['r'])} → {rel['pattern']} · hit rate "
                f"{_n(hr['rate'], 0, sign=False, suf='%')} (n={hr['n']}) · 24h {rel['alignment_24h']}, 30d {rel['alignment_30d']}"
                + (f" · alerts: {'; '.join(a.split(':')[0] for a in rel['alerts'])}" if rel["alerts"] else "")
                + (f" · 1M trend {_n(fc['trend_pct'], 1, suf='%')} → P(up) {pk['prob_up_1m']}% / 2M {pk['prob_up_2m']}%"
                   f" · {fc['signal']} ({fc['confidence']})" if fc.get("available") else " · not enough price history"))

    def _view(self, ctx):
        out = []
        for s in ctx.symbols:
            m = ctx.analysis[s]["pstats"]
            sent, r, f = ctx.sentiment[s]["combined"], ctx.analysis[s]["relationship"], ctx.analysis[s]["forecast"]
            out.append({"sym": s, "price_24h%": m.get("change_24h_pct"), "price_30d%": m.get("change_30d_pct"),
                        "sent_avg": sent["avg"], "sent_24h_chg": sent["change_24h"], "n_items": sent["count"],
                        "sent_7d_trend": sent["trend_7d"], "price_7d%": m.get("change_7d_pct"),
                        "pattern": r["pattern"], "r_same_day": r["corr_same_day"]["r"],
                        "r_next_day": r["corr_next_day"]["r"], "days_paired": r["corr_next_day"]["n"],
                        "hit_rate%": r["hit_rate"]["rate"], "align_24h": r["alignment_24h"],
                        "align_30d": r["alignment_30d"], "alerts": r["alerts"],
                        "fc_1m%": f.get("trend_pct"), "fc_range%": f.get("range_pct"), "signal": f.get("signal"),
                        "confidence": f.get("confidence"), "sentiment_used": f.get("sentiment_used"),
                        "p_up_1m%": ctx.analysis[s]["pick"].get("prob_up_1m"),
                        "p_up_2m%": ctx.analysis[s]["pick"].get("prob_up_2m"),
                        "pick_rank": ctx.analysis[s]["pick"].get("rank")})
        return _j(out)

    def ensure(self, ctx):
        self._analyze(ctx)

    def fallback(self, ctx):
        an = ctx.analysis
        sig = [s for s in ctx.symbols if an[s]["relationship"]["pattern"] in ("Leading", "Contrarian")]
        echo = [s for s in ctx.symbols if an[s]["relationship"]["pattern"] == "Echo"]
        al = [f"{s}: {a}" for s in ctx.symbols for a in an[s]["relationship"]["alerts"]]
        lines = ["## Bottom line", "- Computed analysis (AI narrative unavailable right now).",
                 f"- Sentiment ahead of price: {', '.join(sig) or 'none'}. Echoing price: {', '.join(echo) or 'none'}.",
                 f"- Alerts: {'; '.join(al) or 'none'}.", "",
                 "## Hype ahead of price or echoing it?",
                 "| Symbol | Pattern | Lead r | Same-day r | Hit rate | 1M trend % | Signal | Confidence |",
                 "|---|---|---|---|---|---|---|---|"]
        for s in ctx.symbols:
            r, f = an[s]["relationship"], an[s]["forecast"]
            lines.append(f"| {s} | {r['pattern']} | {r['corr_next_day']['r']} | {r['corr_same_day']['r']} | "
                         f"{r['hit_rate']['rate']} | {f.get('trend_pct', 'n/a')} | {f.get('signal', 'n/a')} | "
                         f"{f.get('confidence', 'n/a')} |")
        ranked = sorted([s for s in ctx.symbols if an[s]["pick"].get("rank")], key=lambda s: an[s]["pick"]["rank"])
        top = [s for s in ranked if an[s]["pick"]["prob_up_1m"] >= 55][:3]
        lines += ["", "## Investor call-out: top picks for the next 1-2 months"]
        lines += [f"{i}. **{s}**: {an[s]['pick']['prob_up_1m']}% (1M) / {an[s]['pick']['prob_up_2m']}% (2M) chance of a "
                  f"higher price; {'; '.join(an[s]['pick']['reasons'])}" for i, s in enumerate(top, 1)] or \
            ["No strong candidates right now (no asset above 55%)."]
        lines += ["", "## Strategist actions"] + [f"- **{s}**: {an[s]['relationship']['takeaway']}" for s in ctx.symbols]
        lines += ["", "_Decision support only, not financial advice._"]
        return "\n".join(lines)


def _proxy_prices(ctx, proxies):
    """Equal-weight index of proxy closes (for a private company like Anthropic)."""
    ps = [ctx.prices[p] for p in proxies if ctx.prices.get(p, {}).get("closes")]
    if not ps:
        return {}, {}
    common = sorted(set.intersection(*[set(p["dates"]) for p in ps]))
    if len(common) < 2:
        return {}, {}
    idx = [sum(p["closes"][p["dates"].index(d)] / p["closes"][p["dates"].index(common[0])] for p in ps) / len(ps) * 100
           for d in common]
    prices = {"dates": common, "closes": idx, "last": idx[-1], "prev_close": idx[-2]}
    return prices, A.price_stats(prices)


def _api_summary(calls: list) -> list:
    agg = {}
    for c in calls:
        a = agg.setdefault(c["source"], {"source": c["source"], "calls": 0, "ok": 0, "records": 0, "ms": 0})
        a["calls"] += 1
        a["ok"] += c["ok"]
        a["records"] += c["n"]
        a["ms"] += c["ms"]
    return [{**a, "avg_ms": a["ms"] // max(1, a["calls"])} for a in agg.values()]


def _load_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _save_json(p: Path, obj):
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, default=str), encoding="utf-8")
    except OSError:
        pass


# =============================================================== Orchestrator
def run_pipeline(symbols: list[str], listener=None) -> dict:
    ctx = Context(symbols, listener)
    ctx.log("Orchestrator", "plan", "Market Data Agent ∥ Sentiment Agent → hand-offs → Investment Strategist")
    market, senti = MarketAgent(), SentimentAgent()
    with ThreadPoolExecutor(2) as ex:
        f1, f2 = ex.submit(market.run, ctx), ex.submit(senti.run, ctx)
        m_sum, s_sum = f1.result(), f2.result()
    ctx.send(market.name, "Investment Strategist", m_sum)
    ctx.send(senti.name, "Investment Strategist", s_sum)
    strategist = StrategistAgent(senti, {market.name: m_sum, senti.name: s_sum})
    report = strategist.run(ctx)
    ok = sum(c["ok"] for c in ctx.api_calls)
    ctx.log("Orchestrator", "done", f"Run finished in {round(time.time() - ctx.t0, 1)}s · "
                                    f"{ok}/{len(ctx.api_calls)} data API calls OK")
    out = _build_output(ctx, m_sum, s_sum, report)
    try:
        RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(RUN_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": out["generated_at"], "secs": round(time.time() - ctx.t0, 1),
                                "data_mode": SRC.DATA_MODE, "llm": out["llm"], "api_ok": ok,
                                "api_failed": len(ctx.api_calls) - ok, "issues": ctx.issues[:10]}) + "\n")
    except OSError:
        pass
    return out


def _build_output(ctx, m_sum, s_sum, report) -> dict:
    rows, charts = [], {}
    for s in ctx.symbols:
        m, sent = ctx.analysis[s]["pstats"], ctx.sentiment[s]["combined"]
        rel, fc = ctx.analysis[s]["relationship"], ctx.analysis[s]["forecast"]
        rows.append({"symbol": s, "name": WATCHLIST[s]["name"], "type": WATCHLIST[s]["type"],
                     "price": m.get("last"), "price_source": m.get("source"),
                     "chg_24h": m.get("change_24h_pct"), "chg_7d": m.get("change_7d_pct"),
                     "chg_30d": m.get("change_30d_pct"), "since_last_pull": m.get("since_last_pull_pct"),
                     "sent_avg": sent["avg"], "sent_24h_chg": sent["change_24h"], "items": sent["count"],
                     "news_items": ctx.sentiment[s]["news"]["count"], "social_items": ctx.sentiment[s]["social"]["count"],
                     "pos_pct": sent["pos_pct"], "neg_pct": sent["neg_pct"],
                     "sent_7d_trend": sent["trend_7d"],
                     "align_24h": rel["alignment_24h"], "align_30d": rel["alignment_30d"],
                     "pattern": rel["pattern"], "hit_rate": rel["hit_rate"]["rate"], "alerts": rel["alerts"],
                     "takeaway": rel["takeaway"], "r_same": rel["corr_same_day"]["r"],
                     "r_next": rel["corr_next_day"]["r"], "fc_1m": fc.get("trend_pct"),
                     "fc_range": fc.get("range_pct"), "signal": fc.get("signal"), "confidence": fc.get("confidence"),
                     "sentiment_used": fc.get("sentiment_used"), "pick": ctx.analysis[s]["pick"],
                     "group": WATCHLIST[s].get("group", "core"),
                     "top_positive": sent["top_positive"], "top_negative": sent["top_negative"],
                     "calc": {"prev_close": m.get("prev_close"), "ref_7d": m.get("ref_7d"), "ref_30d": m.get("ref_30d"),
                              "vol": m.get("volatility_daily_pct"), "source": m.get("source"),
                              "last24h_avg": sent["last24h_avg"], "prev24h_avg": sent["prev24h_avg"],
                              "last24h_count": sent["last24h_count"], "last7d_avg": sent["last7d_avg"],
                              "prior_avg": sent["prior_avg"], "neu_pct": sent["neu_pct"],
                              "n_same": rel["corr_same_day"]["n"], "n_next": rel["corr_next_day"]["n"],
                              "hit_n": rel["hit_rate"]["n"], "projected_price": fc.get("projected_price"),
                              "examples": sent["examples"], "reasons": ctx.analysis[s]["pick"].get("reasons", []),
                              "rank": ctx.analysis[s]["pick"].get("rank")}})
        p = ctx.prices.get(s) or (_proxy_prices(ctx, WATCHLIST[s]["proxies"])[0]
                                  if WATCHLIST[s]["type"] == "private" else {})
        dates = (p.get("dates") or [])[-30:]
        charts[s] = {"dates": dates, "closes": [round(c, 2) for c in (p.get("closes") or [])[-30:]],
                     "sentiment": [sent["daily"].get(d) for d in dates],
                     "counts": [sent["daily_counts"].get(d, 0) for d in dates],
                     "price_label": "Proxy index (AMZN+GOOGL)" if WATCHLIST[s]["type"] == "private" else "Close"}
    llm = {"calls": sum(x["live_calls"] for x in ctx.llm), "cache_hits": sum(x["cache_hits"] for x in ctx.llm),
           "cost_usd": round(sum(x["cost_usd"] for x in ctx.llm), 5)}
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "symbols": ctx.symbols, "rows": rows, "charts": charts,
            "agents": {"market": m_sum, "sentiment": s_sum, "strategist": report},
            "picks": A.rank_picks(rows), "data_mode": SRC.DATA_MODE,
            "trace": ctx.trace, "messages": ctx.messages, "llm": llm, "issues": ctx.issues,
            "api_calls": ctx.api_calls,
            "api_summary": _api_summary(ctx.api_calls),
            "ai_narrative": llm["calls"] + llm["cache_hits"] > 0,
            "has_data": any(r["price"] for r in rows) or any(r["items"] for r in rows)}
