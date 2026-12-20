"""Offline invariants for point-in-time replay, investigations and graph evidence."""

from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch

from polymarket_radar import investigate, monitor, onchain, render, replay, webui
from polymarket_radar.client import DataSourceError, TradeBatch
from polymarket_radar.detector import detect_accumulation, detect_disputed_whales
from polymarket_radar.models import Market, Trade
from polymarket_radar.states import States, observe
from polymarket_radar.store import Store

W = "0x" + "a" * 40
V = "0x" + "b" * 40
CID = "0x" + "c" * 64


def fill(ts, size=12000, price="0.5", who=W, cid=CID, token="9", side="BUY"):
    return Trade(
        who, side, token, cid, Decimal(size), Decimal(price), ts, f"0x{ts}", "Example", "example", "No"
    )


def event(ts, kind="disputed", delay=0):
    return {"condition_id": CID, "kind": kind, "timestamp": ts, "known_at": ts + delay}


def client_for(rows, complete=True):
    client = Mock()
    market = Market.from_gamma(
        {
            "conditionId": CID,
            "question": "Example?",
            "umaResolutionStatus": "disputed",
            "clobTokenIds": ["7", "9"],
            "outcomes": ["Yes", "No"],
        }
    )
    client.trades.return_value = TradeBatch(rows, 1, complete)
    client.market_by_condition.return_value = market
    client.market_by_slug.return_value = market
    client.disputed_markets.return_value = [market]
    client.activity.return_value = ([], True)
    client.positions.return_value = ([], True)
    client.value.return_value = Decimal(0)
    client.book.side_effect = DataSourceError("closed")
    client.prices_history.return_value = []
    return client


class TimelineTests(TestCase):
    def test_unknown_never_uses_current_flag(self):
        self.assertFalse(detect_disputed_whales([fill(100)], disputed=True))
        self.assertFalse(detect_disputed_whales([fill(100)], states=States([event(101)])))

    def test_known_at_and_exclusive_end(self):
        states = States([event(105, "resolved"), event(90, delay=10)])
        for ts in [90, 99, 105, 106]:
            self.assertFalse(detect_disputed_whales([fill(ts)], states=states))
        self.assertTrue(detect_disputed_whales([fill(100)], states=states))

    def test_pre_dispute_buys_are_not_in_window_but_count_for_age(self):
        states = States([event(100)])
        self.assertFalse(detect_disputed_whales([fill(99), fill(101, 8000)], states=states))
        a = detect_disputed_whales([fill(80), fill(101)], states=states)[0]
        self.assertEqual((a.trade_count, a.first_seen_at, a.window_start_at), (1, 80, 101))

    def test_reopened_and_stale_events(self):
        states = States([event(100), event(105, "resolved"), event(102, delay=6), event(110)])
        self.assertIsNone(states.dispute(CID, 109))
        self.assertFalse(detect_disputed_whales([fill(103, 7000), fill(111, 7000)], states=states))

    def test_gate_before_first_signal(self):
        rows = [fill(10, 18000, cid="other", token="8", side="SELL"), fill(100), fill(105)]
        a = detect_disputed_whales(rows, states=States([event(50)]))[0]
        self.assertEqual(a.first_alert_at, 105)

    def test_live_observations_expire(self):
        markets = client_for([]).disputed_markets()
        with Store() as store:
            self.assertIsNone(observe(markets, store, 100).dispute(CID, 99))
            self.assertEqual(observe(markets, store, 160).dispute(CID, 151), 100)
            self.assertIsNone(observe(markets, store, 800).dispute(CID, 161))
            observe([], store, 810)
            self.assertIsNone(observe(markets, store, 820).dispute(CID, 819))

    def test_closed_market(self):
        self.assertFalse(detect_accumulation([fill(101, price="0.1")], states=States([event(100, "closed")])))


