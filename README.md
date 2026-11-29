# Market Sentiment Agents

**Is the hype ahead of the price, or just echoing it?**
A decision-support tool for investors and strategists. Three AI agents pull live prices and 30 days of news and social posts for Tesla, Alphabet, Microsoft, Nvidia, Amazon, Bitcoin and Anthropic, plus a discovery scan of Apple, Meta, AMD, Broadcom, Palantir, Netflix and Ethereum, and test, per asset, whether sentiment **leads** price moves (an early signal worth monitoring), **echoes** them (headlines reacting to price, so no timing value), or runs **contrarian** (hype preceding the opposite move). It flags divergences and hype risk, shows each signal's track record, and ends with a **bottom line for the investor's own selection** (Favourable / Wait / Unfavourable per ticked asset, with the evidence basis) and an **investor call-out**: the assets with the highest model-implied probability of a higher price over the next 1-2 months, and the ones to handle with caution.

Built for SSI Agent-A-Thon 2026 · Python (FastAPI) · Claude via the SSI LiteLLM gateway · public data only.

## Why it matters
Most sentiment dashboards assume "positive news means the price goes up". Research says otherwise: much financial news is written *after* the move (e.g. "stock soars 8%"), so same-day sentiment mostly echoes price, and real predictive value is rare, short-lived and asset-specific (stronger for retail-driven names like TSLA or BTC). Strategists need to know **for which assets, right now, sentiment is a real signal and where it is noise**. This app answers that per asset with evidence (lead vs same-day correlation, hit rate, divergence alerts) in about 30-60 seconds.

## The agents
| # | Agent | Model | Single job | Tools it calls |
|---|---|---|---|---|
| 1 | **Market Data Agent** | Claude Haiku | Prices + 24h / 7d / 30d change, volatility, change since the previous pull | `get_market_data` (Yahoo Finance → Stooq fallback; Binance for BTC) |
| 2 | **Sentiment Agent** | Claude Haiku | 30-day news + social sentiment, 24h sentiment shift | `get_news_sentiment` (Google News, Yahoo Finance RSS), `get_social_sentiment` (Hacker News, Reddit); VADER + TextBlob + finance lexicon |
| 3 | **Investment Strategist** | Claude Sonnet | Relates sentiment to price, projects 1 month, writes the report | `analyze_relationship` (Pearson r same-day and next-day, direction alignment, trend forecast), `request_more_sentiment` (**sends work back to Agent 2**) |

```mermaid
flowchart LR
    U[User / Judge] -->|Run analysis| O[Orchestrator]
    O -->|parallel| A1[1 Market Data Agent<br/>Haiku]
    O -->|parallel| A2[2 Sentiment Agent<br/>Haiku]
    A1 -->|tool| Y[(Yahoo Finance / Stooq / Binance)]
    A2 -->|tool| N[(Google News · Yahoo RSS<br/>Hacker News · Reddit)]
    A1 -->|hand-off: market summary| A3[3 Investment Strategist<br/>Sonnet]
    A2 -->|hand-off: sentiment summary| A3
    A3 -->|request_more_sentiment| A2
    A3 -->|tool| S[[Correlation + forecast]]
    A3 --> R[Investor report + charts + agent trace]
```

Everything the agents do streams **live** into the app: every request to an online data source (status, latency, records), every AI call and tool call, every calculation with its real numbers, the Strategist's data-quality check, its requests back to the Sentiment Agent, its ranking decisions, and every hand-off. The **Agent communication log** can be filtered by agent or by event type. Every table column has a formula tooltip, clicking a row shows each number for that asset calculated step by step (including example posts with their VADER/TextBlob scores), and a **"How every number is calculated"** section documents the full method.

## The method
| Output | How it is computed |
|---|---|
| **Pattern** | Pearson r of daily sentiment against **same-day** returns (echo test) and against **next-day** returns (lead test). Leading: \|lead r\| ≥ 0.2 and at least as strong as same-day r. Contrarian: same, but negative. Echo: only same-day r ≥ 0.2. Otherwise No link. |
| **Hit rate** | Track record: on above-median-sentiment days, how often the next day closed up (and vice versa). 50% = coin flip. |
| **Alerts** | *Bearish divergence* (7d price up, sentiment trend down), *Bullish divergence* (the reverse), *Hype risk* (euphoric 7d sentiment after a >15% 30d run-up), *Capitulation watch* (the reverse). |
| **Direct / inverse** | 24h: sentiment change against price change. 30d: average sentiment against 30d price change. |
| **Investor call-out** | P(price higher in 1 and 2 months) = Φ(μ/σ), using the 1-month trend with only **half assumed to persist** (μ) against 1-month volatility (σ). Then +5 points if sentiment has *led* price (hit rate ≥ 60%) and points up (−5 if down; inverted for Contrarian), −5 per bearish-divergence/hype alert, +3 for a bullish divergence; clipped to 5-95%. **Top picks** = the best 3 investable assets above 55%; **Handle with caution** = 45% or below, or a bearish/hype alert. Private companies (Anthropic) are excluded. |
| **1-month outlook** | Log-linear trend (about 60 trading days) with a ±1σ band. Sentiment only adjusts the signal if it has **led** price (inverted if Contrarian). Confidence is Medium only with lead r ≥ 0.3 and hit rate ≥ 60%; otherwise Low. |
* **Anthropic** is private (no ticker), so its sentiment is compared with an equal-weight index of its major investors, Amazon and Alphabet.

