"""
check_api.py - check the LiteLLM key/gateway while spending (almost) nothing.

  python check_api.py --check     # FREE: config + list models + key budget info
  python check_api.py             # + ONE tiny haiku call (max 10 tokens), then repeats it to prove cache
  python check_api.py --sonnet    # + ONE tiny sonnet call too
  python check_api.py --tools     # + ONE tiny tool-calling round trip (2 haiku calls)
"""
import sys
import httpx

import llm_client as L


def mask(k: str) -> str:
    return (k[:4] + "..." + k[-2:]) if len(k) > 8 else "(set)" if k else "(MISSING)"


def step(n, title):
    print(f"\n[{n}] {title}")


def main():
    args = set(sys.argv[1:])

    step(1, "Config")
    print("  base_url :", L.BASE_URL)
    print("  api_key  :", mask(L.API_KEY))
    print("  models   :", L.MODEL_FAST, "|", L.MODEL_SMART)
    if not L.API_KEY:
        print("  FAIL: put LITELLM_API_KEY in .env"); return 1

    headers = {"Authorization": f"Bearer {L.API_KEY}"}

    step(2, "List models (free, no tokens)")
    try:
        r = httpx.get(f"{L.BASE_URL}/models", headers=headers, timeout=20)
        print("  HTTP", r.status_code)
        if r.status_code == 200:
            ids = [m.get("id") for m in r.json().get("data", [])]
            print("  available:", ids)
            for m in (L.MODEL_FAST, L.MODEL_SMART):
                print(f"  {m!r} {'OK' if m in ids else 'NOT FOUND - copy exact name into .env'}")
        else:
            print("  body:", r.text[:200])
            return 1
    except httpx.HTTPError as e:
        print("  FAIL network:", type(e).__name__); return 1

    step(3, "Key spend / budget (free; skipped if gateway hides it)")
    try:
        root = L.BASE_URL.rsplit("/v1", 1)[0]
        r = httpx.get(f"{root}/key/info", headers=headers, timeout=20)
        if r.status_code == 200:
            info = r.json().get("info", r.json())
            print("  spend:", info.get("spend"), "| max_budget:", info.get("max_budget"))
        else:
            print("  not available (HTTP", r.status_code, ") - fine")
    except httpx.HTTPError:
        print("  not available - fine")

    if "--check" in args:
        print("\nFree checks done."); return 0

    c = L.LLMClient(mode="live")
    prompt = ("You are a test.", "Reply with exactly: OK")

    step(4, f"ONE tiny call to {L.MODEL_FAST} (max_tokens=30)")
    try:
        print("  reply:", c.chat(*prompt, model=L.MODEL_FAST, max_tokens=30))
    except L.LLMError as e:
        print("  FAIL:", e); return 1

    step(5, "Same call again -> must come from cache (no cost)")
    print("  reply:", c.chat(*prompt, model=L.MODEL_FAST, max_tokens=30))

    if "--tools" in args:
        step(6, f"Tool-calling check on {L.MODEL_FAST} (agents need this; max_tokens=400)")

        def add(a: float, b: float) -> str:
            """Add two numbers."""
            return str(a + b)

        schema = {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
                  "required": ["a", "b"]}
        try:
            ans = c.run_with_tools("Use the add tool, then answer with the number only.",
                                   "What is 17 + 25?", {"add": (schema, add)}, max_tokens=400,
                                   on_step=lambda s: print("  tool step:", s))
            print("  final:", ans)
        except L.LLMError as e:
            print("  FAIL:", e); return 1

    if "--sonnet" in args:
        step(7, f"ONE tiny call to {L.MODEL_SMART} (max_tokens=30)")
        try:
            print("  reply:", c.chat(*prompt, model=L.MODEL_SMART, max_tokens=30))
        except L.LLMError as e:
            print("  FAIL:", e); return 1

    st = c.stats()
    print(f"\nStats: live_calls={st['live_calls']}  cache_hits={st['cache_hits']}  cost={L.usd(st['cost_usd'])}")
    print("(cache_hits should be >= 1; run again and live_calls will be 0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