class ReplayTests(TestCase):
    def setUp(self):
        self.db = replay.open_archive(":memory:")
        self.addCleanup(self.db.close)

    def add(self, *rows):
        with self.db:
            replay.insert(self.db, [t.to_row() for t in rows])

    def run_replay(self, **kw):
        return replay.replay(self.db, States([event(5)]), 100, horizon=10, tolerance=4, **kw)

    def test_first_not_best_and_dedup(self):
        self.add(fill(20), fill(20), fill(21, 10, "0.55", V), fill(31, 5, "0.65", V), fill(150, 999999))
        r = self.run_replay(complete=True)
        self.assertEqual(r["coverage"]["rows"], 4)
        a = [s for s in r["signals"] if s["kind"] == "disputed_whale"]
        self.assertEqual(len(a), 1)
        self.assertEqual((a[0]["ts"], a[0]["change_pp"]), (20, 10))
        self.assertEqual(
            a[0]["score"], detect_disputed_whales([fill(20)], states=States([event(5)]))[0].score
        )

    def test_boundary_and_missing_prices(self):
        self.add(fill(91), fill(92, 10, who=V), fill(100, who=V), fill(101, 1), fill(150, 2))
        r = self.run_replay(complete=True)["summary"]
        self.assertEqual(r["train"]["disputed_whale"]["statuses"], {"purged": 1})
        self.assertEqual(r["test"]["disputed_whale"]["statuses"], {"no_mark": 1})
        self.assertIsNone(r["test"]["disputed_whale"]["up_rate"])

    def test_no_wallet_history_no_final_alert(self):
        self.add(fill(10), fill(150))
        result = self.run_replay()
        self.assertEqual(result["coverage"]["candidate_wallets"]["missing_history"], 1)
        self.assertEqual(result["summary"]["train"]["disputed_whale"]["signals"], 0)

    def test_progress_and_cursor_recovery(self):
        c = Mock(data_api="https://example.org", pause=0)
        c._get.side_effect = [
            {"data": [fill(100).to_row()], "pagination": {"has_more": True, "next_cursor": "A"}},
            {"data": [fill(99).to_row()], "pagination": {"has_more": True, "next_cursor": "A"}},
            {"data": [fill(98).to_row()], "pagination": {"has_more": False}},
        ]
        with self.assertRaises(DataSourceError):
            replay.download(self.db, c, 2)
        replay.download(self.db, c, 2)
        self.assertIn("cursor=A", c._get.call_args.args[0])
        self.assertEqual(self.db.execute("select count(*) from fills").fetchone()[0], 2)

    def test_interval_validation(self):
        self.add(fill(1), fill(100))
        with self.assertRaises(ValueError):
            self.run_replay(start=110)


class InvestigationTests(TestCase):
    def test_unknown_dispute_and_truncated_wallet(self):
        r = investigate.investigate(client_for([fill(15)], False), W, chain=False).to_dict()
        self.assertIsNone(r["alert"])
        self.assertIsNone(r["profile"]["target_concentration"])
        self.assertIsNone(r["pnl"]["realized_pnl_usdc"])
        self.assertTrue(r["meta"]["gaps"])
        for f in [webui.case_page, render.report_text, render.report_markdown]:
            self.assertIn("Example?", f(r))

    def test_no_fills_or_sell_only(self):
        for rows in ([], [fill(30, side="SELL")]):
            r = investigate.investigate(client_for(rows), W, condition=CID, chain=False).to_dict()
            self.assertIsNone(r["alert"])
            self.assertIn("Example?", webui.case_page(r))
            self.assertIn("Example?", render.report_markdown(r))

    def test_auto_report_dedup_and_store(self):
        c = client_for([fill(20)])
        with Store() as store, patch.object(investigate, "chain_for", return_value={}) as chain:
            for _ in range(2):
                o = monitor.run_scan_once(store, client=c, states=States([event(10)]), auto_report=True)[0]
                self.assertEqual(o.status, "ok")
            chain.assert_called_once()
            self.assertEqual(len(store.list_reports()), 1)
            r = store.get_report(store.list_reports()[0]["case_id"])
            self.assertEqual(r["alert"]["kind"], "disputed_whale")
            self.assertEqual(r["meta"]["token_id"], "9")

    def test_shared_source_dedup_services_and_time(self):
        def report(w, ts):
            hops = [
                {
                    "timestamp": ts,
                    "kind": "transfer",
                    "chain": "Polygon",
                    "from_address": x,
                    "to_address": w,
                    "asset": "USDC",
                    "amount": 100,
                    "tx_hash": w + x,
                }
                for x in ["source", onchain.RELAY_SOLVER]
            ]
            return {
                "market": {"condition_id": CID},
                "meta": {"wallet": w, "token_id": "9", "window_fills": [{"timestamp": ts, "tx_hash": w}]},
                "funding": {"hops": hops},
            }

        rows = [report(W, 100), report(V, 119), report(V, 119)]
        r = investigate.correlate(rows, 20)
        self.assertEqual(len(r["common_sources"]), 1)
        self.assertEqual(len(r["common_sources"][0]["transfers"]), 2)
        self.assertEqual(len(r["pairs"][0]["evidence"]), 2)
        self.assertFalse(investigate.correlate(rows, 10, exclude=["source"])["pairs"])
        self.assertFalse(investigate.correlate(rows, 20, as_of=105)["pairs"])


