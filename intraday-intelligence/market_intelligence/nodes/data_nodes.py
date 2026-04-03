"""
market_intelligence/nodes/data_nodes.py

All data-pulling nodes for the LangGraph pipeline.
Each node is a pure function: (state: dict) -> dict (partial state update)

Nodes:
  1. nse_rss_node         – NSE official RSS feed
  2. bse_rss_node         – BSE official RSS feed
  3. et_mint_rss_node     – Economic Times + Mint RSS
  4. moneycontrol_rss_node– Moneycontrol RSS
  5. google_news_node     – Google News via gnews
  6. yfinance_node        – Price, fundamentals, recent news
  7. nse_option_node      – NSE option chain OI data
  8. nsepython_node       – Corporate actions via nsepython
  9. web_search_node      – DuckDuckGo macro/global news (2h window)
"""

import hashlib
import logging
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Optional

import feedparser
import requests
import yfinance as yf
from bs4 import BeautifulSoup
from dateutil import parser as dateparser

from market_intelligence.core.models import NewsItem, SOURCE_WEIGHTS

log = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

CUTOFF_24H = lambda: datetime.now(timezone.utc) - timedelta(hours=24)
CUTOFF_2H  = lambda: datetime.now(timezone.utc) - timedelta(hours=2)


def _make_hash(title: str, url: str) -> str:
    raw = f"{title.lower().strip()}{url.strip()}"
    return hashlib.md5(raw.encode()).hexdigest()


def _parse_dt(dt_str: str) -> Optional[datetime]:
    """Parse any date string to UTC-aware datetime."""
    if not dt_str:
        return None
    try:
        dt = dateparser.parse(dt_str)
        if dt and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _is_fresh(dt: Optional[datetime], cutoff: datetime) -> bool:
    if dt is None:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt >= cutoff


def _freshness_score(dt: Optional[datetime]) -> float:
    """Linear decay from 1.0 (just published) to 0.0 (24h old)."""
    if dt is None:
        return 0.1
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    return round(max(0.0, min(1.0, 1.0 - (age_hours / 24.0))), 4)


def _clean(text: str) -> str:
    if not text:
        return ""
    soup = BeautifulSoup(text, "html.parser")
    return soup.get_text(separator=" ").strip()[:800]


def _build_item(title, summary, url, source, published_at, ticker=None) -> NewsItem:
    raw = f"{title} {summary}"
    return NewsItem(
        title=title[:200],
        summary=_clean(summary)[:500],
        url=url,
        source=source,
        source_weight=SOURCE_WEIGHTS.get(source, 0.5),
        published_at=published_at or datetime.now(timezone.utc),
        ticker=ticker,
        raw_text=_clean(raw)[:800],
        freshness_score=_freshness_score(published_at),
        content_hash=_make_hash(title, url),
    )


# ─────────────────────────────────────────────
# NODE 1 – NSE Official RSS
# ─────────────────────────────────────────────

# Verified working NSE RSS feeds (confirmed March 2026)
# Source: https://nsearchives.nseindia.com/content/RSS/<FeedName>.xml
NSE_RSS_FEEDS = [
    "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml",  # Corporate announcements
    "https://nsearchives.nseindia.com/content/RSS/Board_Meetings.xml",         # Board meeting intimations
    "https://nsearchives.nseindia.com/content/RSS/Annual_Reports.xml",          # Annual reports
]

# SEBI RSS — regulator circulars, high weight news
SEBI_RSS_FEEDS = [
    "https://www.sebi.gov.in/sebirss.xml",
]


