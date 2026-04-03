"""
market_intelligence/ui/dashboard.py

Run:  streamlit run market_intelligence/ui/dashboard.py
      (from the project root, i.e. one level above market_intelligence/)
"""

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime

import streamlit as st

# ── path setup (Windows + Linux compatible) ──────────────────────
# dashboard.py:  …/market_intelligence/ui/dashboard.py
# Need on path:  …/intraday-intelligence/   (parent of the package)
#
# Streamlit reruns this file from its own CWD, so we ALWAYS resolve
# relative to __file__ — never rely on os.getcwd().
_UI_DIR  = os.path.dirname(os.path.abspath(__file__))   # …/ui/
_PKG_DIR = os.path.dirname(_UI_DIR)                      # …/market_intelligence/
_ROOT    = os.path.dirname(_PKG_DIR)                     # …/intraday-intelligence/

# Insert ONLY the package parent (_ROOT).
# Do NOT insert _PKG_DIR — that would let Python find "core" and "nodes"
# as top-level packages, which breaks "from market_intelligence.core…".
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

# ── market_intelligence imports ───────────────────────────────────
# Import graph DIRECTLY — never via market_intelligence.core (its
# __init__ must NOT re-export graph, to avoid a circular import).
from market_intelligence.core.graph import run_pipeline    # noqa: E402
from market_intelligence.core.cache import (               # noqa: E402
    save_report, load_report, list_reports,
    delete_report, clear_all_reports, get_cache_stats,
)

