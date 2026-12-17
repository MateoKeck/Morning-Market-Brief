#!/usr/bin/env python3
"""Morning Market Brief.

Pulls pre-market futures, Treasury yields, the VIX, semiconductor stocks and the
morning's headlines, then writes a one-page brief (HTML, Markdown and JSON).

Standard library only, so there is nothing to install:

    python3 brief.py            build the brief and write the files
    python3 brief.py --print    build it and only print it
    python3 brief.py --check    also show which data sources answered
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import email.utils
import html
import io
import json
import os
import re
import smtplib
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
PACIFIC = ZoneInfo("America/Los_Angeles")
EASTERN = ZoneInfo("America/New_York")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/17.4 Safari/605.1.15")


def load_watchlist() -> list[tuple[str, str]]:
    """The semiconductor names to follow. Edit watchlist.json to change them."""
    default = [("NVIDIA", "NVDA"), ("AMD", "AMD"), ("TSMC", "TSM"),
               ("Intel", "INTC"), ("Broadcom", "AVGO"), ("Qualcomm", "QCOM")]
    try:
        rows = json.loads((ROOT / "watchlist.json").read_text(encoding="utf8"))["semiconductors"]
        return [(r["name"], r["ticker"].upper()) for r in rows] or default
    except (OSError, ValueError, KeyError, TypeError):
        return default


# name, Yahoo symbol, CNBC symbol (the second source, used when Yahoo does not answer)
FUTURES = [("S&P 500 futures", "ES=F", "@SP.1"), ("Nasdaq 100 futures", "NQ=F", "@ND.1"),
           ("Dow futures", "YM=F", "@DJ.1"), ("Russell 2000 futures", "RTY=F", "@RTY.1")]
INDEXES = [("S&P 500", "^GSPC", ".SPX"), ("Nasdaq Composite", "^IXIC", ".IXIC"),
           ("Dow Industrials", "^DJI", ".DJI"), ("Russell 2000", "^RUT", ".RUT")]
CROSS = [("US dollar index", "DX-Y.NYB", ".DXY"), ("Crude oil (WTI)", "CL=F", "@CL.1"),
         ("Gold", "GC=F", "@GC.1"), ("Bitcoin", "BTC-USD", "BTC.CM=")]
CHIP_TICKERS = {"NVDA", "AMD", "TSM", "INTC", "AVGO", "QCOM", "MU", "ASML", "AMAT", "LRCX", "KLAC", "TXN", "ADI", "MRVL",
                "ON", "NXPI", "MCHP", "ARM", "SMCI", "WDC", "STX", "GFS", "MPWR", "SWKS", "QRVO", "TER"}
FRED_INDEX = {"^GSPC": "SP500", "^IXIC": "NASDAQCOM", "^DJI": "DJIA"}   # daily closes for the index charts
OPTIONAL = {"Russell 2000 futures", "Bitcoin"}   # left off the page when no source has them
VIX = ("VIX", "^VIX", ".VIX")
SOX = ("PHLX Semiconductor index", "^SOX", ".SOX")
SEMIS = load_watchlist()
# name, short label, Treasury.gov column, CNBC symbol, Yahoo symbol, FRED series
RATES = [("2-year Treasury", "2Y", "2 Yr", "US2Y", None, "DGS2"),
         ("5-year Treasury", "5Y", "5 Yr", "US5Y", "^FVX", "DGS5"),
         ("10-year Treasury", "10Y", "10 Yr", "US10Y", "^TNX", "DGS10"),
         ("30-year Treasury", "30Y", "30 Yr", "US30Y", "^TYX", "DGS30")]
CURVE = [("3M", "3 Mo"), ("1Y", "1 Yr"), ("2Y", "2 Yr"), ("5Y", "5 Yr"), ("10Y", "10 Yr"), ("30Y", "30 Yr")]
CHIP_WORDS = ["nvidia", "amd", "advanced micro", "tsmc", "taiwan semi", "intel", "broadcom", "qualcomm",
              "semiconductor", "chipmaker", "chip stock", "chips", "micron", "asml", "foundry"]
MARKET_WORDS = ["stock", "wall street", "s&p", "nasdaq", "dow", "futures", "fed", "treasury", "yield", "inflation", "rate",
                "earnings", "market", "shares", "equities", "bond", "oil", "dollar", "tariff", "jobs", "economy", "rally", "selloff", "investors"]
SKIP_TITLE = re.compile(r"^(i|my|we|our|should i|can i|how i)\b|should you buy|could be worth|history suggests|prediction|"
                        r"millionaire|jim cramer|\b(ftse|sensex|nifty|asx|tsx|dax)\b|\bstocks? to (buy|watch|sell)\b|\$\d[\d,]* investment|here.s (why|how)|affair", re.I)
SKIP_SOURCE = re.compile(r"motley fool|benzinga|insider monkey|24/7 wall|zacks|tipranks|seeking alpha|investorplace|marketbeat|"
                         r"simply wall|gurufocus|stocktwits|thestreet|investing\.com|finbold|ad hoc news", re.I)
TOP_SOURCE = re.compile(r"reuters|bloomberg|cnbc|wall street journal|wsj|barron|financial times|marketwatch|associated press|ap news|"
                        r"nikkei|new york times|investor.s business daily|axios|the information|fortune|techcrunch|the verge|digitimes|"
                        r"ee times|tom.s hardware|ars technica|south china morning post|semafor|yahoo finance|the economist", re.I)
# Ranking the top stories. A story about the US stock market scores 2. A macro story (the Fed, yields, inflation,
# earnings) or a story about another country's stock market scores 1. Anything else scores 0.
# Whole words only, so "Fed:" and "Fed's" count and "FedEx" does not. "S&P Global" is the company, not the index.
# "US" must be in capitals, so "tell us which stocks" does not count. A place name marks an overseas story only when
# it describes the market ("Asian stocks", "stocks in Europe"), not when it is the news ("stocks slide as China ...").
# This is a keyword ranking, so it orders the five stories shown; it does not decide which stories qualify.
_US = r"(?-i:U\.?S\.?)"
_PLACE = r"(asian?|europe(an)?|chin(a|ese)|japan(ese)?|india(n)?|hong kong|uk|british|german(y)?|korean?|emerging)"
_EQUITY = r"(stocks?|shares|equities)"
US_WORDS = re.compile(rf"\b(wall street|s&p(?! global)|nasdaq|dow|{_US} markets?|{_US}( [\w-]+){{0,2}} {_EQUITY})\b", re.I)
ABROAD_WORDS = re.compile(rf"\b{_PLACE}('s)? markets?\b|\b{_PLACE}('s)?( [\w-]+){{0,2}} {_EQUITY}\b|"
                          rf"\b({_EQUITY}|markets?) (in|across) {_PLACE}\b", re.I)
STOCK_WORDS = re.compile(r"\b(stocks?|equities)\b", re.I)
MACRO_WORDS = re.compile(r"\b(fed|treasury|yields?|inflation|earnings)\b", re.I)
GOOGLE = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
STORY_FEEDS = ["https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
               "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
               "https://www.cnbc.com/id/100003114/device/rss/rss.html",
               "https://www.cnbc.com/id/20910258/device/rss/rss.html",
               GOOGLE.format(q=urllib.parse.quote("stock market Wall Street futures when:12h"))]
CHIP_FEEDS = [GOOGLE.format(q=urllib.parse.quote("(Nvidia OR AMD OR TSMC OR Intel OR Broadcom OR Qualcomm OR semiconductor) when:1d")),
              GOOGLE.format(q=urllib.parse.quote("semiconductor chip stocks when:1d")),
              "https://feeds.finance.yahoo.com/rss/2.0/headline?s=" + ",".join(t for _, t in SEMIS) + "&region=US&lang=en-US"]


# ---------------------------------------------------------------- fetching

def fetch(url: str, timeout: int = 12, tries: int = 2) -> str:
    """GET a URL as text. Raises RuntimeError with a short reason after the last try."""
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as err:  # network errors come in many types; all mean "try the next source"
            last = err
            if attempt + 1 < tries:
                time.sleep(1.5)
    raise RuntimeError(f"{type(last).__name__}: {str(last)[:110]}")


def get(parse, url: str, label: str, log: list, **kw):
    """Fetch and parse one source. Returns None on any failure and writes one line to the log."""
    try:
        body = fetch(url)
    except Exception as err:
        log.append(f"FAIL  {label}: {err}")
        return None
    try:
        out = parse(body, **kw)
    except Exception as err:
        log.append(f"PARSE {label}: {type(err).__name__} {str(err)[:80]} | starts {body[:160]!r}")
        return None
    log.append(f"ok    {label}" + (f" ({len(out)})" if isinstance(out, (list, dict)) else ""))
    return out


def num(value) -> float | None:
    """'4.895%', '+1,234.5', '$3.1B' -> float. Anything unreadable -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("%", "").replace("+", "").replace("$", "")
    if text.upper() in ("UNCH", "UNCH."):
        return 0.0
    try:
        return float(text)
    except ValueError:
        return None


