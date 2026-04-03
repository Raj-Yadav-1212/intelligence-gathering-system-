"""
market_intelligence/nodes/scoring_node.py

Scoring strategy (no Ollama — rule-based only, instant):
  - General news : scored + filtered for relevance to Indian markets
  - Ticker news  : scored + strict ticker-relevance filter applied
                   (removes news about OTHER companies wrongly matched)

Fixes applied vs previous version:
  1. Ollama disabled — was timing out on every call with qwen2.5-coder:3b
  2. NSE RSS items (company-name-only titles) get enriched from URL filename
  3. Empty reason/score bug fixed — items with no signals now get scored
  4. Strict ticker relevance: news must mention ticker name or be clearly
     about Indian macro to be kept in ticker_news
"""

import logging
import os
import re
from market_intelligence.core.models import NewsItem, SCORE_FORMULA

log = logging.getLogger(__name__)

# ── Thresholds ────────────────────────────────────────────────────
THRESHOLDS = {
    "min_relevance":        0.25,   # general news filter
    "min_ticker_relevance": 0.35,   # stricter filter for ticker news
    "min_confidence":       0.20,
    "min_freshness":        0.05,
    "bullish_signal":       0.55,
    "bearish_signal":      -0.55,
    "watch_signal":         0.28,
}

# ── Keyword lists ─────────────────────────────────────────────────
_BULLISH = [
    "rally","surge","gain","profit","beat","strong","growth","buy","upgrade",
    "record high","positive","bullish","outperform","dividend","buyback",
    "expansion","contract win","order win","record profit","robust","jump",
    "soar","milestone","breakout","recovery","wins","awarded","rises","up",
    "climbs","advances","lifts","boosts","agrees","approved","launches",
    # Corporate actions that are positive catalysts
    "split","demerger","spin-off","spinoff","bonus issue","rights issue",
    "fundraise","raises funds","qip","preferential allotment","stake sale",
    "strategic partnership","jv","joint venture","capacity expansion",
    "capex","new plant","new facility","export order","government order",
    "rating upgrade","credit upgrade","narrowed loss","turnaround",
    "record revenue","record sales","all-time high","ath","beats estimate",
]
_BEARISH = [
    "crash","fall","drop","loss","miss","weak","decline","sell","downgrade",
    "record low","negative","bearish","underperform","fraud","scam","probe",
    "penalty","ban","cut","reduce","slump","plunge","warning","default",
    "write-off","strike","layoff","resign","investigation","bleeds","pain",
    "selloff","sell-off","rout","tumbles","sinks","slips","shed","sheds",
    "hit","hurt","concern","worry","risk","threat","disappoints",
]
_MACRO_INDIA = [
    "rbi","sebi","nse","bse","sensex","nifty","dalal street","fii","fpi",
    "dii","rupee","inr","inflation","gdp","repo rate","monetary policy",
    "budget","tariff","earnings","results","ipo","quarterly","annual",
    "fed","us fed","dollar","oil","crude","global","macro",
]
_CORP_ACTION = [
    "board meeting","agm","egm","dividend","bonus","split","buyback",
    "rights issue","merger","acquisition","demerger","restructuring",
    "trading window","intimation","outcome","investor","shareholding",
]

# ── NSE RSS URL → readable title ──────────────────────────────────

def _enrich_nse_title(item: NewsItem) -> str:
    """
    NSE RSS entries often have the company name as title and a PDF/XML URL.
    Extract meaningful context from the filename so rule-based scoring works.
    e.g. COALINDIA_28032026210731_signedloa.pdf → "Coal India: LOA / award"
         MEDPLUS_28032026171605_BM_Intimation.pdf → "Medplus: Board Meeting intimation"
    """
    if item.source != "NSE RSS":
        return item.title

    url = item.url.lower()
    fname = url.split("/")[-1].replace("_", " ").replace("-", " ")
    # Remove date patterns like 28032026
    fname = re.sub(r'\b\d{8}\b', '', fname)
    # Remove ticker prefix (all caps word)
    fname = re.sub(r'^[a-z0-9]{3,12}\s+', '', fname.strip())
    fname = re.sub(r'\.pdf|\.xml|web', '', fname).strip()

    # Map common abbreviations
    abbr = {
        "bm intimation": "Board Meeting intimation",
        "bm outcome":    "Board Meeting outcome",
        "ann award bagging": "Order/Award win",
        "award bagging":     "Order/Award win",
        "loa":               "Letter of Award",
        "trading window":    "Trading window closure",
        "prior intimation":  "Board Meeting prior intimation",
        "restructuring":     "Restructuring announcement",
        "agm":               "Annual General Meeting",
        "egm":               "Extraordinary General Meeting",
        "dividend":          "Dividend announcement",
        "buyback":           "Buyback announcement",
        "reg30":             "Regulatory disclosure",
        "scrutinizer":       "Voting results",
        "signed loa":        "Letter of Award signed",
        "guarantee":         "Corporate guarantee",
        "credit rating":     "Credit rating update",
    }
    enriched = fname
    for k, v in abbr.items():
        if k in fname:
            enriched = v
            break

    return f"{item.title}: {enriched}".strip(": ")


