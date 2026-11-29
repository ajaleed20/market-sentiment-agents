"""
Offline test-suite: MOCK LLM + fake data sources -> zero API calls, zero network, zero cost.
Run:  pytest -q
"""
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["LLM_MODE"] = "mock"                                   # before importing the app
os.environ["LLM_CACHE_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest                                                       # noqa: E402
from fastapi.testclient import TestClient                           # noqa: E402

import agents                                                       # noqa: E402
import analytics as A                                               # noqa: E402
import app as appmod                                                # noqa: E402
import llm_client as L                                              # noqa: E402
import sentiment as S                                               # noqa: E402
import sources as SRC                                               # noqa: E402

NOW = datetime.now(timezone.utc)


def fake_prices(symbol, cfg):
    days = [(NOW - timedelta(days=60 - i)).date().isoformat() for i in range(60)]
    closes = [100 * math.exp(0.003 * i + 0.02 * math.sin(i)) for i in range(60)]
    return {"dates": days, "closes": closes, "last": closes[-1], "prev_close": closes[-2], "source": "fake", "error": None}


def fake_items(n, word):
    return [{"text": f"{word} shares surge on record demand" if i % 3 else f"{word} stock plunges after weak outlook",
             "time": (NOW - timedelta(hours=7 * i)).isoformat(), "source": "fake", "url": ""} for i in range(n)]


def _down(monkeypatch):
    monkeypatch.setattr(SRC, "fetch_prices", lambda s, c: {"dates": [], "closes": [], "last": None,
                                                           "prev_close": None, "source": None, "error": "down"})
    monkeypatch.setattr(SRC, "fetch_news", lambda q, t=None: {"items": [], "error": "down"})
    monkeypatch.setattr(SRC, "fetch_social", lambda q: {"items": [], "error": "down"})


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(SRC, "fetch_prices", fake_prices)
    monkeypatch.setattr(SRC, "fetch_news", lambda q, t=None: {"items": fake_items(40, q.split()[0]), "error": None})
    monkeypatch.setattr(SRC, "fetch_social", lambda q: {"items": fake_items(20, q), "error": None})
    monkeypatch.setattr(appmod, "SNAPSHOT", tmp_path / "none.json")
    monkeypatch.setattr(appmod, "REPORT_FILE", tmp_path / "rep.json")
    appmod._state.update(report=None, runs_today=0, day=None)


client = TestClient(appmod.app)


# ---------------- API
def test_home_and_health():
    assert client.get("/").status_code == 200
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and h["mode"] == "mock"


def test_report_empty_then_filled():
    assert client.get("/api/report").json() == {"empty": True}
    client.post("/api/analyze", json={"symbols": ["TSLA"]})
    assert client.get("/api/report").json()["origin"] == "cached"


def test_full_pipeline_all_symbols():
    d = client.post("/api/analyze", json={}).json()
    assert d["origin"] == "live" and len(d["rows"]) == len(agents.WATCHLIST)
    seen = {t["agent"] for t in d["trace"]}
    assert {"Market Data Agent", "Sentiment Agent", "Investment Strategist", "Orchestrator"} <= seen
    assert any(t["kind"] == "handoff" for t in d["trace"])
    anth = next(r for r in d["rows"] if r["symbol"] == "ANTHROPIC")
    assert anth["price"] is not None                        # proxy index from AMZN+GOOGL
    assert all(r["signal"] for r in d["rows"])


def test_second_call_is_cached():
    client.post("/api/analyze", json={"symbols": ["MSFT"]})
    assert client.post("/api/analyze", json={"symbols": ["MSFT"]}).json()["origin"] == "cached"


def test_invalid_symbols():
    assert client.post("/api/analyze", json={"symbols": ["XXXX"]}).json()["origin"] == "live"   # -> full watchlist
    assert client.post("/api/analyze", json={"symbols": "TSLA"}).status_code == 422


def test_bad_json_rejected():
    r = client.post("/api/analyze", content="nope", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_daily_cap(monkeypatch):
    monkeypatch.setattr(appmod, "MAX_LIVE_RUNS_PER_DAY", 0)
    d = client.post("/api/analyze", json={"symbols": ["TSLA"]}).json()
    assert "limit" in d.get("notice", "")


def test_all_sources_down_uses_snapshot(monkeypatch, tmp_path):
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"generated_at": "2026-11-29T00:00:00+00:00", "rows": [], "symbols": []}))
    monkeypatch.setattr(appmod, "SNAPSHOT", snap)
    _down(monkeypatch)
    d = client.post("/api/analyze", json={"symbols": ["TSLA"]}).json()
    assert d["origin"] == "snapshot" and "unavailable" in d["notice"]