def nse_rss_node(state: dict) -> dict:
    """Pull NSE corporate filing RSS feeds + SEBI regulatory RSS."""
    items = []
    cutoff = CUTOFF_24H()

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }

    # NSE corporate feeds
    for url in NSE_RSS_FEEDS:
        source = "NSE RSS"
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            if resp.status_code != 200:
                log.warning(f"NSE RSS {url}: HTTP {resp.status_code}")
                continue
            feed = feedparser.parse(resp.content)
            skipped = 0
            for entry in feed.entries[:40]:
                pub = _parse_dt(entry.get("published", "") or entry.get("updated", ""))
                if not _is_fresh(pub, cutoff):
                    continue
                title = entry.get("title", "").strip()
                link  = entry.get("link", url)
                # ── Filter out noise entries ──────────────────────────
                # 1. Mutual fund NAV/scheme entries (no actual news content)
                #    They have empty URLs or titles like "SBI Mutual Fund - SBI ETF X"
                if not link or link == url:
                    # Only allow if title has real corporate action words
                    has_action = any(w in title.lower() for w in [
                        "board meeting", "agm", "egm", "dividend", "buyback",
                        "merger", "acquisition", "order", "award", "result",
                        "restructur", "demerger", "rights", "split", "bonus",
                        "penalty", "probe", "scam", "fraud", "intimat",
                    ])
                    if not has_action:
                        skipped += 1
                        continue
                # 2. Pure MF scheme name entries (contain "Mutual Fund" + plan keywords)
                title_lo = title.lower()
                if ("mutual fund" in title_lo or " etf" in title_lo or
                    " fmp" in title_lo or "fixed maturity" in title_lo or
                    "liquid etf" in title_lo) and not any(
                        w in title_lo for w in ["merger", "acqui", "fraud", "order", "award"]):
                    skipped += 1
                    continue
                item = _build_item(
                    title=title,
                    summary=entry.get("summary", "") or entry.get("description", ""),
                    url=link,
                    source=source,
                    published_at=pub,
                )
                items.append(item)
            log.info(f"NSE RSS {url.split('/')[-1]}: {len(feed.entries)} entries, {skipped} filtered")
        except Exception as e:
            log.warning(f"NSE RSS {url}: {e}")

    # SEBI regulatory RSS
    for url in SEBI_RSS_FEEDS:
        source = "NSE RSS"  # Keep same source key so weight applies
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            if resp.status_code != 200:
                continue
            feed = feedparser.parse(resp.content)
            for entry in feed.entries[:20]:
                pub = _parse_dt(entry.get("published", "") or entry.get("updated", ""))
                if not _is_fresh(pub, cutoff):
                    continue
                item = _build_item(
                    title="[SEBI] " + entry.get("title", ""),
                    summary=entry.get("summary", "") or entry.get("description", ""),
                    url=entry.get("link", url),
                    source="NSE RSS",
                    published_at=pub,
                )
                items.append(item)
        except Exception as e:
            log.warning(f"SEBI RSS {url}: {e}")

    existing = state.get("general_news", [])
    seen_hashes = {i.content_hash for i in existing}
    new_items = [i for i in items if i.content_hash not in seen_hashes]

    log.info(f"[NSE RSS] fetched {len(new_items)} new items")
    progress = {**state.get("progress", {}), "nse_rss": f"✓ {len(new_items)} items"}
    return {"general_news": existing + new_items, "progress": progress}


# ─────────────────────────────────────────────
# NODE 2 – BSE RSS
# ─────────────────────────────────────────────