# ---------------------------------------------------------------- parsers (pure functions, tested offline)

def _bars(res: dict) -> list[tuple[int, float]]:
    stamps = res.get("timestamp") or []
    closes = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    return [(t, c) for t, c in zip(stamps, closes) if c is not None]


def parse_yahoo_daily(text: str) -> dict:
    """Yahoo chart API with daily bars -> last price, previous close, time, and recent closes for a sparkline."""
    res = json.loads(text)["chart"]["result"][0]
    meta, bars = res.get("meta", {}), _bars(res)
    last = num(meta.get("regularMarketPrice"))
    if last is None and bars:
        last = bars[-1][1]
    if last is None:
        raise ValueError("no price in response")
    when = meta.get("regularMarketTime") or (bars[-1][0] if bars else None)
    prev = None
    if bars:
        zone = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
        day = lambda t: dt.datetime.fromtimestamp(t, zone).date()
        if when and day(bars[-1][0]) >= day(when):   # the last bar is today's, still forming
            prev = bars[-2][1] if len(bars) > 1 else None
        else:
            prev = bars[-1][1]
    if prev is None:
        prev = num(meta.get("previousClose")) or num(meta.get("chartPreviousClose"))
    closes = [round(c, 4) for _, c in bars][-22:]
    if closes and abs(closes[-1] - last) > 1e-9:
        closes.append(round(last, 4))
    return {"last": last, "prev": prev, "time": when, "closes": closes}


def parse_yahoo_extended(text: str) -> dict | None:
    """Yahoo chart API with 5-minute bars and includePrePost -> the latest pre-market or after-hours trade."""
    res = json.loads(text)["chart"]["result"][0]
    meta, bars = res.get("meta", {}), _bars(res)
    regular, regular_time = num(meta.get("regularMarketPrice")), meta.get("regularMarketTime")
    if not bars or not regular or not regular_time:
        return None
    when, price = bars[-1]
    if when <= regular_time + 60:   # nothing has traded since the regular session's last price
        return None
    zone = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    day = lambda t: dt.datetime.fromtimestamp(t, zone).date()
    label = "pre-market" if day(when) > day(regular_time) else "after hours"
    return {"price": price, "pct": (price / regular - 1) * 100, "label": label, "time": when}


def parse_cnbc(text: str) -> dict:
    """CNBC quote service -> {symbol: {last, prev, change, pct, extended}}."""
    quotes = (json.loads(text).get("FormattedQuoteResult") or {}).get("FormattedQuote") or []
    if isinstance(quotes, dict):
        quotes = [quotes]
    out = {}
    for q in quotes:
        last, change, pct = num(q.get("last")), num(q.get("change")), num(q.get("change_pct"))
        if last is None:
            continue
        prev = last - change if change is not None else num(q.get("previous_day_closing"))
        if pct is None and prev:
            pct = (last / prev - 1) * 100
        ext = q.get("ExtendedMktQuote") or {}
        ext_last, ext_pct = num(ext.get("last")), num(ext.get("change_pct"))
        extended = None
        if ext_last is not None and ext_pct is not None:
            kind = str(ext.get("type") or "").upper()
            extended = {"price": ext_last, "pct": ext_pct,
                        "label": "pre-market" if "PRE" in kind else "after hours", "time": None}
        out[q.get("symbol")] = {"last": last, "prev": prev, "change": change if change is not None else (last - prev if prev else None),
                                "pct": pct, "time": None, "closes": [], "extended": extended}
    return out


