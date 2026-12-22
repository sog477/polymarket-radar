"""Run the provenance engine without contacting any external service."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from polymarket_radar import cli, server
from polymarket_radar.store import Store
from polymarket_radar.echo import app, collect
from polymarket_radar.echo.engine import analyze, canonical, clock, documents


class EchoTest(TestCase):
    def setUp(self):
        self.case = collect.simulation()
        self.docs = self.case["documents"]
        self.rows = self.case["trades"]

    def result(self):
        return analyze(self.case)

    def test_trace(self):
        r = self.result()
        self.assertEqual(r["status"], "trace")
        self.assertEqual((r["counts"]["direct"], r["counts"]["indirect"]), (2, 2))
        self.assertEqual(r["documents"][2]["roots"], [0])
        self.assertEqual(
            r["loops"], [{"first": 0, "relay": 1, "last": 3, "alternatives": []}]
        )
        self.assertEqual(r["first"], {"post": 0, "news": 3})
        self.assertEqual(r["large"][0]["amount"], 1360)

    def test_counter_and_same_source(self):
        for i in range(2):
            self.docs.append(
                dict(
                    kind="primary",
                    origin="one issuer",
                    relation="counter",
                    reviewed=True,
                    title="Original",
                    url=f"https://news.org/{i}",
                    ts=self.rows[2]["timestamp"],
                )
            )
        r = self.result()
        self.assertEqual(r["counts"]["counter"], 1)
        self.assertEqual(r["counts"]["support"], 0)
        self.assertEqual(r["status"], "mixed")

    def test_late_primary_not_an_earlier_confounder(self):
        self.docs.append(
            dict(
                kind="primary",
                origin="late",
                relation="support",
                reviewed=True,
                title="Release",
                url="https://source.org/",
                ts=self.rows[-1]["timestamp"],
            )
        )
        self.assertEqual(self.result()["status"], "trace")
        self.assertEqual(analyze(self.case, self.docs[3]["ts"])["counts"]["support"], 0)

    def test_manual_review_required(self):
        self.docs[0]["reviewed"] = False
        r = self.result()
        self.assertTrue(r["documents"][0]["candidate"])
        self.assertTrue(r["documents"][1]["relay_hint"])
        self.assertTrue(r["documents"][2]["relay_hint"])
        self.assertEqual(r["counts"]["indirect"], 0)
        self.assertFalse(r["loops"])

    def test_link_removed_not_a_relay(self):
        self.docs[1]["links"] = []
        self.docs[1]["title"] = self.docs[0]["title"]
        r = self.result()
        self.assertFalse(r["loops"])
        self.assertEqual(r["documents"][1]["similar"], 0)

    def test_no_future_edges(self):
        self.docs[1]["links"] = [self.docs[3]["url"]]
        r = self.result()
        self.assertEqual(r["documents"][1]["parents"], [])
        self.assertEqual(r["documents"][1]["ambiguous_time"], 1)
        self.assertFalse(r["loops"])

    def test_same_minute(self):
        d = self.docs[0]
        d["precision"] = "minute"
        self.docs[1]["ts"] = d["ts"] + 30
        r = self.result()
        self.assertFalse(r["loops"])
        self.assertEqual(r["documents"][0]["ties"], 1)
        self.assertEqual(len(analyze(self.case, d["ts"] + 25)["documents"]), 0)

    def test_target_cutoff(self):
        t = self.docs[0]["ts"]
        r = analyze(self.case, t)
        self.assertEqual(len(r["documents"]), 1)
        self.assertFalse(r["loops"])
        self.assertFalse(r["documents"][0]["bounded"])
        self.assertEqual(r["documents"][0]["after"]["n"], 0)
        self.assertLessEqual(r["end"], t)

    def test_retrospective_prices(self):
        self.docs[0]["quote"] = None
        self.assertFalse(self.result()["loops"])
        self.docs[0]["quote"] = 90
        self.assertFalse(self.result()["loops"])

    def test_single_event_duplicate(self):
        baseline = self.result()
        self.rows.append(dict(self.rows[35], size="5000.00"))
        self.rows.append(dict(self.rows[35], outcome="No"))
        self.rows.append(dict(self.rows[35], condition_id="other"))
        r = self.result()
        self.assertEqual(r["counts"]["other"], 2)
        self.assertEqual(r["counts"]["duplicate"], 1)
        self.assertEqual(baseline["large"], r["large"])
        self.assertEqual(baseline["series"], r["series"])

    def test_sell_only(self):
        for t in self.rows:
            t["side"] = "SELL"
        r = self.result()
        self.assertFalse(r["loops"])
        self.assertEqual(r["documents"][0]["after"]["buy"], 0)
        self.assertEqual(r["documents"][0]["ratio"], None)

    def test_split_fills(self):
        self.rows[35]["size"] = 2000
        self.rows.append(dict(self.rows[35], size=3000))
        self.assertEqual(self.result()["large"][0]["amount"], 1360)

    def test_mismatched_tokens(self):
        self.rows[3]["token_id"] = "extra"
        with self.assertRaises(ValueError):
            self.result()

    def test_dedup_reviewed(self):
        self.docs.append(
            dict(
                self.docs[0],
                url=self.docs[0]["url"] + "?utm_source=x#top",
                reviewed=False,
                ts=self.rows[1]["timestamp"],
            )
        )
        r = self.result()
        self.assertEqual(r["counts"]["repeated"], 1)
        self.assertEqual(r["status"], "trace")

    def test_bad_urls_and_times(self):
        self.assertEqual(
            canonical("https://WWW.Twitter.com/aa/status/34?utm_medium=x"),
            canonical("https://x.com/aa/status/34"),
        )
        for url in ("javascript:alert(1)", "file:///foo", "https://user@abc.org/"):
            with self.assertRaises(ValueError):
                canonical(url)
        with self.assertRaises(ValueError):
            clock("2026-01-01T08:32:00")
        self.assertEqual(
            clock("2026-01-01T08:32:00+08:00"), clock("2026-01-01T00:32:00Z")
        )

    def test_no_implied_evidence(self):
        self.docs[0]["relation"] = "support"
        with self.assertRaises(ValueError):
            self.result()

    def test_real_case(self):
        r = analyze(collect.satoshi())
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["counts"]["kept"], 17149)
        self.assertEqual(r["counts"]["support"], 0)
        self.assertEqual(r["counts"]["counter"], 1)
        self.assertEqual(r["documents"][7]["parents"], [0])
        self.assertAlmostEqual(r["documents"][7]["after"]["buy"], 3474.05)
        self.assertFalse(r["documents"][1]["bounded"])

    def test_safe_html(self):
        self.case["title"] = '</script><script>alert("foo")</script>'
        page = app.page([self.result()])
        self.assertNotIn(self.case["title"], page)
        self.assertIn("\\u003c/script>", page)

    def test_delayed_relay(self):
        self.docs[1]["ts"] = self.docs[0]["ts"] + 1700
        r = self.result()
        self.assertEqual(r["status"], "partial")
        self.assertTrue(r["documents"][0]["checks"]["后窗内存在明确转引"])

    def test_rss_anchor_extraction(self):
        xml = b'<rss><channel><item><title>Quoted story</title><link>https://news.org/</link><pubDate>Sat, 05 Dec 2026 11:30:00 GMT</pubDate><description><![CDATA[<a href="https://other.org/article">source</a>]]></description></item></channel></rss>'
        row = next(collect.feed(xml, "RSS"))
        self.assertEqual(row["links"], ["https://other.org/article"])
        self.assertFalse(row["reviewed"])

    def test_rss_and_atom(self):
        xml = b"<rss><channel><item><title>Polymarket price 33%</title><link>https://news.org/</link><pubDate>Sat, 05 Dec 2026 11:30:00 GMT</pubDate></item></channel></rss>"
        rows = list(collect.feed(xml, "rss"))
        self.assertTrue(documents(rows, None)[0][0]["candidate"])
        xml = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>News</title><link href="https://example.org/"/><published>2026-12-05T11:30:00Z</published></entry></feed>'
        self.assertEqual(list(collect.feed(xml, "atom"))[0]["ts"], rows[0]["ts"])
        with self.assertRaises(ValueError):
            list(collect.feed(b"<!DOCTYPE rss><rss/>", "test"))

    def test_missing_channels(self):
        with patch.object(collect, "fetch", side_effect=TimeoutError("offline")):
            collect.discover(self.case, "topic")
        self.assertTrue(all(x["error"] == "offline" for x in self.case["channels"]))
        self.assertEqual(self.result()["status"], "trace")

    def test_round_trip(self):
        with TemporaryDirectory() as root:
            p = Path(root)
            self.assertEqual(cli.main(["echo", "--case", "demo", "--out", root]), 0)
            original = (p / "report.json").read_bytes()
            self.assertEqual(
                cli.main(
                    ["echo", "--input", str(p / "snapshot.json.gz"), "--out", root]
                ),
                0,
            )
            self.assertEqual(original, (p / "report.json").read_bytes())

    def test_api(self):
        with Store(":memory:") as db:
            s = server.make_server(db, port=0)
            thread = threading.Thread(target=s.serve_forever, daemon=True)
            thread.start()
            try:

                def post(obj, origin=None):
                    req = Request(
                        f"http://127.0.0.1:{s.server_port}/api/echo",
                        data=json.dumps(obj).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    if origin:
                        req.add_header("Origin", origin)
                    with urlopen(req, timeout=5) as r:
                        return json.load(r)

                with patch.object(app, "live") as live:
                    for payload, origin, code in [
                        ({"mode": "live"}, None, 403),
                        ({"mode": "demo", "query": "X"}, None, 403),
                        ({"mode": "demo"}, "https://another.example", 403),
                        ({}, None, 400),
                    ]:
                        with self.assertRaises(HTTPError) as err:
                            post(payload, origin)
                        self.assertEqual(err.exception.code, code)
                    live.assert_not_called()
                self.assertEqual(
                    post({"mode": "snapshot", "snapshot": self.case})["result"][
                        "status"
                    ],
                    "trace",
                )
            finally:
                s.shutdown()
                thread.join()
                s.server_close()


class EchoWorkbenchPageTests(TestCase):
    """The served /echo page carries the function switcher, read-only hint and archived CN cases."""

    @staticmethod
    def blob(html):
        start = html.index("const { reports, online, topics: savedTopics } = ")
        start += len("const { reports, online, topics: savedTopics } = ")
        end = html.index(";\n", start)
        return json.loads(html[start:end])

    def test_page_has_site_menu_offline_hint_and_escapes_data(self):
        page = app.page([], False)
        for marker in ('id="siteMenu"', "切换功能", 'href="/" role="menuitem"', 'href="/echo#agenda"',
                       'href="/api/health"', 'id="offlineHint"', "只读模式", "--allow-scan",
                       "① Polymarket Radar", "② EchoMarket"):
            self.assertIn(marker, page, marker)
        self.assertEqual(self.blob(page)["online"], False)
        self.assertEqual(self.blob(app.page([], True))["online"], True)
        # static offline export (online=None) keeps the hint hidden at render time
        self.assertEqual(self.blob(app.page([], None))["online"], None)

    def test_dashboard_merges_archived_cn_cases_and_caches_per_online_flag(self):
        import gzip

        data = collect.simulation()
        data["topic"] = {"input": "合成 演示 主题", "query": "synthetic demo"}
        with TemporaryDirectory() as root:
            base = Path(root)
            (base / "cases").mkdir()
            (base / "cases" / "demo.json.gz").write_bytes(
                gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8")))
            index = base / "index.json"
            index.write_text(json.dumps({"cases": [
                {"files": {"snapshot": "../outside.json.gz"}},
                {"files": {"snapshot": "cases/missing.json.gz"}},
                {"files": {}},
                {"files": {"snapshot": "cases/demo.json.gz"}},
            ]}), encoding="utf-8")
            with patch.object(app, "CN_CASES_INDEX", index):
                app.dashboard.cache_clear()
                try:
                    offline = self.blob(app.dashboard(False))
                    online = self.blob(app.dashboard(True))
                finally:
                    app.dashboard.cache_clear()
        # 2 built-in reports (satoshi + synthetic demo) plus the one archived case
        self.assertEqual(len(offline["reports"]), 3)
        self.assertEqual([t["input"] for t in offline["topics"]], ["合成 演示 主题"])
        self.assertEqual(offline["reports"][2]["topic"]["input"], "合成 演示 主题")
        self.assertEqual(len(online["reports"]), 3)
        self.assertEqual(online["online"], True)
        self.assertEqual(offline["online"], False)

    def test_archived_cn_cases_tolerates_missing_or_bad_index(self):
        with TemporaryDirectory() as root:
            with patch.object(app, "CN_CASES_INDEX", Path(root) / "nope.json"):
                self.assertEqual(app.archived_cn_cases(), ([], []))
            broken = Path(root) / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            with patch.object(app, "CN_CASES_INDEX", broken):
                self.assertEqual(app.archived_cn_cases(), ([], []))
            empty = Path(root) / "empty.json"
            empty.write_text(json.dumps({"cases": "nope"}), encoding="utf-8")
            with patch.object(app, "CN_CASES_INDEX", empty):
                self.assertEqual(app.archived_cn_cases(), ([], []))

    def test_repo_archive_index_is_loaded_when_present(self):
        if not app.CN_CASES_INDEX.exists():
            self.skipTest("reports/echomarket not copied in this tree")
        reports, topics = app.archived_cn_cases()
        self.assertEqual(len(reports), 7)
        self.assertEqual(len(topics), 7)
        self.assertEqual(topics[0]["input"], "英伟达 恢复 中国 AI 芯片 出货")
        for report in reports:
            self.assertEqual(report["status"], "insufficient")
            self.assertIn("topic", report)

    def test_served_echo_route_reflects_allow_scan(self):
        with Store(":memory:") as db:
            for allow in (False, True):
                srv = server.make_server(db, port=0, allow_scan=allow, quiet=True)
                thread = threading.Thread(target=srv.serve_forever, daemon=True)
                thread.start()
                try:
                    with urlopen(f"http://127.0.0.1:{srv.server_port}/echo", timeout=10) as r:
                        html = r.read().decode("utf-8")
                finally:
                    srv.shutdown()
                    thread.join(timeout=5)
                    srv.server_close()
                self.assertEqual(self.blob(html)["online"], allow)
                self.assertIn('id="siteMenu"', html)
                self.assertIn("只读模式", html)
                self.assertGreaterEqual(len(self.blob(html)["reports"]), 2)
