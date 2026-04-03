"""
market_intelligence/core/graph.py

LangGraph 1.x pipeline.

Graph topology:
  START ──► [9 data nodes in parallel] ──► scoring ──► aggregation ──► report ──► END

All 9 data nodes write into shared state via Annotated reducers so parallel
outputs merge cleanly without overwriting each other.
"""

import logging
from typing import TypedDict, Annotated

from langgraph.graph import StateGraph, END

from market_intelligence.nodes.data_nodes import (
    nse_rss_node, bse_rss_node, et_mint_rss_node, moneycontrol_rss_node,
    google_news_node, yfinance_node, nse_option_node, nsepython_node,
    web_search_node,
)
from market_intelligence.nodes.scoring_node import scoring_node
from market_intelligence.nodes.aggregation_node import aggregation_node, report_node

log = logging.getLogger(__name__)


# ── State reducers ───────────────────────────────────────────────

def _merge_news_lists(a: list, b: list) -> list:
    existing = list(a or [])
    seen = {item.content_hash for item in existing}
    for item in (b or []):
        if item.content_hash not in seen:
            existing.append(item)
            seen.add(item.content_hash)
    return existing


def _merge_ticker_news(a: dict, b: dict) -> dict:
    merged = dict(a or {})
    for ticker, items in (b or {}).items():
        if ticker not in merged:
            merged[ticker] = list(items)
        else:
            seen = {i.content_hash for i in merged[ticker]}
            merged[ticker] = merged[ticker] + [i for i in items if i.content_hash not in seen]
    return merged


def _merge_dicts(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


def _merge_progress(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


def _merge_errors(a: list, b: list) -> list:
    return (a or []) + (b or [])


# ── Typed state ──────────────────────────────────────────────────

class PipelineState(TypedDict):
    tickers:          list
    general_news:     Annotated[list, _merge_news_lists]
    ticker_news:      Annotated[dict, _merge_ticker_news]
    price_data:       Annotated[dict, _merge_dicts]
    option_data:      Annotated[dict, _merge_dicts]
    ticker_signals:   dict
    report:           dict
    errors:           Annotated[list, _merge_errors]
    status:           str
    progress:         Annotated[dict, _merge_progress]


DATA_NODES = [
    "nse_rss", "bse_rss", "et_mint_rss", "moneycontrol_rss",
    "google_news", "yfinance", "nse_option", "nsepython", "web_search",
]


def build_graph() -> StateGraph:
    b = StateGraph(PipelineState)

    b.add_node("nse_rss",          nse_rss_node)
    b.add_node("bse_rss",          bse_rss_node)
    b.add_node("et_mint_rss",      et_mint_rss_node)
    b.add_node("moneycontrol_rss", moneycontrol_rss_node)
    b.add_node("google_news",      google_news_node)
    b.add_node("yfinance",         yfinance_node)
    b.add_node("nse_option",       nse_option_node)
    b.add_node("nsepython",        nsepython_node)
    b.add_node("web_search",       web_search_node)
    b.add_node("scoring",          scoring_node)
    b.add_node("aggregation",      aggregation_node)
    b.add_node("report",           report_node)

    for node in DATA_NODES:
        b.add_edge("__start__", node)
    for node in DATA_NODES:
        b.add_edge(node, "scoring")

    b.add_edge("scoring",     "aggregation")
    b.add_edge("aggregation", "report")
    b.add_edge("report",      END)

    return b.compile()


def run_pipeline(tickers: list, progress_callback=None, save_to_cache: bool = True) -> dict:
    """
    Execute the full intelligence pipeline.

    Args:
        tickers:           NSE symbols e.g. ['RELIANCE', 'TCS']
        progress_callback: Optional callable(node_name, status_str)
        save_to_cache:     Persist final report to disk

    Returns:
        dict with keys: report, ticker_signals, price_data, option_data,
                        progress, errors, status, general_news_count
    """
    graph = build_graph()
    clean_tickers = [t.upper().strip() for t in tickers if t.strip()]

    initial = PipelineState(
        tickers=clean_tickers,
        general_news=[],
        ticker_news={},
        price_data={},
        option_data={},
        ticker_signals={},
        report={},
        errors=[],
        status="running",
        progress={},
    )

    log.info(f"Pipeline start — tickers: {clean_tickers}")
    final_state = dict(initial)

    for step in graph.stream(initial, stream_mode="updates"):
        for node_name, node_output in step.items():
            if node_name.startswith("__"):
                continue
            final_state.update(node_output)
            prog = node_output.get("progress", {})
            node_status = prog.get(node_name, "✓")
            log.info(f"  [{node_name}] {node_status}")
            if progress_callback:
                progress_callback(node_name, node_status)

    if save_to_cache and final_state.get("report"):
        try:
            from market_intelligence.core.cache import save_report
            rid = save_report(final_state["report"], clean_tickers)
            final_state["report"]["cache_id"] = rid
        except Exception as e:
            log.warning(f"Cache save failed: {e}")

    return {
        "report":             final_state.get("report", {}),
        "ticker_signals":     final_state.get("ticker_signals", {}),
        "price_data":         final_state.get("price_data", {}),
        "option_data":        final_state.get("option_data", {}),
        "progress":           final_state.get("progress", {}),
        "errors":             final_state.get("errors", []),
        "status":             final_state.get("status", "complete"),
        "general_news_count": len(final_state.get("general_news", [])),
    }