# ── Rule-based scorer ─────────────────────────────────────────────

def _rule_based_score(item: NewsItem, ticker: str = "") -> dict:
    """
    Score a news item using keyword matching.
    Returns dict with all scoring dimensions.
    """
    # Use enriched title for NSE RSS items
    title_text = _enrich_nse_title(item)
    text = (title_text + " " + item.summary).lower()
    tk   = ticker.lower().replace("nse:", "").strip()

    import re as _re
    def _match(word, haystack):
        # Use word boundaries for short/ambiguous words to avoid
        # "ban" in "bank", "ril" in "april", "up" in "supply" etc.
        if len(word) <= 4 or word in ("miss","beat","gain","weak","drop","slip","fall",
                                       "ban","cut","buy","sell","hit","hurt","shed","risk"):
            return bool(_re.search(r'\b' + _re.escape(word) + r'\b', haystack))
        return word in haystack

    b = sum(1 for w in _BULLISH    if _match(w, text))
    r = sum(1 for w in _BEARISH    if _match(w, text))
    m = sum(1 for w in _MACRO_INDIA if _match(w, text))
    c = sum(1 for w in _CORP_ACTION if _match(w, text))

    total     = b + r
    sentiment = 0.0
    if total > 0:
        sentiment = (b - r) / total * 0.85

    # Corporate action keywords are moderately positive by default
    if c > 0 and total == 0:
        sentiment = 0.08 * min(c, 3)
    # Structural value-unlocking events are explicitly bullish
    vunlock = ["split","demerger","spinoff","spin-off","bonus","buyback","fundraise","qip"]
    if any(v in text for v in vunlock) and r == 0:
        sentiment = max(sentiment, 0.35)

    confidence = min(0.75, 0.25 + total * 0.10 + c * 0.05)
    relevance  = min(0.92,
        0.20                          # baseline
        + m * 0.12                    # macro India keywords
        + c * 0.10                    # corporate action keywords
        + (0.25 if tk and tk in text else 0.0)   # ticker mentioned
        + (0.05 if b + r > 0 else 0.0)           # has sentiment signal
    )
    prob = min(0.85,
        0.15 + m * 0.08 + total * 0.06 + c * 0.05
        + (0.12 if tk and tk in text else 0.0)
    )

    parts = []
    if b or r:
        parts.append(f"{b}↑ {r}↓")
    if m:
        parts.append(f"{m} macro")
    if c:
        parts.append(f"{c} corp-action")
    if not parts:
        parts.append("no signals")

    reason = f"Rule-based: {', '.join(parts)}"

    return {
        "sentiment_score":    round(sentiment, 3),
        "confidence":         round(confidence, 3),
        "relevance":          round(relevance, 3),
        "probability_impact": round(prob, 3),
        "reason":             reason,
    }


# ── Formula ───────────────────────────────────────────────────────

def _apply_formula(item: NewsItem) -> float:
    w  = SCORE_FORMULA
    ns = (item.sentiment_score + 1) / 2
    c  = (
        w["sentiment"]          * ns +
        w["relevance"]          * item.relevance +
        w["freshness"]          * item.freshness_score +
        w["confidence"]         * item.confidence +
        w["probability_impact"] * item.probability_impact
    )
    return round((c * item.source_weight * 2) - 1, 4)


def _apply_scores(item: NewsItem, scores: dict) -> NewsItem:
    item.sentiment_score    = float(scores.get("sentiment_score", 0))
    item.confidence         = float(scores.get("confidence", 0.5))
    item.relevance          = float(scores.get("relevance", 0.5))
    item.probability_impact = float(scores.get("probability_impact", 0.3))
    item.llm_reason         = scores.get("reason", "")
    item.final_score        = _apply_formula(item)
    return item


