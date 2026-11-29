"""
app.py - FastAPI backend + Python-served dashboard. Runs locally (uvicorn app:app --reload) and on Vercel.

How refreshing works (nothing runs in the background, nothing costs money while nobody visits):
  * GET  /api/report  -> newest saved report or the committed snapshot. NEVER calls the AI.
  * POST /api/analyze -> if the newest report is younger than REFRESH_MINUTES it is returned ($0);
                         otherwise ONE fresh run of the whole watchlist (prices + news + ~6 AI calls).
                         The symbol checkboxes only filter the display, so they never trigger extra runs.
  * POST /api/analyze/stream -> same, but streams every agent event live (NDJSON) so the page can show the
                         agents' communication and data-source calls while they happen.
  * One run at a time (lock), plus a per-instance daily cap and the gateway budget guard.
"""
import json
import os
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

import llm_client as L
import sources as SRC
from agents import SNAPSHOT, _load_json, _save_json, run_pipeline
from config import REFRESH_MINUTES, WATCHLIST

app = FastAPI(title="Stocks Market Sentiment Agents")

MAX_LIVE_RUNS_PER_DAY = int(os.getenv("MAX_LIVE_RUNS_PER_DAY", "30"))
# on page open: show the saved report instantly, and if it is older than REFRESH_MINUTES (or is the snapshot)
# start ONE fresh live run automatically. Still limited by REFRESH_MINUTES, the daily cap and the budget guard.
AUTO_REFRESH_ON_OPEN = os.getenv("AUTO_REFRESH_ON_OPEN", "on").strip().lower() == "on"
REPORT_FILE = L.CACHE_DIR / "latest_report.json"
_lock = threading.Lock()
_state = {"report": None, "runs_today": 0, "day": None}


class AnalyzeRequest(BaseModel):
    symbols: list[str] | None = None          # accepted for compatibility; display filtering happens in the page


def _age_min(rep: dict) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(rep["generated_at"])).total_seconds() / 60
    except (KeyError, TypeError, ValueError):
        return 1e9


def _fresh():
    """Newest live report (memory, then disk) if it is younger than REFRESH_MINUTES and from the same data mode."""
    rep = _state["report"] or _load_json(REPORT_FILE)
    if rep and rep.get("data_mode") == SRC.DATA_MODE and _age_min(rep) < REFRESH_MINUTES:
        _state["report"] = rep
        return rep
    return None


def _latest():
    rep = _state["report"] or _load_json(REPORT_FILE)
    if rep:
        return rep, "cached"
    snap = _load_json(SNAPSHOT)
    return (snap, "snapshot") if snap else (None, None)


def _changes(old: dict | None, new: dict) -> dict:
    """Compare a fresh report with the previous one: prices moved, new posts, signal flips, top-pick changes."""
    if not old or not old.get("rows"):
        return {"summary": "First report on this server, so everything is new.", "first": True}
    prev = {r["symbol"]: r for r in old["rows"]}
    moved, new_posts, flips = [], 0, []
    for r in new["rows"]:
        p = prev.get(r["symbol"])
        if not p:
            continue
        if r.get("price") and p.get("price") and abs(r["price"] / p["price"] - 1) > 0.0001:
            moved.append((r["symbol"], (r["price"] / p["price"] - 1) * 100))
        new_posts += max(0, (r.get("items") or 0) - (p.get("items") or 0))
        if r.get("signal") and p.get("signal") and r["signal"] != p["signal"]:
            flips.append(f"{r['symbol']} {p['signal']} → {r['signal']}")
    top_old = [x["symbol"] for x in (old.get("picks") or {}).get("top", [])]
    top_new = [x["symbol"] for x in (new.get("picks") or {}).get("top", [])]
    priced = sum(1 for r in new["rows"] if r.get("price"))
    parts = []
    if moved:
        sym, pct = max(moved, key=lambda m: abs(m[1]))
        parts.append(f"prices changed for {len(moved)}/{priced} assets (largest move {sym} {pct:+.2f}%)")
    else:
        parts.append("prices unchanged (markets closed or no new trades)")
    parts.append(f"{new_posts} new news/social posts" if new_posts else "no new news/social posts")
    parts.append(f"signal changes: {', '.join(flips[:4])}" if flips else "no signal changes")
    parts.append(f"top picks now {', '.join(top_new) or 'none'} (were {', '.join(top_old) or 'none'})"
                 if top_new != top_old else "top picks unchanged")
    when = str(old.get("generated_at", ""))[:16].replace("T", " ")
    return {"summary": f"Compared with the previous report ({when} UTC): " + "; ".join(parts) + ".",
            "prices_changed": len(moved), "new_posts": new_posts, "signal_changes": flips,
            "picks_changed": top_new != top_old, "unchanged": not moved and not new_posts and not flips}


def _meta(rep: dict, origin: str, notice: str | None = None) -> dict:
    age = _age_min(rep)
    out = {**rep, "origin": origin, "age_minutes": round(min(age, 99999), 1), "refresh_minutes": REFRESH_MINUTES,
           "next_refresh_in_min": 0 if origin == "snapshot" else max(0, round(REFRESH_MINUTES - age))}
    if notice:
        out["notice"] = notice
    return out


@app.get("/api/health")
def health():
    return {"status": "ok", "mode": L.LLM_MODE, "data_mode": SRC.DATA_MODE, "key_configured": bool(L.API_KEY),
            "models": {"fast": L.MODEL_FAST, "smart": L.MODEL_SMART}, "refresh_minutes": REFRESH_MINUTES,
            "runs_today": _state["runs_today"], "max_runs_per_day": MAX_LIVE_RUNS_PER_DAY,
            "budget_stop_usd": L.BUDGET_STOP, "auto_refresh_on_open": AUTO_REFRESH_ON_OPEN}


@app.get("/api/watchlist")
def watchlist():
    return [{"symbol": k, "name": v["name"], "type": v["type"], "group": v.get("group", "core")}
            for k, v in WATCHLIST.items()]


@app.get("/api/report")
def report():
    rep, origin = _latest()
    if not rep:
        return {"empty": True}
    return _meta(rep, origin)


