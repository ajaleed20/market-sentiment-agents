# Market Sentiment Agents

**Is the hype ahead of the price, or just echoing it?**

A decision-support tool for investors and strategists. Three Claude agents pull live Stocks prices and 30 days of relevant news and social posts for **Tesla, Alphabet, Microsoft, Nvidia, Amazon, Bitcoin and Anthropic**, plus a discovery scan of **Apple, Meta, AMD, Broadcom, Palantir, Netflix and Ethereum**. For each asset they test whether sentiment **leads** price moves (an early signal worth watching), only **echoes** them (headlines reacting to price, so no timing value), or runs **contrarian** (hype before the opposite move). The app flags divergences and hype risk, shows each signal's track record, and gives the investor a **bottom line for their own selection** (Favourable / Wait / Unfavourable) and an **investor call-out**: the assets with the highest model-implied probability of a higher price over the next 1-2 months.

Built for **SSI Agent-A-Thon 2026** · Python (FastAPI) · Claude via the SSI LiteLLM gateway · public data only · deployed on Vercel.

> Live app: `https://market-sentiment-agents.vercel.app` · Repo: `https://github.com/ajaleed20/market-sentiment-agents`
> Decision support only, not financial advice.

---

## 1. Why it matters
Most sentiment dashboards assume "positive news means the price goes up". The evidence says otherwise: much financial news is written *after* the move ("stock soars 8%"), so same-day sentiment mostly **echoes** price, and real predictive value is rare, short-lived and asset-specific (stronger for retail-driven names like TSLA or BTC). Strategists need to know **for which assets, right now, sentiment is a real signal and where it is noise**. This app answers that per asset, with evidence (lead vs same-day correlation, hit rate, divergence alerts), in about 30-60 seconds.

## 2. What the investor sees (top to bottom)
1. **Bottom line for your selection:** Favourable / Wait / Unfavourable for every ticked asset, with its probability and the evidence basis ("price trend + sentiment that has led price" or "price trend only").
2. **Investor call-out:** top picks across all 13 investable assets, plus a "handle with caution" list.
3. **Alerts** (divergence, hype, capitulation) and **what it means for each holding**.
4. **Hype ahead of price, or echoing it?** table: hover any column title for its formula; **click any row** to see every number for that asset calculated step by step, including example posts with their VADER/TextBlob scores.
5. **Investor report** written by the Investment Strategist agent.
6. **Price vs daily sentiment charts** (30 days) for each asset.
7. **Agent communication log** (live while running): every data-source request, AI call, tool call, calculation, decision and hand-off, filterable by agent or event type, plus **messages between agents** and **online data sources used**.
8. **How every number is calculated:** the full method.

## 3. The agents
| # | Agent | Model | Single job | Tools it calls |
|---|---|---|---|---|
| 1 | **Market Data Agent** | Claude Haiku | Prices, 24h / 7d / 30d change, volatility, change since the previous pull | `get_market_data` |
| 2 | **Sentiment Agent** | Claude Haiku | 30-day news + social sentiment, 24h and 7-day sentiment shifts | `get_news_sentiment`, `get_social_sentiment` (VADER + TextBlob + 56-word finance lexicon) |
| 3 | **Investment Strategist** | Claude Sonnet | Data-quality check, lead vs echo, alerts, 1-month outlook, probabilities, ranking, investor report | `analyze_relationship`, `request_more_sentiment` (**sends work back to Agent 2**) |

```mermaid
flowchart LR
    U[User / Judge] -->|opens page / Run| O[Orchestrator]
    O -->|parallel| A1[1 Market Data Agent<br/>Haiku]
    O -->|parallel| A2[2 Sentiment Agent<br/>Haiku]
    A1 -->|tool| Y[(Yahoo Finance · Stooq · Binance)]
    A2 -->|tool| N[(Google News · Yahoo RSS<br/>Hacker News · Reddit)]
    A1 -->|hand-off: market summary| A3[3 Investment Strategist<br/>Sonnet]
    A2 -->|hand-off: sentiment summary| A3
    A3 -->|data-quality check: request_more_sentiment| A2
    A3 -->|tool| S[[Correlation · alerts · forecast · probability]]
    A3 --> R[Bottom line · call-out · report · charts · live agent log]
```

