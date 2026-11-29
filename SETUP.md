# SETUP GUIDE: Market Sentiment Agents (Agent-A-Thon 2026)

**Deadline: Mon 30 Nov 2026, 2:00 PM PKT.** Resubmit as often as you like; the latest version is judged.
All commands are typed in the **VS Code terminal (PowerShell, Windows)**. ✅ = what you should see. 💲 = costs AI budget.

**Budget rules (read first).** The key has **$25 in total**, it never refills, and judging uses it too.
- Phases A and B cost **$0**. Do all building and checking there.
- Phase C makes your **first real AI calls**: a few cents, measured exactly.
- **Budget split: $3 for ALL testing, $20 reserved for judges (`JUDGING_RESERVE_USD=20`), $2 safety margin.** A **budget guard** pauses the AI automatically when total spend reaches `LLM_BUDGET_STOP_USD`: **3 while testing**, **23 for judging (final value)**. The app keeps working without the AI.

**Final settings for judging:** `REFRESH_MINUTES=10` · `LLM_BUDGET_STOP_USD=23` · `JUDGING_RESERVE_USD=20` · `MAX_LIVE_RUNS_PER_DAY=30` · `AUTO_REFRESH_ON_OPEN=on` · `DATA_MODE=live` · `LLM_MODE=live`.

The two switches in `.env` control everything:

| `DATA_MODE` | `LLM_MODE` | What happens | Cost |
|---|---|---|---|
| `demo` | `mock` | Synthetic data, no internet, no AI | **$0** |
| `live` | `mock` | Real prices, news and social posts; no AI | **$0** |
| `live` | `live` | Real data + real Claude agents | 💲 ~6 calls per run |

---

## PART 1: Install the tools (once, ~15 min)

### 1.1 Python 3.14
1. Open https://www.python.org/downloads/windows/ → under **Python 3.14.x** click **"Windows installer (64-bit)"**.
2. Run it. On the first screen **tick ☑ "Add python.exe to PATH"** (bottom of the window). This is important.
3. Click **Install Now** → wait → **Close**.
4. Press **Win+R** → type `cmd` → Enter → type `python --version`
   ✅ `Python 3.14.x`
   ❌ "not recognized" → reinstall and tick "Add to PATH" (or choose "Modify" → tick "Add Python to environment variables").

### 1.2 Git
1. https://git-scm.com/download/win → **"Click here to download"** (64-bit).
2. Run the installer, click **Next** on every screen (the defaults are fine), then **Install** → **Finish**.
3. Close and reopen cmd, then run `git --version` ✅ `git version 2.x`

### 1.3 VS Code + extensions
1. https://code.visualstudio.com → **Download for Windows** → install.
   On "Select Additional Tasks" tick **"Add 'Open with Code'"** and **"Add to PATH"**.
2. Open VS Code → **Extensions** (left bar, or **Ctrl+Shift+X**) → search and install:
   - **Python** (publisher: Microsoft). This also installs Pylance.
3. If you use Claude Code / Cursor here: set it to **Accept Edits** mode, never full auto (competition rule).

---

## PART 2: Create the project in VS Code (~10 min)

### 2.1 Folder and files
1. In File Explorer create `C:\projects\agentathon`.
2. Unzip `market-sentiment-agents.zip`. Open the `agentathon` folder **inside** it and copy **everything inside it** into `C:\projects\agentathon`.
3. VS Code → **File → Open Folder…** → `C:\projects\agentathon` → **Select Folder** → **"Yes, I trust the authors"**.
4. ✅ The Explorer pane (left) shows:
   ```
   .env.example  .gitignore  .python-version  README.md  SETUP.md  pytest.ini  vercel.json
   requirements.txt  requirements-dev.txt
   app.py  agents.py  llm_client.py  sources.py  sentiment.py  analytics.py  config.py  demo_data.py
   scheduler.py  check_api.py  check_sources.py  cost_report.py
   static/  tests/
   ```
   If `.gitignore` or `.env.example` is missing, Windows hid or renamed it. Create it in VS Code (Explorer → New File) and paste the contents from the zip.