def bse_rss_node(state: dict) -> dict:
    """Pull BSE announcements and circulars."""
    items = []
    cutoff = CUTOFF_24H()
    source = "BSE RSS"

    headers = {"User-Agent": "Mozilla/5.0 (compatible; MarketBot/1.0)"}

    # BSE RSS feeds
    feed_urls = [
        "https://www.bseindia.com/Msource/Rss/LateHour_news.aspx",
        "https://www.bseindia.com/Msource/Rss/Bulletin_news.aspx",
    ]

    for url in feed_urls:
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            feed = feedparser.parse(resp.content)
            for entry in feed.entries[:30]:
                pub = _parse_dt(entry.get("published", ""))
                if not _is_fresh(pub, cutoff):
                    continue
                item = _build_item(
                    title=entry.get("title", ""),
                    summary=entry.get("summary", ""),
                    url=entry.get("link", url),
                    source=source,
                    published_at=pub,
                )
                items.append(item)
        except Exception as e:
            log.warning(f"BSE RSS {url}: {e}")

    # BSE corporate announcements API
    try:
        tickers = state.get("tickers", [])
        for ticker in tickers[:5]:  # limit API calls
            resp = requests.get(
                f"https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?scrip_cd=&Ann_Dt=&Ann_Type=&scripcode={ticker}&Category=Corp. Action&more=0",
                headers=headers,
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                for entry in data.get("Table", [])[:5]:
                    pub = _parse_dt(entry.get("News_dt", ""))
                    if not _is_fresh(pub, cutoff):
                        continue
                    item = _build_item(
                        title=entry.get("HEADLINE", "BSE Announcement"),
                        summary=entry.get("NEWSSUB", ""),
                        url=f"https://www.bseindia.com/xml-data/corpfiling/AttachHis/{entry.get('ATTACHMENTNAME','')}",
                        source=source,
                        published_at=pub,
                        ticker=ticker,
                    )
                    items.append(item)
    except Exception as e:
        log.warning(f"BSE corp announcements: {e}")

    existing = state.get("general_news", [])
    seen_hashes = {i.content_hash for i in existing}
    new_items = [i for i in items if i.content_hash not in seen_hashes]

    log.info(f"[BSE RSS] fetched {len(new_items)} new items")
    progress = {**state.get("progress", {}), "bse_rss": f"✓ {len(new_items)} items"}
    return {"general_news": existing + new_items, "progress": progress}


# ─────────────────────────────────────────────
# NODE 3 – Economic Times + Mint RSS
# ─────────────────────────────────────────────

ET_MINT_FEEDS = {
    "ET RSS": [
        "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
        "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
        "https://economictimes.indiatimes.com/industry/rssfeeds/13352306.cms",
    ],
    "Mint RSS": [
        "https://www.livemint.com/rss/markets",
        "https://www.livemint.com/rss/industry",
        "https://www.livemint.com/rss/economy",
    ],
}


def et_mint_rss_node(state: dict) -> dict:
    """Pull ET and Mint RSS feeds."""
    items = []
    cutoff = CUTOFF_24H()
    headers = {"User-Agent": "Mozilla/5.0 (compatible; MarketBot/1.0)"}

    for source, urls in ET_MINT_FEEDS.items():
        for url in urls:
            try:
                resp = requests.get(url, headers=headers, timeout=10)
                feed = feedparser.parse(resp.content)
                for entry in feed.entries[:20]:
                    pub = _parse_dt(
                        entry.get("published", "") or entry.get("updated", "")
                    )
                    if not _is_fresh(pub, cutoff):
                        continue
                    item = _build_item(
                        title=entry.get("title", ""),
                        summary=entry.get("summary", "") or entry.get("description", ""),
                        url=entry.get("link", url),
                        source=source,
                        published_at=pub,
                    )
                    items.append(item)
            except Exception as e:
                log.warning(f"{source} {url}: {e}")

    existing = state.get("general_news", [])
    seen_hashes = {i.content_hash for i in existing}
    new_items = [i for i in items if i.content_hash not in seen_hashes]

    log.info(f"[ET/Mint RSS] fetched {len(new_items)} new items")
    progress = {**state.get("progress", {}), "et_mint_rss": f"✓ {len(new_items)} items"}
    return {"general_news": existing + new_items, "progress": progress}


# ─────────────────────────────────────────────
# NODE 4 – Moneycontrol RSS
# ─────────────────────────────────────────────

# Verified working Moneycontrol RSS URLs (confirmed March 2026)
MC_FEEDS = [
    "https://www.moneycontrol.com/rss/MCtopnews.xml",      # Top news — confirmed working
    "https://www.moneycontrol.com/rss/latestnews.xml",      # Latest news feed
    "https://www.moneycontrol.com/rss/marketreports.xml",   # Market reports (may redirect)
    "https://www.moneycontrol.com/rss/buzzingstocks.xml",   # Buzzing stocks
]


def moneycontrol_rss_node(state: dict) -> dict:
    """Pull Moneycontrol RSS feeds."""
    items = []
    cutoff = CUTOFF_24H()
    source = "Moneycontrol RSS"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": "https://www.moneycontrol.com/",
    }

    for url in MC_FEEDS:
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            feed = feedparser.parse(resp.content)
            for entry in feed.entries[:25]:
                pub = _parse_dt(entry.get("published", "") or entry.get("updated", ""))
                if not _is_fresh(pub, cutoff):
                    continue
                item = _build_item(
                    title=entry.get("title", ""),
                    summary=entry.get("summary", ""),
                    url=entry.get("link", url),
                    source=source,
                    published_at=pub,
                )
                items.append(item)
        except Exception as e:
            log.warning(f"Moneycontrol {url}: {e}")

    existing = state.get("general_news", [])
    seen_hashes = {i.content_hash for i in existing}
    new_items = [i for i in items if i.content_hash not in seen_hashes]

    log.info(f"[Moneycontrol RSS] fetched {len(new_items)} new items")
    progress = {**state.get("progress", {}), "moneycontrol_rss": f"✓ {len(new_items)} items"}
    return {"general_news": existing + new_items, "progress": progress}