**Orchestration:** agents 1 and 2 run **in parallel**; each Claude agent plans, calls its tools and summarises; both **hand off** to the Strategist. The Strategist first runs a **data-quality check** and asks the Sentiment Agent for more data where an asset has fewer than 15 posts (agents checking each other), then computes, ranks and writes the report. If the AI is unavailable, the same tools run deterministically and a computed summary is shown, so the app never breaks.

## 4. Data sources, freshness and backups
All sources are **free, public and need no keys**. Every request is timed and shown in the app ("Online data sources used").

| Data | Primary source | Backup | How often the source's data changes |
|---|---|---|---|
| **Stock prices** (11 stocks) | **Yahoo Finance** chart API (latest price + 3 months of daily closes) | **Stooq** daily CSV | **US market hours** (about 7:30 PM-2:00 AM PKT, Mon-Fri; one hour later outside US daylight saving): continuously, near real time (some quotes up to ~15 min delayed). **Market closed / weekends:** frozen at the last close. Stooq: once a day |
| **Crypto prices** (BTC, ETH) | **Binance** public market data (`data-api.binance.vision`, daily candles; the latest candle is live) | **Yahoo Finance** (`BTC-USD`, `ETH-USD`) | **24/7**, continuously |
| **News** | **Google News RSS** (all 14 assets, last 30 days) | **Yahoo Finance RSS** (11 stocks), merged and de-duplicated | Whenever new articles are published (frequent for these names) |
| **Social posts** | **Hacker News** (Algolia API, stories + comments, last 30 days) | **Reddit** public JSON (r/stocks, r/investing, r/wallstreetbets) | Continuously |
| **Anthropic** (private) | No ticker: equal-weight index of **Amazon + Alphabet** (its main investors) | | Follows AMZN/GOOGL |

**Honest notes**
* **X/Twitter and Facebook have no free read API**, so Hacker News and Reddit are used. **Reddit usually blocks** requests that don't sign in (shown as `FAILED (HTTP 403)` in the log); Hacker News still supplies the social posts.
* Binance provides **crypto only**; all stock prices come from Yahoo Finance (Stooq if Yahoo fails).
* The free sources give **daily** price history, so 24h change is **day-over-day** (latest price vs previous close); **"since last pull"** is the refresh-over-refresh change. Correlations, lead/echo and the 1-month trend use daily closes, so they change about once a day by design.
* **Fallback chain:** if a source fails, the next one is used; if **every** source fails, the app shows the latest saved report or the committed **snapshot** with a notice. It never shows a blank page.

## 5. How refreshing works
* **`REFRESH_MINUTES=10`** is the **maximum age of a report** before a click is allowed to trigger a fresh, paid run. It is **not a background timer**: no visitors means no pulls and **$0**.
* **Auto-refresh on open** (`AUTO_REFRESH_ON_OPEN=on`): the page shows the saved report instantly; if it is older than 10 minutes (or is only the snapshot), one fresh live run starts automatically and streams into the live agent window.
* **One run serves everyone:** every run covers all 14 assets; the checkboxes only filter the view, so they never trigger extra runs.
* **What-changed message** after every fresh run, e.g. *"prices changed for 9/13 assets (largest move NVDA +0.84%); 23 new news/social posts; signal changes: TSLA Neutral → Mildly bullish; top picks unchanged"*, or *"prices unchanged (markets closed or no new trades) … the report is effectively the same as before"*. Saved reports say **"No new data pulled"** with the age and when the next fresh pull is possible.
* **When 10 minutes matters:** during US market hours stock prices change on almost every pull; crypto and news change around the clock. Outside market hours only crypto and sentiment move, and the message says so.

## 6. ⭐ Cache strategy: saving tokens and cost in an agentic system
Agentic systems are expensive because every agent step is a model call. This app avoids paying for **repeated or unchanged data** at four levels:

| Layer | What it saves | How | Where |
|---|---|---|---|
| **1. Report cache** | **All AI calls and all data fetching** for every visitor within the refresh window | The newest report is reused while it is younger than `REFRESH_MINUTES`; concurrent visitors wait for one run (lock) instead of starting their own | memory + `latest_report.json` (`/tmp` on Vercel) |
| **2. AI response cache (unchanged-data cache)** | **Every Claude call whose input hasn't changed** | Each request is fingerprinted (SHA-256 of model + full messages incl. tool results + tools + limits). Same fingerprint = cached reply, $0. Prompts are **deliberately kept stable**: timestamps and dashboard-only fields are excluded from what the agents see, so unchanged market data produces an identical request | `.cache/llm/*.json` (`/tmp` on Vercel) |
| **3. Snapshot** | AI and data cost on the first visit after a deploy or server restart, and on total source failure | A committed, last-good report shown instantly | `snapshot/latest.json` (repo) |
| **4. Deterministic tools** | Tokens | All data fetching, sentiment scoring, statistics and ranking are plain Python; the agents receive **compact JSON summaries**, never raw articles | `sources.py`, `sentiment.py`, `analytics.py` |

**Measured effect** (same data, consecutive fresh runs): run 1 = **6** paid calls → run 2 = **1** paid call (only "since last pull" is new) → run 3 = **0** paid calls, **$0**. With new data, only the calls whose inputs changed are paid; the planning rounds of agents 1 and 2 are always cache hits after the first run.

**Hard limits on top of caching**
* **Model choice:** Haiku for 4 of the 6 calls, Sonnet only for the final reasoning (as recommended by the organisers).
* **`max_tokens` on every call** (Haiku 700, Sonnet 1,800; only used tokens are billed); per-agent tool rounds (2-3) and call budget (rounds + 2, so the final answer is never blocked); at most 8 calls per agent run.
* **Daily cap:** `MAX_LIVE_RUNS_PER_DAY=30` fresh runs per server instance.
* **Budget guard:** the AI pauses once the key's **total** spend (from the gateway, or the local usage log if the gateway won't say) reaches `LLM_BUDGET_STOP_USD=23`; live data and the computed analysis keep working.
* **Cost visibility:** every fresh run shows its cost on the dashboard; `python cost_report.py` shows spend, cache hit rate, money saved by the cache, cost per run and runs left (free).

**Real numbers:** one full live run with all 3 agents ≈ **$0.037** (6 calls). Worst case during judging with a 10-minute refresh is bounded by the daily cap: 30 × $0.037 ≈ **$1.10/day per instance**, only if visitors click all day. Budget: **$25 total = $3 testing + $20 judging reserve + $2 safety margin**.

## 7. The method
| Output | How it is computed |
|---|---|
| **Post sentiment** | score = 0.65 × VADER compound (with 56 finance words) + 0.35 × TextBlob polarity, range −1…+1. **Positive > +0.05, negative < −0.05**, otherwise neutral |
| **Sentiment 30d / Δ24h / 7-day trend** | Average of all posts; last 24 h vs the previous 24 h (rolling hour windows on post timestamps); last 7 days vs days 8-31 |
| **Price changes** | 24h = latest price vs previous trading-day close (day-over-day); 7d / 30d vs the close 5 / 21 sessions ago; volatility = std-dev of daily returns |
| **Pattern** | Pearson r of daily sentiment against **same-day** returns (echo test) and **next-day** returns (lead test). Leading: \|lead r\| ≥ 0.2 and ≥ 0.8 × \|same-day r\|. Contrarian: same, but negative. Echo: only same-day \|r\| ≥ 0.2. Otherwise No link |
| **Hit rate** | On above-median-sentiment days, how often the next day closed up (and vice versa). 50% = coin flip |
| **Alerts** | *Bearish divergence* (7d price up > 2%, sentiment trend < −0.05), *Bullish divergence* (the reverse), *Hype risk* (7d sentiment > 0.3 after a > 15% 30-day rise), *Capitulation watch* (the reverse) |
| **Direct / inverse** | 24h: sentiment Δ24h vs 24h price change. 30d: average sentiment vs 30-day price change |
| **1-month outlook** | Log-linear trend over about 60 trading days, ±1σ band. Sentiment adjusts the signal only if it has **led** price (inverted if Contrarian). Confidence Medium only with lead r ≥ 0.3 and hit rate ≥ 60% |
| **P(up) / investor call-out** | P(price higher in 1 and 2 months) = Φ(μ/σ) with only **half** of the trend assumed to persist; ±5 points if sentiment has led price (hit rate ≥ 60%), −5 per bearish/hype alert, +3 for a bullish divergence; clipped 5-95%. **Top picks** = best 3 investable assets ≥ 55%; **Handle with caution** = ≤ 45% or a bearish/hype alert. Anthropic excluded (not investable) |
| **Bottom line per asset** | Favourable = P(up) 1M ≥ 55% and no bearish/hype alert; Wait = 45-55%; Unfavourable = ≤ 45% or a bearish/hype alert |

