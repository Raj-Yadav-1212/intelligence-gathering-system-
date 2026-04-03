from dataclasses import dataclass, field
from typing import Optional
from datetime import datetime


@dataclass
class NewsItem:
    """Normalized news item from any source."""
    title: str
    summary: str
    url: str
    source: str                      # e.g. "NSE RSS", "ET RSS", "Web Search"
    source_weight: float             # 0-1, configured per source
    published_at: datetime
    ticker: Optional[str] = None     # None = general market news
    raw_text: str = ""

    # LLM-scored fields (populated by scoring node)
    sentiment_score: float = 0.0     # -1 (very bearish) to +1 (very bullish)
    confidence: float = 0.0          # 0-1
    relevance: float = 0.0           # 0-1
    freshness_score: float = 0.0     # 0-1 decays over 24h
    probability_impact: float = 0.0  # 0-1 probability of market impact
    llm_reason: str = ""
    final_score: float = 0.0         # Aggregated formula result

    # Dedup hash
    content_hash: str = ""


@dataclass
class TickerSignal:
    """Aggregated signal for one ticker."""
    ticker: str
    news_items: list = field(default_factory=list)
    aggregate_score: float = 0.0     # -1 to +1
    signal: str = "NEUTRAL"          # BULLISH / BEARISH / NEUTRAL / WATCH
    confidence: float = 0.0
    summary: str = ""
    price_data: dict = field(default_factory=dict)
    option_data: dict = field(default_factory=dict)
    generated_at: datetime = field(default_factory=datetime.now)


@dataclass
class MarketState:
    """LangGraph state object passed between nodes."""
    tickers: list = field(default_factory=list)
    general_news: list = field(default_factory=list)   # List[NewsItem]
    ticker_news: dict = field(default_factory=dict)    # ticker -> List[NewsItem]
    ticker_signals: dict = field(default_factory=dict) # ticker -> TickerSignal
    price_data: dict = field(default_factory=dict)     # ticker -> dict
    option_data: dict = field(default_factory=dict)    # ticker -> dict
    errors: list = field(default_factory=list)
    status: str = "idle"
    progress: dict = field(default_factory=dict)       # node -> status string


# Source weightage config - each RSS/API node has a weight
SOURCE_WEIGHTS = {
    "NSE RSS":          0.90,
    "BSE RSS":          0.90,
    "NSE Option Chain": 0.85,
    "nsepython":        0.80,
    "ET RSS":           0.75,
    "Mint RSS":         0.75,
    "Moneycontrol RSS": 0.70,
    "yfinance":         0.70,
    "Google News":      0.65,
    "Web Search":       0.60,
}

# Scoring formula weights (must sum to 1.0)
SCORE_FORMULA = {
    "sentiment":         0.30,
    "relevance":         0.25,
    "freshness":         0.20,
    "confidence":        0.15,
    "probability_impact":0.10,
}