def _run_live(listener=None) -> dict:
    with _lock:
        rep = _fresh()
        if rep:
            return _meta(rep, "cached")
        today = datetime.now(timezone.utc).date().isoformat()
        if _state["day"] != today:
            _state.update(day=today, runs_today=0)
        if _state["runs_today"] >= MAX_LIVE_RUNS_PER_DAY:
            old, origin = _latest()
            return _meta(old, origin, "Daily live-run limit reached; showing latest report.") if old \
                else {"empty": True, "notice": "Daily live-run limit reached."}
        _state["runs_today"] += 1

        previous, _ = _latest()                     # saved report or snapshot, to show what changed
        rep = run_pipeline(list(WATCHLIST), listener=listener)
        if rep["has_data"]:
            rep["changes"] = _changes(previous, rep)
        if not rep["has_data"]:
            old, origin = _latest()
            if old:
                return _meta(old, origin, "Live data sources unavailable right now; showing the latest saved report.")
        _state["report"] = rep
        _save_json(REPORT_FILE, rep)
        return _meta(rep, "live")


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest | None = None):
    return _run_live()


@app.post("/api/analyze/stream")
def analyze_stream(req: AnalyzeRequest | None = None):
    """NDJSON stream: {"type":"event","data":{...}} for every agent step, then {"type":"result","data":report}."""
    fresh = _fresh()
    if fresh:
        return StreamingResponse(iter([json.dumps({"type": "result", "data": _meta(fresh, "cached")}) + "\n"]),
                                 media_type="application/x-ndjson")
    q: queue.Queue = queue.Queue()

    def work():
        try:
            q.put({"type": "result", "data": _run_live(listener=lambda ev: q.put({"type": "event", "data": ev}))})
        except Exception as e:  # noqa: BLE001
            q.put({"type": "result", "data": {"error": f"Unexpected error: {type(e).__name__}"}})
        finally:
            q.put(None)

    threading.Thread(target=work, daemon=True).start()

    def gen():
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield json.dumps({"type": "ping"}) + "\n"          # keep the connection alive
                continue
            if item is None:
                return
            yield json.dumps(item, default=str) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.exception_handler(Exception)
async def unhandled(_, exc):
    return JSONResponse({"error": f"Unexpected error: {type(exc).__name__}"}, status_code=500)


STATIC = Path(__file__).resolve().parent / "static"