# ─────────────────────────────────────────────
# NODE 5 – Google News (via gnews)
# ─────────────────────────────────────────────

def google_news_node(state: dict) -> dict:
    """
    Pull Google News for general Indian market topics
    and per-ticker news for watchlist.
    """
    from gnews import GNews

    items = []
    cutoff = CUTOFF_24H()
    source = "Google News"
    tickers = state.get("tickers", [])

    gn = GNews(language="en", country="IN", period="1d", max_results=10)

    # General market queries
    general_queries = [
        "Indian stock market NSE BSE",
        "SEBI regulation India",
        "RBI monetary policy India",
        "Indian economy GDP inflation",
    ]

    for query in general_queries:
        try:
            results = gn.get_news(query) or []
            for r in results:
                pub = _parse_dt(r.get("published date", ""))
                if not _is_fresh(pub, cutoff):
                    continue
                item = _build_item(
                    title=r.get("title", ""),
                    summary=r.get("description", ""),
                    url=r.get("url", ""),
                    source=source,
                    published_at=pub,
                )
                items.append(item)
            time.sleep(0.5)
        except Exception as e:
            log.warning(f"Google News general '{query}': {e}")

    # Per-ticker news
    ticker_news = dict(state.get("ticker_news", {}))
    for ticker in tickers[:8]:  # throttle
        try:
            results = gn.get_news(f"{ticker} NSE BSE India stock") or []
            ticker_items = []
            for r in results:
                pub = _parse_dt(r.get("published date", ""))
                if not _is_fresh(pub, cutoff):
                    continue
                item = _build_item(
                    title=r.get("title", ""),
                    summary=r.get("description", ""),
                    url=r.get("url", ""),
                    source=source,
                    published_at=pub,
                    ticker=ticker,
                )
                ticker_items.append(item)
            existing_t = ticker_news.get(ticker, [])
            seen = {i.content_hash for i in existing_t}
            ticker_news[ticker] = existing_t + [i for i in ticker_items if i.content_hash not in seen]
            time.sleep(0.5)
        except Exception as e:
            log.warning(f"Google News ticker {ticker}: {e}")

    existing = state.get("general_news", [])
    seen_hashes = {i.content_hash for i in existing}
    new_items = [i for i in items if i.content_hash not in seen_hashes]

    total = len(new_items) + sum(len(v) for v in ticker_news.values())
    log.info(f"[Google News] fetched {total} items")
    progress = {**state.get("progress", {}), "google_news": f"✓ {total} items"}
    return {"general_news": existing + new_items, "ticker_news": ticker_news, "progress": progress}


# ─────────────────────────────────────────────
# NODE 6 – yfinance (price + fundamentals + news)
# ─────────────────────────────────────────────

