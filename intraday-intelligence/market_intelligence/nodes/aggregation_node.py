"""
market_intelligence/nodes/aggregation_node.py

Aggregation node: computes per-ticker signal from scored news items,
applies the weighted average formula, and generates a final report.

Signal formula:
  ticker_score = weighted_mean(final_scores, weights=source_weights × freshness)
  signal = BULLISH / BEARISH / NEUTRAL / WATCH based on thresholds
"""

import logging
from datetime import datetime, timezone

from market_intelligence.core.models import TickerSignal, MarketState, SCORE_FORMULA
from market_intelligence.nodes.scoring_node import THRESHOLDS

log = logging.getLogger(__name__)


def _weighted_mean(scores: list, weights: list) -> float:
    """Weighted mean of scores."""
    if not scores:
        return 0.0
    total_w = sum(weights)
    if total_w == 0:
        return 0.0
    return sum(s * w for s, w in zip(scores, weights)) / total_w


def _get_signal(score: float) -> str:
    t = THRESHOLDS
    if score >= t["bullish_signal"]:
        return "BULLISH"
    elif score <= t["bearish_signal"]:
        return "BEARISH"
    elif abs(score) >= t["watch_signal"]:
        return "WATCH"
    return "NEUTRAL"


def aggregation_node(state: dict) -> dict:
    """
    Aggregate scored news into per-ticker TickerSignal objects.
    Uses weighted mean where weight = source_weight × freshness_score.
    """
    ticker_signals = {}
    tickers = state.get("tickers", [])
    ticker_news = state.get("ticker_news", {})
    price_data = state.get("price_data", {})
    option_data = state.get("option_data", {})

    for ticker in tickers:
        items = ticker_news.get(ticker, [])

        if not items:
            ticker_signals[ticker] = TickerSignal(
                ticker=ticker,
                news_items=[],
                aggregate_score=0.0,
                signal="NEUTRAL",
                confidence=0.0,
                summary="No recent news found.",
                price_data=price_data.get(ticker, {}),
                option_data=option_data.get(ticker, {}),
            )
            continue

        # Sort by final_score (abs) × freshness desc
        items.sort(key=lambda x: abs(x.final_score) * x.freshness_score, reverse=True)

        scores  = [i.final_score        for i in items]
        weights = [i.source_weight * i.freshness_score for i in items]
        confs   = [i.confidence         for i in items]

        agg_score  = _weighted_mean(scores, weights)
        avg_conf   = sum(confs) / len(confs) if confs else 0.0
        signal     = _get_signal(agg_score)

        # Incorporate option chain PCR if available
        opt = option_data.get(ticker, option_data.get("NIFTY", {}))
        pcr = opt.get("pcr", 1.0)
        if pcr > 1.2 and signal == "NEUTRAL":
            signal = "WATCH"   # Options market is bullish leaning

        ticker_signals[ticker] = TickerSignal(
            ticker=ticker,
            news_items=items[:15],         # top 15 most impactful
            aggregate_score=round(agg_score, 4),
            signal=signal,
            confidence=round(avg_conf, 3),
            summary=_generate_ticker_summary(ticker, items, agg_score, signal),
            price_data=price_data.get(ticker, {}),
            option_data=opt,
            generated_at=datetime.now(timezone.utc),
        )

    log.info(f"[Aggregation] signals for {len(ticker_signals)} tickers")
    progress = {**state.get("progress", {}), "aggregation": f"✓ {len(ticker_signals)} signals"}
    return {"ticker_signals": ticker_signals, "progress": progress}


def _generate_ticker_summary(ticker: str, items: list, score: float, signal: str) -> str:
    """Generate a 2-3 sentence summary for a ticker."""
    if not items:
        return f"No significant news for {ticker} in the last 24 hours."

    top_items = items[:3]
    titles = "; ".join(i.title[:80] for i in top_items)
    sources = list(set(i.source for i in items))
    direction = "positive" if score > 0 else "negative" if score < 0 else "neutral"

    return (
        f"{ticker} shows a {signal} signal (score: {score:+.2f}) based on "
        f"{len(items)} news items from {', '.join(sources[:3])}. "
        f"Sentiment is broadly {direction}. "
        f"Top headlines: {titles}."
    )


def report_node(state: dict) -> dict:
    """
    Generate the final markdown/structured report for the UI.
    Saves to state['report'].
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tickers = state.get("tickers", [])
    general_news = state.get("general_news", [])
    ticker_signals = state.get("ticker_signals", {})
    option_data = state.get("option_data", {})

    # Market overview from general news
    general_scores = [i.final_score for i in general_news if i.final_score != 0]
    market_score = sum(general_scores) / len(general_scores) if general_scores else 0.0
    market_signal = _get_signal(market_score)

    # NIFTY/BANKNIFTY option sentiment
    nifty_pcr  = option_data.get("NIFTY", {}).get("pcr", 0)
    bnf_pcr    = option_data.get("BANKNIFTY", {}).get("pcr", 0)

    report = {
        "generated_at": now,
        "market_overview": {
            "signal": market_signal,
            "score": round(market_score, 4),
            "total_news_items": len(general_news),
            "nifty_pcr": nifty_pcr,
            "banknifty_pcr": bnf_pcr,
            "nifty_oc_sentiment": option_data.get("NIFTY", {}).get("sentiment", "N/A"),
        },
        "watchlist_signals": {
            t: {
                "signal": sig.signal,
                "score": sig.aggregate_score,
                "confidence": sig.confidence,
                "news_count": len(sig.news_items),
                "summary": sig.summary,
                "price": sig.price_data,
                "options": sig.option_data,
                "top_news": [
                    {
                        "title": i.title,
                        "source": i.source,
                        "url": i.url,
                        "sentiment": i.sentiment_score,
                        "final_score": i.final_score,
                        "reason": i.llm_reason,
                        "freshness": round(i.freshness_score, 2),
                        "published": i.published_at.strftime("%H:%M %d-%b") if i.published_at else "",
                    }
                    for i in sig.news_items[:10]
                ],
            }
            for t, sig in ticker_signals.items()
        },
        "general_news": [
            {
                "title": i.title,
                "source": i.source,
                "url": i.url,
                "sentiment": i.sentiment_score,
                "final_score": i.final_score,
                "reason": i.llm_reason,
                "freshness": round(i.freshness_score, 2),
                "published": i.published_at.strftime("%H:%M %d-%b") if i.published_at else "",
            }
            for i in sorted(general_news, key=lambda x: x.final_score, reverse=True)[:30]
        ],
    }

    log.info(f"[Report] generated at {now}")
    progress = {**state.get("progress", {}), "report": "✓ Report generated"}
    return {"report": report, "status": "complete", "progress": progress}