def test_all_sources_down_no_snapshot_still_answers(monkeypatch):
    _down(monkeypatch)
    r = client.post("/api/analyze", json={"symbols": ["TSLA", "ANTHROPIC"]})
    assert r.status_code == 200 and r.json()["issues"]


# ---------------- analytics / sentiment
def test_finance_lexicon():
    assert S.score("Tesla stock soars after record deliveries") > 0.2
    assert S.score("Microsoft shares plunge on weak outlook") < -0.2
    assert S.score("") == 0.0


def test_summarize_empty_and_bad_items():
    assert S.summarize([])["count"] == 0
    assert S.summarize([{"text": "x", "time": "not-a-date"}])["count"] == 0


def test_correlation_edge_cases():
    assert A.correlate({}, {})["r"] is None
    flat = {f"d{i}": 0.1 for i in range(10)}
    assert A.correlate(flat, {f"d{i}": i for i in range(10)})["r"] is None


def test_forecast_needs_data():
    assert A.forecast({"closes": [1, 2]}, {}, {})["available"] is False
    assert A.price_stats({"closes": []})["available"] is False


# ---------------- parsers (real payload shapes)
def test_parsers():
    y = {"chart": {"result": [{"meta": {"regularMarketPrice": 12}, "timestamp": [1700000000, 1700086400, 1700172800],
                                "indicators": {"quote": [{"close": [10, None, 12]}]}}]}}
    p = SRC.parse_yahoo(y)
    assert p["last"] == 12 and p["prev_close"] == 10
    assert SRC.parse_binance([[1700000000000, 0, 0, 0, "5"], [1700086400000, 0, 0, 0, "6"]])["last"] == 6
    assert SRC.parse_stooq("Date,Open,High,Low,Close,Volume\n2026-11-26,1,1,1,9,1\n2026-11-27,1,1,1,10,1\n")["prev_close"] == 9
    rss = ("<rss><channel><item><title>Tesla &amp; co rally</title><pubDate>Fri, 27 Nov 2026 14:00:00 GMT</pubDate>"
           "<source>Reuters</source></item><item><title>no date</title></item></channel></rss>")
    items = SRC.parse_rss(rss, "Google News")
    assert len(items) == 1 and items[0]["text"] == "Tesla & co rally" and items[0]["source"] == "Reuters"
    assert SRC.parse_hn({"hits": [{"comment_text": "<p>Nice</p>", "created_at_i": 1700000000, "objectID": "1"}]})[0]["text"] == "Nice"
    assert SRC.parse_reddit({"data": {"children": [{"data": {"title": "TSLA", "created_utc": 1700000000}}]}})


# ---------------- LLM client safety
def test_empty_prompt_and_loop_cap():
    with pytest.raises(L.LLMError):
        L.LLMClient(mode="mock").chat("s", "  ")
    c = L.LLMClient(mode="mock")
    c.mode, c.max_live_calls = "live", 0
    with pytest.raises(L.LLMError, match="Safety stop"):
        c.chat("s", "uncached prompt")


def _fake_live(script):
    c = L.LLMClient(mode="mock")
    c.mode = "live"
    it = iter(script)
    c._complete = lambda *a, **k: next(it)
    return c


def test_tool_loop_and_tool_errors():
    def add(a, b):
        """Add."""
        return a + b
    tools = {"add": ({"type": "object", "properties": {}}, add)}
    steps = []
    c = _fake_live([{"content": "", "tool_calls": [{"id": "1", "name": "add", "arguments": '{"a":2,"b":3}'},
                                                   {"id": "2", "name": "nope", "arguments": "{}"},
                                                   {"id": "3", "name": "add", "arguments": "bad json"}]},
                    {"content": "5", "tool_calls": []}])
    assert c.run_with_tools("s", "q", tools, on_step=steps.append) == "5"
    assert steps[0]["result"] == "5" and steps[1]["result"].startswith("ERROR") and steps[2]["result"].startswith("ERROR")


