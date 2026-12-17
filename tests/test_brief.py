"""Offline tests: every parser and the rendering, with no network."""
import datetime as dt
import json
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import brief

UTC = dt.timezone.utc


def epoch(y, m, d, hh, mm):   # a US Eastern wall-clock time as epoch seconds
    return int(dt.datetime(y, m, d, hh, mm, tzinfo=brief.EASTERN).timestamp())


def chart(meta, stamps, closes):
    return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": stamps,
                                             "indicators": {"quote": [{"close": closes}]}}], "error": None}})


class Parsers(unittest.TestCase):
    def test_yahoo_daily_with_todays_bar(self):
        got = brief.parse_yahoo_daily(chart(
            {"regularMarketPrice": 7003.25, "regularMarketTime": epoch(2026, 12, 17, 9, 5), "exchangeTimezoneName": "America/New_York"},
            [epoch(2026, 12, 15, 17, 0), epoch(2026, 12, 16, 17, 0), epoch(2026, 12, 17, 9, 5)], [6900.0, 6980.5, 7003.25]))
        self.assertEqual((got["last"], got["prev"]), (7003.25, 6980.5))

    def test_yahoo_daily_without_todays_bar(self):
        got = brief.parse_yahoo_daily(chart(
            {"regularMarketPrice": 23.1, "regularMarketTime": epoch(2026, 12, 17, 9, 5), "exchangeTimezoneName": "America/New_York"},
            [epoch(2026, 12, 15, 16, 15), epoch(2026, 12, 16, 16, 15)], [25.4, None]))
        self.assertEqual((got["last"], got["prev"]), (23.1, 25.4))

    def test_yahoo_daily_needs_a_price(self):
        with self.assertRaises(ValueError):
            brief.parse_yahoo_daily(chart({}, [], []))

    def test_yahoo_extended_pre_market(self):
        got = brief.parse_yahoo_extended(chart(
            {"regularMarketPrice": 200.0, "regularMarketTime": epoch(2026, 12, 16, 16, 0), "exchangeTimezoneName": "America/New_York"},
            [epoch(2026, 12, 17, 8, 55), epoch(2026, 12, 17, 9, 0)], [203.0, 204.0]))
        self.assertEqual(got["label"], "pre-market")
        self.assertAlmostEqual(got["pct"], 2.0)

    def test_yahoo_extended_after_hours_and_none(self):
        meta = {"regularMarketPrice": 100.0, "regularMarketTime": epoch(2026, 12, 16, 16, 0), "exchangeTimezoneName": "America/New_York"}
        self.assertEqual(brief.parse_yahoo_extended(chart(meta, [epoch(2026, 12, 16, 18, 0)], [99.0]))["label"], "after hours")
        self.assertIsNone(brief.parse_yahoo_extended(chart(meta, [epoch(2026, 12, 16, 16, 0)], [100.0])))

    def test_cnbc(self):
        got = brief.parse_cnbc(json.dumps({"FormattedQuoteResult": {"FormattedQuote": [
            {"symbol": "US10Y", "last": "4.895%", "change": "+0.056", "previous_day_closing": "4.839%"},
            {"symbol": "NVDA", "last": "1,180.50", "change": "-5.50", "ExtendedMktQuote": {"type": "PRE_MKT", "last": "1,190.00", "change_pct": "+0.80%"}},
            {"symbol": "BAD"}]}}))
        self.assertEqual(got["US10Y"]["last"], 4.895)
        self.assertAlmostEqual(got["US10Y"]["prev"], 4.839)
        self.assertAlmostEqual(got["NVDA"]["prev"], 1186.0)
        self.assertAlmostEqual(got["NVDA"]["pct"], -5.5 / 1186.0 * 100)
        self.assertEqual(got["NVDA"]["extended"]["label"], "pre-market")
        self.assertNotIn("BAD", got)

    def test_cnbc_prefers_its_own_change(self):
        # after the close CNBC repeats the close as previous_day_closing; the change fields still hold the day's move
        got = brief.parse_cnbc(json.dumps({"FormattedQuoteResult": {"FormattedQuote": [
            {"symbol": ".SPX", "last": "6,974.08", "change": "+80.62", "change_pct": "+1.17%", "previous_day_closing": "6,974.08"}]}}))
        self.assertAlmostEqual(got[".SPX"]["pct"], 1.17)
        self.assertAlmostEqual(got[".SPX"]["prev"], 6893.46)

    def test_spark_both_shapes(self):
        one = brief.parse_spark(json.dumps({"NVDA": {"close": [1, 2, None, 3]}, "AMD": {"close": [1]}}))
        self.assertEqual(one, {"NVDA": [1, 2, 3]})
        two = brief.parse_spark(json.dumps({"spark": {"result": [{"symbol": "^VIX", "response": [{"indicators": {"quote": [{"close": [20, 21, 22]}]}}]}]}}))
        self.assertEqual(two, {"^VIX": [20, 21, 22]})
        with self.assertRaises(ValueError):
            brief.parse_spark("{}")

    def test_nasdaq_history(self):
        rows = [{"date": "12/16/2026", "close": "$123.28"}, {"date": "12/15/2026", "close": "$120.00"}, {"date": "12/14/2026", "close": "$119.50"}]
        self.assertEqual(brief.parse_nasdaq_history(json.dumps({"data": {"tradesTable": {"rows": rows}}})), [119.5, 120.0, 123.28])

    def test_news_filters(self):
        self.assertTrue(brief.SKIP_TITLE.search("I retired at 45 with $5 million. Why can I only justify splurging?"))
        self.assertTrue(brief.SKIP_TITLE.search("Nvidia Stock Is Down. History Suggests a $5,000 Investment Could Be Worth This Much"))
        self.assertFalse(brief.SKIP_TITLE.search("Treasury yields climb ahead of the Fed decision"))
        self.assertTrue(brief.SKIP_SOURCE.search("The Motley Fool"))
        self.assertTrue(brief.TOP_SOURCE.search("Reuters"))
        self.assertTrue(brief.SKIP_TITLE.search("UK Stock Market Today: FTSE 100 Futures Slip"))
        self.assertTrue(brief.same_story("EXCLUSIVE: SpaceX developing in-house AI chip with Broadcom, sources say",
                                         "SpaceX Developing An in-House AI Chip With Broadcom: Reuters"))
        self.assertFalse(brief.same_story("Treasury yields rise before the Fed", "Nvidia suppliers rally in Asia"))
        self.assertEqual(brief.relevance("Stocks rise as Treasury yields fall"), 2)
        self.assertEqual(brief.relevance("US stocks slide as tariffs rise"), 2)
        self.assertEqual(brief.relevance("US stock market hits record"), 2)
        self.assertEqual(brief.relevance("US markets slide on tariff fears"), 2)
        self.assertEqual(brief.relevance("Wall Street is growing wary of AI debt"), 2)
        self.assertEqual(brief.relevance("Dow: a record close"), 2)
        self.assertEqual(brief.relevance("Fed’s Powell speaks as stocks slip"), 2)
        self.assertEqual(brief.relevance("Fed: Rates will stay higher for longer"), 1)
        self.assertEqual(brief.relevance("Oil climbs as inflation and earnings worries build"), 1)   # macro only: below any stock story
        self.assertEqual(brief.relevance("Oil investors rally as prices rise"), 0)                  # generic words do not count
        self.assertEqual(brief.relevance("ExxonMobil invests $14.5 billion in Papua New Guinea"), 0)
        self.assertEqual(brief.relevance("FedEx shares fall"), 0)                                   # "FedEx" is not the Fed
        self.assertEqual(brief.relevance("Buffett shares his outlook"), 0)                          # "shares" as a verb
        self.assertEqual(brief.relevance("US shares fall as Treasury yields rise"), 2)
        self.assertEqual(brief.relevance("S&P 500 closes at a record"), 2)
        self.assertEqual(brief.relevance("S&P Global downgrades France's credit rating"), 0)        # the company, not the index
        self.assertEqual(brief.relevance("Asian stocks mixed as investors weigh tech deals"), 1)    # another market: below US stories
        self.assertEqual(brief.relevance("European shares slip before the ECB"), 1)
        self.assertEqual(brief.relevance("Asian shares advance after Wall Street rallies"), 2)      # names the US market too
        self.assertEqual(brief.relevance("U.S. technology stocks slide as China tightens chip restrictions"), 2)
        self.assertEqual(brief.relevance("Stocks slide as China tightens chip restrictions"), 2)    # China is the news, not the market
        self.assertEqual(brief.relevance("Stocks in Europe open lower"), 1)
        self.assertEqual(brief.relevance("Emerging market stocks post best week since June"), 1)
        self.assertEqual(brief.relevance("China property market slump deepens"), 0)                 # not a stock market
        self.assertEqual(brief.relevance("Give us shares, say striking workers"), 0)                # "us" is not "US"
        self.assertEqual(brief.relevance("US labor market cools"), 0)
        self.assertEqual(brief.relevance("Stock futures rise before the jobs report"), 2)
        self.assertEqual(brief.relevance("US stock futures slip"), 2)
        self.assertEqual(brief.relevance("European stock futures fall"), 1)
        self.assertEqual(brief.relevance("European stock futures fall after Wall Street slide"), 2)

    def test_equities_headline_reaches_the_top_stories(self):
        now = dt.datetime(2026, 12, 17, 14, 0, tzinfo=UTC)
        feed = """<rss><channel>
          <item><title>US equities extend gains - Reuters</title><link>https://example.com/eq</link>
                <pubDate>Thu, 17 Dec 2026 12:30:00 GMT</pubDate><source>Reuters</source></item>
          <item><title>Oil climbs as inflation worries build - Reuters</title><link>https://example.com/oil</link>
                <pubDate>Thu, 17 Dec 2026 13:30:00 GMT</pubDate><source>Reuters</source></item>
        </channel></rss>"""
        items = brief.parse_rss(feed, now, words=brief.MARKET_WORDS)
        self.assertIn("US equities extend gains", [i["title"] for i in items])
        with mock.patch.object(brief, "fetch", return_value=feed):
            picked = brief.pick_news(["https://example.com/feed"], "Top stories", now, [], brief.MARKET_WORDS, 5, 18, set(), rank=brief.relevance)
        self.assertEqual(picked[0]["title"], "US equities extend gains")                            # older, but about US stocks

    def test_treasury(self):
        rows = brief.parse_treasury('Date,"1 Mo","2 Yr","10 Yr","30 Yr"\n12/15/2026,4.60,4.69,4.84,5.24\n12/16/2026,4.61,4.71,4.90,5.30\n')
        self.assertEqual(rows[0][0], dt.date(2026, 12, 16))
        self.assertEqual(rows[0][1]["10 Yr"], 4.90)

    def test_fred(self):
        rows = brief.parse_fred("observation_date,DGS10\n2026-12-14,4.85\n2026-12-15,.\n2026-12-16,4.90\n")
        self.assertEqual(rows[0], (dt.date(2026, 12, 16), 4.90))
        self.assertEqual(len(rows), 2)

    def test_rss(self):
        now = dt.datetime(2026, 12, 17, 14, 0, tzinfo=UTC)
        feed = """<rss><channel>
          <item><title>Nvidia climbs as chip rally builds - Reuters</title><link>https://example.com/a</link>
                <pubDate>Thu, 17 Dec 2026 12:30:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
          <item><title>Nvidia climbs as chip rally builds - Reuters</title><link>https://example.com/dup</link>
                <pubDate>Thu, 17 Dec 2026 12:31:00 GMT</pubDate><source>Reuters</source></item>
          <item><title>Local bakery wins award</title><link>https://example.com/b</link><pubDate>Thu, 17 Dec 2026 12:00:00 GMT</pubDate></item>
          <item><title>Intel outlook, a week ago</title><link>https://example.com/c</link><pubDate>Thu, 10 Dec 2026 12:00:00 GMT</pubDate></item>
        </channel></rss>"""
        items = brief.parse_rss(feed, now, words=brief.CHIP_WORDS)
        self.assertEqual([i["title"] for i in items], ["Nvidia climbs as chip rally builds"])
        self.assertEqual(items[0]["source"], "Reuters")
        self.assertEqual(len(brief.parse_rss(feed, now)), 2)   # no topic filter: the recent off-topic item stays, the old one goes
        bad = feed.replace("https://example.com/a", "javascript:alert(1)").replace("https://example.com/dup", "data:text/html,x")
        self.assertEqual(brief.parse_rss(bad, now, words=brief.CHIP_WORDS), [])   # only http and https links are passed on

    def test_num(self):
        self.assertEqual(brief.num("+1,234.50%"), 1234.5)
        self.assertEqual(brief.num("UNCH"), 0.0)
        self.assertIsNone(brief.num("n/a"))