def parse_spark(text: str) -> dict:
    """Yahoo spark API (one call, many symbols) -> {symbol: [recent closes]}. Accepts both response shapes."""
    data, out = json.loads(text), {}
    if "spark" in data:
        for item in (data["spark"].get("result") or []):
            resp = (item.get("response") or [{}])[0]
            closes = ((resp.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            out[item.get("symbol")] = [round(c, 4) for c in closes if c is not None][-22:]
    else:
        for symbol, body in data.items():
            if isinstance(body, dict):
                out[symbol] = [round(c, 4) for c in (body.get("close") or []) if c is not None][-22:]
    out = {k: v for k, v in out.items() if len(v) >= 3}
    if not out:
        raise ValueError("no series")
    return out


def parse_treasury(text: str) -> list[tuple[dt.date, dict]]:
    """Treasury.gov daily par yield curve CSV -> [(date, {column: yield})], newest first."""
    rows = []
    for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        try:
            day = dt.datetime.strptime(row["Date"].strip(), "%m/%d/%Y").date()
        except (KeyError, ValueError):
            continue
        rows.append((day, {k.strip(): num(v) for k, v in row.items() if k and k.strip() != "Date"}))
    if not rows:
        raise ValueError("no rows")
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows


def parse_fred(text: str) -> list[tuple[dt.date, float]]:
    """FRED fredgraph.csv -> [(date, value)], newest first. Missing days are '.' and are skipped."""
    rows = []
    for line in text.strip().splitlines()[1:]:
        parts = line.split(",")
        value = num(parts[1]) if len(parts) > 1 else None
        if value is None:
            continue
        try:
            rows.append((dt.date.fromisoformat(parts[0].strip()), value))
        except ValueError:
            continue
    if len(rows) < 2:
        raise ValueError("fewer than two rows")
    rows.sort(reverse=True)
    return rows


def parse_rss(text: str, now: dt.datetime, words: list[str] | None = None, max_age_hours: int = 30, default_source: str = "") -> list[dict]:
    """RSS feed -> [{title, source, link, time}] for recent items, newest first. `words` keeps only on-topic titles."""
    items, seen = [], set()
    root = ET.fromstring(text)
    feed_name = (root.findtext("channel/title") or "").strip()
    for item in root.iter("item"):
        title = re.sub(r"\s+", " ", item.findtext("title") or "").strip()
        source = (item.findtext("source") or "").strip()
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        key = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        if not title or key in seen or (words and not any(w in title.lower() for w in words)):
            continue
        try:
            when = email.utils.parsedate_to_datetime(item.findtext("pubDate") or "")
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.timezone.utc)
        except (TypeError, ValueError):
            continue
        if not -3600 < (now - when).total_seconds() < max_age_hours * 3600:
            continue
        link = (item.findtext("link") or "").strip()
        if not link.lower().startswith(("http://", "https://")):   # never pass on javascript: or other schemes
            continue
        seen.add(key)
        items.append({"title": title, "source": source or default_source or feed_name, "link": link,
                      "time": when.astimezone(dt.timezone.utc).isoformat()})
    items.sort(key=lambda i: i["time"], reverse=True)
    return items


def parse_earnings(text: str, floor: float = 10e9) -> list[dict]:
    """Nasdaq earnings calendar -> large companies reporting today, biggest first."""
    rows = ((json.loads(text).get("data") or {}).get("rows")) or []
    when = {"time-pre-market": "before the open", "time-after-hours": "after the close"}
    out = []
    for row in rows:
        cap = num(row.get("marketCap"))
        if cap and cap >= floor and row.get("symbol"):
            out.append({"symbol": row["symbol"], "name": re.sub(r",? (Inc|Corp|Corporation|Ltd|plc|Co|Company|Holdings)\.?.*$", "", row.get("name") or ""),
                        "cap": cap, "when": when.get(row.get("time"), "")})
    out.sort(key=lambda r: r["cap"], reverse=True)
    return out[:8]


# ---------------------------------------------------------------- collecting

YAHOO = "https://query{n}.finance.yahoo.com/v8/finance/chart/{sym}?{args}"


def quote(name, symbol, cnbc_symbol, cnbc, log, extended=False) -> dict:
    """One row: CNBC first, Yahoo second. Never raises."""
    row = {"name": name, "symbol": symbol, "last": None, "prev": None, "pct": None, "change": None,
           "time": None, "closes": [], "extended": None, "source": None}
    if cnbc_symbol and cnbc.get(cnbc_symbol):
        row.update(cnbc[cnbc_symbol], source="CNBC")
    else:
        got = get(parse_yahoo_daily, YAHOO.format(n=1, sym=urllib.parse.quote(symbol), args="range=1mo&interval=1d"), f"Yahoo {symbol}", log)
        if got:
            row.update(got, source="Yahoo Finance")
            if extended:
                row["extended"] = get(parse_yahoo_extended, YAHOO.format(n=1, sym=urllib.parse.quote(symbol),
                                      args="range=1d&interval=5m&includePrePost=true"), f"Yahoo {symbol} extended", [])
    if row["last"] is not None and row["prev"] and row["pct"] is None:
        row["change"] = row["last"] - row["prev"]
        row["pct"] = (row["last"] / row["prev"] - 1) * 100
    return row


def session(now: dt.datetime) -> str:
    local = now.astimezone(EASTERN)
    minutes = local.hour * 60 + local.minute
    if local.weekday() >= 5:
        return "Weekend"
    if minutes < 4 * 60:
        return "Overnight"
    if minutes < 9 * 60 + 30:
        return "Pre-market"
    return "Market open" if minutes < 16 * 60 else "After the close"


def parse_nasdaq_history(text: str) -> list[float]:
    """Nasdaq historical prices -> recent closes, oldest first."""
    rows = (((json.loads(text).get("data") or {}).get("tradesTable") or {}).get("rows")) or []
    closes = [num(r.get("close")) for r in rows]
    closes = [c for c in closes if c is not None][:22][::-1]
    if len(closes) < 3:
        raise ValueError("fewer than three closes")
    return closes


def feed_source(url: str) -> str:
    if "cnbc.com" in url:
        return "CNBC"
    if "RSSMarketsMain" in url:
        return "The Wall Street Journal"
    return "MarketWatch" if "dowjones" in url else ""


def same_story(a: str, b: str) -> bool:
    """True when two headlines share most of their longer words, which means two outlets ran the same story."""
    words = lambda t: {w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) > 3}
    wa, wb = words(a), words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6


def relevance(title: str) -> int:
    """2 for a headline about the US stock market, 1 for a macro or overseas-market story, 0 for anything else."""
    if US_WORDS.search(title):
        return 2
    if ABROAD_WORDS.search(title):
        return 1
    if STOCK_WORDS.search(title):
        return 2
    return 1 if MACRO_WORDS.search(title) else 0


def pick_news(feeds: list[str], label: str, now: dt.datetime, log: list, words: list[str], limit: int, hours: int, skip: set,
              rank=None) -> list[dict]:
    """Merge several feeds, drop advice columns and stock-tip sites, and put the best-known outlets first.
    `rank` scores a title; higher scores go ahead of newer items from the same tier of outlet."""
    pool, seen = [], set(skip)
    for feed in feeds:
        found = get(parse_rss, feed, f"{label} {urllib.parse.urlparse(feed).netloc}", log, now=now, words=words,
                    max_age_hours=hours, default_source=feed_source(feed)) or []
        for item in found:
            key = re.sub(r"[^a-z0-9]+", " ", item["title"].lower()).strip()
            if key in seen or SKIP_TITLE.search(item["title"]) or SKIP_SOURCE.search(item["source"] or ""):
                continue
            seen.add(key)
            item["top"] = bool(TOP_SOURCE.search(item["source"] or ""))
            pool.append(item)
    pool.sort(key=lambda i: (i["top"], rank(i["title"]) if rank else 0, i["time"]), reverse=True)
    picked: list[dict] = []
    for item in pool:
        if not any(same_story(item["title"], other["title"]) for other in picked):
            picked.append(item)
        if len(picked) == limit:
            break
    return picked