### 2.2 Open the terminal
**Terminal → New Terminal** (or **Ctrl+`**). A PowerShell terminal opens at the bottom, already inside `C:\projects\agentathon`.
✅ The prompt ends with `C:\projects\agentathon>`

### 2.3 Virtual environment (keeps this project's packages separate)
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```
✅ The prompt now starts with **`(.venv)`**.
❌ *"running scripts is disabled on this system"* → run the line below once, type **Y**, Enter, then run the activate line again:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```
> Every time you open a new terminal, activate again with `.venv\Scripts\Activate.ps1`.

### 2.4 Point VS Code at the venv
**Ctrl+Shift+P** → type **Python: Select Interpreter** → choose **`Python 3.14.x ('.venv')`**.

### 2.5 Install the packages (requirements)
```powershell
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```
- `requirements.txt` = what the app needs: fastapi, pydantic, openai, httpx, python-dotenv, vaderSentiment, textblob. **Vercel installs this file.**
- `requirements-dev.txt` = the same plus `uvicorn` (local web server) and `pytest` (tests). Local only.

✅ It ends with `Successfully installed …`. Verify:
```powershell
python -c "import fastapi, openai, httpx, vaderSentiment, textblob, uvicorn, pytest; print('ALL PACKAGES OK')"
```
✅ `ALL PACKAGES OK`

### 2.6 Create your `.env` (your key lives ONLY here)
```powershell
copy .env.example .env
```
Open `.env` in VS Code and change **only the key line** for now:
```
LITELLM_API_KEY=<paste your key here, no quotes, no spaces>
```
Leave `DATA_MODE=demo` and `LLM_MODE=mock` as they are. **Ctrl+S** to save.
> `.env` is listed in `.gitignore`, so Git will never upload it. Never paste the key into any `.py` file.

---

## PART 3 (Phase A): Test with demo data, no internet, no AI ($0)

### 3.1 Automated tests
```powershell
pytest -q
```
✅ `45 passed`. These use fake data and a fake AI: no network, no cost.

### 3.2 Run the app with demo data
`.env` must contain `DATA_MODE=demo` and `LLM_MODE=mock`.
```powershell
uvicorn app:app --reload
```
✅ The terminal shows `Uvicorn running on http://127.0.0.1:8000`. **Ctrl+click** that link.

In the browser:
1. Click **Run live analysis**. ✅ After 1-2 seconds:
   - a yellow banner **"DEMO DATA"** and "AI narrative unavailable" (expected: AI is off)
   - **Bottom line for your selection**: Favourable / Wait / Unfavourable for each ticked asset (untick boxes and it updates instantly)
   - the **Investor call-out** with top picks and "handle with caution"
   - **Alerts**, **What it means for each holding**, the **Hype ahead of price, or echoing it?** table
   - the **Investor report**, 14 **charts**, the **Agent communication log** (filter ③ Strategist to see its checks, calculations and decisions), and **How every number is calculated**
   - click any table row → every number for that asset calculated step by step
   - status line: `AI calls: 0 · cost $0`
2. Untick some symbols → **Run live analysis** → only those appear.
3. http://127.0.0.1:8000/api/health ✅ `"mode":"mock","data_mode":"demo"`
4. http://127.0.0.1:8000/docs → interactive API docs (optional).

Stop the server: click the terminal → **Ctrl+C**.

---

## PART 4 (Phase B): Real data, still no AI ($0)

### 4.1 Check every free data source
In `.env` set `DATA_MODE=live` (keep `LLM_MODE=mock`) → save.
```powershell
python check_sources.py
```
✅ Expected:
```
PRICES
  TSLA   OK  source=Yahoo Finance last=... points=6x
  ...
  BTC    OK  source=Binance ...
NEWS / SOCIAL (TSLA, ANTHROPIC)
  TSLA      news=100+   social=100+
```
- `Reddit: HTTPStatusError` → normal (Reddit blocks many networks); Hacker News still gives social posts.
- Yahoo `FAIL` but `source=Stooq` → fine, the fallback works.
- **Every** price `FAIL` → your network blocks these sites (office firewall/VPN). Try another network (e.g. a mobile hotspot).

### 4.2 Run the app with real data
```powershell
uvicorn app:app --reload
```
→ **Run live analysis** → takes about 10-20 s (fetching 14 assets) → real prices, news and charts; the AI text is replaced by computed summaries. ✅ status `AI calls: 0 · cost $0`.
**Ctrl+C** to stop.

---

## PART 5 (Phase C): First real AI calls, smallest first (💲 cents)

Set `LLM_MODE=live` in `.env` and save. Then go step by step and **stop at the first ❌**.

| Step | Command | Cost | ✅ Expect |
|---|---|---|---|
| C1 | `python check_api.py --check` | **$0** | `HTTP 200`, both models `OK`, spend shown |
| C2 | `python check_api.py` | ~$0.0001 (1 Haiku call, 10 tokens) | `reply: OK` twice, `cache_hits: 1` |
| C3 | `python check_api.py` again | **$0** | `live_calls: 0` (all from cache) |
| C4 | `python check_api.py --tools` | ~$0.0005 (2 tiny Haiku calls) | `tool step … '42'` and `final: 42` |
| C5 | `python cost_report.py` | **$0** | shows the calls above and their cost |

Fixes: `NOT FOUND` → copy the exact model name from the "available:" list into `MODEL_FAST`/`MODEL_SMART` · `HTTP 401` → key wrong/expired, re-paste it · `FAIL network` → internet/VPN.

**C6: One full analysis (the real measurement).**
```powershell
uvicorn app:app --reload
```
→ **Run live analysis** **once** (about 30-60 s).
✅ No yellow "AI narrative unavailable" banner; the Investor report is written by the Strategist; the agent steps show `tool` calls and `handoff` messages.
The status line shows the **exact cost of this run**, e.g. `AI calls: 6 (cached 0) · cost $0.0xx`.

**C7: Measure.** In a second terminal (click **+** in the terminal panel, then activate the venv):
```powershell
python cost_report.py
```
✅ `Average full run ≈ $0.0xx` and "Runs you can still use for testing".
**Rule:** if one run costs more than **$0.10**, stop and tell me, and I'll shrink the prompts.

---

## PART 6: Data sources, refresh and the cache strategy

### 6.1 Where the data comes from (all free, no keys) and what backs it up
| Data | Primary source | Backup | How often the source's data changes |
|---|---|---|---|
| **Stock prices** (TSLA, GOOGL, MSFT, NVDA, AMZN, AAPL, META, AMD, AVGO, PLTR, NFLX) | **Yahoo Finance** (latest price + 3 months of daily closes) | **Stooq** (daily CSV) | **US market hours** (about **7:30 PM-2:00 AM PKT, Mon-Fri**; one hour later outside US daylight saving): continuously, near real time (some quotes up to ~15 min delayed). **Market closed / weekends:** frozen. Stooq: once a day |
| **Crypto prices** (BTC, ETH) | **Binance** public market data | **Yahoo Finance** | **24/7**, continuously |
| **News** | **Google News RSS** (all 14 assets, last 30 days) | **Yahoo Finance RSS** (11 stocks), merged | Whenever new articles appear |
| **Social posts** | **Hacker News** (Algolia API) | **Reddit** (usually blocked: `FAILED (HTTP 403)` is normal) | Continuously |
| **Anthropic** (private) | Index of **Amazon + Alphabet** | | Follows AMZN/GOOGL |

- **Binance is crypto only**; every stock price comes from Yahoo Finance (or Stooq).
- **If a source fails**, the backup is used automatically; failures are listed under "Data notes" and in "Online data sources used". **If every source fails**, the app shows the latest saved report or the snapshot with a notice.
- X/Twitter and Facebook have no free read API, so they are not used.

### 6.2 What a 10-minute refresh means
- `REFRESH_MINUTES=10` = the **maximum age** of a report before a click (or opening the page) triggers **one** fresh run. **Not a background timer:** no visitors = no pulls = $0.
- **During US market hours:** almost every fresh run has new stock prices. **Outside market hours:** only crypto and news/social sentiment move. The dashboard says so after every run:
  - *Fresh data pulled.* "Compared with the previous report: prices changed for 9/13 assets (largest move NVDA +0.84%); 23 new news/social posts; …"
  - or "prices unchanged (markets closed or no new trades); no new news/social posts; … The report is effectively the same as before."
  - *No new data pulled:* "showing the saved report from 4 min ago … next fresh pull possible in 6 min."
- Correlations, lead/echo and the 1-month trend use **daily closes**, so they change about once a day by design.

### 6.3 ⭐ Cache strategy: four layers, all automatic
| Layer | Saves | How it works | Where |
|---|---|---|---|
| **1. Report cache** | **Everything** (data fetching + all 6 AI calls) for every visitor within 10 minutes | Newest report reused while younger than `REFRESH_MINUTES`; checkboxes only filter the view; concurrent visitors share one run | memory + `.cache/llm/latest_report.json` (`/tmp` on Vercel) |
| **2. AI response cache (unchanged-data cache)** | Every Claude call whose input didn't change | Each request is fingerprinted (model + messages incl. tool results + tools + limits). Same fingerprint = cached reply, $0. Timestamps and dashboard-only fields are kept out of the agents' input, so **unchanged data gives an identical request** | `.cache/llm/*.json` |
| **3. Snapshot** | First visit after a deploy/restart; total source failure | Committed last-good report shown instantly | `snapshot/latest.json` |
| **4. Deterministic tools** | Tokens | Fetching, scoring, statistics and ranking are plain Python; agents get compact JSON summaries, never raw articles | `sources.py`, `sentiment.py`, `analytics.py` |

**Measured** with identical data on consecutive fresh runs: **6 → 1 → 0 paid AI calls** (the third run costs $0). With new data, only the calls whose inputs changed are paid.

### 6.4 Check the cache is working
1. Click **Run live analysis** again within 10 minutes → ✅ "**No new data pulled:** showing the saved report from N min ago…". Untick boxes → the view filters instantly, still free.
2. Reload the page (F5) → ✅ the saved report loads instantly (no AI).
3. `python cost_report.py` → ✅ `cache hits` above 0, "**Cache saved about $…**", and in "RECENT RUNS" later runs with fewer paid calls.
4. After 10 minutes the next click triggers a new run; if nothing changed in the data, its AI calls come from cache.

Need a truly fresh run while testing? Stop the server, delete the `.cache` folder (right-click → Delete), start again. The next run then costs a full run.

---

## PART 7: Cost control (BE STRICT)

### What REFRESH_MINUTES really means
It is **not** a background timer. Nothing runs by itself on Vercel, and **no visitors means no pulls and $0**.
When someone clicks **Run live analysis**:
- the newest report is **younger** than `REFRESH_MINUTES` → it is returned instantly, **$0**
- it is **older** → **one** fresh run: new prices + news + social posts for all 14 assets, about 6 AI calls

So `REFRESH_MINUTES=10` (the final value) means "data at most 10 minutes old, and at most one paid run per 10 minutes" (per server instance); the daily cap (`MAX_LIVE_RUNS_PER_DAY=30`) bounds the total.
`60` would be cheaper but staler; this project uses **10** for testing and judging. Page loads (F5) and ticking boxes never cost anything.
For true timed pulls (e.g. every 10 min, even with no visitors) use `python scheduler.py --every 10` on your PC; every pull is a paid run.

### What one run costs (measured prompt sizes)
| Call | Model | Input | Output cap |
|---|---|---|---|
| Market Data Agent (2 calls) | Haiku | ~0.4k tokens | 700 each |
| Sentiment Agent (2 calls) | Haiku | ~2.8k tokens | 700 each |
| Investment Strategist (2 calls) | Sonnet | ~3.3-3.6k tokens | 1,800 each (only used tokens billed) |

**Measured on the SSI gateway: ≈ $0.037 per full run** (6 calls). Runs with unchanged inputs cost less, or $0, thanks to the AI response cache (Part 6.3). `cost_report.py` always shows the current figure.

### Plan your $25: $3 testing, $20 judges, $2 margin
| Phase | `LLM_BUDGET_STOP_USD` | Where | What it allows |
|---|---|---|---|
| **Testing** (local + Vercel) | **3** | `.env` **and** Vercel env vars | AI pauses once the key's total spend hits $3 (~75-85 runs at ~$0.035 each; more than enough) |
| **Judging** | **23** | Vercel env vars only (then Redeploy) | Judges get up to $20 of AI runs (from $3 to $23); $2 stays unused so the key never runs dry mid-run |

How the guard knows the spend: it asks the gateway for the key's **total** spend (includes local, Vercel and judges; free, re-checked every 10 min). If the gateway doesn't expose it, it falls back to this server's own usage log (tokens × price estimate). Both are shown by `python cost_report.py` as `source: gateway` or `source: local log`.
> With `source: local log`, Vercel's spend is not visible from your PC. Keep testing runs on Vercel to a handful.
> Because spend is re-checked every 10 minutes, the guard can overshoot by a run or two (cents).

### Protections already in the code
- **Budget guard:** at `LLM_BUDGET_STOP_USD` the AI pauses and the computed analysis is shown; the app never breaks. Check the active value at `/api/health` → `"budget_stop_usd"`.
- **One run serves everyone:** the full watchlist is analysed once per window; checkboxes only filter the view.
- **Caps:** at most 8 AI calls per run, 3 tool rounds per agent, `max_tokens` on every call (Haiku agents 700, Strategist 1,800; only used tokens are billed), Haiku for 4 of the 6 calls, at most `MAX_LIVE_RUNS_PER_DAY` (30) fresh runs per instance per day.
- **AI response cache:** an identical prompt is never paid for twice.

**Worst case for judging** (measured ~$0.037 per run): with `REFRESH_MINUTES=10` the daily cap (`MAX_LIVE_RUNS_PER_DAY=30`) is the limit → 30 × $0.037 ≈ **$1.10/day** per server instance, only if visitors click all day; the $20 judging reserve covers about 18 days of that worst case (the guard at $23 gives ~$23 in practice, since testing used only cents).

**Check spend at any time (free):** `python cost_report.py`. "Spent" comes from the gateway, so it includes Vercel and judges.

---

## PART 8: Create the snapshot (what judges see first)
`.env`: `DATA_MODE=live`, `LLM_MODE=live`.
```powershell
python scheduler.py
```
✅ `snapshot saved` + one line per asset + `TOP PICKS …`. This writes `snapshot/latest.json` and `data/history.csv`. 💲 Costs about one run; it reuses the cache if you just ran the app.
> In demo mode the scheduler deliberately does NOT save a snapshot, so demo data can never reach judges.
> Optional real 15-minute pulls on your PC: `python scheduler.py --every 15` (Ctrl+C to stop). Each pull is a paid run, so use it sparingly.

---

## PART 9: GitHub (public repo, required)

### 9.1 Account
1. https://github.com/signup → email, password, username → verify the email → choose **Free**.
2. Recommended: profile picture → **Settings → Password and authentication → Enable two-factor authentication**.
3. Tell Git who you are (in the VS Code terminal):
   ```powershell
   git config --global user.name "Your Name"
   git config --global user.email "your-github-email@example.com"
   ```

### 9.2 Create the repository
1. GitHub → **+** (top-right) → **New repository**.
2. Repository name: `market-sentiment-agents` · Description: "3-agent AI: is the hype ahead of the price?"
3. **Public** (rule: evaluators must open it).
4. **Leave every box unticked**: no README, no .gitignore, no license. You already have these.
5. **Create repository**. Keep the page open; you need its URL.

### 9.3 Safety check before the first commit (never skip)
```powershell
git init
git add .
git status
```
✅ The green list includes `app.py`, `.env.example`, `snapshot/latest.json`…, and **does NOT include `.env` or `.cache`**.
```powershell
git check-ignore -v .env
```
✅ `.gitignore:2:.env	.env`. **If nothing prints → STOP** (`.gitignore` is missing or misnamed).
```powershell
git grep --cached -n "PASTE_FIRST_8_CHARACTERS_OF_YOUR_KEY"
```
✅ Prints **nothing** (the key is in no file being uploaded).

### 9.4 Commit and push
```powershell
git commit -m "Market Sentiment Agents: 3-agent decision-support system"
git branch -M main
git remote add origin https://github.com/<your-username>/market-sentiment-agents.git
git push -u origin main
```
- The first push opens a **GitHub sign-in window** → **Sign in with your browser** → **Authorize Git Credential Manager**.
- ✅ Refresh the repo page: the files are there, the README shows the diagram, and **there is no `.env` file**.

### 9.5 Later changes
VS Code **Source Control** icon (left bar) → type a message → **✓ Commit** → **Sync Changes**.
Or in the terminal: `pytest -q` → `git add .` → `git status` (no `.env`!) → `git commit -m "what changed"` → `git push`.

> If the key is ever committed: deleting it later does **not** remove it from history. Ask the organisers for a new key and recreate the repo.

---

## PART 10: Vercel (free Hobby plan)

### 10.1 Account
1. https://vercel.com/signup → **Hobby** ("personal projects") → your name → **Continue with GitHub** → **Authorize Vercel**.
2. No card is needed. If a page asks for a card, you're on the Pro trial → go back and choose Hobby.

### 10.2 Import the project
1. https://vercel.com/dashboard → **Add New… → Project**.
2. Find `market-sentiment-agents` → **Import**.
   Not listed? Click **"Adjust GitHub App Permissions"** → allow the repo → back.
3. **Configure Project** screen:
   - Framework Preset: **FastAPI** (if it shows "Other", leave it)
   - Root Directory: `./`
   - Build and Output Settings: don't change

### 10.3 Environment variables (BEFORE clicking Deploy)
Open **Environment Variables** and add each one: Key → Value → **Add**.

| Key | Value |
|---|---|
| `LITELLM_API_KEY` | your key |
| `LITELLM_BASE_URL` | `https://apissidevbuddy-qa.ssidecisions.com/litellm/v1` |
| `MODEL_SMART` | `claude-sonnet-5-5` (exact name from C1) |
| `MODEL_FAST` | `claude-haiku` (exact name from C1) |
| `DATA_MODE` | `live` |
| `LLM_MODE` | `live` |
| `REFRESH_MINUTES` | `10` (testing and judging) |
| `MAX_LIVE_RUNS_PER_DAY` | `30` |
| `LLM_BUDGET_STOP_USD` | `3` while testing → **`23` for judging (final)** |
| `JUDGING_RESERVE_USD` | `20` (only used by `cost_report.py`; optional on Vercel) |
| `AUTO_REFRESH_ON_OPEN` | `on` |

### 10.4 Deploy
**Deploy** → wait about 1-2 min → 🎉 → **Continue to Dashboard**. Copy the link under **Domains**: `https://market-sentiment-agents-xxx.vercel.app`.

### 10.5 Make it public (no login), required
Project → **Settings → Deployment Protection** → **Vercel Authentication**: make sure it does **not** cover production (or set it to **Disabled**) → Save.

### 10.6 Test the live site (in an Incognito / Private window)
1. `https://<your-link>/api/health` ✅ `"status":"ok","mode":"live","data_mode":"live","key_configured":true`
2. `https://<your-link>` ✅ the snapshot report loads instantly with no login.
3. Click **Run live analysis** **once** ✅ a fresh report after 30-60 s (💲 one run).
4. Click again ✅ `saved report (free) · next fresh run possible in N min`.
5. If the page shows "Live data sources unavailable … showing the latest saved report": Vercel's servers were blocked by a data source. The app still works from the snapshot. Check **Data notes** at the bottom and tell me which source failed.

### 10.7 Updating and troubleshooting
- Every `git push` redeploys automatically (about 1 min).
- Changed an environment variable? **Deployments** → newest → **⋯ → Redeploy**. Changes only apply after a redeploy.
- Build failed → **Deployments** → click it → **Build Logs**. Error at runtime → project → **Logs**.

---

## PART 11: Final deployment (ONE redeploy) and submission

After this step the app runs **on its own** through judging; no further changes or redeploys are needed.

**Do it in this order (one deployment picks up everything):**
1. **Vercel env vars first** (saving them does NOT redeploy yet): `REFRESH_MINUTES=10`, `LLM_BUDGET_STOP_USD=23`, `JUDGING_RESERVE_USD=20`, `MAX_LIVE_RUNS_PER_DAY=30`, `AUTO_REFRESH_ON_OPEN=on`, `DATA_MODE=live`, `LLM_MODE=live`.
2. **Fresh snapshot on your PC** (`.env`: live + live): `python scheduler.py`
3. `pytest -q` → `git add .` → `git status` (no `.env`!) → `git commit -m "Final: fresh snapshot"` → `git push`.
   The push triggers **one** production deployment that includes the new snapshot **and** the new env vars.
4. Wait for **Ready** in Vercel → Incognito window: `/api/health` shows `"refresh_minutes":10,"budget_stop_usd":23.0,"auto_refresh_on_open":true` → open the page → it shows the snapshot and refreshes itself with live data.
5. `python cost_report.py` → spent ≤ $3.
6. Portal → **Submit** (registered SSI email): **public GitHub URL**, **live Vercel URL**, summary below.

**After the deadline: do not push to `main`.** Every push to `main` redeploys production automatically, and the repo must keep matching what judges saw.
If you want to keep experimenting, use another branch (`git checkout -b experiments`): Vercel builds it as a separate *preview* link and production stays untouched.

### What runs automatically during judging (no action from you)
| Situation | What happens by itself |
|---|---|
| A judge opens the page | Saved report shows instantly; if older than 10 min (or only the snapshot) → one fresh live run starts automatically, and the page says what changed |
| Several judges at once | One run at a time; the others get its result |
| Vercel restarts its server (idle) | Snapshot shows instantly, then auto-refresh |
| Yahoo / Reddit / a news source fails | Fallback sources; failures listed in "Data notes" |
| All live sources fail | Last saved report or snapshot + notice |
| Budget reaches $23 | AI pauses, live data + computed analysis continue |
| 30 fresh runs in a day | Saved report until midnight UTC, then the counter resets |
| Key expires (~29 Dec) or Claude unavailable | Same as the budget case: live data + computed analysis |

### The only reasons you would ever need to change something
| Situation | Fix | Redeploy? |
|---|---|---|
| Forgot env vars before the final push | Change them in Vercel → Deployments → ⋯ → Redeploy | Yes (no code change) |
| SSI renames the models | `MODEL_SMART` / `MODEL_FAST` in Vercel → Redeploy | Yes (no code change) |
| Every price source breaks permanently for weeks | Code fix (the snapshot covers the gap meanwhile) | Yes, rare |

> **Market Sentiment Agents: is the hype ahead of the price, or just echoing it?** A decision-support tool for investors and strategists covering Tesla, Alphabet, Microsoft, Nvidia, Amazon, Bitcoin and Anthropic (private; tracked via its investors AMZN/GOOGL), plus a discovery scan of Apple, Meta, AMD, Broadcom, Palantir, Netflix and Ethereum. Three Claude agents coordinate through an orchestrator: (1) a **Market Data Agent** (Haiku) pulls prices from Yahoo Finance/Binance and computes 24h/7d/30d changes since the previous pull; (2) a **Sentiment Agent** (Haiku) gathers 30 days of news (Google News, Yahoo Finance) and social posts (Hacker News, Reddit) and scores them with VADER + TextBlob plus a finance lexicon; both hand off to (3) an **Investment Strategist** (Sonnet), which tests whether sentiment *leads* price (next-day correlation, hit rate), merely *echoes* it, or runs *contrarian*, raises divergence/hype alerts, can send work back to the Sentiment Agent for more data, and writes a report ending in an **investor call-out**: the assets with the highest model-implied probability of a higher price over the next 1-2 months, plus a 'handle with caution' list. Sentiment only influences the outlook where it has proven to lead price. Every tool call and hand-off is visible in the app. Public data only; caching, a snapshot fallback, call caps and a budget guard keep it fast, cheap and always up.

---

## Troubleshooting
| Symptom | Fix |
|---|---|
| `python` not recognized | Reinstall Python with "Add to PATH" ticked; reopen VS Code |
| `(.venv)` missing | `.venv\Scripts\Activate.ps1` (new terminals need it each time) |
| `ModuleNotFoundError` | venv not active, or run `pip install -r requirements-dev.txt` again |
| Port 8000 busy | `uvicorn app:app --reload --port 8001` |
| `.env` changes ignored | Save the file, then restart uvicorn (Ctrl+C, run again) |
| "AI narrative unavailable (…)" | The reason is in brackets: mock mode, budget guard, wrong key, gateway down. The app still works |
| Cost shows $0 with LLM_MODE=live | The gateway sent no cost header; `cost_report.py` then estimates from tokens and the gateway spend stays authoritative |
| Vercel `key_configured:false` | Env var name typo → fix → Redeploy |