def sample():
    def q(name, sym, last, prev, ext=None, closes=None):
        return {"name": name, "symbol": sym, "last": last, "prev": prev, "change": last - prev, "pct": (last / prev - 1) * 100,
                "time": None, "closes": closes or [prev * 0.97, prev * 0.99, prev, last], "extended": ext, "source": "Yahoo Finance"}
    empty = {"name": "Russell 2000 futures", "symbol": "RTY=F", "last": None, "prev": None, "change": None, "pct": None,
             "time": None, "closes": [], "extended": None, "source": None}
    rate = lambda name, short, last, prev, live=True, asof=None, src="CNBC": {
        "name": name, "short": short, "last": last, "prev": prev, "bp": round((last - prev) * 100, 1), "live": live, "asof": asof, "source": src}
    return {"generated": "2026-12-17T14:05:00+00:00", "date": "2026-12-17", "session": "Pre-market", "slot": "morning",
            "futures": [q("S&P 500 futures", "ES=F", 7010.0, 6980.0), q("Nasdaq 100 futures", "NQ=F", 25500.0, 25350.0),
                        q("Dow futures", "YM=F", 48000.0, 47950.0), empty],
            "indexes": [q("S&P 500", "^GSPC", 6974.08, 6893.46), q("Nasdaq Composite", "^IXIC", 23448.5, 23106.43),
                        q("Dow Industrials", "^DJI", 47916.42, 47713.51), q("Russell 2000", "^RUT", 2606.77, 2585.55)],
            "cross": [q("US dollar index", "DX-Y.NYB", 105.9, 105.97), q("Crude oil (WTI)", "CL=F", 71.2, 70.1),
                      q("Gold", "GC=F", 3678.4, 3740.9), q("Bitcoin", "BTC-USD", 91250.0, 93100.0)],
            "vix": q("VIX", "^VIX", 23.77, 25.4), "sox": q("PHLX Semiconductor index", "^SOX", 6100.0, 5950.0),
            "semis": [q("NVIDIA", "NVDA", 180.0, 176.0, {"price": 182.0, "pct": 1.11, "label": "pre-market", "time": None}),
                      q("AMD", "AMD", 240.0, 219.6), q("TSMC", "TSM", 301.0, 296.5), q("Intel", "INTC", 38.2, 38.9),
                      q("Broadcom", "AVGO", 402.0, 395.0), q("Qualcomm", "QCOM", 171.0, 170.2)],
            "rates": [rate("2-year Treasury", "2Y", 4.71, 4.69), rate("5-year Treasury", "5Y", 4.76, 4.72),
                      rate("10-year Treasury", "10Y", 4.90, 4.84), rate("30-year Treasury", "30Y", 5.30, 5.24, False, "2026-12-16", "Treasury.gov")],
            "curve": {"asof": "2026-12-16", "points": [["3M", 4.62], ["1Y", 4.66], ["2Y", 4.71], ["5Y", 4.76], ["10Y", 4.90], ["30Y", 5.30]]},
            "stories": [{"title": "Stocks rebound as chipmakers rally", "source": "Example Wire", "link": "https://example.com/s", "time": "2026-12-17T11:30:00+00:00"}],
            "headlines": [{"title": "Chip stocks <rally> & more", "source": "Example", "link": "https://example.com/x?a=1&b=2",
                           "time": "2026-12-17T12:30:00+00:00"}],
            "earnings": [{"symbol": "MU", "name": "Micron Technology", "cap": 1.4e11, "when": "after the close"}],
            "log": ["ok    Yahoo ES=F"]}