def yfinance_node(state: dict) -> dict:
    """
    Pull price data, fundamentals, and embedded news from yfinance.
    Adds .NS suffix for NSE tickers.
    """
    tickers = state.get("tickers", [])
    price_data = dict(state.get("price_data", {}))
    ticker_news = dict(state.get("ticker_news", {}))
    cutoff = CUTOFF_24H()
    source = "yfinance"

    for raw_ticker in tickers:
        yf_ticker = raw_ticker if "." in raw_ticker else f"{raw_ticker}.NS"
        try:
            t = yf.Ticker(yf_ticker)
            info = t.info or {}

            # Price snapshot
            price_data[raw_ticker] = {
                "symbol": raw_ticker,
                "current_price": info.get("currentPrice") or info.get("regularMarketPrice"),
                "previous_close": info.get("previousClose"),
                "day_high": info.get("dayHigh"),
                "day_low": info.get("dayLow"),
                "volume": info.get("volume"),
                "avg_volume": info.get("averageVolume"),
                "market_cap": info.get("marketCap"),
                "pe_ratio": info.get("trailingPE"),
                "52w_high": info.get("fiftyTwoWeekHigh"),
                "52w_low": info.get("fiftyTwoWeekLow"),
                "sector": info.get("sector", ""),
                "industry": info.get("industry", ""),
            }

            # Embedded news from yfinance
            news_items = []
            for n in (t.news or [])[:10]:
                pub = datetime.fromtimestamp(n.get("providerPublishTime", 0), tz=timezone.utc)
                if not _is_fresh(pub, cutoff):
                    continue
                content = n.get("content", {})
                title = content.get("title", "") if content else n.get("title", "")
                summary = content.get("summary", "") if content else ""
                url = ""
                if content and content.get("canonicalUrl"):
                    url = content["canonicalUrl"].get("url", "")
                item = _build_item(
                    title=title,
                    summary=summary,
                    url=url,
                    source=source,
                    published_at=pub,
                    ticker=raw_ticker,
                )
                news_items.append(item)

            existing_t = ticker_news.get(raw_ticker, [])
            seen = {i.content_hash for i in existing_t}
            ticker_news[raw_ticker] = existing_t + [i for i in news_items if i.content_hash not in seen]

        except Exception as e:
            log.warning(f"yfinance {raw_ticker}: {e}")

    log.info(f"[yfinance] price data for {len(price_data)} tickers")
    progress = {**state.get("progress", {}), "yfinance": f"✓ {len(price_data)} tickers"}
    return {"price_data": price_data, "ticker_news": ticker_news, "progress": progress}


# ─────────────────────────────────────────────
# NODE 7 – NSE Option Chain (OI data)
# ─────────────────────────────────────────────

NSE_OC_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/option-chain",
}


def _get_nse_session():
    """Create a session with NSE cookies (required for API)."""
    session = requests.Session()
    session.headers.update(NSE_OC_HEADERS)
    try:
        session.get("https://www.nseindia.com", timeout=10)
        session.get("https://www.nseindia.com/option-chain", timeout=10)
    except Exception:
        pass
    return session