## Reliability and cost control
* **Demo data mode** (`DATA_MODE=demo`: synthetic prices and posts, no network) and **mock AI mode** (`LLM_MODE=mock`: zero AI calls) for development, plus **37 offline tests**: `pytest -q`.
* **Budget guard:** the AI pauses automatically once the key's gateway spend reaches `LLM_BUDGET_STOP_USD`; the app keeps serving the computed analysis. `python cost_report.py` shows spend, cache savings and runs left (free).
* **LLM response cache:** an identical request is never paid for twice.
* **Report cache:** a fresh run (all 14 assets) happens only when someone clicks and the newest report is older than `REFRESH_MINUTES` (10 for testing, 60 for judging). Everyone else gets the saved report for free, whatever assets they filter. Nothing runs in the background, so no visitors means $0. There is also a per-instance daily cap.
* **Runs on its own:** opening the page shows the saved report instantly and, if it is older than `REFRESH_MINUTES`, automatically starts one fresh live run (`AUTO_REFRESH_ON_OPEN`). No scheduler or manual step is needed after deployment.
* **Snapshot fallback:** `snapshot/latest.json` (committed) loads instantly and is shown if the live data sources fail.
* **Graceful degradation:** if the AI is unavailable, every tool still runs and a computed report is shown. Data sources each have fallbacks and time out cleanly.
* Haiku for the simple steps, Sonnet only for the final reasoning. Every call has `max_tokens`, and agent loops are capped. About 6 AI calls per run (~$0.03-0.04 estimated).

## Data sources and limits (honest notes)
* Prices: Yahoo Finance chart API (unofficial, free), Stooq fallback, Binance public market data. Prices may be delayed about 15 minutes.
* Social: **X/Twitter and Facebook have no free read API**, so Hacker News (Algolia API) and Reddit public JSON are used instead. Reddit often blocks cloud servers; the app continues without it.
* Scheduling: Vercel's free plan allows only one cron job per day, so data is pulled on demand with a 15-minute cache. `scheduler.py` runs true 15-minute or hourly pulls locally and keeps a change record in `data/history.csv`.
* The forecast is a statistical trend projection, not a price prediction. **Decision support only, not financial advice.**

## Run locally
```
python -m venv .venv
.venv\Scripts\Activate.ps1          # Mac/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env              # then put your LiteLLM key in .env
python check_sources.py             # free: are the data sources reachable?
python check_api.py --tools         # tiny: does the key + tool calling work?
uvicorn app:app --reload            # http://127.0.0.1:8000
```
See **SETUP.md** for the full step-by-step guide (VS Code, GitHub, Vercel).

## Project layout
| File | Purpose |
|---|---|
| `app.py` | FastAPI API + dashboard (Vercel entrypoint) |
| `agents.py` | 3 agents + orchestrator, hand-offs, step trace |
| `llm_client.py` | LiteLLM client: tool-calling loop, cache, mock mode, call caps, spend log |
| `sources.py` | Free data sources with fallbacks (pure parsers + fail-safe fetchers) |
| `sentiment.py` | VADER + TextBlob ensemble with a finance lexicon |
| `analytics.py` | Price stats, correlation, direction alignment, forecast |
| `scheduler.py` | Local 15-minute / hourly pulls → snapshot + `data/history.csv` |
| `check_api.py`, `check_sources.py`, `cost_report.py` | Key / gateway check, data-source check, spend + cache savings + runs left |
| `demo_data.py` | Synthetic offline data for `DATA_MODE=demo` |
| `tests/` | Offline test-suite (no network, no cost) |

## Security
The LiteLLM key is read from environment variables only (`.env` locally, which is git-ignored, and Vercel environment variables when deployed). It never appears in the code or the repo.