class Rendering(unittest.TestCase):
    def test_talking_points(self):
        points = brief.talking_points(sample())
        self.assertIn("higher open", points[0])
        self.assertIn("4.90%, up 6 basis points", points[1])
        self.assertIn("+19 basis points against the 2-year", points[1])
        self.assertIn("elevated", points[2])
        self.assertIn("against +1.17% for the S&P 500", points[3])
        self.assertIn("NVIDIA at +1.11%", points[4])
        self.assertIn("Micron Technology reports earnings after the close.", points[5])

    def test_markdown_note_and_html(self):
        data = sample()
        md, page, note = brief.to_markdown(data), brief.to_html(data, ["2026-12-16"], "owner/repo"), brief.to_note(data)
        self.assertIn("Thursday, December 17, 2026", md)
        self.assertIn("6:05 am PT (9:05 am ET)", md)
        self.assertIn("| 10-year Treasury | 4.90% | +6.0 bp | now |", md)
        self.assertIn("Missing this run: Russell 2000 futures", md)
        self.assertIn("Chip stocks &lt;rally&gt; &amp; more", page)   # headline text is escaped
        self.assertNotIn("<rally>", page)
        self.assertIn("7:30 am ET", page)
        self.assertIn('href="archive/2026-12-16.html"', page)
        self.assertIn("https://github.com/owner/repo", page)
        self.assertEqual(page.count("<svg"), page.count("</svg>"))
        self.assertTrue(note.startswith("Morning brief, Thursday, December 17, 2026"))
        self.assertIn("Top story: Stocks rebound", note)

    def test_market_hours_wording(self):
        data = sample()
        data["session"] = "Market open"
        for s in data["semis"]:
            s["extended"] = None                                         # collect() drops stale pre-market quotes after the open
        points = " ".join(brief.talking_points(data))
        self.assertIn("Stocks are higher today: S&P 500", points)
        self.assertNotIn("Futures point", points)
        self.assertNotIn("pre-market", points)
        self.assertIn("the biggest move today is", points)
        page, note = brief.to_html(data), brief.to_markdown(data)
        self.assertNotIn("<th>Latest</th>", page)
        self.assertNotIn("pre-market or after-hours move", page)
        self.assertNotIn("Pre-market or after hours", note)
        data["session"] = "After the close"
        self.assertIn("Stocks closed higher: S&P 500", " ".join(brief.talking_points(data)))
        before = sample()                                                # before the open nothing changes
        self.assertIn("Futures point to", " ".join(brief.talking_points(before)))
        self.assertIn("<th>Latest</th>", brief.to_html(before))
        self.assertIn("Pre-market or after hours", brief.to_markdown(before))

    def test_source_line_names_data_sources_not_news_outlets(self):
        data = sample()
        data["log"] = ["ok    CNBC quotes (23)", "FAIL  Yahoo history: HTTPError", "ok    Nasdaq history NVDA (22)", "ok    Nasdaq earnings (0)",
                       "ok    FRED VIX history (32)", "ok    Top stories news.google.com (35)"]
        self.assertEqual(brief.sources(data), "CNBC, FRED, Nasdaq, Treasury.gov, Yahoo Finance")
        self.assertNotIn("Example", brief.sources(data))                 # outlets are credited on each headline instead
        data["log"] = ["ok    Nasdaq earnings (0)"]                      # nothing came back, so no credit
        self.assertEqual(brief.sources(data), "CNBC, Treasury.gov, Yahoo Finance")
        del data["log"]
        self.assertEqual(brief.sources(data), "CNBC, Treasury.gov, Yahoo Finance")
        data["log"] = ["ok    Treasury.gov 2026 (1)"]                    # fetched, but nothing on the page uses it
        data["curve"] = None
        data["rates"][3]["source"] = "CNBC"
        self.assertEqual(brief.sources(data), "CNBC, Yahoo Finance")
        for row in data["futures"] + data["indexes"] + data["cross"] + data["semis"] + [data["vix"], data["sox"]]:
            row["source"] = "CNBC" if row["source"] else None
        self.assertEqual(brief.sources(data), "CNBC")
        data["log"] = ["ok    Yahoo history (38)"]                       # Yahoo supplied the chart history
        self.assertEqual(brief.sources(data), "CNBC, Yahoo Finance")

    def test_empty_run_does_not_crash(self):
        data = sample()
        for row in data["futures"] + data["indexes"] + data["cross"] + data["semis"] + [data["vix"], data["sox"]]:
            row.update(last=None, prev=None, change=None, pct=None, extended=None, source=None, closes=[])
        for row in data["rates"]:
            row.update(last=None, prev=None, bp=None)
        data.update(stories=[], headlines=[], earnings=[], curve=None)
        self.assertIn("No market data came back", brief.to_markdown(data))
        self.assertIn("Nothing came back this run", brief.to_html(data))

    def test_small_helpers(self):
        self.assertTrue(brief.vix_read(12).startswith("calm"))
        self.assertTrue(brief.vix_read(35).startswith("stressed"))
        self.assertEqual(brief.spark([1, 2]), "")
        self.assertIn("polyline", brief.spark([1, 2, 3]))
        self.assertEqual(brief.cls(-1, "hide-s"), ' class="down hide-s"')
        self.assertEqual(brief.session(dt.datetime(2026, 12, 17, 14, 5, tzinfo=UTC)), "Pre-market")
        self.assertEqual(brief.session(dt.datetime(2026, 12, 17, 18, 0, tzinfo=UTC)), "Market open")
        self.assertEqual(brief.session(dt.datetime(2026, 12, 19, 18, 0, tzinfo=UTC)), "Weekend")

    def test_earnings(self):
        rows = brief.parse_earnings(json.dumps({"data": {"rows": [
            {"symbol": "MU", "name": "Micron Technology, Inc.", "marketCap": "$140,000,000,000", "time": "time-after-hours"},
            {"symbol": "TINY", "name": "Tiny Co", "marketCap": "$90,000,000", "time": "time-pre-market"},
            {"symbol": "NONE", "name": "No Cap", "marketCap": "N/A"}]}}))
        self.assertEqual([(r["symbol"], r["name"], r["when"]) for r in rows], [("MU", "Micron Technology", "after the close")])


