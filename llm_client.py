"""
llm_client.py - the ONE place that talks to the LLM (SSI LiteLLM gateway -> Claude).

Budget protection built in:
  * LLM_MODE=mock   -> zero API calls (UI / pipeline / test development)
  * Disk cache      -> .cache/llm/ locally, /tmp on Vercel. Identical request
                       (model + messages + tools + limits) is paid for ONCE.
  * max_tokens cap  -> every call has a hard output limit
  * max_live_calls  -> per-run cap so an agent / tool loop can never run away
  * usage.jsonl     -> every live call AND cache hit logged with tokens + cost (cost_report.py reads it)
  * budget guard    -> AI pauses automatically once total spend >= LLM_BUDGET_STOP_USD
                       (spend from the gateway; if the gateway won't say, from the local usage log).
                       The app keeps working with computed analysis.

Supports plain chat (chat) and tool-calling agents (run_with_tools).
"""
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Callable

import httpx
from dotenv import load_dotenv
from openai import OpenAI, APIError, APITimeoutError, APIConnectionError, AuthenticationError

load_dotenv()

BASE_URL = os.getenv("LITELLM_BASE_URL", "https://apissidevbuddy-qa.ssidecisions.com/litellm/v1")
API_KEY = os.getenv("LITELLM_API_KEY", "").strip()
MODEL_SMART = os.getenv("MODEL_SMART", "claude-sonnet-5-5")
MODEL_FAST = os.getenv("MODEL_FAST", "claude-haiku")
LLM_MODE = os.getenv("LLM_MODE", "live").strip().lower()          # live | mock
CACHE_ON = os.getenv("LLM_CACHE", "on").strip().lower() == "on"
DEFAULT_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "600"))
MAX_LIVE_CALLS_PER_RUN = int(os.getenv("LLM_MAX_CALLS_PER_RUN", "8"))
BUDGET_TOTAL = float(os.getenv("LLM_BUDGET_TOTAL_USD", "25"))
BUDGET_STOP = float(os.getenv("LLM_BUDGET_STOP_USD", "23"))     # final value 23 = $3 testing + $20 judges + $2 margin
# price ESTIMATES per 1M tokens, only used when the gateway reports no cost for a call
PRICE = {"in": {"smart": float(os.getenv("PRICE_SMART_IN", "3")), "fast": float(os.getenv("PRICE_FAST_IN", "1"))},
         "out": {"smart": float(os.getenv("PRICE_SMART_OUT", "15")), "fast": float(os.getenv("PRICE_FAST_OUT", "5"))}}
_spend_cache = {"t": 0.0, "v": None}


def gateway_spend(force: bool = False):
    """Total USD spent on this key according to the LiteLLM gateway (free call, cached 10 min).
    Returns None if the gateway doesn't expose it."""
    if not API_KEY:
        return None
    if not force and time.time() - _spend_cache["t"] < 600:
        return _spend_cache["v"]
    val = None
    try:
        r = httpx.get(BASE_URL.rsplit("/v1", 1)[0] + "/key/info",
                      headers={"Authorization": f"Bearer {API_KEY}"}, timeout=8)
        if r.status_code == 200:
            info = r.json().get("info", r.json())
            val = float(info["spend"]) if info.get("spend") is not None else None
    except Exception:  # noqa: BLE001 - spend check must never break the app
        val = None
    _spend_cache.update(t=time.time(), v=val)
    return val

ROOT = Path(__file__).resolve().parent
# Vercel's filesystem is read-only except /tmp (wiped on cold start).
CACHE_DIR = Path(os.getenv("LLM_CACHE_DIR") or ("/tmp/llm_cache" if os.getenv("VERCEL") else ROOT / ".cache" / "llm"))


def usd(x) -> str:
    """Readable dollars: never scientific notation (4e-05 -> $0.00004)."""
    try:
        x = float(x or 0)
    except (TypeError, ValueError):
        return "$0.00"
    return f"${x:.5f}" if 0 < abs(x) < 0.01 else f"${x:.4f}"


def call_cost(row: dict) -> float:
    """Cost of one logged call: the gateway's figure if present, else an estimate from tokens."""
    if row.get("cache"):
        return 0.0
    if row.get("cost_usd"):
        return float(row["cost_usd"])
    t = "smart" if row.get("model") == MODEL_SMART else "fast"
    return (row.get("in") or 0) / 1e6 * PRICE["in"][t] + (row.get("out") or 0) / 1e6 * PRICE["out"][t]


