# Market Intelligence — NSE/BSE

A LangGraph-powered news intelligence system for Indian equity markets.
Fans out across 9 parallel data sources, scores every news item with an
Ollama LLM (+ rule-based fallback), aggregates into per-stock signals,
and serves results through a Streamlit dashboard.

---

## Directory structure

```
market_intelligence/
├── core/
│   ├── models.py          # NewsItem, TickerSignal, SOURCE_WEIGHTS, SCORE_FORMULA
│   ├── graph.py           # LangGraph pipeline (fan-out → scoring → aggregation → report)
│   ├── cache.py           # Report persistence (JSON on disk, 50-report rolling window)
│   └── __init__.py
├── nodes/
│   ├── data_nodes.py      # All 9 data-pulling nodes
│   ├── scoring_node.py    # Ollama LLM scoring + rule-based fallback + formula
│   ├── aggregation_node.py# Weighted signal aggregation + report generation
│   └── __init__.py
├── ui/
│   └── dashboard.py       # Streamlit dark-mode dashboard
├── cache/
│   └── reports/           # Persisted JSON reports (auto-created)
├── requirements.txt
├── test_nodes.py          # Smoke test individual nodes
└── README.md
```

---

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) running locally with `qwen2.5-coder:3b`
  (the system falls back to rule-based scoring if Ollama is unavailable)

---

## Setup

```bash
# 1. Clone / copy the project
cd market_intelligence

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Pull the LLM model (optional — rule-based fallback works without it)
ollama pull qwen2.5-coder:3b
ollama serve          # keep this running in a separate terminal

# 4. Launch the dashboard (run from the PARENT directory of market_intelligence/)
streamlit run market_intelligence/ui/dashboard.py
```

---

## Data sources and weights

| Node | Source | Time window | Weight |
|---|---|---|---|
| `nse_rss_node` | NSE circulars RSS + JSON API | 24 h | 0.90 |
| `bse_rss_node` | BSE late-hour RSS + corp API | 24 h | 0.90 |
| `nse_option_node` | NSE option chain (PCR, OI) | live | 0.85 |
| `nsepython_node` | Corporate actions via nsepython | 24 h | 0.80 |
| `et_mint_rss_node` | Economic Times + Mint RSS | 24 h | 0.75 |
| `moneycontrol_rss_node` | Moneycontrol RSS (4 feeds) | 24 h | 0.70 |
| `yfinance_node` | Price snapshot + embedded news | 24 h | 0.70 |
| `google_news_node` | gnews — general + per-ticker | 24 h | 0.65 |
| `web_search_node` | DuckDuckGo macro/global news | **2 h only** | 0.60 |

---

## Scoring formula

Each news item receives five LLM-scored dimensions, then a weighted formula
computes a `final_score ∈ [−1, +1]`:

```
norm_sentiment = (sentiment_score + 1) / 2          # shift −1..+1 → 0..1

component =  0.30 × norm_sentiment
           + 0.25 × relevance
           + 0.20 × freshness_score                  # linear decay over 24 h
           + 0.15 × confidence
           + 0.10 × probability_impact

final_score = (component × source_weight × 2) − 1   # back to −1..+1
```

**Signal thresholds:**

| Signal | Condition |
|---|---|
| BULLISH | `final_score > +0.60` |
| BEARISH | `final_score < −0.60` |
| WATCH | `0.30 < |score| ≤ 0.60` |
| NEUTRAL | `|score| ≤ 0.30` |

---

## LangGraph pipeline

```
START
  │
  ├─► nse_rss          ─┐
  ├─► bse_rss           │
  ├─► et_mint_rss       │
  ├─► moneycontrol_rss  │  (all parallel)
  ├─► google_news       │
  ├─► yfinance          │
  ├─► nse_option        │
  ├─► nsepython         │
  └─► web_search        ─┘
                         │
                         ▼
                     scoring          ← Ollama / rule-based
                         │
                         ▼
                     aggregation      ← weighted mean per ticker
                         │
                         ▼
                      report          ← JSON report + cache save
                         │
                        END
```

State merging: the 9 parallel nodes write to `general_news` (list),
`ticker_news` (dict of lists), `price_data` and `option_data` (dicts)
via custom Annotated reducers that deduplicate by `content_hash`.

---

## Cache behaviour

- Every completed report is saved to `cache/reports/<timestamp>_<hash>.json`.
- The `cache/index.json` keeps metadata for the last 50 reports.
- Raw pipeline data (intermediate NewsItem objects) is **never** persisted —
  only the final structured report is saved.
- Clicking "Clear all reports" in the sidebar wipes both the files and the index.
- On the next scan, previous report files are left untouched; only new ones are added.

---

## Running smoke tests

```bash
# Test individual data nodes (no pipeline, no Ollama needed)
python -m market_intelligence.test_nodes
```

---

## Extending

**Add a new data source:**
1. Write a new node function in `nodes/data_nodes.py` with signature `(state: dict) -> dict`.
2. Add it to the `DATA_NODES` list and wire it in `core/graph.py`.
3. Add its weight to `SOURCE_WEIGHTS` in `core/models.py`.

**Adjust scoring weights:**
Edit `SCORE_FORMULA` in `core/models.py` (values must sum to 1.0).

**Change signal thresholds:**
Edit `THRESHOLDS` in `nodes/scoring_node.py`.

**Swap the LLM:**
Edit `OLLAMA_MODEL` in `nodes/scoring_node.py` — any model available
in your local Ollama instance works.
