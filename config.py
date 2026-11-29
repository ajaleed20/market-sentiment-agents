"""config.py - watchlist and tunables (all public data, no keys needed for data sources)."""
import os

from dotenv import load_dotenv

load_dotenv()                    # read .env before any setting below (no effect on Vercel: env vars are set there)

# type: stock -> Yahoo Finance (fallback Stooq) | crypto -> Binance public API (fallback Yahoo)
# private -> no market price; sentiment compared against its public "proxy" investors
WATCHLIST = {
    "TSLA":  {"name": "Tesla",     "type": "stock",  "news": "Tesla stock",              "social": "Tesla"},
    "GOOGL": {"name": "Alphabet",  "type": "stock",  "news": "Alphabet Google stock",    "social": "Google"},
    "MSFT":  {"name": "Microsoft", "type": "stock",  "news": "Microsoft stock",          "social": "Microsoft"},
    "NVDA":  {"name": "Nvidia",    "type": "stock",  "news": "Nvidia stock",             "social": "Nvidia"},
    "AMZN":  {"name": "Amazon",    "type": "stock",  "news": "Amazon stock",             "social": "Amazon"},
    "BTC":   {"name": "Bitcoin",   "type": "crypto", "news": "Bitcoin price",            "social": "Bitcoin",
              "binance": "BTCUSDT", "yahoo": "BTC-USD"},
    "ANTHROPIC": {"name": "Anthropic (private)", "type": "private", "news": "Anthropic AI",
                  "social": "Anthropic", "proxies": ["AMZN", "GOOGL"]},
    # ---- discovery list: other heavily-discussed large caps / crypto scanned by the same analysis
    "AAPL":  {"name": "Apple",     "type": "stock",  "news": "Apple stock",              "social": "Apple", "group": "more"},
    "META":  {"name": "Meta",      "type": "stock",  "news": "Meta Platforms stock",     "social": "Meta", "group": "more"},
    "AMD":   {"name": "AMD",       "type": "stock",  "news": "AMD stock",                "social": "AMD", "group": "more"},
    "AVGO":  {"name": "Broadcom",  "type": "stock",  "news": "Broadcom stock",           "social": "Broadcom", "group": "more"},
    "PLTR":  {"name": "Palantir",  "type": "stock",  "news": "Palantir stock",           "social": "Palantir", "group": "more"},
    "NFLX":  {"name": "Netflix",   "type": "stock",  "news": "Netflix stock",            "social": "Netflix", "group": "more"},
    "ETH":   {"name": "Ethereum",  "type": "crypto", "news": "Ethereum price",           "social": "Ethereum",
              "binance": "ETHUSDT", "yahoo": "ETH-USD", "group": "more"},
}

LOOKBACK_DAYS = 30                                            # sentiment window (1 month)
REFRESH_MINUTES = int(os.getenv("REFRESH_MINUTES", "10"))     # max report age in minutes (10 testing, 60 judging)
FORECAST_DAYS = 21                                            # ~1 month of trading days
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "8"))