# ── Ticker relevance check ────────────────────────────────────────

def _is_relevant_to_ticker(item: NewsItem, ticker: str) -> bool:
    """
    Return True only if the news item is genuinely relevant to this ticker.
    Rejects news about completely different companies.
    """
    tk   = ticker.lower()
    text = (item.title + " " + item.summary).lower()

    # Direct mention of ticker
    if tk in text:
        return True

    # Known ticker → company name mappings
    _NAMES = {
        "reliance":   ["reliance", "ril", "jio", "mukesh ambani"],
        "tcs":        ["tcs", "tata consultancy"],
        "infy":       ["infosys", "infy"],
        "hdfcbank":   ["hdfc bank", "hdfcbank"],
        "icicibank":  ["icici bank", "icicibank"],
        "sbi":        ["sbi", "state bank"],
        "wipro":      ["wipro"],
        "hindunilvr": ["hul", "hindustan unilever", "hindunilvr"],
        "bajfinance": ["bajaj finance", "bajfinance"],
        "kotakbank":  ["kotak bank", "kotakbank"],
        "axisbank":   ["axis bank", "axisbank"],
        "lt":         ["larsen", "l&t", " lt "],
        "titan":      ["titan"],
        "asian paint":["asian paint"],
        "maruti":     ["maruti", "suzuki"],
        "tatamotors": ["tata motors", "tatamotors"],
        "tatasteel":  ["tata steel", "tatasteel"],
        "coalindia":  ["coal india", "coalindia"],
        "ongc":       ["ongc", "oil and natural gas"],
        "ntpc":       ["ntpc"],
        "powergrid":  ["power grid", "powergrid"],
    }

    aliases = _NAMES.get(tk, [tk])
    for alias in aliases:
        if len(alias) <= 3:
            # Short aliases (ril, tcs, sbi) need word-boundary match to avoid
            # false positives like "ril" inside "april", "tcs" inside "matches"
            import re as _re
            if _re.search(r'\b' + _re.escape(alias) + r'\b', text):
                return True
        else:
            if alias in text:
                return True

    # ── Strict policy: watchlist = stock-specific news ONLY ─────────
    # General macro/market news (FII flows, RBI policy, Sensex moves)
    # belongs in the General News tab, NOT in any ticker's watchlist.
    # A ticker entry must explicitly name the company or its known aliases.
    # If we reach here, no alias matched → reject.
    return False


# ── Public: score single item ─────────────────────────────────────

def score_item(item: NewsItem, use_llm: bool = False, ticker: str = "") -> NewsItem:
    return _apply_scores(item, _rule_based_score(item, ticker))


# ── Main LangGraph node ───────────────────────────────────────────

def scoring_node(state: dict) -> dict:
    t = THRESHOLDS

    # ── General news: score all, filter by relevance ──────────────
    general_news   = state.get("general_news", [])
    scored_general = []
    for item in general_news:
        if item.freshness_score < t["min_freshness"]:
            continue
        scores = _rule_based_score(item)
        item   = _apply_scores(item, scores)
        if item.relevance >= t["min_relevance"] and item.confidence >= t["min_confidence"]:
            scored_general.append(item)

    # Sort: most impactful first
    scored_general.sort(key=lambda x: abs(x.final_score), reverse=True)

    # ── Ticker news: score + strict ticker-relevance filter ───────
    ticker_news = {}
    for ticker, items in state.get("ticker_news", {}).items():
        scored = []
        for item in items:
            if item.freshness_score < t["min_freshness"]:
                continue
            # Strict relevance gate BEFORE scoring — reject unrelated news
            if not _is_relevant_to_ticker(item, ticker):
                log.debug(f"[Scoring] dropped '{item.title[:50]}' — not relevant to {ticker}")
                continue
            scores = _rule_based_score(item, ticker)
            item   = _apply_scores(item, scores)
            if item.relevance >= t["min_ticker_relevance"]:
                scored.append(item)

        scored.sort(key=lambda x: abs(x.final_score), reverse=True)
        ticker_news[ticker] = scored

    n_gen    = len(scored_general)
    n_ticker = sum(len(v) for v in ticker_news.values())
    log.info(f"[Scoring] general={n_gen} ticker={n_ticker} (rule-based, no Ollama)")

    return {
        "general_news": scored_general,
        "ticker_news":  ticker_news,
        "progress": {
            **state.get("progress", {}),
            "scoring": f"✓ {n_gen + n_ticker} items scored",
        },
    }