class WorkflowTests(TestCase):
    def test_observation_archive_round_trip(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        markets = client_for([]).disputed_markets()
        with TemporaryDirectory() as temp:
            path = Path(temp) / "observations.db"
            with Store(path) as store:
                observe(markets, store, 10)
                observe(markets, store, 90)
                observe([], store, 180)
                self.assertEqual(investigate.observed_states(store).dispute(CID, 80), 10)
            states = States.load(path)
            self.assertEqual(states.dispute(CID, 90), 10)
            self.assertIsNone(states.dispute(CID, 91))

    def test_investigation_http_and_alert(self):
        import json
        import threading
        from http.client import HTTPConnection

        from polymarket_radar import server

        client = client_for([fill(25)])
        with Store() as store, patch.object(investigate, "chain_for", return_value={}):
            alert = detect_disputed_whales([fill(25)], states=States([event(10)]))[0]
            store.save_alert(alert)
            for allow in (False, True):
                with server.make_server(
                    store, "127.0.0.1", 0, allow_scan=allow, quiet=True, client_factory=lambda: client
                ) as srv:
                    thread = threading.Thread(
                        target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
                    )
                    thread.start()
                    conn = HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
                    try:
                        conn.request("GET", "/")
                        page = conn.getresponse().read().decode()
                        self.assertEqual('id="investigate-form"' in page, allow)
                        for form in [{"alert_id": alert.alert_id}, {"wallet": W}]:
                            conn.request(
                                "POST",
                                "/api/investigate",
                                json.dumps(form),
                                {"Content-Type": "application/json"},
                            )
                            response = conn.getresponse()
                            payload = json.loads(response.read())
                            self.assertEqual(response.status, 200 if allow else 403, payload)
                            if allow:
                                conn.request("GET", "/case/" + payload["case_id"])
                                self.assertIn(b"Example?", conn.getresponse().read())
                        conn.request("GET", "/api/links")
                        self.assertEqual(json.loads(conn.getresponse().read())["wallets"], int(allow))
                    finally:
                        conn.close()
                        srv.shutdown()
                        thread.join(timeout=2)

    def test_alert_on_current_dispute_only(self):
        rows = [fill(30, 100000), fill(110)]
        states = States([event(1), event(40, "resolved"), event(100)])
        with Store() as store:
            scan = monitor.run_scan_once(store, client=client_for(rows), states=states)[0]
            self.assertEqual(scan.alerts[0]["window_start_at"], 110)
            self.assertEqual(scan.alerts[0]["first_alert_at"], 110)

    def test_cursor_missing_cannot_certify_complete_history(self):
        from polymarket_radar.client import PolymarketClient

        client = PolymarketClient(pause=0)
        with patch.object(
            client, "_get", return_value={"data": [fill(5).to_row()], "pagination": {"has_more": True}}
        ):
            self.assertFalse(client.trades(wallet=W).complete)