## 8. Reliability
* Fallback source for every data type; snapshot fallback if all sources fail; computed analysis if the AI is unavailable.
* One run at a time; daily cap; budget guard; clean JSON errors (never a stack trace).
* **45 offline tests** (`pytest -q`, no network, no cost) covering parsers, analytics, caching, limits, fallbacks, the agent tool loop, the live stream and the dashboard code; passing on Python 3.12 and 3.14.
* **Demo data mode** (`DATA_MODE=demo`, synthetic data, no network) and **mock AI mode** (`LLM_MODE=mock`, zero AI calls) for development.

## 9. Run locally
```
python -m venv .venv
.venv\Scripts\Activate.ps1          # Mac/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env              # then put your LiteLLM key in .env
python check_sources.py             # free: are the data sources reachable?
python check_api.py --tools         # tiny: does the key + tool calling work?
uvicorn app:app --reload            # http://127.0.0.1:8000
```
See **SETUP.md** for the full step-by-step guide (VS Code, GitHub, Vercel, testing, costs).

**Final settings (judging):**

| Setting | Value | Meaning |
|---|---|---|
| `DATA_MODE` / `LLM_MODE` | `live` / `live` | Real data + real Claude agents |
| `REFRESH_MINUTES` | `10` | Max report age before a click triggers a fresh run |
| `AUTO_REFRESH_ON_OPEN` | `on` | Opening the page refreshes a stale report automatically |
| `MAX_LIVE_RUNS_PER_DAY` | `30` | Fresh runs per server instance per day |
| `LLM_BUDGET_STOP_USD` | `23` | AI pauses at this total spend ($25 key) |
| `JUDGING_RESERVE_USD` | `20` | Shown by `cost_report.py` |

## 10. Project layout
| File | Purpose |
|---|---|
| `app.py` | FastAPI API + dashboard (Vercel entrypoint): report cache, refresh rules, live stream, what-changed summary |
| `agents.py` | Orchestrator + 3 agents: tools, hand-offs, data-quality check, step log |
| `llm_client.py` | LiteLLM client: tool-calling loop, AI response cache, mock mode, call budgets, budget guard, cost log |
| `sources.py` | Free data sources with fallbacks (pure parsers + timed, fail-safe fetchers) |
| `sentiment.py` | VADER + TextBlob ensemble with a finance lexicon |
| `analytics.py` | Price stats, correlation, lead/echo pattern, hit rate, alerts, forecast, probabilities |
| `demo_data.py` | Synthetic offline data for `DATA_MODE=demo` |
| `scheduler.py` | Local timed pulls → `snapshot/latest.json` + `data/history.csv` |
| `check_api.py`, `check_sources.py`, `cost_report.py` | Key/gateway check, data-source check, spend + cache savings + runs left |
| `config.py` | Watchlist and settings (reads `.env`) |
| `tests/` | Offline test suite |

## 11. Security
The LiteLLM key is read from environment variables only: `.env` locally (listed in `.gitignore`, never committed) and Vercel environment variables when deployed. It never appears in the code or the repo. Only the SSI-provided key is used.

---

## 12. Agent-A-Thon 2026 requirements checklist