def collect(now: dt.datetime) -> dict:
    log: list[str] = []
    symbols = [c for _, _, c in FUTURES + INDEXES + CROSS if c] + [VIX[2], SOX[2]] + [t for _, t in SEMIS] + [r[3] for r in RATES]
    cnbc = get(parse_cnbc, "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols="
               + urllib.parse.quote("|".join(symbols), safe="|@.=") + "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json",
               "CNBC quotes", log) or {}

    def keep(rows):
        return [r for r in rows if r["last"] is not None or r["name"] not in OPTIONAL]

    futures = keep([quote(n, y, c, cnbc, log) for n, y, c in FUTURES])
    indexes = [quote(n, y, c, cnbc, log) for n, y, c in INDEXES]
    cross = keep([quote(n, y, c, cnbc, log) for n, y, c in CROSS])
    vix, sox = quote(*VIX, cnbc, log), quote(*SOX, cnbc, log)
    semis = [quote(n, t, t, cnbc, log, extended=True) for n, t in SEMIS]
    if session(now) == "Market open":          # the sources keep the last pre-market trade all day; it is stale after 9:30 am ET
        for row in semis:
            row["extended"] = None

    # One-month history for the small charts: one Yahoo call for everything, then Nasdaq and FRED as backups
    need = [r for r in futures + indexes + cross + semis + [vix, sox] if r["last"] is not None and len(r["closes"]) < 3]
    if need:
        series = get(parse_spark, "https://query1.finance.yahoo.com/v8/finance/spark?symbols="
                     + urllib.parse.quote(",".join(r["symbol"] for r in need), safe=",") + "&range=1mo&interval=1d", "Yahoo history", log) or {}
        for row in need:
            row["closes"] = series.get(row["symbol"], [])
    start = (now - dt.timedelta(days=45)).date().isoformat()
    for row in semis:
        if row["last"] is not None and len(row["closes"]) < 3:
            row["closes"] = get(parse_nasdaq_history, f"https://api.nasdaq.com/api/quote/{row['symbol']}/historical?assetclass=stocks"
                                f"&fromdate={start}&limit=30&todate={now.date().isoformat()}", f"Nasdaq history {row['symbol']}", log) or []
    since = (now - dt.timedelta(days=45)).date().isoformat()
    for row in indexes:
        series_id = FRED_INDEX.get(row["symbol"])
        if series_id and row["last"] is not None and len(row["closes"]) < 3:
            series = get(parse_fred, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={since}", f"FRED {series_id} history", log)
            if series:
                closes = [v for _, v in series[:21]][::-1]
                row["closes"] = closes + ([row["last"]] if abs(closes[-1] - row["last"]) > 0.005 else [])
    if vix["last"] is not None and len(vix["closes"]) < 3:
        series = get(parse_fred, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=VIXCLS&cosd={since}", "FRED VIX history", log)
        if series:
            vix["closes"] = [v for _, v in series[:21]][::-1] + [vix["last"]]
            if not vix["change"]:
                prior = series[1][1] if abs(series[0][1] - vix["last"]) < 0.005 else series[0][1]
                vix.update(prev=prior, change=vix["last"] - prior, pct=(vix["last"] / prior - 1) * 100)

    # Treasury yields: live from CNBC or Yahoo when possible, official closing yields otherwise
    official = []
    for year in (now.year, now.year - 1):
        official = get(parse_treasury, "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                       f"daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv",
                       f"Treasury.gov {year}", log) or []
        if len(official) >= 2:
            break
    rates = []
    for name, short, column, cnbc_symbol, ysym, fred in RATES:
        row = {"name": name, "short": short, "last": None, "prev": None, "bp": None, "live": False, "asof": None, "source": None}
        hit = cnbc.get(cnbc_symbol)
        if hit and hit["last"] and hit["prev"]:
            row.update(last=hit["last"], prev=hit["prev"], live=True, source="CNBC")
        elif ysym:
            got = get(parse_yahoo_daily, YAHOO.format(n=1, sym=urllib.parse.quote(ysym), args="range=5d&interval=1d"), f"Yahoo {ysym}", log)
            if got and got["prev"]:
                scale = 10 if got["last"] > 20 else 1   # some feeds quote the yield times ten
                row.update(last=got["last"] / scale, prev=got["prev"] / scale, live=True, source="Yahoo Finance")
        if row["last"] is None and len(official) >= 2 and official[0][1].get(column) is not None:
            row.update(last=official[0][1][column], prev=official[1][1].get(column),
                       asof=official[0][0].isoformat(), source="Treasury.gov")
        if row["last"] is None:
            series = get(parse_fred, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={fred}", f"FRED {fred}", log)
            if series:
                row.update(last=series[0][1], prev=series[1][1], asof=series[0][0].isoformat(), source="FRED")
        if row["last"] is not None and row["prev"] is not None:
            row["bp"] = round((row["last"] - row["prev"]) * 100, 1)
        rates.append(row)
    curve = None
    if official:
        points = [(label, official[0][1].get(col)) for label, col in CURVE]
        if all(v is not None for _, v in points):
            curve = {"asof": official[0][0].isoformat(), "points": points}

    stories = pick_news(STORY_FEEDS, "Top stories", now, log, MARKET_WORDS, 5, 18, set(), rank=relevance)
    taken = {re.sub(r"[^a-z0-9]+", " ", s["title"].lower()).strip() for s in stories}
    headlines = pick_news(CHIP_FEEDS, "Chip news", now, log, CHIP_WORDS, 6, 30, taken)
    today = now.astimezone(EASTERN).date().isoformat()
    earnings = get(parse_earnings, f"https://api.nasdaq.com/api/calendar/earnings?date={today}", "Nasdaq earnings", log) or []

    return {"generated": now.astimezone(dt.timezone.utc).isoformat(), "date": today,
            "session": session(now), "futures": futures, "indexes": indexes, "cross": cross, "vix": vix, "sox": sox,
            "semis": semis, "rates": rates, "curve": curve, "stories": stories, "headlines": headlines,
            "earnings": earnings, "log": log}


# ---------------------------------------------------------------- words

def vix_read(level: float) -> str:
    if level < 15:
        return "calm (under 15)"
    if level < 20:
        return "normal (15 to 20)"
    if level < 30:
        return "elevated (20 to 30 means investors are nervous)"
    return "stressed (above 30 means real fear)"


def signed(value: float | None, digits: int = 2, unit: str = "%") -> str:
    return "n/a" if value is None else f"{value:+,.{digits}f}{unit}"


def price(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.2f}"


def pretty_date(iso: str | None) -> str:
    if not iso:
        return "latest"
    day = dt.date.fromisoformat(iso[:10])
    return f"{day:%b} {day.day}"


def clock(iso_or_epoch, zone=EASTERN) -> str:
    """12-hour clock time, e.g. '9:05 am ET'."""
    if iso_or_epoch is None:
        return ""
    when = (dt.datetime.fromtimestamp(iso_or_epoch, dt.timezone.utc) if isinstance(iso_or_epoch, (int, float))
            else dt.datetime.fromisoformat(iso_or_epoch))
    local = when.astimezone(zone)
    return f"{local.hour % 12 or 12}:{local:%M} {'am' if local.hour < 12 else 'pm'} {'ET' if zone is EASTERN else 'PT'}"


def talking_points(data: dict) -> list[str]:
    """Plain sentences a person could say out loud."""
    points = []
    trading = data.get("session") in ("Market open", "After the close")      # today's session has started
    fut = [f for f in data["futures"] if f["pct"] is not None]
    idx = [i for i in data["indexes"] if i["pct"] is not None]
    if trading and idx:
        lead = idx[0]["pct"]
        direction = "little changed" if abs(lead) < 0.15 else ("higher" if lead > 0 else "lower")
        start = f"Stocks are {direction} today" if data["session"] == "Market open" else f"Stocks closed {direction}"
        points.append(f"{start}: " + ", ".join(f"{i['name']} {signed(i['pct'])}" for i in idx[:2]) + ".")
    elif fut:
        lead = fut[0]["pct"]
        direction = "a flat open" if abs(lead) < 0.15 else ("a higher open" if lead > 0 else "a lower open")
        if trading:
            direction = "little change" if abs(lead) < 0.15 else ("gains" if lead > 0 else "losses")
        points.append(f"Futures point to {direction}: " + ", ".join(f"{f['name']} {signed(f['pct'])}" for f in fut[:2]) + ".")
    rates = {r["short"]: r for r in data["rates"] if r["last"] is not None}
    ten, two = rates.get("10Y"), rates.get("2Y")
    if ten:
        move = "unchanged" if not ten["bp"] else f"{'up' if ten['bp'] > 0 else 'down'} {abs(ten['bp']):g} basis points"
        text = f"The 10-year Treasury yield is {ten['last']:.2f}%, {move}"
        text += " from the prior close." if ten["live"] else f" at the {pretty_date(ten['asof'])} close."
        if two:
            text += f" It yields {round((ten['last'] - two['last']) * 100):+d} basis points against the 2-year."
        points.append(text)
    vix = data["vix"]
    if vix["last"] is not None:
        points.append(f"The VIX is {vix['last']:.1f}, which is {vix_read(vix['last'])}.")
    sox, spx = data["sox"], next((i for i in data["indexes"] if i["symbol"] == "^GSPC"), None)
    if sox["pct"] is not None and spx and spx["pct"] is not None:
        when = "today" if trading else "in the last session"
        points.append(f"The semiconductor index moved {signed(sox['pct'])} {when}, against {signed(spx['pct'])} for the S&P 500.")
    semis = [s for s in data["semis"] if s["last"] is not None]
    moves = [(s["extended"]["pct"], s["name"], s["extended"]["label"]) for s in semis if s["extended"]]
    if moves:
        pct, name, label = max(moves, key=lambda m: abs(m[0]))
        points.append(f"In semiconductors, the biggest {label} move is {name} at {signed(pct)}.")
    elif any(s["pct"] is not None for s in semis):
        best = max((s for s in semis if s["pct"] is not None), key=lambda s: abs(s["pct"]))
        points.append(f"In semiconductors, the biggest move {'today' if trading else 'in the latest session'} is {best['name']} at {signed(best['pct'])}.")
    if data.get("earnings"):
        chips = [e for e in data["earnings"] if e["symbol"] in CHIP_TICKERS]
        rest = [e["name"] or e["symbol"] for e in data["earnings"] if e["symbol"] not in CHIP_TICKERS][:3]
        text = " ".join(f"{e['name'] or e['symbol']} reports earnings {e['when'] or 'today'}." for e in chips[:2])
        if rest:
            text += (" Also reporting today: " if chips else "Reporting earnings today: ") + ", ".join(rest) + "."
        points.append(text.strip())
    return points


def day_label(data: dict) -> str:
    return "Today" if data.get("session") in ("Market open", "After the close") else "Last session"


def heading(data: dict) -> tuple[str, str]:
    day = dt.date.fromisoformat(data["date"])
    return f"{day:%A}, {day:%B} {day.day}, {day.year}", f"{clock(data['generated'], PACIFIC)} ({clock(data['generated'])})"


def gaps(data: dict) -> list[str]:
    rows = data["futures"] + data["indexes"] + data["cross"] + data["semis"] + data["rates"] + [data["vix"], data["sox"]]
    missing = [r["name"] for r in rows if r["last"] is None]
    return missing + ([] if data["stories"] or data["headlines"] else ["headlines"])


def sources(data: dict) -> str:
    """Where the numbers came from: the quote sources, plus the history sources behind the charts.
    News outlets are not listed here because each headline already names its own."""
    rows = data["futures"] + data["indexes"] + data["cross"] + data["semis"] + data["rates"] + [data["vix"], data["sox"]]
    used = {r["source"] for r in rows if r["source"]}
    if data.get("curve"):                      # the yield curve is drawn from Treasury.gov's daily rates
        used.add("Treasury.gov")
    for line in data.get("log") or []:
        hit = re.match(r"ok\s+(FRED|Nasdaq|Yahoo history)\b.*\((\d+)\)$", line)
        if hit and int(hit.group(2)) > 0:
            used.add("Yahoo Finance" if hit.group(1).startswith("Yahoo") else hit.group(1))
    return ", ".join(sorted(used)) or "none"


def to_note(data: dict) -> str:
    """A short plain-text note, the kind you would send a client before the open."""
    title, stamp = heading(data)
    lines = [f"Morning brief, {title} (as of {stamp})", ""] + [f"- {p}" for p in talking_points(data)]
    if data["stories"]:
        lines += ["", "Top story: " + data["stories"][0]["title"]]
    return "\n".join(lines)


def to_markdown(data: dict) -> str:
    title, stamp = heading(data)
    out = ["# Morning Market Brief", f"**{title}**  ", f"{data.get('session', '')}, built at {stamp}", "", "## The 30-second read"]
    out += [f"- {p}" for p in talking_points(data)] or ["- No market data came back this run."]

    def table(name, rows):
        lines = ["", f"## {name}", "| | Last | Change | % |", "| --- | ---: | ---: | ---: |"]
        return lines + [f"| {r['name']} | {price(r['last'])} | {signed(r['change'], 2, '')} | {signed(r['pct'])} |" for r in rows]

    out += table("Futures", data["futures"]) + table("Major indexes", data["indexes"])
    out += ["", "## Treasury yields", "| Maturity | Yield | Change | As of |", "| --- | ---: | ---: | --- |"]
    for r in data["rates"]:
        asof = "" if r["last"] is None else "now" if r["live"] else f"{pretty_date(r['asof'])} close"
        out.append(f"| {r['name']} | {'n/a' if r['last'] is None else format(r['last'], '.2f') + '%'} | {signed(r['bp'], 1, ' bp')} | {asof} |")
    vix = data["vix"]
    out += ["", "## Volatility", f"VIX: **{vix['last']:.2f}** ({signed(vix['pct'])}). That is {vix_read(vix['last'])}."
            if vix["last"] is not None else "VIX: n/a"]
    out += table("Dollar, oil, gold, bitcoin", data["cross"])
    has_ext = any(s["extended"] for s in data["semis"])
    out += ["", "## Semiconductors", f"| Company | Ticker | Last | {day_label(data)} |" + (" Pre-market or after hours |" if has_ext else ""),
            "| --- | --- | ---: | ---: |" + (" --- |" if has_ext else "")]
    for s in data["semis"]:
        ext = f"{price(s['extended']['price'])} ({signed(s['extended']['pct'])}, {s['extended']['label']})" if s["extended"] else ""
        out.append(f"| {s['name']} | {s['symbol']} | {price(s['last'])} | {signed(s['pct'])} |" + (f" {ext} |" if has_ext else ""))
    if data["sox"]["last"] is not None:
        out.append(f"\n{data['sox']['name']}: {price(data['sox']['last'])} ({signed(data['sox']['pct'])})")
    if data["earnings"]:
        out += ["", "## Earnings today"] + [f"- {e['name']} ({e['symbol']}) {e['when']}".rstrip() for e in data["earnings"]]
    for name, items in (("Top stories", data["stories"]), ("Semiconductor headlines", data["headlines"])):
        out += ["", f"## {name}"] + ([f"- [{h['title']}]({h['link']}) {h['source']}, {clock(h['time'])}" for h in items]
                                    or ["- Nothing came back this run."])
    missing = gaps(data)
    out += ["", "---", f"Data: {sources(data)}. Prices can be delayed by 15 minutes or more."
            + (f" Missing this run: {', '.join(missing)}." if missing else "") + " A study tool, not investment advice."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- the page

CSS = """
:root{--ink:#0e1b2a;--muted:#5a6a7b;--rule:#dde3e8;--paper:#f3f5f4;--card:#fff;--up:#0a7f4f;--down:#b4232a;--accent:#1f4e79;--soft:#eaf1f7;--warn:#9a6700}
@media (prefers-color-scheme:dark){:root{--ink:#e7edf3;--muted:#93a2b1;--rule:#26323e;--paper:#0b1016;--card:#121922;--up:#4cc38a;--down:#ff8f86;--accent:#8fc1ea;--soft:#16222e;--warn:#e3b341}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:1040px;margin:0 auto;padding:26px 18px 56px}
header{display:flex;flex-wrap:wrap;align-items:flex-end;gap:6px 18px;margin-bottom:18px;padding-bottom:14px;border-bottom:2px solid var(--ink)}
h1{margin:0;font:700 1.9rem/1.1 "Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif;letter-spacing:-.01em}
.date{flex:1 1 200px;color:var(--muted)}
.pill{padding:4px 12px;border-radius:999px;background:var(--soft);color:var(--accent);font-size:.86rem;font-weight:600;white-space:nowrap}
.grid{display:grid;gap:14px;grid-template-columns:repeat(2,minmax(0,1fr))}
.wide{grid-column:1/-1}
section{padding:14px 18px 16px;background:var(--card);border:1px solid var(--rule);border-radius:12px;min-width:0}
h2{margin:0 0 8px;font-size:.98rem;font-weight:650;color:var(--ink)}
h2 small{margin-left:8px;font-weight:400;color:var(--muted);font-size:.82rem}
.read{border-left:5px solid var(--accent)}
.read ul{margin:0;padding-left:1.1em;font:1.06rem/1.5 "Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif}
.read li{margin:.35em 0}
.copy{margin-top:10px;padding:7px 14px;border:1px solid var(--rule);border-radius:8px;background:var(--card);color:var(--accent);font:600 .88rem inherit;cursor:pointer}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:7px 4px;border-bottom:1px solid var(--rule);text-align:right;font-size:.94rem;white-space:nowrap}
th{color:var(--muted);font-weight:500;font-size:.8rem}
th:first-child,td:first-child{text-align:left;white-space:normal}
tr:last-child td{border-bottom:0}
.up{color:var(--up)}.down{color:var(--down)}
.tk{margin-left:6px;color:var(--muted);font-size:.8rem}
.bar{display:inline-block;width:64px;height:8px;margin-left:8px;border-radius:4px;background:var(--rule);vertical-align:middle;position:relative;overflow:hidden}
.bar i{position:absolute;top:0;bottom:0;background:currentColor}
.big{margin:0;font:700 2.4rem/1.05 "Iowan Old Style",Palatino,Georgia,serif}
.big span{margin-left:10px;font:600 1rem -apple-system,"Segoe UI",sans-serif}
.note{margin:6px 0 0;color:var(--muted);font-size:.9rem}
.vixrow{display:flex;align-items:flex-end;justify-content:space-between;gap:12px}.trend{text-align:right;color:var(--muted);font-size:.74rem}.trend small{display:block}
.gauge{position:relative;height:10px;margin:14px 0 4px;border-radius:5px;background:linear-gradient(90deg,var(--up) 0 37.5%,#c9a227 37.5% 50%,#d97b29 50% 75%,var(--down) 75%)}
.gauge i{position:absolute;top:-5px;width:4px;height:20px;margin-left:-2px;border-radius:2px;background:var(--ink)}
.scale{display:flex;justify-content:space-between;color:var(--muted);font-size:.74rem}
svg{display:block}.spark{display:inline-block;vertical-align:middle}
.news{margin:0;padding:0;list-style:none}.news li{padding:8px 0;border-bottom:1px solid var(--rule)}.news li:last-child{border-bottom:0}
.news a{color:var(--ink);font-weight:550;text-decoration:none}.news a:hover{text-decoration:underline}
.news span{display:block;color:var(--muted);font-size:.82rem}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0;padding:0;list-style:none}
.chips li{padding:5px 11px;border:1px solid var(--rule);border-radius:8px;font-size:.9rem}.chips small{color:var(--muted);margin-left:6px}.chips .hot{border-color:var(--accent);background:var(--soft)}
details{margin-top:14px;color:var(--muted);font-size:.92rem}summary{cursor:pointer;color:var(--accent);font-weight:600}
dl{margin:8px 0 0}dt{font-weight:650;color:var(--ink);margin-top:8px}dd{margin:0}
footer{margin-top:18px;color:var(--muted);font-size:.82rem}footer a{color:var(--accent)}
@media (max-width:760px){.grid{grid-template-columns:minmax(0,1fr)}h1{font-size:1.55rem}main{padding:18px 12px 44px}section{padding:12px 14px 14px}.bar{display:none}.hide-s{display:none}.lab{display:none}th,td{padding:7px 3px}}
@media print{.copy,details{display:none}body{background:#fff}}
"""


def tone(value: float | None) -> str:
    return "" if not value else (' class="up"' if value > 0 else ' class="down"')


def spark(closes: list[float], width: int = 92, height: int = 26) -> str:
    """A small line chart of recent closes."""
    if len(closes) < 3:
        return ""
    low, high = min(closes), max(closes)
    span = (high - low) or 1
    step = (width - 4) / (len(closes) - 1)
    pts = " ".join(f"{2 + i * step:.1f},{height - 3 - (c - low) / span * (height - 6):.1f}" for i, c in enumerate(closes))
    color = "var(--up)" if closes[-1] >= closes[0] else "var(--down)"
    return (f'<svg class="spark" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="One-month trend"><polyline points="{pts}" fill="none" stroke="{color}" stroke-width="1.6" '
            f'stroke-linejoin="round" stroke-linecap="round"/></svg>')


def curve_chart(curve: dict | None) -> str:
    """The yield curve: yield at each maturity, short to long."""
    if not curve:
        return ""
    pts = curve["points"]
    values = [v for _, v in pts]
    low, high = min(values) - 0.08, max(values) + 0.08
    w, h, pad = 320, 92, 22
    xs = [pad + i * (w - 2 * pad) / (len(pts) - 1) for i in range(len(pts))]
    ys = [h - 26 - (v - low) / (high - low) * (h - 46) for v in values]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.6" fill="var(--accent)"/>'
                   f'<text x="{x:.1f}" y="{y - 7:.1f}" text-anchor="middle" font-size="10" fill="var(--ink)">{v:.2f}</text>'
                   f'<text x="{x:.1f}" y="{h - 6}" text-anchor="middle" font-size="10" fill="var(--muted)">{html.escape(label)}</text>'
                   for x, y, (label, v) in zip(xs, ys, pts))
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="Yield curve at the {html.escape(pretty_date(curve["asof"]))} close" '
            f'style="max-width:420px;margin-top:10px"><polyline points="{line}" fill="none" stroke="var(--accent)" stroke-width="1.6"/>{dots}</svg>'
            f'<p class="note">Yield curve at the {html.escape(pretty_date(curve["asof"]))} close, 3 months to 30 years.</p>')


def cls(value: float | None, extra: str = "") -> str:
    names = ([("up" if value > 0 else "down")] if value else []) + ([extra] if extra else [])
    return f' class="{" ".join(names)}"' if names else ""


def rows_html(rows: list[dict], bars: bool = False, charts: bool = False) -> str:
    out = ""
    for r in rows:
        bar = ""
        if bars and r["pct"] is not None:
            width = min(abs(r["pct"]) / 2, 1) * 50
            side = f"left:50%;width:{width:.0f}%" if r["pct"] > 0 else f"right:50%;width:{width:.0f}%"
            bar = f'<span class="bar"><i style="{side}"></i></span>'
        out += (f"<tr><td>{html.escape(r['name'])}</td><td>{price(r['last'])}</td>"
                f"<td{cls(r['change'], 'hide-s')}>{signed(r['change'], 2, '')}</td>"
                f"<td{tone(r['pct'])}>{signed(r['pct'])}{bar}</td>"
                + (f"<td class=\"hide-s\">{spark(r['closes'], 80, 24)}</td>" if charts else "") + "</tr>")
    return out


GLOSSARY = [
    ("Futures", "Contracts on where an index will be later. They trade almost around the clock, so before the open they show which way stocks are leaning."),
    ("Treasury yield", "The interest rate the US government pays to borrow. The 10-year is the benchmark for rates across the economy. When it rises, stocks that depend on future growth, such as tech, tend to feel it."),
    ("Basis point", "One hundredth of one percent. A move from 4.80% to 4.90% is 10 basis points."),
    ("Yield curve", "Yields lined up from short to long maturities. Normally long rates are higher. When short rates are higher, the curve is inverted, which has often come before a recession."),
    ("VIX", "The market's estimate of how much the S&P 500 will swing over the next 30 days, taken from option prices. It is often called the fear gauge."),
    ("PHLX Semiconductor index", "Thirty of the largest chip companies in one index, known by its ticker, SOX."),
]


def to_html(data: dict, archive: list[str] | None = None, repo: str = "") -> str:
    e = html.escape
    title, stamp = heading(data)
    vix, sox = data["vix"], data["sox"]
    read = "".join(f"<li>{e(p)}</li>" for p in talking_points(data)) or "<li>No market data came back this run.</li>"
    rates = "".join(
        f"<tr><td>{e(r['name'])}</td><td>{'n/a' if r['last'] is None else format(r['last'], '.2f') + '%'}</td>"
        f"<td{tone(r['bp'])}>{signed(r['bp'], 1, ' bp')}</td><td class=\"hide-s\">{'' if r['last'] is None else 'now' if r['live'] else e(pretty_date(r['asof'])) + ' close'}</td></tr>"
        for r in data["rates"])
    by = {r["short"]: r for r in data["rates"] if r["last"] is not None}
    spread = (f"<p class=\"note\">The 10-year yields {round((by['10Y']['last'] - by['2Y']['last']) * 100):+d} basis points against the 2-year.</p>"
              if "10Y" in by and "2Y" in by else "")
    if vix["last"] is not None:
        spot = min(max(vix["last"], 0), 40) / 40 * 100
        vix_block = (f"<div class=\"vixrow\"><p class=\"big\">{vix['last']:.2f}<span{tone(vix['pct'])}>{signed(vix['pct'])}</span></p>"
                     f"<div class=\"trend\">{spark(vix['closes'], 130, 34)}<small>one month</small></div></div>"
                     f"<div class=\"gauge\" role=\"img\" aria-label=\"VIX at {vix['last']:.1f} on a scale of 0 to 40\"><i style=\"left:{spot:.1f}%\"></i></div>"
                     f"<div class=\"scale\"><span>0</span><span>calm</span><span>15</span><span>20</span><span>nervous</span><span>30</span><span>fear</span><span>40</span></div>"
                     f"<p class=\"note\">That is {e(vix_read(vix['last']))}.</p>")
    else:
        vix_block = "<p>n/a</p>"
    semis = ""
    has_ext = any(s["extended"] for s in data["semis"])
    ext_head = "<th>Latest</th>" if has_ext else ""
    ext_note = "<p class=\"note\">Latest is the newest pre-market or after-hours move.</p>" if has_ext else ""
    for s in data["semis"]:
        ext = (f"<td{tone(s['extended']['pct'])}>{signed(s['extended']['pct'])}<span class=\"tk lab\">{e(s['extended']['label'])}</span></td>"
               if s["extended"] else "<td></td>") if has_ext else ""
        semis += (f"<tr><td>{e(s['name'])}<span class=\"tk\">{e(s['symbol'])}</span></td><td>{price(s['last'])}</td>"
                  f"<td{tone(s['pct'])}>{signed(s['pct'])}</td>{ext}<td class=\"hide-s\">{spark(s['closes'])}</td></tr>")
    sox_line = (f"<p class=\"note\">{e(sox['name'])}: {price(sox['last'])} <span{tone(sox['pct'])}>{signed(sox['pct'])}</span> {spark(sox['closes'])}</p>"
                if sox["last"] is not None else "")

    def news(items):
        return "".join(f"<li><a href=\"{e(h['link'], quote=True)}\" rel=\"noopener\">{e(h['title'])}</a><span>{e(h['source'])}, {e(clock(h['time']))}</span></li>"
                       for h in items) or "<li>Nothing came back this run.</li>"

    earnings = ""
    if data["earnings"]:
        hot = lambda x: ' class="hot"' if x["symbol"] in CHIP_TICKERS else ""
        chips = "".join(f"<li{hot(x)}>{e(x['name'] or x['symbol'])}<small>{e(x['symbol'])} {e(x['when'])}</small></li>" for x in data["earnings"])
        earnings = f"<section class=\"wide\"><h2>Earnings today<small>largest companies reporting</small></h2><ul class=\"chips\">{chips}</ul></section>"
    glossary = "".join(f"<dt>{e(t)}</dt><dd>{e(d)}</dd>" for t, d in GLOSSARY)
    missing = gaps(data)
    older = ""
    if archive:
        older = " Earlier briefs: " + ", ".join(f"<a href=\"archive/{e(d)}.html\">{e(pretty_date(d))}</a>" for d in archive[:10]) + "."
    repo_link = f" <a href=\"https://github.com/{e(repo)}\">How it works</a>." if repo else ""
    note = e(to_note(data))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Morning Market Brief, {e(title)}</title><style>{CSS}</style></head><body><main>
<header><h1>Morning Market Brief</h1><span class="date">{e(title)}</span><span class="pill">{e(data.get('session', ''))}, as of {e(stamp)}</span></header>
<div class="grid">
<section class="wide read"><h2>The 30-second read</h2><ul>{read}</ul>
<button class="copy" type="button" id="copy">Copy as a client note</button><textarea id="note" hidden>{note}</textarea></section>
<section><h2>Futures<small>where stocks are leaning</small></h2><table><tr><th>Contract</th><th>Last</th><th class="hide-s">Change</th><th>%</th></tr>{rows_html(data['futures'], True)}</table></section>
<section><h2>Major indexes<small>latest session</small></h2><table><tr><th>Index</th><th>Last</th><th class="hide-s">Change</th><th>%</th><th class="hide-s">One month</th></tr>{rows_html(data['indexes'], charts=True)}</table></section>
<section><h2>Treasury yields</h2><table><tr><th>Maturity</th><th>Yield</th><th>Change</th><th class="hide-s">As of</th></tr>{rates}</table>{spread}{curve_chart(data.get('curve'))}</section>
<section><h2>Volatility: the VIX</h2>{vix_block}
<h2 style="margin-top:18px">Dollar, oil, gold, bitcoin</h2><table><tr><th></th><th>Last</th><th class="hide-s">Change</th><th>%</th></tr>{rows_html(data['cross'])}</table></section>
<section class="wide"><h2>Semiconductors<small>the watchlist</small></h2><table><tr><th>Company</th><th>Last</th><th>{day_label(data)}</th>{ext_head}<th class="hide-s">One month</th></tr>{semis}</table>{ext_note}{sox_line}</section>
{earnings}
<section><h2>Top stories</h2><ul class="news">{news(data['stories'])}</ul></section>
<section><h2>Semiconductor headlines</h2><ul class="news">{news(data['headlines'])}</ul></section>
</div>
<details><summary>How to read this page</summary><dl>{glossary}</dl></details>
<footer>Data: {e(sources(data))}. Prices can be delayed by 15 minutes or more.{' Missing this run: ' + e(', '.join(missing)) + '.' if missing else ''} A study tool, not investment advice.{older}{repo_link}</footer>
</main><script>
document.getElementById('copy').addEventListener('click', function () {{
  var b = this, t = document.getElementById('note').value;
  function done() {{ b.textContent = 'Copied'; setTimeout(function () {{ b.textContent = 'Copy as a client note'; }}, 1600); }}
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(done, function () {{ b.textContent = 'Copy failed'; }});
  else {{ var a = document.getElementById('note'); a.hidden = false; a.select(); try {{ document.execCommand('copy'); done(); }} catch (x) {{}} a.hidden = true; }}
}});
</script></body></html>
"""


# ---------------------------------------------------------------- output

START, END = "<!-- BRIEF:START -->", "<!-- BRIEF:END -->"


def write_files(data: dict, root: Path, morning: bool = False) -> None:
    """Write the page and the data. The dated copies are the morning brief: later builds the same day leave them alone."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    for folder in ("data/history", "docs/archive"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    markdown = to_markdown(data)
    (root / "brief.md").write_text(markdown, encoding="utf8")
    (root / "data" / "latest.json").write_text(json.dumps(data, indent=1), encoding="utf8")
    dated = root / "data" / "history" / f"{data['date']}.json"
    if morning or not dated.exists():
        dated.write_text(json.dumps(data, indent=1), encoding="utf8")
        (root / "docs" / "archive" / f"{data['date']}.html").write_text(to_html(data, repo=repo), encoding="utf8")
    days = sorted((p.stem for p in (root / "docs" / "archive").glob("*.html") if p.stem != data["date"]), reverse=True)
    (root / "docs" / "index.html").write_text(to_html(data, days, repo), encoding="utf8")
    readme = root / "README.md"
    if readme.exists() and START in readme.read_text(encoding="utf8"):
        text = readme.read_text(encoding="utf8")
        body = markdown.replace("# Morning Market Brief\n", "", 1)
        readme.write_text(text[: text.index(START) + len(START)] + "\n" + body + text[text.index(END):], encoding="utf8")


def send_email(data: dict) -> str:
    """Email the brief through Gmail if SMTP_USER and SMTP_PASS are set. Returns what happened."""
    user, password = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASS")
    if not user or not password:
        return "email: not set up (add SMTP_USER and SMTP_PASS to turn it on)"
    msg = EmailMessage()
    msg["Subject"] = "Morning Market Brief: " + heading(data)[0]
    msg["From"], msg["To"] = user, os.environ.get("EMAIL_TO") or user
    msg.set_content(to_note(data) + "\n\n" + to_markdown(data))
    msg.add_alternative(to_html(data, repo=os.environ.get("GITHUB_REPOSITORY", "")), subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
        server.login(user, password)
        server.send_message(msg)
    return f"email: sent to {msg['To']}"


SLOTS = [(6, "morning"), (9, "midday"), (13, "close")]   # Pacific hours of the three scheduled builds


def saved_slot(root: Path, date: str) -> str | None:
    """The slot recorded by the last build, if that build was for the same date."""
    try:
        old = json.loads((root / "data" / "latest.json").read_text(encoding="utf8"))
        return old.get("slot") if old.get("date") == date else None
    except (OSError, ValueError):
        return None


def scheduled_slot(now: dt.datetime, root: Path) -> tuple[str | None, str]:
    """For scheduled runs: which of the day's builds is due, or None with the reason to skip."""
    local = now.astimezone(PACIFIC)
    due = [name for hour, name in SLOTS if local.hour >= hour]
    if not due or local.weekday() >= 5:
        return None, f"nothing is due at {clock(now.isoformat(), PACIFIC)}"
    if saved_slot(root, now.astimezone(EASTERN).date().isoformat()) == due[-1]:
        return None, f"the {due[-1]} build is already done"
    return due[-1], ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the Morning Market Brief.")
    ap.add_argument("--print", action="store_true", help="print the brief and write nothing")
    ap.add_argument("--check", action="store_true", help="also show which data sources answered")
    ap.add_argument("--scheduled", action="store_true", help="used by the schedule: build only when one of the day's three builds is due")
    ap.add_argument("--email", action="store_true", help="also email the brief if SMTP_USER and SMTP_PASS are set (scheduled runs: morning only)")
    ap.add_argument("--from-json", metavar="FILE", help="rebuild the brief from saved data without going online")
    args = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    out = os.environ.get("GITHUB_OUTPUT")

    slot = None
    if args.scheduled:
        slot, reason = scheduled_slot(now, ROOT)
        if not slot:
            print("Skipping:", reason)
            if out:
                Path(out).open("a").write("skip=true\n")
            return 0
    data = json.loads(Path(args.from_json).read_text(encoding="utf8")) if args.from_json else collect(now)
    # A manual or push-triggered run has no slot of its own, so it keeps today's saved one.
    data["slot"] = slot or saved_slot(ROOT, data["date"])
    if out:
        Path(out).open("a").write(f"slot={slot or 'manual'}\n")

    print(to_markdown(data))
    if args.check:
        print("\n".join(["", "Sources:"] + ["  " + line for line in data.get("log", [])]))

    prices = [r["last"] for r in data["futures"] + data["indexes"] + data["semis"] + [data["vix"]]]
    if all(v is None for v in prices):
        print("No prices came back from any source, so nothing was saved or sent.", file=sys.stderr)
        return 1
    if not args.print:
        write_files(data, ROOT, morning=(slot == "morning"))
    if args.email and (slot == "morning" or not args.scheduled):
        try:
            print(send_email(data))
        except Exception as err:
            print("email: failed,", err)
    return 0


if __name__ == "__main__":
    sys.exit(main())