# ── page config ─────────────────────────────────────────────────
st.set_page_config(
    page_title="Market Intelligence · NSE/BSE",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── CSS ──────────────────────────────────────────────────────────
st.markdown("""
<style>
/* Base */
[data-testid="stAppViewContainer"] { background:#0d0d14; color:#e2e8f0; }
[data-testid="stSidebar"]           { background:#111118; border-right:1px solid #1e1e2e; }
[data-testid="stSidebar"] label     { color:#94a3b8 !important; font-size:.85rem; }
.block-container { padding-top:.75rem; max-width:1400px; }
h1,h2,h3        { color:#e2e8f0 !important; }

/* Signal colours */
.sig-BULLISH { color:#22c55e; font-weight:700; }
.sig-BEARISH { color:#ef4444; font-weight:700; }
.sig-WATCH   { color:#f59e0b; font-weight:700; }
.sig-NEUTRAL { color:#64748b; font-weight:700; }

/* Cards */
.kpi-card {
  background:#161622; border:1px solid #1e1e30;
  border-radius:10px; padding:14px 16px;
  text-align:center; height:100%;
}
.kpi-label  { color:#64748b; font-size:.75rem; text-transform:uppercase; letter-spacing:.08em; }
.kpi-value  { font-size:1.5rem; font-weight:700; color:#e2e8f0; margin:4px 0 0; }
.kpi-sub    { font-size:.75rem; color:#475569; margin-top:2px; }

.news-card {
  background:#111118; border:1px solid #1e1e2e;
  border-radius:8px; padding:12px 14px; margin:5px 0;
  transition:border-color .15s;
}
.news-card:hover { border-color:#334155; }

.badge {
  display:inline-block; background:#1e1e2e;
  padding:2px 8px; border-radius:12px;
  font-size:.72rem; color:#64748b; margin:2px 3px 2px 0;
}
.badge-bull { background:#052e16; color:#4ade80; }
.badge-bear { background:#2c0a0a; color:#f87171; }
.badge-watch{ background:#2c1a00; color:#fbbf24; }

/* Progress */
.prog-row {
  display:flex; align-items:center; gap:10px;
  padding:5px 0; border-bottom:1px solid #1e1e2e; font-size:.85rem;
}
.prog-done   { color:#22c55e; }
.prog-running{ color:#f59e0b; }
.prog-wait   { color:#334155; }

/* Score bar */
.score-track {
  height:6px; background:#1e1e2e; border-radius:3px; overflow:hidden; margin-top:4px;
}
.score-fill-bull { height:100%; background:#22c55e; border-radius:3px; }
.score-fill-bear { height:100%; background:#ef4444; border-radius:3px; }

/* Ticker card */
.ticker-card {
  background:#111118; border:1px solid #1e1e2e;
  border-radius:10px; padding:14px;
}
.ticker-card:hover { border-color:#334155; }

/* Table-like news row */
.tbl-row {
  display:flex; gap:10px; align-items:flex-start;
  padding:8px 0; border-bottom:1px solid #1a1a28; font-size:.84rem;
}
.tbl-score { min-width:52px; font-weight:700; text-align:right; font-size:.9rem; }
.tbl-body  { flex:1; color:#cbd5e1; line-height:1.4; }
.tbl-meta  { min-width:110px; text-align:right; color:#475569; font-size:.75rem; }

/* Sidebar history */
.hist-item {
  padding:8px 10px; border-radius:6px; border:1px solid #1e1e2e;
  margin:4px 0; cursor:pointer; font-size:.82rem;
}
.hist-item:hover { background:#1a1a28; border-color:#334155; }
</style>
""", unsafe_allow_html=True)


# ── session state defaults ───────────────────────────────────────
for k, v in {
    "report":       None,
    "last_run":     None,
    "is_running":   False,
    "error":        None,
}.items():
    if k not in st.session_state:
        st.session_state[k] = v


# ── helpers ──────────────────────────────────────────────────────

SIGNAL_EMOJI = {"BULLISH": "🟢", "BEARISH": "🔴", "WATCH": "🟡", "NEUTRAL": "⚪"}

def _score_color(score: float) -> str:
    if score > 0.15:  return "#22c55e"
    if score < -0.15: return "#ef4444"
    return "#64748b"

def _score_badge_class(score: float) -> str:
    if score > 0.15:  return "badge-bull"
    if score < -0.15: return "badge-bear"
    return ""

def _score_bar(score: float) -> str:
    pct = int(abs(score) * 100)
    cls = "score-fill-bull" if score >= 0 else "score-fill-bear"
    return f'<div class="score-track"><div class="{cls}" style="width:{pct}%"></div></div>'

def _fmt_score(score: float) -> str:
    color = _score_color(score)
    return f'<span style="color:{color};font-weight:700">{score:+.3f}</span>'

def _render_news_row(item: dict):
    score  = item.get("final_score", 0)
    s_col  = _score_color(score)
    url    = item.get("url", "")
    link   = f'<a href="{url}" target="_blank" style="color:#60a5fa;font-size:.8rem;margin-left:6px">↗</a>' if url else ""
    reason = item.get("reason", "")
    reason_html = f'<div style="color:#475569;font-size:.77rem;margin-top:3px;font-style:italic">{reason}</div>' if reason else ""

    st.markdown(f"""
    <div class="tbl-row">
      <div class="tbl-score" style="color:{s_col}">{score:+.2f}</div>
      <div class="tbl-body">
        {item.get('title', '')} {link}
        <div style="margin-top:3px">
          <span class="badge">{item.get('source','')}</span>
          <span class="badge">{item.get('published','')}</span>
          <span class="badge">⏱ {item.get('freshness',0):.0%}</span>
        </div>
        {reason_html}
      </div>
    </div>
    """, unsafe_allow_html=True)


# ── SIDEBAR ──────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## Market Intelligence")
    st.caption("NSE/BSE · LangGraph · Ollama")
    st.divider()

    # Watchlist
    st.markdown("**Watchlist**")
    ticker_input = st.text_area(
        "One ticker per line",
        value="RELIANCE\nTCS\nINFY\nHDFCBANK\nICICIBANK\nSBI\nWIPRO\nHINDUNILVR",
        height=180,
        label_visibility="collapsed",
    )

    st.divider()

    # Source toggles
    with st.expander("⚙️ Data sources", expanded=False):
        src_nse  = st.checkbox("NSE RSS",              value=True)
        src_bse  = st.checkbox("BSE RSS",              value=True)
        src_et   = st.checkbox("ET / Mint RSS",        value=True)
        src_mc   = st.checkbox("Moneycontrol RSS",     value=True)
        src_gn   = st.checkbox("Google News",          value=True)
        src_yf   = st.checkbox("yfinance",             value=True)
        src_oc   = st.checkbox("NSE Option Chain",     value=True)
        src_np   = st.checkbox("nsepython",            value=True)
        src_ws   = st.checkbox("Web Search (2h macro)",value=True)

    st.divider()
    run_btn = st.button(
        "🚀  Run Intelligence Scan",
        use_container_width=True,
        type="primary",
        disabled=st.session_state.is_running,
    )

    if st.session_state.last_run:
        st.caption(f"Last scan: {st.session_state.last_run}")

    st.divider()

    # Report history from cache
    st.markdown("**Report history**")
    try:
        history = list_reports(limit=10)
        if not history:
            st.caption("No saved reports yet.")
        for entry in history:
            sig = SIGNAL_EMOJI.get(entry.get("signal", ""), "⚪")
            tickers_str = ", ".join(entry.get("tickers", [])[:4])
            if st.button(
                f"{sig} {entry['generated_at'][:16]}  ·  {tickers_str}",
                key=f"hist_{entry['id']}",
                use_container_width=True,
            ):
                loaded = load_report(entry["id"])
                if loaded:
                    st.session_state.report = loaded
                    st.rerun()

        stats = get_cache_stats()
        st.caption(f"{stats['report_count']} reports · {stats['total_size_kb']} KB")

        if history and st.button("🗑 Clear all reports", use_container_width=True):
            clear_all_reports()
            st.session_state.report = None
            st.rerun()
    except Exception as e:
        st.caption(f"Cache unavailable: {e}")


# ── RUN PIPELINE ─────────────────────────────────────────────────
if run_btn and not st.session_state.is_running:
    tickers = [t.strip().upper() for t in ticker_input.split("\n") if t.strip()]
    if not tickers:
        st.error("Enter at least one ticker symbol.")
    else:
        st.session_state.is_running = True
        st.session_state.report = None
        st.session_state.error  = None

        # ── Thread-safe progress: use plain dict, NOT st.session_state ──────
        # st.session_state cannot be accessed from background threads on Windows.
        # _prog is a plain dict written by the thread, read by the polling loop.
        _prog = {n: "pending" for n in [
            "nse_rss","bse_rss","et_mint_rss","moneycontrol_rss",
            "google_news","yfinance","nse_option","nsepython","web_search",
            "scoring","aggregation","report",
        ]}
        result_box = {}

        def _run():
            try:
                def cb(node, status):
                    _prog[node] = status  # plain dict write — safe from any thread

                result = run_pipeline(tickers, progress_callback=cb)
                result_box["result"] = result
            except Exception as ex:
                import traceback
                result_box["error"] = traceback.format_exc()

        t = threading.Thread(target=_run, daemon=True)
        t.start()

        node_labels = {
            "nse_rss":          "NSE RSS",
            "bse_rss":          "BSE RSS",
            "et_mint_rss":      "ET / Mint RSS",
            "moneycontrol_rss": "Moneycontrol RSS",
            "google_news":      "Google News",
            "yfinance":         "yfinance",
            "nse_option":       "NSE Option Chain",
            "nsepython":        "nsepython",
            "web_search":       "Web Search (2h)",
            "scoring":          "LLM Scoring",
            "aggregation":      "Signal Aggregation",
            "report":           "Report Generation",
        }

        prog_ph = st.empty()
        while t.is_alive():
            prog_rows = ""
            for node, label in node_labels.items():
                status = _prog.get(node, "pending")
                if status == "pending":
                    cls, icon = "prog-wait", "○"
                elif status.startswith("✓"):
                    cls, icon = "prog-done", "✓"
                else:
                    cls, icon = "prog-running", "◌"
                prog_rows += (
                    f'<div class="prog-row">'
                    f'<span class="{cls}">{icon}</span>'
                    f'<span>{label}</span>'
                    f'<span style="margin-left:auto;color:#475569;font-size:.78rem">'
                    f'{status if status != "pending" else ""}</span></div>'
                )

            prog_ph.markdown(
                f'''<div style="background:#111118;border:1px solid #1e1e2e;'''
                f'''border-radius:10px;padding:16px">'''
                f'''<div style="color:#94a3b8;font-weight:500;margin-bottom:10px">'''
                f'''⚙️ Pipeline running…</div>{prog_rows}</div>''',
                unsafe_allow_html=True,
            )
            time.sleep(0.6)

        prog_ph.empty()
        st.session_state.is_running = False

        if "error" in result_box:
            st.session_state.error = result_box["error"]
        elif "result" in result_box:
            st.session_state.report   = result_box["result"].get("report", {})
            st.session_state.last_run = datetime.now().strftime("%Y-%m-%d %H:%M")

        st.rerun()


# ── ERROR ────────────────────────────────────────────────────────
if st.session_state.error:
    st.error("Pipeline error — see traceback below")
    st.code(st.session_state.error)


# ── REPORT ───────────────────────────────────────────────────────
if st.session_state.report:
    report    = st.session_state.report
    overview  = report.get("market_overview", {})
    watchlist = report.get("watchlist_signals", {})
    gen_news  = report.get("general_news", [])

    # ── top KPI bar ──────────────────────────────────────────────
    signal     = overview.get("signal", "NEUTRAL")
    mkt_score  = overview.get("score", 0)
    nifty_pcr  = overview.get("nifty_pcr", "—")
    bnf_pcr    = overview.get("banknifty_pcr", "—")
    news_total = overview.get("total_news_items", 0)

    st.markdown(f"### {SIGNAL_EMOJI.get(signal,'')} Market Intelligence Report")
    st.caption(f"Generated: {report.get('generated_at','')}  ·  Cache: {report.get('cache_id','unsaved')}")

    c1,c2,c3,c4,c5 = st.columns(5)
    with c1:
        st.markdown(f"""<div class="kpi-card">
          <div class="kpi-label">Market signal</div>
          <div class="kpi-value sig-{signal}">{signal}</div>
        </div>""", unsafe_allow_html=True)
    with c2:
        bar = _score_bar(mkt_score)
        st.markdown(f"""<div class="kpi-card">
          <div class="kpi-label">Market score</div>
          <div class="kpi-value">{mkt_score:+.3f}</div>{bar}
        </div>""", unsafe_allow_html=True)
    with c3:
        oc_sig = overview.get("nifty_oc_sentiment","—")
        st.markdown(f"""<div class="kpi-card">
          <div class="kpi-label">NIFTY PCR</div>
          <div class="kpi-value">{nifty_pcr}</div>
          <div class="kpi-sub">{oc_sig}</div>
        </div>""", unsafe_allow_html=True)
    with c4:
        st.markdown(f"""<div class="kpi-card">
          <div class="kpi-label">BANKNIFTY PCR</div>
          <div class="kpi-value">{bnf_pcr}</div>
        </div>""", unsafe_allow_html=True)
    with c5:
        st.markdown(f"""<div class="kpi-card">
          <div class="kpi-label">News items (24h)</div>
          <div class="kpi-value">{news_total}</div>
        </div>""", unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    # ── tabs ──────────────────────────────────────────────────────
    tab_gen, tab_watch, tab_json = st.tabs([
        f"📰 General News ({len(gen_news)})",
        f"📊 Watchlist ({len(watchlist)} stocks)",
        "🔍 Raw JSON",
    ])

    # ── GENERAL NEWS TAB ─────────────────────────────────────────
    with tab_gen:
        st.markdown("#### General market news — last 24 h")
        st.caption("Macro events · regulatory · global indicators · web search (2 h window)")

        if not gen_news:
            st.info("No general news returned. Verify your internet connection and data source toggles.")
        else:
            # Quick filter
            filter_cols = st.columns([2,2,1])
            with filter_cols[0]:
                src_filter = st.selectbox(
                    "Source", ["All"] + sorted(set(i.get("source","") for i in gen_news)),
                    label_visibility="collapsed",
                )
            with filter_cols[1]:
                sig_filter = st.selectbox("Signal", ["All","Bullish","Bearish","Neutral"],
                                          label_visibility="collapsed")
            with filter_cols[2]:
                show_n = st.number_input("Show", min_value=5, max_value=100, value=30, step=5,
                                         label_visibility="collapsed")

            filtered = gen_news
            if src_filter != "All":
                filtered = [i for i in filtered if i.get("source") == src_filter]
            if sig_filter == "Bullish":
                filtered = [i for i in filtered if i.get("final_score",0) > 0.15]
            elif sig_filter == "Bearish":
                filtered = [i for i in filtered if i.get("final_score",0) < -0.15]
            elif sig_filter == "Neutral":
                filtered = [i for i in filtered if abs(i.get("final_score",0)) <= 0.15]

            filtered = sorted(filtered, key=lambda x: abs(x.get("final_score",0)), reverse=True)
            for item in filtered[:show_n]:
                _render_news_row(item)

    # ── WATCHLIST TAB ────────────────────────────────────────────
    with tab_watch:
        if not watchlist:
            st.info("No watchlist data. Add tickers in the sidebar and run a scan.")
        else:
            # Summary grid
            st.markdown("#### Quick view")
            cols_per_row = 4
            tlist = list(watchlist.keys())
            for i in range(0, len(tlist), cols_per_row):
                row = tlist[i:i+cols_per_row]
                for col, ticker in zip(st.columns(cols_per_row), row):
                    sig   = watchlist[ticker]
                    sv    = sig.get("signal","NEUTRAL")
                    sc    = sig.get("score",0)
                    cnt   = sig.get("news_count",0)
                    price = sig.get("price",{})
                    cp    = price.get("current_price","—")
                    pc    = price.get("previous_close")
                    chg   = ""
                    chg_c = "#64748b"
                    if cp and pc and cp != "—":
                        try:
                            pct = ((float(cp) - float(pc)) / float(pc)) * 100
                            chg = f"{'▲' if pct>=0 else '▼'} {pct:+.2f}%"
                            chg_c = "#22c55e" if pct >= 0 else "#ef4444"
                        except Exception:
                            pass

                    with col:
                        st.markdown(f"""
                        <div class="ticker-card">
                          <div style="display:flex;justify-content:space-between;align-items:center">
                            <span style="font-weight:700;font-size:1rem;color:#e2e8f0">{ticker}</span>
                            <span class="sig-{sv}" style="font-size:.9rem">{SIGNAL_EMOJI.get(sv,'')} {sv}</span>
                          </div>
                          <div style="margin-top:5px">
                            <span style="color:#94a3b8;font-size:.82rem">Score: </span>
                            <span style="color:{_score_color(sc)};font-weight:700">{sc:+.3f}</span>
                          </div>
                          {_score_bar(sc)}
                          <div style="margin-top:5px;font-size:.8rem;color:{chg_c}">{chg}</div>
                          <div style="font-size:.75rem;color:#475569;margin-top:2px">{cnt} news · ₹{cp}</div>
                        </div>
                        """, unsafe_allow_html=True)

            st.markdown("<br>", unsafe_allow_html=True)
            st.markdown("#### Detailed analysis")

            for ticker, sig in watchlist.items():
                sv    = sig.get("signal","NEUTRAL")
                sc    = sig.get("score",0)
                conf  = sig.get("confidence",0)
                summ  = sig.get("summary","")
                news  = sig.get("top_news",[])
                price = sig.get("price",{})
                opt   = sig.get("options",{})

                with st.expander(
                    f"{SIGNAL_EMOJI.get(sv,'')} **{ticker}**  ·  {sv}  ·  score {sc:+.3f}  ·  {len(news)} news",
                    expanded=False,
                ):
                    # Price strip
                    pc1,pc2,pc3,pc4,pc5,pc6 = st.columns(6)
                    pc1.metric("Price",      f"₹{price.get('current_price','—')}")
                    pc2.metric("Prev Close", f"₹{price.get('previous_close','—')}")
                    pc3.metric("52W High",   f"₹{price.get('52w_high','—')}")
                    pc4.metric("52W Low",    f"₹{price.get('52w_low','—')}")
                    pc5.metric("PCR",        opt.get("pcr","—"))
                    pc6.metric("OC Signal",  opt.get("sentiment","—"))

                    st.markdown(f"**Summary:** {summ}")
                    st.markdown(
                        f"**Confidence:** {conf:.0%}  ·  "
                        f"**Sector:** {price.get('sector','—')}  ·  "
                        f"**Industry:** {price.get('industry','—')}"
                    )
                    st.markdown("---")
                    st.markdown("**News (ranked by impact score):**")
                    for item in news:
                        _render_news_row(item)

    # ── RAW JSON TAB ─────────────────────────────────────────────
    with tab_json:
        st.markdown("#### Raw report JSON")
        st.json(report)
        blob = json.dumps(report, indent=2, default=str)
        fn   = f"mi_report_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
        st.download_button("⬇️  Download JSON", blob, fn, "application/json")

# ── LANDING ──────────────────────────────────────────────────────
else:
    if not st.session_state.is_running:
        st.markdown("""
        <div style="text-align:center;padding:80px 0 60px;color:#334155">
          <div style="font-size:4rem">📈</div>
          <h2 style="color:#64748b;font-weight:500;margin:16px 0 8px">
            NSE / BSE Market Intelligence
          </h2>
          <p style="color:#475569;max-width:520px;margin:0 auto">
            Configure your watchlist in the sidebar, then click
            <strong style="color:#94a3b8">Run Intelligence Scan</strong>.
            All 9 data sources are queried in parallel via LangGraph.
            News is scored by Ollama (qwen2.5-coder:3b) with a rule-based fallback,
            then aggregated into per-stock signals and a market overview.
          </p>
          <div style="display:flex;justify-content:center;flex-wrap:wrap;gap:8px;margin-top:24px">
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">NSE RSS · weight 0.90</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">BSE RSS · weight 0.90</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">NSE Option Chain · 0.85</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">nsepython · 0.80</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">ET / Mint RSS · 0.75</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">Moneycontrol RSS · 0.70</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">yfinance · 0.70</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">Google News · 0.65</span>
            <span style="background:#161622;border:1px solid #1e1e2e;padding:5px 12px;border-radius:20px;color:#64748b;font-size:.82rem">Web Search (2 h) · 0.60</span>
          </div>
        </div>
        """, unsafe_allow_html=True)