@app.get("/static/{name}")
def static_file(name: str):
    f = STATIC / name
    if name not in {"chart.umd.js", "marked.min.js"} or not f.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(f, media_type="application/javascript", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/", response_class=HTMLResponse)
def home():
    return (PAGE.replace("__WATCHLIST__", json.dumps(watchlist())).replace("__REFRESH__", str(REFRESH_MINUTES))
            .replace("__AUTO__", "true" if AUTO_REFRESH_ON_OPEN else "false"))


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stocks Market Sentiment Agents</title>
<script src="/static/chart.umd.js"></script>
<script src="/static/marked.min.js"></script>
<style>
 body{font-family:system-ui,Segoe UI,sans-serif;margin:0;background:#f6f7f9;color:#1d232b}
 header{background:#14213d;color:#fff;padding:18px 24px} header h1{margin:0;font-size:22px} header p{margin:4px 0 0;opacity:.8;font-size:14px}
 main{max-width:1180px;margin:0 auto;padding:18px}
 .card{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:16px;margin-bottom:16px}
 h2{font-size:17px;margin:0 0 10px}
 button{background:#1f6feb;color:#fff;border:0;border-radius:6px;padding:9px 18px;font-size:15px;cursor:pointer}
 button:disabled{background:#8aa9d6;cursor:wait}
 label.chk{margin-right:12px;font-size:14px;white-space:nowrap}
 .muted{color:#6b7280;font-size:13px} .notice.info{background:#eef5ff;border-color:#b9d3ff}
 .notice{background:#fff7e0;border:1px solid #f1d38a;padding:8px 12px;border-radius:6px;margin-top:10px}
 table{border-collapse:collapse;width:100%;font-size:13px} th,td{padding:6px 8px;border-bottom:1px solid #eef0f2;text-align:right}
 th:first-child,td:first-child{text-align:left} th{background:#f3f5f8}
 .pos{color:#0a7a3d}.neg{color:#c0262d}
 .tag{display:inline-block;padding:1px 7px;border-radius:10px;font-size:12px;background:#eef2f7}
 .direct{background:#dcf5e5}.inverse{background:#fde2e2}
 .flow{display:flex;gap:10px;flex-wrap:wrap;align-items:center;font-size:14px}
 .node{border:2px solid #1f6feb;border-radius:8px;padding:8px 12px;background:#f0f6ff}
 .trace{font-size:13px;max-height:420px;overflow:auto} .trace>div{padding:4px 0;border-bottom:1px dashed #eee}
 .livelog{font:12.5px ui-monospace,Consolas,monospace;background:#0d1117;color:#c9d1d9;border-radius:6px;padding:10px;
   max-height:260px;overflow:auto;margin-top:10px} .livelog .a1{color:#79b8ff}.livelog .a2{color:#d2a8ff}.livelog .a3{color:#7ee787}.livelog .a0{color:#aaa}
 .k{display:inline-block;min-width:62px;font-size:11px;padding:0 5px;border-radius:8px;background:#eef2f7;color:#333;text-align:center}
 .k-api{background:#e0f0ff}.k-handoff{background:#fff0c2}.k-tool{background:#e9e1ff}.k-llm{background:#e3f7e8}.k-note{background:#ffe2e2}
 .k-calc{background:#f0f0f0}.k-step{background:#d9f2e3}.k-decision{background:#0a7a3d;color:#fff}
 tr.main{cursor:pointer} tr.main:hover{background:#f7faff} tr.detail td{background:#fbfcfe;text-align:left;padding:10px 14px}
 .calc{font-size:13px;line-height:1.55} .calc h4{margin:10px 0 4px;font-size:14px} .calc code{background:#eef2f7;padding:1px 5px;border-radius:4px}
 th[title]{cursor:help;text-decoration:underline dotted}
 details{margin:6px 0;font-size:14px} details summary{cursor:pointer;font-weight:600} details div{margin:6px 0 6px 18px;line-height:1.55}
 .fail{color:#c0262d;font-weight:600}
 .filters button{background:#eef2f7;color:#222;padding:4px 10px;font-size:13px;margin-right:6px}
 .filters button.on{background:#1f6feb;color:#fff}
 .bubble{border:1px solid #e3e6ea;border-radius:10px;padding:8px 10px;margin:6px 0;font-size:13px;background:#fafbfc}
 .a1{color:#1f6feb}.a2{color:#8a3ffc}.a3{color:#0a7a3d}.a0{color:#555}
 .charts{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:14px}
 .report h2{font-size:16px;margin-top:14px} .report table{margin:6px 0}
 .leading{background:#dcf5e5}.contrarian{background:#ffe9c7}.echo{background:#e8ecf3}.nolink{background:#f3f3f3}
 .alert{border-left:4px solid #e0a800;background:#fffaf0;padding:6px 10px;margin:4px 0;font-size:14px}
 .alert.bear{border-color:#c0262d;background:#fff4f4}.alert.bull{border-color:#0a7a3d;background:#f2fbf5}
 .take{font-size:14px;margin:4px 0}
 .callout{background:linear-gradient(135deg,#0f2a5c,#1f6feb);color:#fff;border:0}
 .callout h2{color:#fff;font-size:19px} .callout .muted{color:#d6e2ff}
 .picks{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,340px));gap:12px;margin-top:8px}
 .pick{background:#fff;color:#1d232b;border-radius:8px;padding:12px} .callout .pick .muted{color:#6b7280}
 .pick .prob{font-size:30px;font-weight:700;color:#0a7a3d} .pick .rank{float:right;font-size:13px;color:#6b7280}
 .caut{margin-top:12px;background:#ffffff1a;border-radius:6px;padding:8px 12px;font-size:14px}
 .grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px} @media(max-width:800px){.grid2{grid-template-columns:1fr}}
</style></head><body>
<header><h1>Stocks Market Sentiment Agents</h1>
<p>Is the Stocks hype <b>ahead of their prices</b> or just <b>echoing it</b>? 3 AI agents test news &amp; social sentiment against stocks prices moves, flag divergences and give strategists a 1-month predictive outlook to help in making decisions on investments.</p></header>
<main>
<div class="card">
  <div class="flow"><span class="node">① Market Data Agent<br><span class="muted">Yahoo Finance / Binance</span></span>
  <span class="node">② Sentiment Agent<br><span class="muted">News + social, VADER+TextBlob</span></span><b>⇒ hand-offs ⇒</b>
  <span class="node">③ Investment Strategist<br><span class="muted">correlation, forecast, report</span></span></div>
  <div style="margin-top:12px" id="syms"></div>
  <div style="margin-top:12px"><button id="go" onclick="analyze()">Run live analysis</button>
  <span class="muted" id="status" style="margin-left:10px"></span></div>
  <div class="muted" style="margin-top:6px">Fresh data + AI analysis at most once every __REFRESH__ minutes; in between everyone gets the saved report free. A fresh run takes ~30-60 s. Ticking boxes only filters the view (no extra cost).</div>
  <div id="notice"></div>
  <div id="live" class="livelog" style="display:none"></div>
</div>
<div id="out"></div>
</main>
<script>
const WL = __WATCHLIST__;
const box = w => `<label class="chk"><input type="checkbox" value="${w.symbol}" checked onchange="lastData && render(lastData)"> ${w.symbol} <span class="muted">${w.name}</span></label>`;
document.getElementById('syms').innerHTML =
  `<div><b style="font-size:13px">Core:</b> ${WL.filter(w=>w.group==='core').map(box).join('')}</div>
   <div style="margin-top:6px"><b style="font-size:13px">Discovery scan:</b> ${WL.filter(w=>w.group!=='core').map(box).join('')}</div>`;
const usd = v => { v = +v || 0; return '$' + (v > 0 && v < 0.01 ? v.toFixed(5) : v.toFixed(4)); };
const fmt = (v, d=2, suf='') => (v===null||v===undefined) ? '–' : (+v).toFixed(d)+suf;
const cls = v => v>0 ? 'pos' : v<0 ? 'neg' : '';
const esc = s => String(s??'').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const md = s => (window.marked ? marked.parse(s||'') : '<pre>'+esc(s)+'</pre>');
let charts = [], lastData = null;
const METHOD = `<div class="card"><h2>How every number is calculated</h2>
<details><summary>Price, 24h / 7d / 30d change, volatility (Market Data Agent)</summary><div>
Prices are <b>daily closing prices</b> for the last ~3 months (stocks: Yahoo Finance, fallback Stooq; crypto: Binance, fallback Yahoo) plus the latest quote (may be ~15 min delayed).
<b>24h</b> is a <b>day-over-day</b> change: (latest price ÷ previous trading-day close − 1) × 100. <b>7d</b> and <b>30d</b> compare with the close 5 and 21 trading sessions ago.
<b>Since last pull</b> compares with the price at the previous refresh (e.g. 10 minutes earlier), so it is the refresh-over-refresh change. Free sources only provide daily history, so there is no full hour-by-hour price series.
<b>Volatility</b> = standard deviation of daily % returns. <b>Anthropic</b> is private: its "price" is an equal-weight index of Amazon and Alphabet (its main investors), starting at 100.</div></details>
<details><summary>How a post is scored and labelled positive / negative / neutral (Sentiment Agent)</summary><div>
Every headline / post gets two scores: <b>VADER</b> compound (−1…+1, tuned for short social text, extended with 56 finance words such as <i>soar, rally, upgrade, plunge, downgrade, lawsuit</i>) and <b>TextBlob</b> polarity (−1…+1).
<b>score = 0.65 × VADER + 0.35 × TextBlob</b>. Label: <span class="pos">positive if score &gt; +0.05</span>, <span class="neg">negative if score &lt; −0.05</span>, otherwise neutral.
Example: "Tesla stock soars after record deliveries" → VADER +0.691, TextBlob 0.000 → score +0.449 → positive.
Click any row in the table to see real example posts with their scores.</div></details>
<details><summary>Sentiment 30d, Δ24h (hour-over-hour windows), 7-day trend, % positive</summary><div>
<b>Sentiment 30d</b> = average score of all posts in the last 30 days. <b>% positive / negative / neutral</b> = share of posts with each label.
<b>Δ24h</b> uses rolling hour windows on each post's timestamp: average of posts from the last 24 hours minus average of posts from 24-48 hours ago (positive = mood improving today).
<b>7-day trend</b> = average of the last 7 days minus average of days 8-31. <b>Daily sentiment</b> (chart bars) = average score of that calendar day's posts (UTC).</div></details>
<details><summary>Lead vs echo: correlation, pattern, hit rate (Investment Strategist)</summary><div>
<b>Same-day r</b>: Pearson correlation between each day's sentiment and that day's price return. <b>Lead r</b>: sentiment on day t vs the return on day t+1 (does sentiment move first?). At least 5 paired days are needed.
<b>Pattern</b>: <i>Leading</i> if |lead r| ≥ 0.2 and at least 0.8 × |same-day r| (positive r); <i>Contrarian</i> if the same but negative; <i>Echo</i> if only same-day |r| ≥ 0.2; otherwise <i>No link</i>.
<b>Hit rate</b>: on days with above-median sentiment, how often the next day closed up (and below-median → down). 50% = coin flip.</div></details>
<details><summary>Direct vs inverse relation (24h and 30d)</summary><div>
<b>24h</b>: the sign of sentiment Δ24h against the sign of the 24h price change. <b>30d</b>: the sign of the 30-day average sentiment against the sign of the 30d price change.
Same sign = <span class="tag direct">direct</span>, opposite = <span class="tag inverse">inverse</span>; changes that are too small (|sentiment| &lt; 0.02 or |price| &lt; 0.1%) = unclear.</div></details>
<details><summary>Alerts</summary><div>
<b>Bearish divergence</b>: price up &gt; 2% over 7 days while the 7-day sentiment trend &lt; −0.05. <b>Bullish divergence</b>: price down &gt; 2% while the trend &gt; +0.05.
<b>Hype risk</b>: last-7-day sentiment &gt; 0.3 after a 30-day rise &gt; 15%. <b>Capitulation watch</b>: last-7-day sentiment &lt; −0.2 after a 30-day fall &gt; 15%. Needs ≥ 10 posts.</div></details>
<details><summary>1-month trend, range, signal, confidence</summary><div>
<b>1M trend</b>: straight-line fit to the log of the last ~60 daily closes, projected 21 trading days ahead. <b>Range</b>: ± one standard deviation of 21 days of returns.
<b>Signal</b> = price-trend vote (+1 if trend &gt; +1%, −1 if &lt; −1%) + sentiment vote (7-day trend direction; only if the pattern is Leading, inverted for Contrarian): +2 Bullish … −2 Bearish; "(caution)" with a bearish/hype alert.
<b>Confidence</b> is Medium only when sentiment is Leading/Contrarian with |lead r| ≥ 0.3 and hit rate ≥ 60%; otherwise Low.</div></details>
<details><summary>P(up) and the investor call-out</summary><div>
<b>P(higher price in 1 month)</b> = Φ(μ ÷ σ), the normal-distribution probability, where μ = half of the 1M trend (only half is assumed to persist) and σ = 1-month volatility; for 2 months μ and σ scale with time.
Adjustments: +5 points if sentiment has <i>led</i> price (hit rate ≥ 60%) and points up (−5 if down), −5 per bearish-divergence / hype alert, +3 for a bullish divergence; clipped to 5-95%.
<b>Top picks</b> = the best 3 investable assets with P(up) 1M ≥ 55%; <b>Handle with caution</b> = ≤ 45% or a bearish/hype alert. Decision support only, not financial advice.</div></details>
</div>`;
const selected = () => new Set([...document.querySelectorAll('#syms input:checked')].map(i=>i.value));

const AUTO = __AUTO__;
async function load(){
  let d = null;
  try{ const r = await fetch('/api/report'); d = await r.json(); }catch(e){}
  if (d && !d.empty) render(d);
  else document.getElementById('status').textContent = 'No report yet. Click "Run live analysis".';
  // AUTO mode: saved report missing, is the snapshot, or older than the refresh window -> refresh it once
  const stale = !d || d.empty || d.origin === 'snapshot' || (d.age_minutes ?? 1e9) >= (d.refresh_minutes ?? __REFRESH__);
  if (AUTO && stale){
    document.getElementById('notice').insertAdjacentHTML('afterbegin',
      '<div class="notice" id="autonote">Showing the saved report while the agents fetch fresh live data automatically…</div>');
    await analyze();
    const n = document.getElementById('autonote'); if (n) n.remove();
  }
}

const KIND = {plan:'plan', start:'start', llm:'AI', api:'data API', tool:'tool', handoff:'hand-off', note:'note', done:'done',
              calc:'calculation', step:'step', decision:'decision'};
const acls = a => a.startsWith('Market')?'a1':a.startsWith('Sentiment')?'a2':a.startsWith('Investment')?'a3':'a0';
function evLine(s){
  const txt = esc(s.text).replace(/FAILED[^·]*/, m => `<span class="fail">${m}</span>`);
  return `<div data-kind="${s.kind}" data-agent="${acls(s.agent)}"><span class="muted">${(+s.t).toFixed(1)}s</span> <b class="${acls(s.agent)}">${esc(s.agent)}</b>
    <span class="k k-${s.kind}">${KIND[s.kind]||s.kind}</span> ${txt}
    ${s.data ? `<div class="muted" style="margin-left:46px">↳ ${esc(String(s.data).slice(0,220))}</div>` : ''}</div>`;
}
function handle(d){
  if (d.error || d.empty) document.getElementById('status').textContent = 'Error: ' + (d.error || d.notice || 'no data');
  else render(d);
}
async function analyze(){
  const btn = document.getElementById('go'); btn.disabled = true;
  const live = document.getElementById('live'); live.innerHTML = ''; live.style.display = 'block';
  let t = 0, got = false; const timer = setInterval(()=>{ document.getElementById('status').textContent = `Agents working... ${++t}s`; }, 1000);
  try{
    const r = await fetch('/api/analyze/stream', {method:'POST', headers:{'Content-Type':'application/json'}, body: '{}'});
    const reader = r.body.getReader(), dec = new TextDecoder(); let buf = '';
    while (true){
      const {value, done} = await reader.read(); if (done) break;
      buf += dec.decode(value, {stream:true}); const lines = buf.split('\n'); buf = lines.pop();
      for (const ln of lines){ if (!ln.trim()) continue; const m = JSON.parse(ln);
        if (m.type === 'event'){ live.insertAdjacentHTML('beforeend', evLine(m.data)); live.scrollTop = live.scrollHeight; }
        else if (m.type === 'result'){ got = true; handle(m.data); } }
    }
  }catch(e){ /* streaming not available -> fall back below */ }
  if (!got){
    try{ const r = await fetch('/api/analyze', {method:'POST', headers:{'Content-Type':'application/json'}, body: '{}'}); handle(await r.json()); }
    catch(e){ document.getElementById('status').textContent = 'Network error, please retry.'; }
  }
  clearInterval(timer); btn.disabled = false;
  setTimeout(()=>{ live.style.display = 'none'; }, 1500);
}
// Final per-asset verdict for the investor (decision support, never an order)
function verdict(r){
  const p = r.pick || {};
  if (r.type === 'private') return {v:'Not directly investable', c:'nolink', why:'private company: exposure only via its investors AMZN / GOOGL (see those rows)'};
  if (!p.available) return {v:'No call', c:'nolink', why:'not enough price history'};
  const bad = (r.alerts||[]).filter(a => /^(Bearish|Hype)/.test(a)).map(a => a.split(':')[0]);
  const proven = ['Leading','Contrarian'].includes(r.pattern) && r.confidence === 'Medium';
  const v = (p.prob_up_1m >= 55 && !bad.length) ? ['Favourable','direct'] : (p.prob_up_1m <= 45 || bad.length) ? ['Unfavourable','inverse'] : ['Wait / neutral','echo'];
  const basis = proven ? `price trend + sentiment that has led price (hit rate ${fmt(r.hit_rate,0,'%')})`
              : r.pattern === 'Echo' ? 'price trend only: headlines just echo the price here'
              : 'price trend only: sentiment is not a reliable signal here';
  return {v:v[0], c:v[1], p1:p.prob_up_1m, p2:p.prob_up_2m,
          why:`${p.prob_up_1m}% chance of a higher price in 1 month (${p.prob_up_2m}% in 2) · basis: ${basis}` + (bad.length ? ` · warning: ${bad.join(', ')}` : '')};
}
function bottomLine(R){
  const V = R.map(r => ({r, ...verdict(r)}));
  const inv = V.filter(x => x.p1 !== undefined).sort((a,b) => b.p1 - a.p1);
  const grp = k => inv.filter(x => x.v === k).map(x => x.r.symbol);
  const fav = grp('Favourable'), wait = grp('Wait / neutral'), unf = grp('Unfavourable');
  const head = inv.length ? `Of the ${inv.length} investable assets you selected: <b class="pos">${fav.length} favourable</b>${fav.length ? ' ('+fav.join(', ')+')' : ''},
     <b>${wait.length} wait</b>${wait.length ? ' ('+wait.join(', ')+')' : ''}, <b class="neg">${unf.length} unfavourable</b>${unf.length ? ' ('+unf.join(', ')+')' : ''}.
     ${fav.length ? `Strongest case: <b>${fav[0]}</b> (${inv[0].p1}% / ${inv[0].p2}%).` : 'None of your selection currently shows a favourable 1-2 month set-up; waiting is a valid decision.'}`
     : 'Select at least one investable asset.';
  const lines = [...inv, ...V.filter(x => x.p1 === undefined)].map(x => `<div class="take"><span class="tag ${x.c}">${x.v}</span> <b>${x.r.symbol}</b> ${esc(x.why)}</div>`).join('');
  return `<div class="card" style="border:2px solid #1f6feb"><h2>Bottom line for your selection (next 1-2 months)</h2>
    <div style="font-size:15px;margin-bottom:8px">${head}</div>${lines}
    <div class="muted" style="margin-top:8px;font-size:12px"><b>Favourable</b> = P(up) 1M ≥ 55% and no bearish/hype alert · <b>Wait</b> = 45-55% (no edge either way) ·
    <b>Unfavourable</b> = ≤ 45% or a bearish-divergence/hype alert. "Basis" tells you whether sentiment actually adds evidence for that asset or only the price trend does.
    Use this to shortlist and size risk, then check fundamentals, valuation and your own horizon. Decision support only, not financial advice.</div></div>`;
}
function toggleExplain(sym){ const el = document.getElementById('x_'+sym); if (el) el.style.display = el.style.display === 'none' ? '' : 'none'; }
const sgn = v => v === null || v === undefined ? '–' : (v > 0 ? '+' : '') + (+v).toFixed(3);
function explain(r){
  const c = r.calc || {}, pr = r.type === 'private' ? 'index' : 'price';
  const ex = (c.examples||[]).map(e => `<tr><td style="text-align:left">${esc(e.text)}</td><td>${esc(e.source)}</td><td>${e.time.slice(5).replace('T',' ')}</td>
      <td>${sgn(e.vader)}</td><td>${sgn(e.textblob)}</td><td><b>${sgn(e.score)}</b></td><td><span class="tag ${e.label==='positive'?'direct':e.label==='negative'?'inverse':''}">${e.label}</span></td></tr>`).join('');
  return `<div class="calc"><b>How every number for ${r.symbol} was calculated</b>
  <h4>① Market Data Agent: price changes (day-over-day, from daily closes, source: ${esc(c.source||'n/a')})</h4>
  24h = (${pr} <code>${fmt(r.price)}</code> ÷ previous trading-day close <code>${fmt(c.prev_close)}</code> − 1) × 100 = <b class="${cls(r.chg_24h)}">${fmt(r.chg_24h,2,'%')}</b><br>
  7d = (${fmt(r.price)} ÷ close 5 sessions ago <code>${fmt(c.ref_7d)}</code> − 1) × 100 = <b>${fmt(r.chg_7d,2,'%')}</b> ·
  30d = (${fmt(r.price)} ÷ close 21 sessions ago <code>${fmt(c.ref_30d)}</code> − 1) × 100 = <b>${fmt(r.chg_30d,2,'%')}</b><br>
  Since the previous pull (refresh-over-refresh change, e.g. 10 minutes): <b>${fmt(r.since_last_pull,2,'%')}</b> ·
  daily volatility (std-dev of daily % returns): <b>${fmt(c.vol,2,'%')}</b>
  <h4>② Sentiment Agent: ${r.items} posts scored (${r.news_items} news, ${r.social_items} social, last 30 days)</h4>
  Each post: <code>score = 0.65 × VADER + 0.35 × TextBlob</code> → <span class="pos">positive if &gt; +0.05</span>, <span class="neg">negative if &lt; −0.05</span>, otherwise neutral.<br>
  30-day sentiment = average of all post scores = <b>${sgn(r.sent_avg)}</b> → ${r.pos_pct}% positive, ${r.neg_pct}% negative, ${c.neu_pct ?? '–'}% neutral<br>
  Δ24h (hour-based rolling windows) = avg of last 24 h <code>${sgn(c.last24h_avg)}</code> (${c.last24h_count ?? 0} posts) − avg of the 24 h before <code>${sgn(c.prev24h_avg)}</code> = <b>${sgn(r.sent_24h_chg)}</b><br>
  7-day trend = avg of last 7 days <code>${sgn(c.last7d_avg)}</code> − avg of days 8-31 <code>${sgn(c.prior_avg)}</code> = <b>${sgn(r.sent_7d_trend)}</b>
  ${ex ? `<div style="overflow:auto;margin-top:6px"><table><tr><th style="text-align:left">Example posts (strongest positive, negative, neutral)</th><th>Source</th><th>Time (UTC)</th><th>VADER</th><th>TextBlob</th><th>Score</th><th>Label</th></tr>${ex}</table></div>` : ''}
  <h4>③ Investment Strategist: relationship, outlook, probability</h4>
  Same-day correlation r = <b>${fmt(r.r_same,2)}</b> over ${c.n_same ?? 0} days · next-day (lead) r = <b>${fmt(r.r_next,2)}</b> over ${c.n_next ?? 0} days →
  pattern <b>${esc(r.pattern)}</b> <span class="muted">(Leading if |lead r| ≥ 0.2 and ≥ 0.8 × |same-day r|; Echo if only same-day |r| ≥ 0.2)</span><br>
  Hit rate = <b>${fmt(r.hit_rate,0,'%')}</b> of ${c.hit_n ?? 0} days · 24h relation <b>${r.align_24h}</b> (sentiment Δ24h ${sgn(r.sent_24h_chg)} vs price ${fmt(r.chg_24h,2,'%')}) ·
  30d relation <b>${r.align_30d}</b> (avg sentiment ${sgn(r.sent_avg)} vs price ${fmt(r.chg_30d,2,'%')})<br>
  1-month trend <b>${fmt(r.fc_1m,1,'%')}</b> → projected ${pr} ${fmt(c.projected_price)} (±1σ range ${r.fc_range ? fmt(r.fc_range[0],1,'%')+' to '+fmt(r.fc_range[1],1,'%') : '–'}) ·
  signal <b>${esc(r.signal||'–')}</b> (${esc(r.confidence||'')} confidence)<br>
  P(higher price) <b>${r.pick?.prob_up_1m ?? '–'}% in 1 month / ${r.pick?.prob_up_2m ?? '–'}% in 2 months</b>${c.rank ? ` · rank #${c.rank}` : ''} — ${esc((c.reasons||[]).join('; '))}
  </div>`;
}
function filt(kind, btn){
  document.querySelectorAll('.filters button').forEach(b => b.classList.toggle('on', b === btn));
  document.querySelectorAll('#trace > div').forEach(el => {
    const show = kind === 'all' || el.dataset.kind === kind || (kind.startsWith('agent:') && el.dataset.agent === kind.slice(6));
    el.style.display = show ? '' : 'none'; });
}

function tag(a){ return `<span class="tag ${a}">${a}</span>`; }

function render(d){
  lastData = d;
  const when = new Date(d.generated_at).toLocaleString();
  const src = d.origin === 'live' ? `fresh run · AI calls ${d.llm?.calls ?? 0} (cached ${d.llm?.cache_hits ?? 0}) · cost ${usd(d.llm?.cost_usd)}`
            : d.origin === 'cached' ? `saved report (free) · next fresh run possible in ${d.next_refresh_in_min ?? 0} min`
            : 'snapshot (free) · click Run live analysis for fresh data';
  document.getElementById('status').textContent = `Report: ${when} · ${src}`;
  const ch = d.changes || {}, ageTxt = d.age_minutes < 1 ? 'just now' : `${Math.round(d.age_minutes)} min ago`;
  const info = d.origin === 'live'
      ? `<b>Fresh data pulled.</b> ${esc(ch.summary || '')}${ch.unchanged ? ' The report is effectively the same as before.' : ''}`
      : d.origin === 'cached'
      ? `<b>No new data pulled:</b> showing the saved report from ${ageTxt} (data refreshes at most every ${d.refresh_minutes} min; next fresh pull possible in ${d.next_refresh_in_min} min).${ch.summary ? ' At that run: ' + esc(ch.summary) : ''}`
      : d.origin === 'snapshot'
      ? `<b>Saved snapshot</b> from ${new Date(d.generated_at).toLocaleString()} (no live data pulled yet). Click <b>Run live analysis</b>${AUTO ? ', or wait: fresh data is fetched automatically' : ''}.`
      : '';
  document.getElementById('notice').innerHTML = (info ? `<div class="notice info">${info}</div>` : '') +
    (d.notice ? `<div class="notice">${esc(d.notice)}</div>` : '') +
    (d.data_mode === 'demo' ? '<div class="notice"><b>DEMO DATA</b>: synthetic prices and posts (DATA_MODE=demo). Not real market data.</div>' : '') +
    (d.ai_narrative ? '' : '<div class="notice">AI narrative unavailable for this run; showing computed analysis.</div>');
  const pcls = p => ({'Leading':'leading','Contrarian':'contrarian','Echo':'echo'}[p] || 'nolink');
  const sel = selected();
  const R = d.rows.filter(r => sel.has(r.symbol)), S = d.symbols.filter(s => sel.has(s));
  const rows = R.map(r => `<tr class="main" onclick="toggleExplain('${r.symbol}')" title="Click to see how every number was calculated"><td><b>${r.symbol}</b> <span class="muted">${esc(r.name)}</span> <span class="muted">ⓘ</span></td>
    <td>${r.type==='private' ? fmt(r.price,1)+' idx' : fmt(r.price)}</td>
    <td class="${cls(r.chg_24h)}">${fmt(r.chg_24h,2,'%')}</td><td class="${cls(r.chg_30d)}">${fmt(r.chg_30d,2,'%')}</td>
    <td class="${cls(r.sent_avg)}">${fmt(r.sent_avg,3)}</td><td class="${cls(r.sent_7d_trend)}">${fmt(r.sent_7d_trend,3)}</td>
    <td>${r.news_items}/${r.social_items}</td>
    <td><span class="tag ${pcls(r.pattern)}">${esc(r.pattern ?? '–')}</span></td>
    <td>${fmt(r.r_next,2)} <span class="muted">/ ${fmt(r.r_same,2)}</span></td><td>${fmt(r.hit_rate,0,'%')}</td>
    <td>${tag(r.align_24h ?? 'unclear')} ${tag(r.align_30d ?? 'unclear')}</td>
    <td class="${cls(r.fc_1m)}">${fmt(r.fc_1m,1,'%')}</td><td>${r.pick && r.pick.available ? r.pick.prob_up_1m+'% / '+r.pick.prob_up_2m+'%' : '–'}</td><td><b>${esc(r.signal||'–')}</b> <span class="muted">${esc(r.confidence||'')}</span></td></tr>
    <tr class="detail" id="x_${r.symbol}" style="display:none"><td colspan="14">${explain(r)}</td></tr>`).join('');
  const alerts = R.flatMap(r => (r.alerts||[]).map(a => `<div class="alert ${a.startsWith('Bearish')||a.startsWith('Hype')?'bear':a.startsWith('Bullish')?'bull':''}"><b>${r.symbol}</b>: ${esc(a)}</div>`)).join('')
    || '<div class="muted">No divergence, hype or capitulation alerts right now.</div>';
  const takes = R.map(r => `<div class="take"><b>${r.symbol}</b> <span class="tag ${pcls(r.pattern)}">${esc(r.pattern ?? '–')}</span> ${esc(r.takeaway || '')}</div>`).join('');
  const P = d.picks || {top:[], caution:[]};
  const pickCard = (p, i) => `<div class="pick"><span class="rank">#${i+1}</span><b style="font-size:17px">${p.symbol}</b>
     <span class="muted">${esc(p.name)}</span><div class="prob">${p.prob_up_1m}%</div>
     <div style="font-size:13px">chance of a higher price in 1 month · <b>${p.prob_up_2m}%</b> in 2 months</div>
     <div class="muted" style="margin-top:4px">1M range: ${p.range_1m ? fmt(p.range_1m[0],1,'%')+' to '+fmt(p.range_1m[1],1,'%') : '–'} ·
     <span class="tag ${pcls(p.pattern)}">${esc(p.pattern||'')}</span></div>
     <div style="font-size:12px;margin-top:6px">${esc((p.reasons||[]).join(' · '))}</div></div>`;
  const callout = `<div class="card callout"><h2>Investor call-out: highest probability for the next 1-2 months</h2>
    ${P.top.length ? `<div class="picks">${P.top.map(pickCard).join('')}</div>`
       : '<div style="margin-top:6px">No strong candidates right now: no asset shows above 55% probability of a higher price next month.</div>'}
    ${P.caution.length ? `<div class="caut"><b>Handle with caution:</b> ${P.caution.map(c => `${c.symbol} (${c.prob_up_1m}%${(c.reasons||[]).filter(r=>/divergence|hype/.test(r)).length ? ', ' + esc(c.reasons.filter(r=>/divergence|hype/.test(r)).join(', ')) : ''})`).join(' · ')}</div>` : ''}
    <div class="muted" style="margin-top:8px;font-size:12px">${esc(P.method || '')} Covers all ${(P.ranking||[]).length} investable assets. Full ranking: ${(P.ranking||[]).join(' › ')}. Decision support only, not financial advice.</div></div>`;
  const trace = (d.trace||[]).map(evLine).join('');
  const cnt = k => (d.trace||[]).filter(s => s.kind === k).length;
  const apiRows = (d.api_summary||[]).map(a => `<tr><td>${esc(a.source)}</td><td>${a.calls}</td>
     <td class="${a.ok < a.calls ? 'neg' : 'pos'}">${a.ok}/${a.calls}</td><td>${a.records}</td><td>${a.avg_ms} ms</td></tr>`).join('');
  const bubbles = (d.messages||[]).map(m => `<div class="bubble"><b class="${acls(m.from)}">${esc(m.from)}</b> → <b class="${acls(m.to)}">${esc(m.to)}</b>
     <div style="margin-top:4px">${md(m.content)}</div></div>`).join('') || '<div class="muted">No messages.</div>';
  document.getElementById('out').innerHTML = `${bottomLine(R)}${callout}
  <div class="grid2"><div class="card"><h2>Alerts</h2>${alerts}</div>
    <div class="card"><h2>What it means for each holding</h2>${takes}</div></div>
  <div class="card"><h2>Hype ahead of price, or echoing it?</h2><div style="overflow:auto"><table>
    <tr><th>Entity</th>
    <th title="Latest price (stocks: Yahoo Finance/Stooq, crypto: Binance; may be ~15 min delayed). Anthropic: equal-weight index of AMZN+GOOGL (start = 100).">Price</th>
    <th title="Day-over-day: (latest price ÷ previous trading-day close − 1) × 100">24h</th>
    <th title="(latest price ÷ close 21 trading sessions ago − 1) × 100">30d</th>
    <th title="Average score of all news+social posts in the last 30 days. Each post: 0.65×VADER + 0.35×TextBlob, −1…+1">Sentiment 30d</th>
    <th title="Average of the last 7 days minus average of days 8-31. Positive = mood improving">Sent. 7d trend</th>
    <th title="Number of news headlines / social posts scored (30 days)">News/Social</th>
    <th title="Leading: sentiment matched NEXT-day returns. Echo: only SAME-day. Contrarian: predicted the opposite. No link: |r| < 0.2">Pattern</th>
    <th title="Pearson correlation of daily sentiment vs next-day return / same-day return (−1…+1)">Lead r / same-day r</th>
    <th title="On above-median-sentiment days, % of times the next day closed up (and vice versa). 50% = coin flip">Hit rate</th>
    <th title="direct = sentiment and price moved the same way, inverse = opposite. 24h: Δ24h sentiment vs 24h price change. 30d: avg sentiment vs 30d price change">24h / 30d relation</th>
    <th title="Price trend over ~60 trading days (log-linear regression) projected 21 trading days ahead">1M trend</th>
    <th title="Model-implied probability the price is higher in 1 / 2 months (trend vs volatility, adjusted for proven sentiment lead and alerts)">P(up) 1M / 2M</th>
    <th title="Votes: price trend (+1/−1) + sentiment shift (only if Leading/Contrarian). Confidence Medium only with lead r ≥ 0.3 and hit rate ≥ 60%">Signal</th></tr>${rows}</table></div>
    <div class="muted" style="margin-top:6px"><b>Leading</b>: sentiment moved before price (next-day correlation) — an early signal. <b>Contrarian</b>: hype preceded opposite moves.
    <b>Echo</b>: news only matched same-day moves — it reacts to price, no timing value. <b>Hit rate</b>: how often above-median sentiment was followed by a rising next day (50% = coin flip).
    <b>direct/inverse</b>: sentiment and price moved the same/opposite way. Sentiment −1…+1.
    <b>Hover a column title for its formula; click any row to see every number calculated step by step for that asset.</b></div></div>
  <div class="card report"><h2>Investor report (Investment Strategist)</h2>${md(d.agents.strategist)}</div>
  <div class="grid2"><div class="card"><h2 class="a1">① Market Data Agent</h2>${md(d.agents.market)}</div>
    <div class="card"><h2 class="a2">② Sentiment Agent</h2>${md(d.agents.sentiment)}</div></div>
  <div class="card"><h2>Price vs daily sentiment (30 days)</h2>
    <div class="muted" style="margin-bottom:8px"><b>Blue line</b> (left axis): daily closing price (Anthropic: AMZN+GOOGL index).
    <b>Bars</b> (right axis, −1…+1): that day's average sentiment of all posts, <span class="pos">green</span> = net positive, <span class="neg">red</span> = net negative;
    a gap means no posts that day. Hover a bar to see the number of posts. Look for bars that move <i>before</i> the line (Leading) or only <i>with</i> it (Echo).</div>
    <div class="charts">${S.map(s=>`<div><b>${s}</b><canvas id="c_${s}" height="200"></canvas></div>`).join('')}</div></div>
  <div class="card"><h2>Agent communication log</h2>
    <div class="filters" style="margin-bottom:8px">
      <button class="on" onclick="filt('all',this)">All (${(d.trace||[]).length})</button>
      <button onclick="filt('api',this)">Data API calls (${cnt('api')})</button>
      <button onclick="filt('tool',this)">Agent tool calls (${cnt('tool')})</button>
      <button onclick="filt('llm',this)">AI calls (${cnt('llm')})</button>
      <button onclick="filt('handoff',this)">Hand-offs (${cnt('handoff')})</button>
      <button onclick="filt('calc',this)">Calculations (${cnt('calc')})</button>
      <button onclick="filt('agent:a1',this)">① Market</button><button onclick="filt('agent:a2',this)">② Sentiment</button>
      <button onclick="filt('agent:a3',this)">③ Strategist</button></div>
    <div class="trace" id="trace">${trace}</div></div>
  <div class="grid2"><div class="card"><h2>Messages between agents</h2>${bubbles}</div>
    <div class="card"><h2>Online data sources used</h2>${apiRows ? `<table><tr><th>Source</th><th>Requests</th><th>Succeeded</th><th>Records</th><th>Avg time</th></tr>${apiRows}</table>` : '<div class="muted">No data calls in this report.</div>'}
    <div class="muted" style="margin-top:6px">Every request each agent made to an online resource in this run. Failed sources fall back automatically.</div></div></div>
  ${METHOD}
  ${d.issues?.length ? `<div class="card"><h2>Data notes</h2><div class="muted">${d.issues.map(esc).join('<br>')}</div></div>` : ''}
  <p class="muted">Public data only (Yahoo Finance, Binance, Google News, Yahoo Finance RSS, Hacker News, Reddit). X/Facebook offer no free read API. Decision support only, not financial advice.</p>`;
  charts.forEach(c => c.destroy()); charts = [];
  if (!window.Chart) return;
  S.forEach(s => { const c = d.charts[s]; const el = document.getElementById('c_'+s); if(!c || !el) return;
    charts.push(new Chart(el, {data:{labels:c.dates.map(x=>x.slice(5)), datasets:[
      {type:'line', label:c.price_label, data:c.closes, borderColor:'#1f6feb', pointRadius:0, yAxisID:'y'},
      {type:'bar', label:'Sentiment', data:c.sentiment, backgroundColor:c.sentiment.map(v=>v>=0?'#4caf7a99':'#e0525299'), yAxisID:'y1'}]},
      options:{animation:false, plugins:{legend:{labels:{boxWidth:10,font:{size:11}}},
        tooltip:{callbacks:{label: x => x.dataset.label === 'Sentiment'
          ? `Sentiment ${x.raw === null ? 'n/a' : (+x.raw).toFixed(3)} from ${(c.counts||[])[x.dataIndex] ?? '?'} posts (${x.raw > 0.05 ? 'positive' : x.raw < -0.05 ? 'negative' : 'neutral'})`
          : `${x.dataset.label} ${(+x.raw).toFixed(2)}`}}},
        scales:{y:{position:'left'}, y1:{position:'right', min:-1, max:1, grid:{drawOnChartArea:false}}}}})); });
}
load();
</script></body></html>"""