def test_tool_loop_is_bounded():
    call = {"content": "", "tool_calls": [{"id": "1", "name": "add", "arguments": '{"a":1,"b":1}'}]}
    c = _fake_live([call, call, {"content": "final", "tool_calls": []}])
    tools = {"add": ({"type": "object", "properties": {}}, lambda a, b: a + b)}
    assert c.run_with_tools("s", "x", tools, max_rounds=2) == "final"


def test_agents_with_llm_path(monkeypatch):
    """Simulate a live LLM that calls every tool, incl. Strategist -> Sentiment Agent feedback request."""
    def fake_run(self, system, user, tools, on_step=None, **k):
        for name, (schema, fn) in tools.items():
            args = {"symbol": "TSLA", "query": "Tesla Elon Musk"} if name == "request_more_sentiment" else {}
            res = fn(**args)
            if on_step:
                on_step({"tool": name, "args": json.dumps(args), "result": res[:300]})
        return f"LLM summary for {list(tools)}"
    monkeypatch.setattr(L.LLMClient, "__init__", lambda self, **k: setattr(self, "mode", "live"))
    monkeypatch.setattr(L.LLMClient, "run_with_tools", fake_run)
    monkeypatch.setattr(L.LLMClient, "stats", lambda self: {"live_calls": 1, "cache_hits": 0, "cost_usd": 0.001})
    rep = agents.run_pipeline(["TSLA", "BTC", "ANTHROPIC"])
    assert rep["ai_narrative"] and "LLM summary" in rep["agents"]["strategist"]
    assert any(m["from"] == "Investment Strategist" and m["to"] == "Sentiment Agent" for m in rep["messages"])
    assert any(t["kind"] == "tool" for t in rep["trace"])


# ---------------- lead vs echo logic
def _series(n=30):
    days = [f"2026-10-{i + 1:02d}" for i in range(n)]
    rets = {d: math.sin(i * 1.7) * 2 for i, d in enumerate(days)}
    return days, rets


def test_pattern_echo_vs_leading():
    days, rets = _series()
    echo = {d: rets[d] / 10 for d in days}                                   # sentiment = same-day return
    lead = {days[i]: rets[days[i + 1]] / 10 for i in range(len(days) - 1)}   # sentiment = next-day return
    assert A.pattern(A.correlate(echo, rets, 0), A.correlate(echo, rets, 1)) == "Echo"
    assert A.pattern(A.correlate(lead, rets, 0), A.correlate(lead, rets, 1)) == "Leading"
    contra = {d: -v for d, v in lead.items()}
    assert A.pattern(A.correlate(contra, rets, 0), A.correlate(contra, rets, 1)) == "Contrarian"
    assert A.hit_rate(lead, rets)["rate"] >= 90
    assert A.pattern({"r": None}, {"r": None}) == "Insufficient data"


def test_alerts():
    s = {"count": 50, "trend_7d": -0.2, "last7d_avg": 0.4}
    assert any("Bearish divergence" in a for a in A.alerts({"change_7d_pct": 5, "change_30d_pct": 20}, s))
    assert any("Hype risk" in a for a in A.alerts({"change_7d_pct": 5, "change_30d_pct": 20}, s))
    assert A.alerts({"change_7d_pct": 5}, {"count": 3, "trend_7d": -0.5}) == []    # too little data


def test_forecast_ignores_sentiment_when_echo():
    prices = fake_prices("X", {})
    up = {"trend_7d": 0.5}
    f_echo = A.forecast(prices, up, {"pattern": "Echo", "alerts": []})
    f_lead = A.forecast(prices, up, {"pattern": "Leading", "alerts": [], "corr_next_day": {"r": 0.5},
                                     "hit_rate": {"rate": 70}})
    assert f_echo["sentiment_used"] is False and f_lead["sentiment_used"] is True
    assert f_lead["confidence"] == "Medium" and f_echo["confidence"] == "Low"


def test_rows_have_investor_fields():
    d = client.post("/api/analyze", json={"symbols": ["TSLA", "BTC"]}).json()
    for r in d["rows"]:
        assert {"pattern", "hit_rate", "alerts", "takeaway", "sent_7d_trend"} <= set(r)
    assert "Strategist actions" in d["agents"]["strategist"]