def local_spend() -> float:
    """Total cost of the AI calls logged on THIS machine/instance (usage.jsonl)."""
    total = 0.0
    try:
        for line in (CACHE_DIR / "usage.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                total += call_cost(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return round(total, 6)


def current_spend(force: bool = False) -> tuple[float, str]:
    """(USD spent, where the number came from). Gateway = whole key (local + Vercel + judges)."""
    g = gateway_spend(force)
    return (g, "gateway") if g is not None else (local_spend(), "local log")


class LLMError(Exception):
    """Clean, user-showable error. Never contains the API key."""


class LLMClient:
    def __init__(self, max_live_calls: int = MAX_LIVE_CALLS_PER_RUN, mode: str = LLM_MODE):
        self.mode = mode
        self.max_live_calls = max_live_calls
        self.live_calls = 0
        self.cache_hits = 0
        self.total_cost = 0.0
        self._client = None
        if self.mode == "live":
            if not API_KEY:
                raise LLMError("LITELLM_API_KEY is missing. Add it to .env (local) or the host's env vars.")
            spent, _src = current_spend()
            if spent >= BUDGET_STOP:
                raise LLMError(f"Budget guard: ${spent:.2f} of ${BUDGET_TOTAL:.0f} spent (stop at ${BUDGET_STOP:.2f}); "
                               "AI paused, computed analysis shown")
            self._client = OpenAI(api_key=API_KEY, base_url=BASE_URL, timeout=45.0, max_retries=2)
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # cache is optional; never crash because of it

    # ---------------- cache ----------------
    @staticmethod
    def _key(payload: dict) -> str:
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _cache_get(self, key: str):
        if not CACHE_ON:
            return None
        f = CACHE_DIR / f"{key}.json"
        try:
            return json.loads(f.read_text(encoding="utf-8"))["msg"] if f.exists() else None
        except (OSError, ValueError, KeyError):
            return None

    def _cache_put(self, key: str, msg: dict):
        if not CACHE_ON:
            return
        try:
            (CACHE_DIR / f"{key}.json").write_text(json.dumps({"msg": msg}), encoding="utf-8")
        except OSError:
            pass

    def _log_usage(self, row: dict):
        try:
            with open(CACHE_DIR / "usage.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            pass

    # ---------------- one LLM round (cached) ----------------
    def _complete(self, messages: list, model: str, max_tokens: int,
                  temperature: float, tools: list | None, tool_choice: str | None = None) -> dict:
        """Returns {"content": str, "tool_calls": [{"id","name","arguments"}]}."""
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens,
                   "temperature": temperature, "tools": tools or [], "tool_choice": tool_choice}
        key = self._key(payload)
        cached = self._cache_get(key)
        if cached is not None:
            self.cache_hits += 1
            self._log_usage({"ts": round(time.time()), "model": model, "cache": True, "cost_usd": 0.0})
            return cached

        if self.live_calls >= self.max_live_calls:
            raise LLMError(f"Safety stop: more than {self.max_live_calls} LLM calls in one run.")
        self.live_calls += 1

        kwargs = dict(model=model, max_tokens=max_tokens, temperature=temperature, messages=messages)
        if tools:
            kwargs["tools"] = tools
            if tool_choice:
                kwargs["tool_choice"] = tool_choice
        t0 = time.time()
        try:
            raw = self._client.chat.completions.with_raw_response.create(**kwargs)
            resp = raw.parse()
        except AuthenticationError:
            raise LLMError("Gateway rejected the API key (invalid, expired or budget used up).")
        except APITimeoutError:
            raise LLMError("LLM request timed out. Please try again.")
        except APIConnectionError:
            raise LLMError("Cannot reach the LiteLLM gateway (network/VPN/base URL).")
        except APIError as e:
            raise LLMError(f"LLM gateway error: {str(getattr(e, 'message', e))[:200]}")

        if not resp.choices:
            raise LLMError("LLM returned no choices.")
        m = resp.choices[0].message
        msg = {"content": (m.content or "").strip(), "finish": resp.choices[0].finish_reason,
               "tool_calls": [{"id": tc.id, "name": tc.function.name,
                               "arguments": tc.function.arguments or "{}"}
                              for tc in (m.tool_calls or [])]}
        # log the cost FIRST: even an empty or cut-off reply is a paid call (budget guard + cost report must see it)
        try:
            cost = float(raw.headers.get("x-litellm-response-cost") or 0)
        except ValueError:
            cost = 0.0
        self.total_cost += cost
        usage = getattr(resp, "usage", None)
        self._log_usage({"ts": round(t0), "model": model, "cache": False, "secs": round(time.time() - t0, 2),
                         "in": getattr(usage, "prompt_tokens", None),
                         "out": getattr(usage, "completion_tokens", None), "cost_usd": cost})

        cut = msg["finish"] == "length"
        if not msg["content"] and not msg["tool_calls"]:
            raise LLMError(f"LLM hit its output limit (max_tokens={max_tokens}) before answering." if cut
                           else "LLM returned an empty response.")
        if cut and msg["tool_calls"]:
            # a tool call cut off mid-way has incomplete arguments: never run it, never cache it
            raise LLMError(f"LLM hit its output limit (max_tokens={max_tokens}) while writing a tool call.")
        self._cache_put(key, msg)
        return msg

    # ---------------- public API ----------------
    def chat(self, system: str, user: str, model: str = MODEL_FAST,
             max_tokens: int = DEFAULT_MAX_TOKENS, temperature: float = 0.0,
             mock_response: str = "MOCK RESPONSE") -> str:
        """Plain single request -> text."""
        if not user or not user.strip():
            raise LLMError("Empty prompt - nothing to send.")
        if self.mode == "mock":
            return mock_response
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        msg = self._complete(msgs, model, max_tokens, temperature, None)
        if not msg["content"]:
            raise LLMError("LLM returned an empty response.")
        return self._finished_text(msg)

    def run_with_tools(self, system: str, user: str, tools: dict[str, tuple[dict, Callable]],
                       model: str = MODEL_FAST, max_tokens: int = DEFAULT_MAX_TOKENS,
                       max_rounds: int = 3, on_step: Callable[[dict], None] | None = None,
                       mock_response: str = "MOCK RESPONSE") -> str:
        """
        Agent loop: model may call tools, we run them, feed results back, repeat.
        tools = {"name": (json_schema_parameters, python_function(**args) -> str/dict)}
        on_step(dict) receives every tool call/result so the UI can show the agent's steps.
        """
        if not user or not user.strip():
            raise LLMError("Empty prompt - nothing to send.")
        if self.mode == "mock":
            return mock_response

        specs = [{"type": "function", "function": {"name": n, "description": (fn.__doc__ or n).strip()[:300],
                                                   "parameters": schema}}
                 for n, (schema, fn) in tools.items()]
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]

        for rnd in range(max_rounds + 1):
            final = rnd == max_rounds
            if final:
                msg = self._final_round(msgs, model, max_tokens, specs)
            else:
                msg = self._complete(msgs, model, max_tokens, 0.0, specs)
            if not msg["tool_calls"] or final:
                if msg["content"]:
                    return self._finished_text(msg)
                raise LLMError("Agent finished without an answer.")
            msgs.append({"role": "assistant", "content": msg["content"] or None,
                         "tool_calls": [{"id": tc["id"], "type": "function",
                                         "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                                        for tc in msg["tool_calls"]]})
            for tc in msg["tool_calls"]:
                result = self._run_tool(tools, tc)
                if on_step:
                    on_step({"tool": tc["name"], "args": tc["arguments"][:300], "result": result[:300]})
                msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
        raise LLMError("Agent exceeded its tool rounds.")

    def _final_round(self, msgs: list, model: str, max_tokens: int, specs: list) -> dict:
        """Tool rounds used up: ask for the final answer. The tool list MUST still be sent (Anthropic rejects a
        conversation containing tool calls without it); tool_choice='none' forbids further calls. If the gateway
        rejects tool_choice, retry once without it (any further tool call is then ignored)."""
        last = msgs[-1]
        if last.get("role") == "tool":
            last["content"] = f"{last['content']}\n\n[Tool budget used up: do not call tools; write your final answer now.]"
        try:
            return self._complete(msgs, model, max_tokens, 0.0, specs, tool_choice="none")
        except LLMError:
            return self._complete(msgs, model, max_tokens, 0.0, specs)

    @staticmethod
    def _finished_text(msg: dict) -> str:
        text = msg["content"]
        if msg.get("finish") == "length":            # hit max_tokens: say so instead of ending mid-sentence
            text += "\n\n_(Shortened at the length limit.)_"
        return text

    @staticmethod
    def _run_tool(tools: dict, tc: dict) -> str:
        """Run one tool safely. Tool errors are returned to the model as text, never crash the app."""
        entry = tools.get(tc["name"])
        if not entry:
            return f"ERROR: unknown tool {tc['name']}"
        try:
            args = json.loads(tc["arguments"] or "{}")
            out = entry[1](**args) if isinstance(args, dict) else entry[1](args)
            text = out if isinstance(out, str) else json.dumps(out, default=str)
            return text[:10000]                                  # cap prompt size (cost) for 14+ assets
        except Exception as e:  # noqa: BLE001 - tool failures must not crash the agent
            return f"ERROR running {tc['name']}: {type(e).__name__}: {str(e)[:200]}"

    def stats(self) -> dict:
        return {"mode": self.mode, "live_calls": self.live_calls,
                "cache_hits": self.cache_hits, "cost_usd": round(self.total_cost, 6)}