class Output(unittest.TestCase):
    def test_dated_copies_keep_the_morning_brief(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            morning = sample()
            brief.write_files(morning, root, morning=True)
            later = sample()
            later["session"], later["slot"] = "After the close", "close"
            later["vix"]["last"] = 30.0
            brief.write_files(later, root)
            self.assertEqual(json.loads((root / "data/history/2026-12-17.json").read_text())["session"], "Pre-market")
            self.assertIn("Pre-market", (root / "docs/archive/2026-12-17.html").read_text())
            self.assertEqual(json.loads((root / "data/latest.json").read_text())["session"], "After the close")
            self.assertIn("After the close", (root / "docs/index.html").read_text())
            self.assertEqual(brief.saved_slot(root, "2026-12-17"), "close")
            self.assertIsNone(brief.saved_slot(root, "2026-12-18"))

    def test_no_prices_is_a_failed_run(self):
        import tempfile, io, contextlib
        data = sample()
        for row in data["futures"] + data["indexes"] + data["cross"] + data["semis"] + [data["vix"], data["sox"]]:
            row.update(last=None, prev=None, change=None, pct=None, extended=None)
        self.assertTrue(all(r["last"] is not None for r in data["rates"]))   # the rates are still there
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.json"
            path.write_text(json.dumps(data))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(brief.main(["--from-json", str(path), "--print"]), 1)   # rates alone do not make a brief


class Compatibility(unittest.TestCase):
    """The README promises Python 3.9 or later. These keep the code inside what 3.9 accepts."""

    SOURCE = (Path(__file__).resolve().parents[1] / "brief.py").read_text(encoding="utf8")

    def test_syntax_is_valid_for_python_3_9(self):
        import ast
        ast.parse(self.SOURCE, feature_version=(3, 9))

    @unittest.skipIf(sys.version_info < (3, 12), "older Pythons reject these forms by themselves")
    def test_f_strings_avoid_forms_added_in_python_3_12(self):
        import io, tokenize
        stack, bad = [], []
        for tok in tokenize.generate_tokens(io.StringIO(self.SOURCE).readline):
            name = tokenize.tok_name[tok.type]
            if name == "FSTRING_START":
                quote = tok.string.lstrip("rRfFbB")
                stack.append(None if quote in ('"""', "'''") else quote[:1])
            elif name == "FSTRING_END":
                stack.pop()
            elif stack and name != "FSTRING_MIDDLE":
                # inside a {...} expression: no backslash, and no string that reuses the outer quote
                if "\\" in tok.string or (name == "STRING" and stack[-1] and tok.string.lstrip("rRbBuU")[:1] == stack[-1]):
                    bad.append((tok.start[0], tok.string[:40]))
        self.assertEqual(bad, [])


class Schedule(unittest.TestCase):
    def test_three_builds_a_day(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            at = lambda h, m=5, d=17: dt.datetime(2026, 12, d, h, m, tzinfo=UTC)
            self.assertIsNone(brief.scheduled_slot(at(13), root)[0])              # 5:05 am PST
            self.assertEqual(brief.scheduled_slot(at(14), root)[0], "morning")    # 6:05 am PST
            (root / "data").mkdir()
            (root / "data" / "latest.json").write_text(json.dumps({"date": "2026-12-17", "slot": "morning"}))
            self.assertIsNone(brief.scheduled_slot(at(15), root)[0])              # 7:05 am: morning is done
            self.assertEqual(brief.scheduled_slot(at(17), root)[0], "midday")     # 9:05 am
            self.assertEqual(brief.scheduled_slot(at(21), root)[0], "close")      # 1:05 pm
            self.assertIsNone(brief.scheduled_slot(at(21, d=19), root)[0])        # Saturday


if __name__ == "__main__":
    unittest.main()