# ---------------- investor call-out
def test_pick_probability_logic():
    up = {"available": True, "trend_pct": 8.0, "range_pct": [2.0, 14.0]}
    down = {"available": True, "trend_pct": -8.0, "range_pct": [-14.0, -2.0]}
    base = {"pattern": "Echo", "alerts": []}
    p_up, p_dn = A.pick_score(up, base, {}), A.pick_score(down, base, {})
    assert p_up["prob_up_1m"] > 55 > 45 > p_dn["prob_up_1m"]
    assert 5 <= p_dn["prob_up_2m"] <= p_dn["prob_up_1m"] <= p_up["prob_up_1m"] <= p_up["prob_up_2m"] <= 95
    lead = {"pattern": "Leading", "alerts": [], "hit_rate": {"rate": 70}}
    assert A.pick_score(up, lead, {"trend_7d": 0.2})["prob_up_1m"] == p_up["prob_up_1m"] + 5
    hype = {"pattern": "Echo", "alerts": ["Hype risk: euphoric"]}
    assert A.pick_score(up, hype, {})["prob_up_1m"] == p_up["prob_up_1m"] - 5
    assert A.pick_score({"available": False}, base, {})["available"] is False


def test_rank_picks_excludes_private_and_weak():
    mk = lambda s, p, t="stock": {"symbol": s, "name": s, "type": t, "alerts": [], "fc_range": [0, 1],  # noqa: E731
                                  "pattern": "Echo", "pick": {"available": True, "prob_up_1m": p, "prob_up_2m": p,
                                                              "score": p, "reasons": []}}
    res = A.rank_picks([mk("A", 70), mk("B", 50), mk("C", 40), mk("X", 90, "private")])
    assert [p["symbol"] for p in res["top"]] == ["A"]
    assert [c["symbol"] for c in res["caution"]] == ["C"]
    assert "X" not in res["ranking"]


def test_callout_in_api_and_report():
    d = client.post("/api/analyze", json={}).json()
    assert {"top", "caution", "ranking", "method"} <= set(d["picks"])
    assert "ANTHROPIC" not in d["picks"]["ranking"] and "ETH" in d["picks"]["ranking"]
    assert "Investor call-out" in d["agents"]["strategist"]


# ---------------- demo data, budget guard, cost report
def test_demo_data_mode():
    import demo_data
    p = demo_data.prices("TSLA")
    assert len(p["closes"]) == 91 and p["source"] == "Demo data"
    n = demo_data.items("Tesla stock", "news")["items"]
    assert len(n) > 50 and all("Tesla" in i["text"] for i in n)
    assert demo_data.prices("TSLA") == p                      # deterministic


def test_budget_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(L, "API_KEY", "k")
    monkeypatch.setattr(L, "BUDGET_STOP", 3.0)
    monkeypatch.setattr(L, "gateway_spend", lambda force=False: 3.01)          # gateway says: over the cap
    with pytest.raises(L.LLMError, match="Budget guard"):
        L.LLMClient(mode="live")
    monkeypatch.setattr(L, "gateway_spend", lambda force=False: 1.0)
    assert L.LLMClient(mode="live").mode == "live"
    # gateway silent -> local usage log is used instead (incl. token estimate when no cost header)
    monkeypatch.setattr(L, "gateway_spend", lambda force=False: None)
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    (tmp_path / "usage.jsonl").write_text(json.dumps({"model": L.MODEL_SMART, "cache": False, "in": 100000,
                                                      "out": 200000, "cost_usd": 0.0}))   # ≈ $3.30 estimated
    assert L.current_spend() == (pytest.approx(3.3), "local log")
    with pytest.raises(L.LLMError, match="Budget guard"):
        L.LLMClient(mode="live")


