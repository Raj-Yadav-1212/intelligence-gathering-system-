"""
test_nodes.py — Quick smoke test for all data-pulling nodes.

Run FROM INSIDE the market_intelligence/ folder:
    python test_nodes.py

OR from anywhere:
    python path/to/market_intelligence/test_nodes.py
"""
import sys, os, logging

# Ensure the PARENT directory (intraday-intelligence/) is on sys.path
# so that `import market_intelligence.xxx` resolves correctly.
_HERE   = os.path.dirname(os.path.abspath(__file__))   # …/market_intelligence/
_PARENT = os.path.dirname(_HERE)                        # …/intraday-intelligence/
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

from market_intelligence.nodes.data_nodes import (
    nse_rss_node,
    bse_rss_node,
    et_mint_rss_node,
    moneycontrol_rss_node,
    google_news_node,
    yfinance_node,
    nse_option_node,
    nsepython_node,
    web_search_node,
)

TEST_STATE = {
    "tickers":      ["RELIANCE", "TCS", "INFY"],
    "general_news": [],
    "ticker_news":  {},
    "price_data":   {},
    "option_data":  {},
    "progress":     {},
    "errors":       [],
}

NODE_MAP = [
    ("NSE RSS",          nse_rss_node),
    ("BSE RSS",          bse_rss_node),
    ("ET/Mint RSS",      et_mint_rss_node),
    ("Moneycontrol RSS", moneycontrol_rss_node),
    ("Google News",      google_news_node),
    ("yfinance",         yfinance_node),
    ("NSE Option Chain", nse_option_node),
    ("nsepython",        nsepython_node),
    ("Web Search (2h)",  web_search_node),
]

def run_test(name, fn, state):
    print(f"\n{'='*52}")
    print(f"  {name}")
    print(f"{'='*52}")
    try:
        result = fn(state)
        g    = result.get("general_news", [])
        t    = result.get("ticker_news",  {})
        p    = result.get("price_data",   {})
        o    = result.get("option_data",  {})
        prog = result.get("progress",     {})
        print(f"  general_news : {len(g)} items")
        print(f"  ticker_news  : {sum(len(v) for v in t.values())} items across {len(t)} tickers")
        print(f"  price_data   : {len(p)} tickers")
        print(f"  option_data  : {list(o.keys())}")
        print(f"  progress     : {prog}")
        if g:
            print(f"  sample title : {g[0].title[:80]}")
        # Merge result back into state for next node
        merged = dict(state)
        for k, v in result.items():
            if isinstance(v, list) and isinstance(merged.get(k), list):
                seen = {getattr(i, "content_hash", str(i)) for i in merged[k]}
                merged[k] = merged[k] + [i for i in v if getattr(i, "content_hash", str(i)) not in seen]
            elif isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k] = {**merged[k], **v}
            else:
                merged[k] = v
        return merged
    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()
        return state

state = dict(TEST_STATE)
for name, fn in NODE_MAP:
    state = run_test(name, fn, state)

print(f"\n{'='*52}")
print("  TOTALS")
print(f"{'='*52}")
print(f"  general_news  : {len(state.get('general_news', []))} items")
print(f"  ticker_news   : {sum(len(v) for v in state.get('ticker_news',{}).values())} items")
print(f"  price_data    : {len(state.get('price_data', {}))} tickers")
print(f"  option_data   : {list(state.get('option_data', {}).keys())}")
print("\n  Done.")