### Four must-haves
| | Requirement | How this project meets it |
|---|---|---|
| ✅ | **Build an agentic AI solution** (plan, call tools, act on results, via the LiteLLM key; multi-agent scores higher) | 3 Claude agents with their own tools, parallel execution, hand-offs and a feedback loop (Strategist → Sentiment Agent), all through the SSI LiteLLM gateway |
| ✅ | **Public or made-up data only** | Yahoo Finance, Stooq, Binance, Google News, Yahoo RSS, Hacker News, Reddit (all public); synthetic data in demo mode. No client or internal data |
| ✅ | **Live on a public URL** (no login) | Vercel production URL, Deployment Protection off for production |
| ✅ | **Working end to end, each agent's steps shown** | Data → sentiment → analysis → report → verdicts; live agent communication log, messages between agents, and the architecture diagram above |

### Rules and guardrails
| | Rule | How this project meets it |
|---|---|---|
| ✅ | **Individual work** in your own repo, deployed from your own account | Single-builder project, own GitHub repo, own Vercel account |
| ✅ | **Public GitHub repo** with the code and docs | This repository (README + SETUP + tests); Vercel deploys from it, so it always matches the app |
| ✅ | **Protect your API key** (environment variables only, never committed) | `.env` git-ignored; Vercel env vars; pre-push checks in SETUP.md |
| ✅ | **Safe AI-agent settings** (Accept Edits, not full auto) | Build tools used in Accept Edits mode; SETUP.md reminds of this rule |
| ✅ | **App stays up through judging** | Report cache, snapshot fallback, source fallbacks, computed analysis when the AI is unavailable, daily cap, budget guard |
| ✅ | **Only SSI-provided (or personally owned) keys/tools; no client-provided keys** | Only the SSI LiteLLM key is used |

### The filter (all must pass before scoring)
| | Check |
|---|---|
| ✅ | Your own individual work |
| ✅ | No client or internal data |
| ✅ | No API key in the code |
| ✅ | Live on a public URL |
| ✅ | Safe AI-agent settings |
| ✅ | Agentic, not a single prompt |
| ✅ | Works end to end |
| ✅ | App stays up, no crashes |
| ✅ | Public GitHub repo that matches the app |

### The five scoring criteria
| | Criterion | Where to look |
|---|---|---|
| ✅ | **Completeness** incl. multi-agent orchestration and hand-offs | Live agent window, communication log (filter "③ Strategist"), messages between agents, data-quality feedback loop |
| ✅ | **Technical execution** (clean build, sensible agents, key out of code) | Modular files, 45 tests, Haiku/Sonnet split, fallbacks, cache strategy (section 6), env-only key |
| ✅ | **Creativity & uniqueness** | "Is the hype ahead of the price or just echoing it?": lead vs echo vs contrarian per asset, track record, sentiment used only where it has proven to lead |
| ✅ | **Business value** (would SSI or a client use it?) | Decision support for investors and strategists: per-asset verdicts, call-out, alerts, transparent calculations |
| ✅ | **Presentation & live product** | One-screen bottom line, auto-refresh, live agent window, tooltips, click-to-explain rows, methodology section |

### Toolkit and budget rules
| | Rule | How this project meets it |
|---|---|---|
| ✅ | Claude via the **LiteLLM key**; base URL works like the OpenAI API | OpenAI-compatible client pointed at `apissidevbuddy-qa.ssidecisions.com/litellm/v1` |
| ✅ | **claude-sonnet-5-5** for reasoning, **claude-haiku** for quick steps | Haiku: Market + Sentiment agents; Sonnet: Investment Strategist |
| ✅ | **$25 total, covers judging; set `max_tokens`; watch for endless loops** | $3 testing / $20 judging / $2 margin; budget guard at $23; `max_tokens` on every call; bounded tool rounds and call budgets; cache layers |
| ✅ | **60 requests per minute** | About 6 AI calls per run, one run at a time, at most one fresh run per 10 minutes per instance |
| ✅ | Python (FastAPI) allowed; agents can be plain code | FastAPI app; agents in plain Python, no framework required |

### Submission
| | Item |
|---|---|
| ✅ | **GitHub repo URL** (public, opens while logged out) |
| ✅ | **Live URL** (Vercel production domain) |
| ✅ | **Short summary** of what it does and how the agents work together (SETUP.md, Part 11) |
| ✅ | Submitted before **Mon 30 Nov 2026, 2:00 PM PKT** (latest version is evaluated) |