def test_cost_report_runs(monkeypatch, tmp_path, capsys):
    import cost_report
    monkeypatch.setattr(L, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(L, "gateway_spend", lambda force=False: None)
    rows = [{"ts": 1, "model": L.MODEL_FAST, "cache": False, "in": 1000, "out": 100, "cost_usd": 0.001}] * 4 + \
           [{"ts": 1, "model": L.MODEL_SMART, "cache": False, "in": 3000, "out": 800, "cost_usd": 0.02}] * 2 + \
           [{"ts": 1, "model": L.MODEL_SMART, "cache": True, "cost_usd": 0}]
    (tmp_path / "usage.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    cost_report.main()
    out = capsys.readouterr().out
    assert "Average full run ≈ $0.0440" in out and "Cache saved about $0.0200" in out


# ---------------- refresh / cost behaviour
def test_one_run_serves_every_selection(monkeypatch):
    calls = []
    real = appmod.run_pipeline
    monkeypatch.setattr(appmod, "run_pipeline", lambda syms, **k: calls.append(syms) or real(syms, **k))
    a = client.post("/api/analyze", json={"symbols": ["TSLA"]}).json()
    b = client.post("/api/analyze", json={"symbols": ["MSFT", "ETH"]}).json()
    c = client.post("/api/analyze").json()
    assert len(calls) == 1 and len(calls[0]) == len(agents.WATCHLIST)          # always full watchlist, once
    assert a["origin"] == "live" and b["origin"] == c["origin"] == "cached"
    assert 0 <= b["next_refresh_in_min"] <= appmod.REFRESH_MINUTES


def test_refresh_after_window_and_mode_change(monkeypatch):
    client.post("/api/analyze")
    old = dict(appmod._state["report"], generated_at="2020-01-01T00:00:00+00:00")
    appmod._state["report"] = old
    assert client.post("/api/analyze").json()["origin"] == "live"            # too old -> fresh run
    appmod._state["report"]["data_mode"] = "demo-other"
    assert client.post("/api/analyze").json()["origin"] == "live"            # other data mode -> fresh run


def test_report_endpoint_never_runs(monkeypatch):
    monkeypatch.setattr(appmod, "run_pipeline", lambda s, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    assert client.get("/api/report").status_code == 200


# ---------------- live communication stream + data-source call log
def test_stream_events_then_result(monkeypatch):
    def prices_with_calls(s, c):
        return {**fake_prices(s, c), "calls": [{"source": "Yahoo Finance", "ok": False, "ms": 120, "n": 0, "error": "HTTP 429"},
                                               {"source": "Stooq", "ok": True, "ms": 300, "n": 60, "error": None}]}
    monkeypatch.setattr(SRC, "fetch_prices", prices_with_calls)
    lines = [json.loads(x) for x in client.post("/api/analyze/stream").text.splitlines() if x.strip()]
    events = [m["data"] for m in lines if m["type"] == "event"]
    result = [m["data"] for m in lines if m["type"] == "result"][-1]
    assert lines[-1]["type"] == "result" and result["origin"] == "live"
    assert any(e["kind"] == "api" and "FAILED (HTTP 429)" in e["text"] for e in events)
    assert any(e["kind"] == "handoff" for e in events)
    summ = {a["source"]: a for a in result["api_summary"]}
    assert summ["Stooq"]["ok"] == summ["Stooq"]["calls"] and summ["Yahoo Finance"]["ok"] == 0
    again = [json.loads(x) for x in client.post("/api/analyze/stream").text.splitlines() if x.strip()]
    assert len(again) == 1 and again[0]["data"]["origin"] == "cached"          # cached: no events, no cost


def test_source_call_recording():
    calls = []
    assert SRC._call(calls, "X", lambda: [1, 2, 3], len) == [1, 2, 3]
    assert SRC._call(calls, "Y", lambda: 1 / 0, len) is None
    assert calls[0]["ok"] and calls[0]["n"] == 3 and not calls[1]["ok"] and calls[1]["error"] == "ZeroDivisionError"


def test_run_log_written():
    agents.run_pipeline(["TSLA"])
    rows = agents.RUN_LOG.read_text().strip().splitlines()
    assert "api_ok" in json.loads(rows[-1])


# ---------------- strategist visibility + calculation transparency
def test_strategist_steps_visible_without_ai():
    rep = agents.run_pipeline(["TSLA", "MSFT"])
    st = [t for t in rep["trace"] if t["agent"] == "Investment Strategist"]
    kinds = [t["kind"] for t in st]
    assert {"start", "step", "calc", "decision", "done"} <= set(kinds)
    assert kinds.count("start") == 1
    assert any("Data quality check passed" in t["text"] for t in st)
    assert any(t["kind"] == "calc" and "same-day r=" in t["text"] and "P(up)" in t["text"] for t in st)
    assert any(t["agent"] == "Market Data Agent" and t["kind"] == "calc" and "prev close" in t["text"] for t in rep["trace"])
    assert any(t["agent"] == "Sentiment Agent" and t["kind"] == "calc" and "Δ24h" in t["text"] for t in rep["trace"])


def test_quality_gate_requests_more_data(monkeypatch):
    monkeypatch.setattr(SRC, "fetch_social", lambda q: {"items": [], "error": None})
    def news(q, t=None):
        n = 5 if t else 30                                                   # broadened query (no ticker) finds more
        return {"items": [{**it, "text": f"{it['text']} #{q} {i}"} for i, it in enumerate(fake_items(n, q.split()[0]))],
                "error": None}
    monkeypatch.setattr(SRC, "fetch_news", news)
    rep = agents.run_pipeline(["TSLA", "MSFT"])
    asks = [m for m in rep["messages"] if m["from"] == "Investment Strategist" and m["to"] == "Sentiment Agent"]
    assert len(asks) == 2 and any("thin data" in t["text"] for t in rep["trace"])
    assert all(r["items"] > 5 for r in rep["rows"])                         # broadened data was used


def test_calc_details_in_rows():
    d = client.post("/api/analyze", json={}).json()
    r = next(x for x in d["rows"] if x["symbol"] == "TSLA")
    c = r["calc"]
    assert c["prev_close"] and c["ref_30d"] and c["examples"]
    e = c["examples"][0]
    assert abs(e["score"] - (0.65 * e["vader"] + 0.35 * e["textblob"])) < 0.002
    assert e["label"] in ("positive", "negative", "neutral")
    assert d["charts"]["TSLA"]["counts"]


def test_page_has_all_js_functions():
    """Guards against accidentally deleting dashboard code (the Python tests can't run the browser JS)."""
    html = client.get("/").text
    for fn in ("function render(", "function evLine(", "function handle(", "async function analyze(",
               "async function load(", "function explain(", "function bottomLine(", "function verdict(",
               "function filt(", "function toggleExplain(", "const KIND", "const METHOD", "const AUTO"):
        assert fn in html, f"missing in page: {fn}"
    assert "__AUTO__" not in html and "__REFRESH__" not in html and "__WATCHLIST__" not in html


# ---------------- regression: final answer never blocked, truncation labelled, readable costs
def _recording_client(responses):
    c = L.LLMClient(mode="mock")
    c.mode, calls = "live", []

    def fake(messages, model, max_tokens, temperature, tools, tool_choice=None):
        calls.append({"tools": bool(tools), "tool_choice": tool_choice})
        return responses(len(calls), tool_choice)
    c._complete = fake
    return c, calls


def test_final_round_keeps_tools_and_forbids_calls():
    greedy = lambda n, tc: ({"content": "final words", "tool_calls": [], "finish": "stop"} if tc == "none" else  # noqa: E731
                            {"content": "", "tool_calls": [{"id": str(n), "name": "add", "arguments": "{}"}]})
    c, calls = _recording_client(greedy)
    tools = {"add": ({"type": "object", "properties": {}}, lambda: 1)}
    assert c.run_with_tools("s", "q", tools, max_rounds=2) == "final words"
    assert all(x["tools"] for x in calls) and calls[-1]["tool_choice"] == "none"


def test_final_round_retries_when_tool_choice_rejected():
    def resp(n, tc):
        if tc == "none":
            raise L.LLMError("tool_choice not supported")
        return {"content": "draft", "tool_calls": [{"id": str(n), "name": "add", "arguments": "{}"}]}
    c, calls = _recording_client(resp)
    tools = {"add": ({"type": "object", "properties": {}}, lambda: 1)}
    assert c.run_with_tools("s", "q", tools, max_rounds=1) == "draft"


def test_truncated_answer_is_labelled():
    c, _ = _recording_client(lambda n, tc: {"content": "cut off mid", "tool_calls": [], "finish": "length"})
    assert c.run_with_tools("s", "q", {}, max_rounds=1).endswith("_(Shortened at the length limit.)_")


def test_agent_call_budget_covers_final_answer():
    for agent in (agents.MarketAgent(), agents.SentimentAgent(), agents.StrategistAgent(agents.SentimentAgent(), {})):
        assert agent.max_calls >= agent.max_rounds + 2


def test_usd_never_scientific():
    assert L.usd(4.2e-05) == "$0.00004" and L.usd(0.0126) == "$0.0126" and L.usd(None) == "$0.0000"
    assert "e-" not in L.usd(1e-07)