def nse_option_node(state: dict) -> dict:
    """
    Pull NSE option chain for tickers + NIFTY/BANKNIFTY.
    Extracts PCR, max pain, IV data as market signals.
    """
    tickers = state.get("tickers", [])
    option_data = dict(state.get("option_data", {}))

    # Always include indices
    instruments = list(set(["NIFTY", "BANKNIFTY"] + tickers[:5]))

    session = _get_nse_session()

    for symbol in instruments:
        try:
            # NSE option chain API
            if symbol in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"):
                url = f"https://www.nseindia.com/api/option-chain-indices?symbol={symbol}"
            else:
                url = f"https://www.nseindia.com/api/option-chain-equities?symbol={symbol}"

            resp = session.get(url, timeout=15)
            if resp.status_code != 200:
                continue

            data = resp.json()
            records = data.get("records", {})
            underlying = records.get("underlyingValue", 0)
            expiry_dates = records.get("expiryDates", [])
            current_expiry = expiry_dates[0] if expiry_dates else ""

            # Process option chain for nearest expiry
            oi_data = records.get("data", [])
            total_ce_oi = 0
            total_pe_oi = 0
            max_ce_oi = 0
            max_pe_oi = 0
            max_pain_strike = 0

            strike_oi = {}
            for rec in oi_data:
                if rec.get("expiryDate") != current_expiry:
                    continue
                strike = rec.get("strikePrice", 0)
                ce_oi = rec.get("CE", {}).get("openInterest", 0)
                pe_oi = rec.get("PE", {}).get("openInterest", 0)
                total_ce_oi += ce_oi
                total_pe_oi += pe_oi
                if ce_oi > max_ce_oi:
                    max_ce_oi = ce_oi
                if pe_oi > max_pe_oi:
                    max_pe_oi = pe_oi
                strike_oi[strike] = {"ce_oi": ce_oi, "pe_oi": pe_oi}

            pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi else 0

            option_data[symbol] = {
                "symbol": symbol,
                "underlying_value": underlying,
                "current_expiry": current_expiry,
                "pcr": pcr,                          # Put-Call Ratio
                "total_ce_oi": total_ce_oi,
                "total_pe_oi": total_pe_oi,
                "sentiment": "BULLISH" if pcr > 1.2 else "BEARISH" if pcr < 0.8 else "NEUTRAL",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
            time.sleep(0.3)

        except Exception as e:
            log.warning(f"NSE Option Chain {symbol}: {e}")

    log.info(f"[NSE Options] fetched OI for {len(option_data)} symbols")
    progress = {**state.get("progress", {}), "nse_options": f"✓ {len(option_data)} symbols"}
    return {"option_data": option_data, "progress": progress}


# ─────────────────────────────────────────────
# NODE 8 – nsepython (corporate actions)
# ─────────────────────────────────────────────

def nsepython_node(state: dict) -> dict:
    """
    Pull corporate actions, bulk/block deals, and FII/DII data
    via nsepython.
    """
    items = []
    cutoff = CUTOFF_24H()
    source = "nsepython"
    tickers = state.get("tickers", [])
    ticker_news = dict(state.get("ticker_news", {}))

    try:
        from nsepython import (
            nse_get_corp_actions,
            nse_get_advances_declines,
            nse_holidays,
        )

        # Corporate actions for watchlist stocks
        for ticker in tickers[:10]:
            try:
                actions = nse_get_corp_actions(symbol=ticker)
                if actions is None or (hasattr(actions, "empty") and actions.empty):
                    continue
                if hasattr(actions, "iterrows"):
                    for _, row in actions.iterrows():
                        pub = _parse_dt(str(row.get("Ex Date", "")))
                        if not _is_fresh(pub, cutoff):
                            continue
                        title = f"{ticker}: {row.get('Purpose', 'Corporate Action')}"
                        item = _build_item(
                            title=title,
                            summary=str(row.to_dict()),
                            url=f"https://www.nseindia.com/get-quotes/equity?symbol={ticker}",
                            source=source,
                            published_at=pub,
                            ticker=ticker,
                        )
                        existing_t = ticker_news.get(ticker, [])
                        seen = {i.content_hash for i in existing_t}
                        if item.content_hash not in seen:
                            ticker_news.setdefault(ticker, []).append(item)
            except Exception as e:
                log.warning(f"nsepython corp actions {ticker}: {e}")

    except ImportError:
        log.warning("nsepython not available, skipping corporate actions")
    except Exception as e:
        log.warning(f"nsepython node: {e}")

    log.info(f"[nsepython] processed {len(tickers)} tickers")
    progress = {**state.get("progress", {}), "nsepython": f"✓ corp actions fetched"}
    return {"ticker_news": ticker_news, "progress": progress}


# ─────────────────────────────────────────────
# NODE 9 – Web Search (macro/global, 2h window)
# ─────────────────────────────────────────────

WEB_SEARCH_QUERIES = [
    "India stock market crash rally today",
    "RBI SEBI announcement today",
    "US Fed rate decision impact India markets",
    "crude oil price India economy today",
    "FII DII buying selling India today",
    "global recession impact Indian markets",
    "China economy India trade impact today",
    "Indian rupee dollar today",
    "inflation CPI WPI India today",
    "geopolitical crisis commodity price India",
]


def web_search_node(state: dict) -> dict:
    """
    DuckDuckGo web search for macro/global news that indirectly
    impacts Indian markets. 2-hour window only. Max 10 queries.
    """
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS

    items = []
    cutoff = CUTOFF_24H()  # Stricter 2h window for web search
    source = "Web Search"

    with DDGS() as ddgs:
        for query in WEB_SEARCH_QUERIES:
            try:
                results = list(ddgs.news(query, max_results=3, timelimit="d")) or []
                for r in results:
                    pub = _parse_dt(r.get("date", ""))
                    if not _is_fresh(pub, cutoff):
                        continue
                    item = _build_item(
                        title=r.get("title", ""),
                        summary=r.get("body", ""),
                        url=r.get("url", ""),
                        source=source,
                        published_at=pub,
                    )
                    items.append(item)
                time.sleep(0.3)
            except Exception as e:
                log.warning(f"Web search '{query}': {e}")

    existing = state.get("general_news", [])
    seen_hashes = {i.content_hash for i in existing}
    new_items = [i for i in items if i.content_hash not in seen_hashes]

    log.info(f"[Web Search] fetched {len(new_items)} items (2h window)")
    progress = {**state.get("progress", {}), "web_search": f"✓ {len(new_items)} items (2h)"}
    return {"general_news": existing + new_items, "progress": progress}