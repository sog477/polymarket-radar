"""Deterministic tests for clients, SQLite store, monitor, workbench UI/server and CLI.

No test here touches the network: HTTP handlers run on an ephemeral localhost
port with a fake client factory, and the CLI paths exercised are all offline
(snapshots in ``data/cases``).
"""

from __future__ import annotations

import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from polymarket_radar import cli, monitor, render, server, webui
from polymarket_radar.client import DataSourceError, PolymarketClient, TradeBatch
from polymarket_radar.detector import DisputedConfig, RadarConfig
from polymarket_radar.models import Market, OrderBook, PricePoint, Trade
from polymarket_radar.store import Store

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "data" / "cases"


def _trade(ts, amount, price="0.70", wallet="0xnew", condition="0xdisp", token="tok-no",
           title="Disputed?", side="BUY", outcome="No", name=""):
    price = Decimal(price)
    return Trade(
        wallet=wallet, side=side, token_id=token, condition_id=condition,
        size=Decimal(amount) / price, price=price, timestamp=ts,
        transaction_hash=f"0x{wallet[-4:]}{ts}", title=title, slug="disputed-market",
        outcome=outcome, name=name,
    )


def _market_row(condition="0xdisp", question="Will X happen?", slug="disputed-market",
                uma="disputed", closed=False):
    return {
        "conditionId": condition,
        "question": question,
        "slug": slug,
        "outcomes": json.dumps(["Yes", "No"]),
        "clobTokenIds": json.dumps(["tok-yes", "tok-no"]),
        "volume": "12345.6",
        "liquidity": "789.0",
        "endDate": "2027-01-01T00:00:00Z",
        "closed": closed,
        "umaResolutionStatus": uma,
        "resolvedBy": "0x0000000000000000000000000000000000000001",
        "questionID": "0xq",
        "createdAt": "2026-12-01T00:00:00Z",
        "outcomePrices": json.dumps(["0.3", "0.7"]),
    }


def _report_client(base, wallet, rows):
    """FakeClient extended with the read-only calls ``investigate`` makes for ``wallet``."""
    from decimal import Decimal as D

    base.wallet_trades = {wallet: TradeBatch(rows, 1, True)}

    def market_by_condition(cid):
        base.calls.append({"method": "market_by_condition", "condition": cid})
        return base.markets[0]

    base.market_by_condition = market_by_condition
    base.market_by_slug = lambda slug: base.markets[0]
    base.prices_history = lambda token, **kw: [PricePoint(1000, D("0.70")), PricePoint(1100, D("0.70"))]
    base.book = lambda token: OrderBook(
        token_id=token, timestamp_ms=1, bids=[(D("0.69"), D("100"))], asks=[(D("0.70"), D("100"))],
        last_trade_price=D("0.70"),
    )
    base.activity = lambda w, **kw: ([], True)
    base.positions = lambda w, **kw: ([], True)
    base.value = lambda w: D(0)
    return base


class FakeClient:
    """Minimal stand-in for PolymarketClient used by monitor / server tests."""

    def __init__(self, *, markets=None, condition_trades=None, wallet_trades=None, fail=False):
        self.markets = markets if markets is not None else [
            Market.from_gamma(_market_row())
        ]
        self.condition_trades = condition_trades or {}
        self.wallet_trades = wallet_trades or {}
        self.fail = fail
        self.calls: list[dict] = []

    def disputed_markets(self):
        self.calls.append({"method": "disputed_markets"})
        if self.fail:
            raise DataSourceError("gamma down")
        return list(self.markets)

    def trades(self, *, wallet=None, condition=None, **kwargs):
        self.calls.append({"method": "trades", "wallet": wallet, "condition": condition, **kwargs})
        if self.fail:
            raise DataSourceError("data api down")
        if wallet:
            return self.wallet_trades.get(wallet, TradeBatch([], 1, True))
        return self.condition_trades.get(condition, TradeBatch([], 1, True))


def _disputed_fixture_client():
    """One disputed market; the target wallet has 3 buys of 2,500 → 7,500 USDC."""
    rows = [_trade(1000 + i * 60, 2500, wallet="0xbeef0001") for i in range(3)]
    # Context feed includes only the same rows; wallet history is the same set.
    return FakeClient(
        markets=[Market.from_gamma(_market_row())],
        condition_trades={"0xdisp": TradeBatch(rows, 1, True)},
        wallet_trades={"0xbeef0001": TradeBatch(rows, 1, True)},
    )


def _new_disputed_client():
    rows = [_trade(1000 + i * 60, 2500, wallet="0xbeef0001") for i in range(3)]
    # A SELL on another market counts toward turnover → concentration < 1 once
    # the full wallet history is pulled in.
    rows += [_trade(900, 500, "0.50", wallet="0xbeef0001", condition="0xother", token="other", side="SELL")]
    return FakeClient(
        markets=[Market.from_gamma(_market_row())],
        condition_trades={"0xdisp": TradeBatch([r for r in rows if r.condition_id == "0xdisp"], 1, True)},
        wallet_trades={"0xbeef0001": TradeBatch(rows, 1, True)},
    )


class _FakeHTTPResponse:
    """File-like context manager over JSON bytes, for mocking urllib.request.urlopen."""

    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        return self._payload


# ---------------------------------------------------------------------------
# Client paging (mocked _get, no network)
# ---------------------------------------------------------------------------


class ClientPagingTests(unittest.TestCase):
    def setUp(self):
        self.client = PolymarketClient(retries=0, pause=0)

    def test_activity_and_positions_paginate_with_cursor_then_offset(self):
        pages = [
            {"data": [{"type": "TRADE"}], "pagination": {"has_more": True, "next_cursor": "c1"}},
            {"data": [{"type": "REDEEM"}], "pagination": {"has_more": True, "next_cursor": None}},
            {"data": [{"type": "YIELD"}], "pagination": {"has_more": False}},
        ]
        with patch.object(self.client, "_get", side_effect=pages) as get:
            rows, complete = self.client.activity("0xWALLET", page_size=10)
        self.assertTrue(complete)
        self.assertEqual([r["type"] for r in rows], ["TRADE", "REDEEM", "YIELD"])
        urls = [c.args[0] for c in get.call_args_list]
        self.assertIn("/activity?user=0xWALLET&limit=10", urls[0])
        self.assertIn("cursor=c1", urls[1])
        self.assertIn("offset=2", urls[2])
        with patch.object(self.client, "_get", side_effect=pages) as get:
            rows, complete = self.client.positions("0xWALLET", max_pages=1, page_size=5)
        self.assertFalse(complete)
        self.assertEqual(len(rows), 1)
        self.assertIn("/positions?user=0xWALLET&limit=5", get.call_args.args[0])

    def test_activity_rejects_non_list_payload(self):
        with patch.object(self.client, "_get", return_value={"data": "nope"}):
            with self.assertRaises(DataSourceError):
                self.client.activity("0xw")

    def test_value_requires_value_field(self):
        with patch.object(self.client, "_get", return_value={"data": {"value": "99373.111083"}}):
            self.assertEqual(self.client.value("0xw"), Decimal("99373.111083"))
        with patch.object(self.client, "_get", return_value={"data": {}}):
            with self.assertRaises(DataSourceError):
                self.client.value("0xw")

    def test_prices_history_cursor_paging_and_interval_alias(self):
        pages = [
            {"data": [{"timestamp": 300, "price": 0.2, "resolution_seconds": 300},
                      {"timestamp": 100, "price": 0.1}], "pagination": {"has_more": True, "next_cursor": "p2"}},
            {"data": [{"timestamp": 200, "price": 0.15}, {"timestamp": 100, "price": 0.1}],
             "pagination": {"has_more": False}},
        ]
        with patch.object(self.client, "_get", side_effect=pages) as get:
            points = self.client.prices_history("tok", start=100, end=400, bucket_seconds=300)
        self.assertEqual([(p.timestamp, p.price) for p in points],
                         [(100, Decimal("0.1")), (200, Decimal("0.15")), (300, Decimal("0.2"))])
        self.assertEqual(points[1].resolution_seconds, 300)  # default bucket when omitted
        first = get.call_args_list[0].args[0]
        self.assertIn("token_id=tok", first)
        self.assertIn("start=100", first)
        self.assertIn("end=400", first)
        self.assertIn("bucket_seconds=300", first)
        self.assertIn("cursor=p2", get.call_args_list[1].args[0])
        with patch.object(self.client, "_get", return_value={"data": [{"timestamp": 5, "price": "0.5"}]}) as get:
            self.client.prices_history("tok", interval="1m")
        self.assertIn("interval=1m", get.call_args.args[0])
        with self.assertRaises(ValueError):
            self.client.prices_history("tok")
        with patch.object(self.client, "_get", return_value={"data": None}):
            with self.assertRaises(DataSourceError):
                self.client.prices_history("tok", start=1)

    def test_disputed_markets_filters_and_paginates(self):
        rows = [_market_row(condition="0xaaa", uma="disputed"),
                _market_row(condition="0xbbb", uma="resolved"),
                _market_row(condition="0xaaa", uma="disputed")]
        with patch.object(self.client, "_get", return_value=rows) as get:
            markets = self.client.disputed_markets(max_pages=1, page_size=50)
        self.assertEqual([m.condition_id for m in markets], ["0xaaa"])
        url = get.call_args.args[0]
        self.assertIn("closed=false", url)
        self.assertIn("uma_resolution_status=disputed", url)
        self.assertIn("limit=50", url)
        self.assertIn("offset=0", url)
        # full page → second request with offset=50
        with patch.object(self.client, "_get", side_effect=[rows, []]) as get:
            self.client.disputed_markets(max_pages=3, page_size=3)
        self.assertIn("offset=3", get.call_args_list[1].args[0])

    def test_market_by_condition_falls_back_to_closed_true(self):
        resolved = _market_row(condition="0xCLOSED", closed=True, uma="resolved")
        with patch.object(self.client, "_get", side_effect=[[], [resolved]]) as get:
            market = self.client.market_by_condition("0xclosed")
        self.assertEqual(market.condition_id, "0xclosed")
        self.assertTrue(market.closed)
        self.assertIn("closed=true", get.call_args_list[1].args[0])
        with patch.object(self.client, "_get", return_value=[]):
            with self.assertRaises(DataSourceError):
                self.client.market_by_condition("0xnope")

    def test_market_by_slug_and_condition_and_event(self):
        row = _market_row(condition="0xAbC", slug="some-slug")
        with patch.object(self.client, "_get", side_effect=[DataSourceError("x"), [row]]) as get:
            market = self.client.market_by_slug("some-slug")
        self.assertEqual(market.condition_id, "0xabc")
        self.assertIn("closed=true", get.call_args_list[1].args[0])
        with patch.object(self.client, "_get", return_value=[row]):
            self.assertEqual(self.client.market_condition("some-slug"), "0xabc")
        with patch.object(self.client, "_get", return_value=[{"slug": "ev", "id": 1}]):
            self.assertEqual(self.client.event_by_slug("ev")["id"], 1)
        with patch.object(self.client, "_get", return_value=[]):
            with self.assertRaises(DataSourceError):
                self.client.event_by_slug("ev")

    def test_book_validates_payload_shape(self):
        good = {"asset_id": "t", "timestamp": "1", "bids": [{"price": "0.4", "size": "2"}],
                "asks": [{"price": "0.6", "size": "3"}], "tick_size": "0.01", "last_trade_price": "0.5"}
        with patch.object(self.client, "_get", return_value=good):
            book = self.client.book("t")
        self.assertEqual(book.bids, [(Decimal("0.4"), Decimal("2"))])
        self.assertEqual(book.tick_size, Decimal("0.01"))
        with patch.object(self.client, "_get", return_value={"error": "not found"}):
            with self.assertRaises(DataSourceError):
                self.client.book("t")
        with patch.object(self.client, "_get", return_value={"mid": "0.42"}):
            self.assertEqual(self.client.midpoint("t"), Decimal("0.42"))
        with patch.object(self.client, "_get", return_value={}):
            with self.assertRaises(DataSourceError):
                self.client.midpoint("t")

    def test_retry_policy_is_exhaustive_for_5xx_but_not_4xx(self):
        client = PolymarketClient(retries=2, pause=0)
        calls = {"n": 0}

        def flaky(url, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(url, 503, "busy", {}, io.BytesIO(b"busy"))
            if calls["n"] == 2:
                raise urllib.error.URLError("transient")
            return _FakeHTTPResponse(b'{"ok": true}')

        with patch("urllib.request.urlopen", side_effect=flaky):
            self.assertEqual(client._get("http://x/ok"), {"ok": True})
        self.assertEqual(calls["n"], 3)
        calls["n"] = 0

        def not_found(url, **kwargs):
            calls["n"] += 1
            raise urllib.error.HTTPError(url, 404, "missing", {}, io.BytesIO(b"missing"))

        with patch("urllib.request.urlopen", side_effect=not_found):
            with self.assertRaises(DataSourceError):
                client._get("http://x/missing")
        self.assertEqual(calls["n"], 1)  # 4xx is not retried


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class StoreTests(unittest.TestCase):
    def _alert(self, alert_id="a1", kind="disputed_whale", score=77, as_of=2000, **over):
        payload = {
            "alert_id": alert_id, "kind": kind, "wallet": "0xw", "wallet_name": "alice",
            "condition_id": "0xc", "token_id": "0xt", "market": "Question", "slug": "q",
            "outcome": "No", "score": score, "trade_count": 2, "shares": 100.0,
            "notional": 70.0, "vwap": 0.7, "concentration": 1.0, "observed_age_hours": 0.5,
            "history_complete": True, "first_seen_at": 1000, "window_start_at": 1500,
            "first_alert_at": 1900, "as_of": as_of,
        }
        payload.update(over)
        return payload

    def test_alert_upsert_dedupe_and_case_source_preserved(self):
        with Store(":memory:") as store:
            self.assertTrue(store.save_alert(self._alert(), source="disputed_scan"))
            self.assertFalse(store.save_alert(self._alert(score=88), source="disputed_scan"))
            row = store.get_alert("a1")
            self.assertEqual(row["score"], 88)
            self.assertEqual(row["_source"], "disputed_scan")
            self.assertEqual(row["_stored_at"], row["_updated_at"])
            # a case-sourced alert keeps source=case and its case_id on scan re-save
            store.save_report(self._report(alert=self._alert("case1", kind="accumulation")), source="case")
            self.assertEqual(store.get_alert("case1")["_source"], "case")
            self.assertEqual(store.get_alert("case1")["_case_id"], "demo")
            self.assertFalse(store.save_alert(self._alert("case1", kind="accumulation"), source="accumulation_scan"))
            again = store.get_alert("case1")
            self.assertEqual(again["_source"], "case")
            self.assertEqual(again["_case_id"], "demo")
            self.assertEqual(store.count_alerts(), 2)
            self.assertEqual(store.count_alerts(kind="accumulation"), 1)
            self.assertEqual(store.list_alerts(kind="disputed_whale")[0]["alert_id"], "a1")
            self.assertEqual(store.list_alerts(min_score=80)[0]["alert_id"], "a1")
            self.assertEqual([r["alert_id"] for r in store.list_alerts(case_id="demo")], ["case1"])
            self.assertEqual(store.list_alerts(kind="nope"), [])
            self.assertEqual(store.list_alerts(limit=1, offset=1)[0]["_source"], "case")  # a1 as_of 2000 first
            kinds = {k["kind"]: (k["count"], k["max_score"]) for k in store.alert_kinds()}
            self.assertEqual(kinds, {"accumulation": (1, 77), "disputed_whale": (1, 88)})

    def _report(self, case_id="demo", alert=None):
        return {
            "case_id": case_id, "title": "演示案卷", "generated_at": "2026-12-06T00:00:00Z",
            "market": {"question": "Q"}, "alert": alert, "suspicion": [], "tempering": [],
            "timeline": [], "meta": {"price_series": []},
        }

    def test_reports_upsert_meta_and_summary(self):
        with Store(":memory:") as store:
            store.save_report(self._report(alert=self._alert("a1")))
            meta = store.get_report_meta("demo")
            self.assertEqual(meta["alert_kind"], "disputed_whale")
            self.assertEqual(meta["alert_score"], 77)
            self.assertEqual(store.get_report("demo")["title"], "演示案卷")
            updated = self._report(alert=self._alert("a1", score=91))
            updated["title"] = "新标题"
            store.save_report(updated)
            self.assertEqual(len(store.list_reports()), 1)
            self.assertEqual(store.get_report_meta("demo")["alert_score"], 91)
            self.assertEqual(store.get_alert("a1")["score"], 91)
            self.assertIsNone(store.get_report("missing"))
            self.assertIsNone(store.get_report_meta("missing"))
            store.set_meta("monitor", {"ticks": 3, "running": True})
            self.assertEqual(store.get_meta("monitor"), {"ticks": 3, "running": True})
            self.assertEqual(store.get_meta("monitor", {})["ticks"], 3)
            self.assertEqual(store.get_meta("absent", "d"), "d")
            summary = store.summary()
            self.assertEqual(summary["alerts"], 1)
            self.assertEqual(summary["reports"][0]["case_id"], "demo")
            self.assertIsNone(summary["last_scan"])

    def test_scan_lifecycle_and_last_ok(self):
        with Store(":memory:") as store:
            s1 = store.start_scan("disputed")
            s2 = store.start_scan("accumulation")
            self.assertEqual([s["status"] for s in store.latest_scans()], ["running", "running"])
            self.assertIsNone(store.last_ok_scan())
            store.finish_scan(s1, status="failed", error="boom")
            store.finish_scan(s2, status="ok", markets_scanned=3, candidates=5, alerts_new=1,
                              alerts_total=2, summary="done")
            self.assertEqual(store.last_ok_scan()["scan_id"], s2)
            self.assertIsNone(store.last_ok_scan("disputed"))  # only the failed pass is of that kind
            latest = store.latest_scans(1)[0]
            self.assertEqual(latest["candidates"], 5)
            self.assertEqual(latest["finished_at"] is not None, True)

    def test_abandon_stale_scans_marks_only_old_running_rows(self):
        with Store(":memory:") as store:
            fresh = store.start_scan("disputed")
            stale = store.start_scan("accumulation")
            with store._lock:  # backdate one row as if its process was killed
                store.conn.execute("UPDATE scans SET started_at = started_at - 7200 WHERE scan_id = ?", (stale,))
                store.conn.commit()
            self.assertEqual(store.abandon_stale_scans(older_than_seconds=3600), 1)
            by_id = {row["scan_id"]: row for row in store.latest_scans()}
            self.assertEqual(by_id[fresh]["status"], "running")
            self.assertEqual(by_id[stale]["status"], "abandoned")
            self.assertIn("退出", by_id[stale]["error"])
            self.assertIsNotNone(by_id[stale]["finished_at"])
            # idempotent: nothing left to abandon
            self.assertEqual(store.abandon_stale_scans(older_than_seconds=3600), 0)
            # an abandoned row is never the "last ok scan"
            self.assertIsNone(store.last_ok_scan())

    def test_store_is_safe_across_threads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "threads.db"
            store = Store(path)
            errors: list[BaseException] = []

            def writer(worker: int):
                try:
                    for i in range(25):
                        store.save_alert(self._alert(f"w{worker}-{i}", score=i), source="scan")
                        if i % 5 == 0:
                            store.set_meta(f"k{worker}", i)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            def reader():
                try:
                    for _ in range(60):
                        store.list_alerts(limit=500)
                        store.summary()
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=writer, args=(n,)) for n in range(3)]
            threads += [threading.Thread(target=reader) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual(store.count_alerts(), 75)
            self.assertEqual(store.get_meta("k1"), 20)
            store.close()
            # file-backed DB persisted after closing
            with Store(path) as reopened:
                self.assertEqual(reopened.count_alerts(), 75)


# ---------------------------------------------------------------------------
# Monitor
# ---------------------------------------------------------------------------


def observed_fixture():
    # Simulated market was already under dispute before the first test fill.
    return patch("polymarket_radar.monitor.observe", return_value=monitor.States([
        dict(condition_id="0xdisp", timestamp=800, kind="disputed")]))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(observed_fixture())

    def test_run_scan_once_disputed_stores_alert_and_scan_row(self):
        with Store(":memory:") as store:
            client = _disputed_fixture_client()
            outcomes = monitor.run_scan_once(store, kinds=("disputed",), client=client,
                                             disputed_config=DisputedConfig())
            self.assertEqual(len(outcomes), 1)
            out = outcomes[0]
            self.assertEqual(out.status, "ok")
            self.assertEqual(out.markets_scanned, 1)
            self.assertEqual(out.candidates, 1)
            self.assertEqual(len(out.alerts), 1)
            self.assertEqual(len(out.new_alert_ids), 1)
            payload = out.alerts[0]
            self.assertEqual(payload["kind"], "disputed_whale")
            self.assertEqual(payload["alert_id"], out.new_alert_ids[0])
            self.assertEqual(payload["trade_count"], 3)
            self.assertAlmostEqual(payload["notional"], 7500.0)
            self.assertIn("争议市场 1 个", out.summary)
            self.assertIn("新增 1 条", out.summary)
            self.assertEqual(out.to_dict()["alerts_new"], 1)
            self.assertEqual(out.to_dict()["duration_seconds"], out.finished_at - out.started_at)
            stored = store.get_alert(payload["alert_id"])
            self.assertEqual(stored["_source"], "disputed_scan")
            scans = store.latest_scans()
            self.assertEqual(len(scans), 1)
            self.assertEqual(scans[0]["status"], "ok")
            self.assertEqual(scans[0]["markets_scanned"], 1)
            self.assertEqual(scans[0]["candidates"], 1)
            self.assertEqual(scans[0]["alerts_new"], 1)
            self.assertEqual(scans[0]["alerts_total"], 1)
            self.assertEqual(scans[0]["error"], "")

    def test_second_pass_is_deduplicated_and_reports_new_zero(self):
        with Store(":memory:") as store:
            outcomes = monitor.run_scan_once(store, kinds=("disputed",), client=_disputed_fixture_client(),
                                             disputed_config=DisputedConfig())
            again = monitor.run_scan_once(store, kinds=("disputed",), client=_disputed_fixture_client(),
                                          disputed_config=DisputedConfig())
            self.assertEqual(len(again[0].alerts), 1)
            self.assertEqual(again[0].new_alert_ids, [])
            self.assertEqual(store.count_alerts(), 1)
            self.assertEqual(len(store.latest_scans()), 2)
            self.assertEqual(again[0].alerts[0]["alert_id"], outcomes[0].alerts[0]["alert_id"])
            self.assertEqual(again[0].to_dict()["alerts_new"], 0)

    def test_concentration_gate_can_remove_candidate_on_full_history(self):
        with Store(":memory:") as store:
            client = _new_disputed_client()
            outcomes = monitor.run_scan_once(store, kinds=("disputed",), client=client,
                                             disputed_config=DisputedConfig())
            # Candidate was found in context feed (7,500 / 3 fills), but full
            # history shows 500 USDC turnover on another market → concentration
            # 7500/8000 = 0.9375, still concentrated → alert stays but score lower.
            self.assertEqual(len(outcomes[0].alerts), 1)
            self.assertLess(outcomes[0].alerts[0]["concentration"], 1.0)
            self.assertEqual(outcomes[0].alerts[0]["trade_count"], 3)

    def test_failure_is_recorded_not_raised(self):
        with Store(":memory:") as store:
            outcomes = monitor.run_scan_once(store, kinds=("disputed",), client=FakeClient(fail=True))
            out = outcomes[0]
            self.assertEqual(out.status, "failed")
            self.assertIn("gamma down", out.error)
            self.assertIn("采集失败", out.summary)
            self.assertEqual(out.alerts, [])
            scan = store.latest_scans()[0]
            self.assertEqual(scan["status"], "failed")
            self.assertIn("gamma down", scan["error"])
            self.assertIsNone(store.last_ok_scan())
            # unknown kind is caught as a failed pass instead of crashing the loop
            outcomes = monitor.run_scan_once(store, kinds=("bogus",), client=FakeClient())
            self.assertEqual(outcomes[0].status, "failed")
            self.assertIn("未知扫描类型", outcomes[0].error)

    def test_accumulation_pass_enriches_candidates_via_wallet_history(self):
        partial = _trade(100_000, 1500, "0.05", wallet="0xabc00001", condition="0xmkt", token="yes",
                         title="Low odds", outcome="Yes", name="acc")
        older = _trade(1, 1000, "0.05", wallet="0xabc00001", condition="other", token="other", outcome="Yes")
        client = FakeClient(
            condition_trades={"0xmkt": TradeBatch([partial], 1, True)},
            wallet_trades={"0xabc00001": TradeBatch([older, partial], 1, True)},
        )
        with Store(":memory:") as store:
            outcomes = monitor.run_scan_once(store, kinds=("accumulation",), client=client,
                                             radar_config=RadarConfig(min_score=50), condition="0xmkt")
            out = outcomes[0]
            self.assertEqual(out.status, "ok")
            self.assertEqual(out.markets_scanned, 1)
            self.assertEqual(out.candidates, 1)
            self.assertEqual(len(out.alerts), 1)
            alert = out.alerts[0]
            self.assertEqual(alert["kind"], "accumulation")
            self.assertEqual(alert["wallet"], "0xabc00001")
            self.assertAlmostEqual(alert["concentration"], 1500 / 2500, places=6)
            self.assertEqual(store.get_alert(alert["alert_id"])["_source"], "accumulation_scan")
            self.assertIn("候选 1 个", out.summary)

    def test_wallet_history_is_capped_by_history_pages(self):
        rows = [_trade(1000 + i * 60, 2500, wallet="0xbeef0001") for i in range(3)]
        client = FakeClient(
            condition_trades={"0xdisp": TradeBatch(rows, 1, True)},
            wallet_trades={"0xbeef0001": TradeBatch(rows, 1, True)},
        )
        with Store(":memory:") as store:
            monitor.run_scan_once(store, kinds=("disputed",), client=client, history_pages=3)
        wallet_calls = [c for c in client.calls if c["method"] == "trades" and c["wallet"]]
        self.assertEqual(len(wallet_calls), 1)
        self.assertEqual(wallet_calls[0]["max_pages"], 3)
        # the condition feed call keeps its own page budget
        condition_calls = [c for c in client.calls if c["method"] == "trades" and c["condition"]]
        self.assertEqual(condition_calls[0]["max_pages"], 2)
        # a truncated wallet history is surfaced as an incomplete-history caveat
        truncated = FakeClient(
            condition_trades={"0xdisp": TradeBatch(rows, 1, True)},
            wallet_trades={"0xbeef0001": TradeBatch(rows, 12, False)},
        )
        with Store(":memory:") as store:
            out = monitor.run_scan_once(store, kinds=("disputed",), client=truncated)
        self.assertEqual(out[0].alerts, [])  # observable ceiling 52 < min_score 60

    def test_scan_disputed_markets_tolerates_one_market_failing(self):
        good = Market.from_gamma(_market_row(condition="0xdisp"))
        bad = Market.from_gamma(_market_row(condition="0xbad"))
        rows = [_trade(1000 + i * 60, 2500, wallet="0xbeef0001") for i in range(3)]

        class PartialFailClient(FakeClient):
            def trades(self, *, wallet=None, condition=None, **kwargs):
                if condition == "0xbad":
                    raise DataSourceError("condition feed timeout")
                return super().trades(wallet=wallet, condition=condition, **kwargs)

        client = PartialFailClient(
            markets=[bad, good],
            condition_trades={"0xdisp": TradeBatch(rows, 1, True)},
            wallet_trades={"0xbeef0001": TradeBatch(rows, 1, True)},
        )
        alerts, stats = monitor.scan_disputed_markets(client, DisputedConfig())
        self.assertEqual(stats["markets_scanned"], 2)
        self.assertEqual(stats["candidates"], 1)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(stats["markets"][0]["error"][:20], "condition feed timeo")
        self.assertEqual(stats["markets"][1]["question"], "Will X happen?")

    def test_scan_marks_incomplete_market_feed_caveat(self):
        rows = [_trade(1000 + i * 60, 2500, wallet="0xbeef0001") for i in range(3)]
        client = FakeClient(
            markets=[Market.from_gamma(_market_row())],
            condition_trades={"0xdisp": TradeBatch(rows, 1, False)},
            wallet_trades={"0xbeef0001": TradeBatch(rows, 1, True)},
        )
        alerts, stats = monitor.scan_disputed_markets(client, DisputedConfig())
        self.assertEqual(stats["incomplete_markets"], 1)
        self.assertTrue(alerts[0].caveats[-1].startswith("市场成交分页未拉全"))

    def test_watch_loop_once_updates_heartbeat_and_notifies_only_new(self):
        with Store(":memory:") as store:
            notified: list[list[dict]] = []
            logs: list[str] = []
            rc = monitor.watch_loop(store, kinds=("disputed",), once=True,
                                    client=_disputed_fixture_client(), disputed_config=DisputedConfig(),
                                    notify=lambda rows: notified.append(rows), log=logs.append)
            self.assertEqual(rc, 0)
            self.assertEqual(len(notified), 1)
            self.assertEqual(len(notified[0]), 1)
            self.assertTrue(any("开始监控" in line for line in logs))
            self.assertTrue(any("[disputed]" in line for line in logs))
            hb = store.get_meta("monitor")
            self.assertFalse(hb["running"])  # finally-block wrote the stopped heartbeat
            self.assertTrue(hb["once"])
            self.assertEqual(hb["ticks"], 1)
            self.assertEqual(hb["interval"], 120)
            self.assertEqual(hb["kinds"], ["disputed"])
            self.assertIsNotNone(hb["last_tick_at"])
            self.assertIsNotNone(hb["stopped_at"])
            self.assertTrue(hb["started_at"].endswith("Z"))
            self.assertIsInstance(hb["pid"], int)
            # second run: same alert is not new → no notification
            notified.clear()
            monitor.watch_loop(store, kinds=("disputed",), once=True,
                               client=_disputed_fixture_client(), disputed_config=DisputedConfig(),
                               notify=lambda rows: notified.append(rows), log=lambda _: None)
            self.assertEqual(notified, [])
            self.assertEqual(store.get_meta("monitor")["ticks"], 1)
            self.assertEqual(len(store.latest_scans()), 2)

    def test_watch_loop_rejects_unknown_kind_before_touching_store(self):
        with Store(":memory:") as store:
            with self.assertRaises(ValueError):
                monitor.watch_loop(store, kinds=("nope",), once=True, client=_disputed_fixture_client())
            self.assertIsNone(store.get_meta("monitor"))

    def test_watch_loop_logs_failed_pass_and_continues(self):
        with Store(":memory:") as store:
            logs: list[str] = []
            rc = monitor.watch_loop(store, kinds=("disputed",), once=True, client=FakeClient(fail=True),
                                    log=logs.append)
            self.assertEqual(rc, 0)
            self.assertTrue(any("本轮失败" in line for line in logs))
            self.assertEqual(store.latest_scans()[0]["status"], "failed")

    def test_populate_case_reports_saves_both_cases(self):
        with Store(":memory:") as store:
            results = monitor.populate_case_reports(store)
            self.assertEqual([r["case_id"] for r in results], ["nvidia", "uma"])
            nvidia, uma = results
            self.assertEqual(nvidia["score"], 71)
            self.assertEqual((nvidia["suspicion"], nvidia["tempering"]), (8, 4))
            self.assertEqual(nvidia["timeline"], 48)
            self.assertEqual(uma["score"], 100)
            self.assertEqual((uma["suspicion"], uma["tempering"]), (13, 11))
            self.assertEqual(uma["timeline"], 34)
            self.assertEqual(len(store.list_reports()), 2)
            self.assertEqual(store.get_alert(store.get_report("uma")["alert"]["alert_id"])["_case_id"], "uma")
            self.assertEqual(store.count_alerts(), 2)
            only = monitor.populate_case_reports(store, case_ids=["nvidia"])
            self.assertEqual([r["case_id"] for r in only], ["nvidia"])
            with self.assertRaises(ValueError):
                monitor.populate_case_reports(store, case_ids=["nope"])

    def test_watch_loop_shutdown_on_keyboard_interrupt(self):
        with Store(":memory:") as store:
            calls = {"n": 0}

            def fake_sleep(seconds):
                calls["n"] += 1
                raise KeyboardInterrupt

            with patch("polymarket_radar.monitor.time.sleep", side_effect=fake_sleep):
                rc = monitor.watch_loop(store, kinds=("disputed",), interval=7, once=False,
                                        client=_disputed_fixture_client(), log=lambda _: None)
            self.assertEqual(rc, 130)
            self.assertEqual(calls["n"], 1)
            hb = store.get_meta("monitor")
            self.assertFalse(hb["running"])
            self.assertEqual(hb["interval"], 7)
            self.assertIsNotNone(hb["stopped_at"])

    def test_watch_loop_stop_event_and_pass_lock(self):
        import contextlib

        with Store(":memory:") as store:
            stop = threading.Event()
            held = {"n": 0}

            @contextlib.contextmanager
            def counting_lock():
                held["n"] += 1
                yield

            logs: list[str] = []
            thread = threading.Thread(
                target=monitor.watch_loop,
                args=(store,),
                kwargs=dict(kinds=("disputed",), interval=60, once=False, client=_disputed_fixture_client(),
                            log=logs.append, stop_event=stop, pass_lock=counting_lock()),
                daemon=True,
            )
            thread.start()
            for _ in range(200):
                if (store.get_meta("monitor") or {}).get("ticks"):
                    break
                threading.Event().wait(0.02)
            hb = store.get_meta("monitor")
            self.assertTrue(hb["running"])
            self.assertEqual(hb["ticks"], 1)
            self.assertEqual(hb["pid"], os.getpid())
            self.assertIn("在网页点“停止自动监控”", logs[0])
            # while the loop waits out its interval, a stop request wakes it promptly
            self.assertTrue(thread.is_alive())
            stop.set()
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            hb = store.get_meta("monitor")
            self.assertFalse(hb["running"])
            self.assertIsNotNone(hb["stopped_at"])
            self.assertEqual(hb["ticks"], 1)
            self.assertEqual(held["n"], 1)
        # a stop event that is already set exits before any pass or heartbeat write
        with Store(":memory:") as store:
            stop = threading.Event()
            stop.set()
            rc = monitor.watch_loop(store, kinds=("disputed",), interval=60, client=FakeClient(),
                                    log=lambda _: None, stop_event=stop)
            self.assertEqual(rc, 0)
            self.assertFalse(store.get_meta("monitor")["running"])
            self.assertEqual(store.latest_scans(), [])


# ---------------------------------------------------------------------------
# Render + Web UI
# ---------------------------------------------------------------------------


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from polymarket_radar import cases
        cls.nvidia = cases.case_report(cases.NVIDIA).to_dict()
        cls.uma = cases.case_report(cases.UMA).to_dict()

    def test_report_text_contains_verified_numbers(self):
        text = render.report_text(self.uma)
        self.assertGreater(len(text), 15000)
        for needle in ("108,135", "75,686", "22,073", "Tron", "Relay", "UMA", "84.27", "1,400,335"):
            self.assertIn(needle, text, needle)
        nv = render.report_text(self.nvidia)
        for needle in ("4,651", "71,568", "103,936", "0.065"):
            self.assertIn(needle, nv, needle)
        self.assertIn("不构成内幕交易", text)

    def test_report_markdown_is_valid_markdown_with_tables(self):
        md = render.report_markdown(self.uma)
        self.assertTrue(md.startswith("# "))
        self.assertIn("|", md)
        self.assertIn("---", md)
        self.assertIn("不构成内幕交易", md)
        self.assertIn("Tron", md)
        self.assertIn("84.27", md)
        # headline uses the Chinese detector label and is not an accusation
        line = render.headline(self.uma)
        self.assertIn("争议市场重注", line)
        self.assertIn("100/100", line)
        self.assertIn("未形成最终告警", render.headline({"alert": None, "market": {"question": "Q"}}))

    def test_formatting_helpers(self):
        self.assertEqual(render.fmt_num(None), "—")
        self.assertEqual(render.fmt_num("12.345", 2), "12.35")
        self.assertEqual(render.fmt_num("abc"), "abc")
        self.assertEqual(render.fmt_pct(0.1234, 1), "12.3%")
        self.assertEqual(render.fmt_pct(12.34, 1, already_pct=True), "12.3%")
        self.assertEqual(render.fmt_pct(None), "—")
        self.assertEqual(render.fmt_utc(1796592976), "2026-12-06T21:36:16Z")
        self.assertEqual(render.fmt_utc(None), "—")
        self.assertEqual(render.fmt_utc("junk"), "junk")
        self.assertEqual(render.short_hash("0x1234567890abcdef", 4, 3), "0x12…def")
        self.assertEqual(render.short_hash("0xabc"), "0xabc")
        self.assertEqual(render.short_hash(None), "—")
        self.assertEqual(render.event_line("unknown-kind"), "unknown-kind")
        self.assertEqual(render.claim_label("differs"), "不一致")
        self.assertEqual(render.claim_label(None), "—")


class WebUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from polymarket_radar import cases
        cls.nvidia = cases.case_report(cases.NVIDIA).to_dict()
        cls.uma = cases.case_report(cases.UMA).to_dict()

    def test_esc_and_safe_url_reject_script_urls(self):
        self.assertEqual(webui.esc('<script>"x"&'), "&lt;script&gt;&quot;x&quot;&amp;")
        self.assertEqual(webui.esc(None), "")
        self.assertEqual(webui.safe_url("javascript:alert(1)"), "#")
        self.assertEqual(webui.safe_url("JaVaScRiPt:alert(1)"), "#")
        self.assertEqual(webui.safe_url("data:text/html,<script>"), "#")
        self.assertEqual(webui.safe_url("//evil.example/x"), "#")
        self.assertEqual(webui.safe_url("https://example.com/a?b=1&c=2"),
                         "https://example.com/a?b=1&amp;c=2")
        self.assertEqual(webui.safe_url("/case/uma"), "/case/uma")
        self.assertEqual(webui.safe_url(None), "#")
        rendered_link = webui.link("javascript:alert(1)", "bad")
        self.assertNotIn("<a", rendered_link)
        self.assertNotIn("javascript:", rendered_link)
        good = webui.link("https://example.com", "ok", mono=True)
        self.assertIn('rel="noopener noreferrer"', good)
        self.assertIn('class="mono"', good)

    def test_score_and_tone_helpers(self):
        self.assertEqual(webui.score_class(100), "high")
        self.assertEqual(webui.score_class(60), "mid")
        self.assertEqual(webui.score_class(59), "low")
        self.assertEqual(webui.score_class(None), "low")
        self.assertEqual(webui.kind_tone("accumulation"), "amber")
        self.assertEqual(webui.kind_tone("disputed_whale"), "blue")
        self.assertEqual(webui.status_tone("ok"), "green")
        self.assertEqual(webui.status_tone("failed"), "red")
        self.assertEqual(webui.status_tone("x"), "neutral")
        badge = webui.score_badge(None)
        self.assertIn("—", badge)

    def test_chart_svg_is_well_formed_and_contains_markers(self):
        svg_html = webui.chart_svg(self.uma)
        start = svg_html.index("<svg")
        end = svg_html.index("</svg>") + len("</svg>")
        root = ET.fromstring(svg_html[start:end])
        self.assertTrue(root.tag.endswith("svg"))
        tags = [el.tag.split("}")[-1] for el in root.iter()]
        self.assertGreater(tags.count("circle"), 2)   # event markers + last price
        self.assertGreater(tags.count("line"), 10)
        self.assertEqual(tags.count("polyline"), 1)
        self.assertIn("信号窗口", svg_html)
        self.assertIn("价格（5 分钟桶）", svg_html)
        self.assertEqual(webui.chart_svg({"meta": {"price_series": []}}),
                         '<div class="empty">无价格序列（未抓到价格历史）。</div>')
        nv_svg = webui.chart_svg(self.nvidia)
        ET.fromstring(nv_svg[nv_svg.index("<svg"):nv_svg.index("</svg>") + 6])

    def test_case_page_has_all_sections_and_two_sides(self):
        page = webui.case_page(self.uma)
        for section in ('id="market"', 'id="alert"', 'id="profile"', 'id="funding"', 'id="pnl"',
                        'id="flow"', 'id="price"', 'id="timing"', 'id="timeline"', 'id="evidence"',
                        'id="claims"', 'id="limits"'):
            self.assertIn(section, page, section)
        self.assertIn("<!doctype html>", page)
        self.assertIn("正反证据：两种读法并列", page)
        self.assertIn("不构成内幕交易", page)
        self.assertIn("108,135", page)
        self.assertIn("Tron", page)
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("http://", page.replace("http://www.w3.org", ""))  # no insecure external refs
        nv = webui.case_page(self.nvidia)
        self.assertIn("71", nv)
        self.assertIn("4,651.93", nv)

    def test_dashboard_renders_empty_and_populated_stores_and_escapes_untrusted_text(self):
        with Store(":memory:") as store:
            empty = webui.dashboard_page(store)
            self.assertIn("还没有案卷", empty)
            self.assertIn("还没有告警", empty)
            self.assertIn("还没有扫描记录", empty)
            self.assertIn("监控进程未运行", empty)
            # untrusted alert fields must be escaped
            store.save_alert({
                "alert_id": "evil", "kind": "disputed_whale", "wallet": "0xw",
                "wallet_name": '<img src=x onerror=alert(1)>', "condition_id": "0xc",
                "token_id": "0xt", "market": '<script>alert("x")</script>', "slug": "x",
                "outcome": "No", "score": 88, "trade_count": 1, "shares": 1.0, "notional": 1.0,
                "vwap": 0.7, "concentration": 1.0, "observed_age_hours": 0.1,
                "history_complete": True, "first_seen_at": 1, "window_start_at": 1,
                "first_alert_at": 1, "as_of": 1796592976,
            }, source="disputed_scan")
            store.save_report(self.uma, source="case")
            html = webui.dashboard_page(store, can_scan=True, scan_running=True, kind="disputed_whale", min_score=80)
            self.assertNotIn("<script>alert(\"x\")</script>", html)
            self.assertNotIn("<img src=x", html)
            self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", html)
            self.assertIn("案卷", html)
            self.assertIn("扫描中…", html)
            self.assertIn('id="scan-btn"', html)
            self.assertIn("触发一次扫描", webui.dashboard_page(store, can_scan=True))
            self.assertIn("alerts 2 · cases 1", html)
            plain = webui.dashboard_page(store)
            self.assertNotIn('id="scan-btn"', plain)
            self.assertEqual(webui.alerts_page(store), webui.dashboard_page(store))
            msg = webui.message_page("404", "没有", hint="<b>hint</b>")
            self.assertIn("404", msg)
            self.assertNotIn("<b>hint</b>", msg)
            self.assertIn("&lt;b&gt;hint&lt;/b&gt;", msg)

    def test_dashboard_has_two_entry_cards_controls_exports_and_links_block(self):
        with Store(":memory:") as store:
            store.save_report(self.nvidia, source="case")
            store.save_report(self.uma, source="case")
            html = webui.dashboard_page(store, can_scan=True)
            for marker in ('class="entry-card" href="/"', 'class="entry-card" href="/echo"',
                           "① Polymarket Radar", "② EchoMarket",
                           'id="scan-kind"', 'id="scan-pages"', 'id="scan-max-candidates"',
                           'id="scan-max-markets"', 'id="scan-history-pages"', 'id="scan-auto"',
                           'id="scan-state"', 'id="investigate-form"', 'id="investigate-status"',
                           'name="wallet"', 'name="condition"', 'name="pages"', 'name="chain"'):
                self.assertIn(marker, html, marker)
            self.assertIn("钱包关联与资金来源", html)
            self.assertIn("/api/links", html)
            self.assertNotIn("暂无法计算关联", html)
            # read-only rendering keeps the static entry cards but drops the controls
            plain = webui.dashboard_page(store)
            self.assertIn('class="entry-card" href="/echo"', plain)
            self.assertNotIn('id="investigate-form"', plain)
            self.assertNotIn('id="scan-btn"', plain)
            # case pages carry export links and a way back
            page = webui.case_page(self.uma)
            for marker in ('href="/case/uma.json"', 'href="/case/uma.md"', 'href="/case/uma.txt"', "← 返回总览"):
                self.assertIn(marker, page, marker)

    def test_scan_kind_labels_are_readable_in_dropdown_and_scan_table(self):
        with Store(":memory:") as store:
            scan_id = store.start_scan("disputed")
            store.finish_scan(scan_id, status="ok", markets_scanned=1,
                              summary="争议市场 1 个，候选 0 个，警报 0 条（新增 0 条）")
            html = webui.dashboard_page(store, can_scan=True)
            # dropdown keeps raw values for the API but shows Chinese labels
            self.assertIn('<option value="disputed">争议市场重注</option>', html)
            self.assertIn('<option value="accumulation">低赔率累积</option>', html)
            self.assertIn('<option value="">两类都扫</option>', html)
            # the scan table row uses the readable label instead of the raw scan kind
            self.assertIn('<span class="chip blue">争议市场重注</span>', html)
            self.assertNotIn(">disputed</span>", html)
            # JS receives the label map; placeholder and Python repr never reach the page
            self.assertNotIn("__SCAN_KIND_LABELS__", html)
            self.assertIn('"disputed": "争议市场重注"', html)
            self.assertIn('"accumulation": "低赔率累积"', html)
            self.assertNotIn("&#x27;disputed&#x27;", html)
            # monitor heartbeat line uses the same readable labels for its kinds
            store.set_meta("monitor", {"running": True, "last_tick_at": "2026-12-22T10:00:00Z",
                                       "ticks": 2, "interval": 120, "kinds": ["disputed", "accumulation"]})
            self.assertIn("类型 争议市场重注, 低赔率累积", webui.dashboard_page(store))
            self.assertNotIn("类型 disputed", webui.dashboard_page(store))

    def test_dashboard_scan_console_and_monitor_controls(self):
        with Store(":memory:") as store:
            html = webui.dashboard_page(store, can_scan=True)
            # the scan + auto-monitor controls are a top-level card, before cases/alerts/scans
            self.assertIn('id="scan-console"', html)
            self.assertLess(html.index('id="scan-console"'), html.index('id="cases"'))
            self.assertLess(html.index('id="scan-console"'), html.index('id="alerts"'))
            self.assertLess(html.index('id="scan-console"'), html.index('id="investigate-form"'))
            for marker in ('id="monitor-kind"', 'id="monitor-interval"', 'id="monitor-start-btn"',
                           'id="monitor-stop-btn"', 'id="monitor-state"', 'id="monitor-tile-chip"',
                           'id="monitor-tile-sub"', "开始自动监控", "停止自动监控", "扫描与自动监控"):
                self.assertIn(marker, html, marker)
            self.assertIn('<option value="disputed">争议市场重注</option>', html)
            self.assertIn('<option value="accumulation">低赔率累积</option>', html)
            self.assertIn('<option value="">两类都扫</option>', html)
            # start is enabled, stop is disabled until this process owns the loop
            self.assertRegex(html, r'<button id="monitor-start-btn" class="btn primary" *>开始自动监控</button>')
            self.assertRegex(html, r'<button id="monitor-stop-btn" class="btn" disabled>停止自动监控</button>')
            self.assertIn("监控进程未运行", html)
            # read-only rendering hides every control and shows the read-only hint instead
            plain = webui.dashboard_page(store)
            for marker in ('id="scan-console"', 'id="monitor-start-btn"', 'id="monitor-stop-btn"',
                           'id="monitor-interval"', 'id="monitor-state"'):
                self.assertNotIn(marker, plain, marker)
            self.assertIn('id="monitor-tile-chip"', plain)
            # live monitor: tile flips, start is disabled, stop is enabled when in-process
            store.set_meta("monitor", {"running": True, "ticks": 4, "interval": 60,
                                       "kinds": ["disputed"], "last_tick_at": "2026-12-22T10:00:00Z",
                                       "pid": 12345})
            live = webui.dashboard_page(store, can_scan=True, monitor_live=True, monitor_in_process=True)
            self.assertIn("监控进程运行中", live)
            self.assertIn("自动监控 · 已扫 4 轮", live)
            self.assertIn("自动监控已在后台运行（每 60 秒一轮，已完成 4 轮）", live)
            self.assertRegex(live, r'<button id="monitor-start-btn" class="btn primary" disabled>自动监控运行中</button>')
            self.assertRegex(live, r'<button id="monitor-stop-btn" class="btn" *>停止自动监控</button>')
            # heartbeat line uses the readable labels for its kinds
            self.assertIn("最近心跳 2026-12-22T10:00:00Z · 轮次 4 · 间隔 60 秒 · 类型 争议市场重注", live)
            # a CLI monitor (not in this process) can be detected but not stopped from here
            cli = webui.dashboard_page(store, can_scan=True, monitor_live=True, monitor_in_process=False)
            self.assertIn("监控进程运行中", cli)
            self.assertRegex(cli, r'<button id="monitor-start-btn" class="btn primary" disabled>自动监控运行中</button>')
            self.assertRegex(cli, r'<button id="monitor-stop-btn" class="btn" disabled>停止自动监控</button>')
            # the explicit monitor_live=False override wins over the stored heartbeat
            off = webui.dashboard_page(store, can_scan=True, monitor_live=False)
            self.assertIn("监控进程未运行", off)
            self.assertRegex(off, r'<button id="monitor-start-btn" class="btn primary" *>开始自动监控</button>')
            self.assertIn("监控进程运行中", webui.dashboard_page(store))
            self.assertEqual(webui.alerts_page(store, can_scan=True, monitor_live=True, monitor_in_process=True),
                             webui.dashboard_page(store, can_scan=True, monitor_live=True, monitor_in_process=True))

    def test_links_block_shows_shared_source_and_escapes_untrusted_values(self):
        wallet_a, wallet_b = "0x" + "a" * 40, "0x" + "b" * 40
        source = "<script>alert(1)</script>"

        def report(wallet, ts, tx):
            return {
                "case_id": "wallet-" + wallet[-6:], "title": "t", "generated_at": "",
                "alert": {}, "market": {"condition_id": "0x" + "c" * 64},
                "meta": {"wallet": wallet, "token_id": "1", "window_fills": []},
                "funding": {"deposit_addresses": [], "hops": [{
                    "kind": "transfer", "chain": "Polygon", "timestamp": ts, "from_address": source,
                    "to_address": wallet, "asset": "USDC", "amount": 10, "tx_hash": tx,
                }]},
            }

        with Store(":memory:") as store:
            store.save_report(report(wallet_a, 100, "0xtx1"))
            store.save_report(report(wallet_b, 120, "0xtx2"))
            html = webui.dashboard_page(store)
            self.assertIn("钱包关联与资金来源", html)
            self.assertIn("共同来源（Polygon）", html)
            self.assertIn("共同资金来源 1 组 · 关联对 1 对", html)
            self.assertNotIn(source, html)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
            # a single report has nothing to correlate yet: no block
            with Store(":memory:") as one:
                one.save_report(report(wallet_a, 100, "0xtx1"))
                self.assertNotIn('<div class="links-block">', webui.dashboard_page(one))


# ---------------------------------------------------------------------------
# HTTP server (ephemeral localhost port, fake client)
# ---------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from polymarket_radar import cases
        cls.store = Store(":memory:")
        cls.store.save_report(cases.case_report(cases.NVIDIA).to_dict(), source="case")
        cls.store.save_report(cases.case_report(cases.UMA).to_dict(), source="case")
        cls.server = server.make_server(cls.store, "127.0.0.1", 0, quiet=True)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.opener = urllib.request.build_opener(_NoRedirect)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.store.close()

    def request(self, path, *, method="GET", body=None, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
                                     data=body, headers=headers or {})
        try:
            with self.opener.open(req, timeout=10) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_pages_and_security_headers(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["Cache-Control"], "no-store")
        text = body.decode("utf-8")
        self.assertIn("Polymarket Radar 取证工作台", text)
        self.assertIn("/case/nvidia", text)
        self.assertIn("/case/uma", text)
        self.assertNotIn('id="scan-btn"', text)
        for path in ("/alerts", "/alerts?kind=disputed_whale&min_score=80", "/alerts?kind=bogus&min_score=abc",
                     "/index.html"):
            status, _, body = self.request(path)
            self.assertEqual(status, 200, path)
            self.assertIn("Polymarket Radar", body.decode("utf-8"))
        status, _, body = self.request("/alerts?kind=disputed_whale&min_score=90")
        text = body.decode("utf-8")
        self.assertIn("争议市场重注", text)
        # only the UMA alert (disputed_whale, score 100) survives the filter
        tbody = text.split('id="alerts"')[1].split("<tbody>")[1].split("</tbody>")[0]
        self.assertIn("争议市场重注", tbody)
        self.assertNotIn("低赔率累积", tbody)
        self.assertNotIn(">71<", tbody)
        self.assertIn("当前显示 1 条", tbody.split("</form>")[0] if "</form>" in tbody else text)

    def test_case_routes_html_json_md_txt(self):
        status, headers, body = self.request("/case/uma")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        for needle in ("UMA", "108,135", "75,686", "Tron", "Relay", "争议"):
            self.assertIn(needle, text)
        status, headers, body = self.request("/case/uma.json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        report = json.loads(body)
        self.assertEqual(report["case_id"], "uma")
        self.assertEqual(report["alert"]["score"], 100)
        status, headers, body = self.request("/case/uma.md")
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", headers["Content-Type"])
        self.assertTrue(body.decode("utf-8").startswith("# "))
        status, headers, body = self.request("/case/uma.txt")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn("已实现", body.decode("utf-8"))
        for missing in ("/case/nope", "/case/nope.json", "/case/../../etc/passwd", "/case/UPPER", "/case/%2e%2e%2fx",
                        "/nope", "/api/nope", "/api/cases/nope"):
            status, headers, body = self.request(missing)
            self.assertEqual(status, 404, missing)
            if missing.startswith("/api/"):
                self.assertIn("application/json", headers["Content-Type"])
                self.assertIn("error", json.loads(body))
            else:
                self.assertIn("text/html", headers["Content-Type"])

    def test_api_routes_payloads(self):
        status, _, body = self.request("/api/health")
        self.assertEqual(status, 200)
        health = json.loads(body)
        self.assertTrue(health["ok"])
        self.assertEqual(health["alerts"], 2)
        self.assertEqual(sorted(health["reports"]), ["nvidia", "uma"])
        self.assertFalse(health["scan_api_enabled"])
        self.assertFalse(health["scan_running"])
        status, _, body = self.request("/api/alerts")
        data = json.loads(body)
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["total"], 2)
        status, _, body = self.request("/api/alerts?kind=disputed_whale&min_score=80")
        data = json.loads(body)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["total"], 1)  # alerts of the filtered kind, ignoring min_score
        self.assertEqual(data["alerts"][0]["score"], 100)
        self.assertEqual(data["alerts"][0]["_case_id"], "uma")
        self.assertEqual(data["filters"]["kind"], "disputed_whale")
        self.assertEqual(data["filters"]["min_score"], 80)
        status, _, body = self.request("/api/alerts?min_score=80")
        data = json.loads(body)
        self.assertEqual((data["count"], data["total"]), (1, 2))
        self.assertIsNone(data["filters"]["kind"])
        status, _, body = self.request("/api/alerts?kind=accumulation&min_score=80")
        self.assertEqual((json.loads(body)["count"], json.loads(body)["total"]), (0, 1))
        status, _, body = self.request("/api/alerts?kind=accumulation&limit=1&offset=0")
        self.assertEqual([a["kind"] for a in json.loads(body)["alerts"]], ["accumulation"])
        status, _, body = self.request("/api/alerts?limit=notanumber&offset=-5")
        self.assertEqual(status, 200)
        status, _, body = self.request("/api/scans")
        scans = json.loads(body)
        self.assertEqual(scans["scans"], [])
        self.assertEqual(scans["monitor"], {})
        self.assertFalse(scans["scan_running"])
        status, _, body = self.request("/api/reports")
        self.assertEqual(sorted(r["case_id"] for r in json.loads(body)["reports"]), ["nvidia", "uma"])
        status, _, body = self.request("/api/summary")
        summary = json.loads(body)
        self.assertEqual(summary["alerts"], 2)
        self.assertEqual(len(summary["reports"]), 2)
        status, headers, body = self.request("/api/cases/uma")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["alert"]["score"], 100)
        status, headers, body = self.request("/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")

    def test_port_helpers_and_second_bind_on_same_port_fails(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            busy = holder.getsockname()[1]
            self.assertTrue(server._port_in_use("127.0.0.1", busy))
            # serve() asks for an alternative starting at port + 1, never the busy one
            alternative = server.pick_port("127.0.0.1", busy + 1)
            self.assertGreaterEqual(alternative, busy + 1)
            # A second listener on the busy port must fail loudly instead of
            # silently sharing it with the first process (Windows REUSEADDR).
            with self.assertRaises(OSError):
                server.make_server(self.store, "127.0.0.1", busy, quiet=True)

    def test_head_requests_have_headers_and_no_body(self):
        for path, expected in (("/", 200), ("/case/uma", 200), ("/api/health", 200), ("/nope", 404),
                               ("/api/nope", 404)):
            status, headers, body = self.request(path, method="HEAD")
            self.assertEqual(status, expected, path)
            self.assertEqual(body, b"", path)
            self.assertIn("Content-Length", headers, path)
        status, headers, _ = self.request("/", method="HEAD")
        self.assertGreater(int(headers["Content-Length"]), 5000)

    def test_post_scan_disabled_readonly(self):
        status, _, body = self.request("/api/scan", method="POST", body=b"{}",
                                       headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"], "scan_disabled")
        status, _, body = self.request("/api/monitor", method="POST", body=b"{}",
                                       headers={"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"], "monitor_disabled")
        self.assertIn("--allow-scan", json.loads(body)["hint"])
        status, _, body = self.request("/api/other", method="POST", body=b"{}")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not_found")
        status, _, body = self.request("/case/uma", method="POST", body=b"x")
        self.assertEqual(status, 405)
        self.assertIn("只接受 GET", body.decode("utf-8"))

    def test_monitor_status_get_is_read_only_and_reports_cli_heartbeats(self):
        status, _, body = self.request("/api/monitor")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertFalse(data["in_process"])
        self.assertFalse(data["foreign"])
        self.assertFalse(data["active"])
        self.assertFalse(data["stopping"])
        self.assertFalse(data["scan_running"])
        self.assertEqual(data["monitor"], {})
        self.assertEqual(data["default_interval"], 120)
        self.assertEqual(data["interval_range"], [1, 86400])
        self.assertEqual(data["scan_ranges"]["pages"], [1, 50])
        health = json.loads(self.request("/api/health")[2])
        self.assertFalse(health["monitor_api_enabled"])
        self.assertFalse(health["monitor_running"])
        self.assertFalse(health["monitor_in_process"])
        # a heartbeat whose pid is this live process but not the runner is stale, not foreign
        self.store.set_meta("monitor", {"running": True, "pid": os.getpid(), "ticks": 2})
        data = json.loads(self.request("/api/monitor")[2])
        self.assertTrue(data["monitor_running"])
        self.assertFalse(data["in_process"])
        self.assertFalse(data["foreign"])
        self.assertFalse(data["active"])
        self.assertFalse(json.loads(self.request("/api/health")[2])["monitor_running"])
        # a live *other* process id counts as a foreign (CLI) monitor
        with patch.object(server, "_pid_alive", return_value=True) as alive:
            self.store.set_meta("monitor", {"running": True, "pid": os.getpid() + 424242, "ticks": 3})
            data = json.loads(self.request("/api/monitor")[2])
            self.assertTrue(data["foreign"])
            self.assertTrue(data["active"])
            self.assertTrue(json.loads(self.request("/api/health")[2])["monitor_running"])
            alive.assert_called()
        # a dead pid is not a running monitor
        self.store.set_meta("monitor", {"running": True, "pid": os.getpid() + 424242, "ticks": 3})
        data = json.loads(self.request("/api/monitor")[2])
        self.assertFalse(data["foreign"])
        self.assertFalse(data["active"])


class ServerScanTests(unittest.TestCase):
    """allow_scan=True with a fake client: 202 → background pass → 409 while running."""

    def setUp(self):
        self.store = Store(":memory:")
        self.enterContext(observed_fixture())
        self.client = _disputed_fixture_client()
        self.gate = threading.Event()
        self.gate.set()
        gate = self.gate
        client = self.client

        def factory():
            gate.wait(timeout=5)
            return client

        self.server = server.make_server(self.store, "127.0.0.1", 0, allow_scan=True,
                                         client_factory=factory, quiet=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(_NoRedirect)

    def tearDown(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()

    def post(self, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST", data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def get(self, path):
        with self.opener.open(f"http://127.0.0.1:{self.port}{path}", timeout=10) as response:
            return json.loads(response.read())

    def test_scan_endpoint_validation_conflict_and_completion(self):
        # validation errors do not start a scan
        status, payload = self.post("/api/scan", {"kinds": "disputed"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "kinds_must_be_list")
        status, payload = self.post("/api/scan", {"kinds": ["bogus"]})
        self.assertEqual(status, 400)
        self.assertIn("未知扫描类型", payload["error"])
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/scan", method="POST",
                                     data=b"{not json", headers={"Content-Type": "application/json"})
        try:
            self.opener.open(req, timeout=10)
            self.fail("expected 400")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)
            self.assertEqual(json.loads(exc.read())["error"], "invalid_json")
        self.assertEqual(self.get("/api/scans")["scans"], [])  # rejected calls never start a scan

        # hold the worker so the second POST sees a running scan → 409
        self.gate.clear()
        status, payload = self.post("/api/scan", {"kinds": ["disputed"]})
        self.assertEqual(status, 202)
        self.assertTrue(payload["started"])
        self.assertEqual(payload["kinds"], ["disputed"])
        status, payload = self.post("/api/scan", {})
        self.assertEqual(status, 409)
        self.assertFalse(payload["started"])
        self.assertTrue(self.get("/api/scans")["scan_running"])
        # release the worker and wait for the scan row to finish
        self.gate.set()
        for _ in range(200):
            scans = self.get("/api/scans")
            if not scans["scan_running"] and scans["scans"]:
                break
            threading.Event().wait(0.02)
        self.assertFalse(self.get("/api/scans")["scan_running"])
        scans = self.get("/api/scans")["scans"]
        self.assertEqual(len(scans), 1)
        self.assertEqual(scans[0]["kind"], "disputed")
        self.assertEqual(scans[0]["status"], "ok")
        self.assertEqual(scans[0]["alerts_new"], 1)
        self.assertEqual(self.server.RequestHandlerClass.scanner.last_error, "")
        health = self.get("/api/health")
        self.assertEqual(health["alerts"], 1)
        self.assertTrue(health["scan_api_enabled"])
        alerts = self.get("/api/alerts")["alerts"]
        self.assertEqual(alerts[0]["kind"], "disputed_whale")
        self.assertEqual(alerts[0]["_source"], "disputed_scan")
        # dashboard now shows the scan table and alert
        with self.opener.open(f"http://127.0.0.1:{self.port}/", timeout=10) as response:
            html = response.read().decode("utf-8")
        self.assertIn("触发一次扫描（实时网络）", html)
        self.assertIn("disputed_scan", html)
        # a later POST starts a fresh pass (202, not 409)
        status, payload = self.post("/api/scan", {"kinds": ["disputed"]})
        self.assertEqual(status, 202)
        self.server.RequestHandlerClass.scanner.join(timeout=5)
        self.assertEqual(len(self.get("/api/scans")["scans"]), 2)

    def test_scan_runner_auto_report_creates_case_and_is_deduplicated(self):
        from polymarket_radar import investigate

        wallet = "0x" + "ab" * 20
        rows = [_trade(1000 + i * 60, 2500, wallet=wallet) for i in range(3)]
        base = FakeClient(
            markets=[Market.from_gamma(_market_row())],
            condition_trades={"0xdisp": TradeBatch(rows, 1, True)},
        )
        client = _report_client(base, wallet, rows)
        with Store(":memory:") as store, \
                patch("polymarket_radar.monitor.observe", return_value=monitor.States([
                    dict(condition_id="0xdisp", timestamp=800, kind="disputed")])), \
                patch.object(investigate, "chain_for", return_value={}) as chain:
            runner = server.ScanRunner(store, client_factory=lambda: client)
            self.assertTrue(runner.trigger(["disputed"]))
            runner.join(timeout=10)
            self.assertEqual(runner.last_error, "")
            self.assertEqual(runner.last_request, {"kinds": ["disputed"], "auto_report": True})
            self.assertEqual(chain.call_count, 1)
            reports = store.list_reports()
            self.assertEqual(len(reports), 1)
            case_id = reports[0]["case_id"]
            self.assertTrue(case_id.startswith("wallet-"))
            scan = store.latest_scans()[0]
            self.assertEqual(scan["status"], "ok")
            self.assertEqual(scan["alerts_new"], 1)
            self.assertIn(f"/case/{case_id}", scan["summary"])
            report = store.get_report(case_id)
            self.assertEqual(report["alert"]["kind"], "disputed_whale")
            self.assertEqual(report["meta"]["wallet"], wallet)
            self.assertEqual(report["meta"]["token_id"], "tok-no")
            self.assertIn("Will X happen?", webui.case_page(report))
            self.assertEqual(store.get_alert(report["alert"]["alert_id"])["_case_id"], case_id)
            # second pass: the alert is already known, so no second investigation is run
            self.assertTrue(runner.trigger(["disputed"]))
            runner.join(timeout=10)
            self.assertEqual(chain.call_count, 1)
            self.assertEqual(len(store.list_reports()), 1)
            self.assertIn("新增 0 条", store.latest_scans()[0]["summary"])
            self.assertNotIn("/case/", store.latest_scans()[0]["summary"])
            # auto_report=false on the runner skips the investigation entirely
            client2 = _report_client(FakeClient(
                markets=[Market.from_gamma(_market_row())],
                condition_trades={"0xdisp": TradeBatch(rows, 1, True)},
            ), wallet, rows)
            with Store(":memory:") as plain, \
                    patch("polymarket_radar.monitor.observe", return_value=monitor.States([
                        dict(condition_id="0xdisp", timestamp=800, kind="disputed")])):
                off = server.ScanRunner(plain, client_factory=lambda: client2, auto_report=False)
                self.assertTrue(off.trigger(["disputed"]))
                off.join(timeout=10)
                self.assertEqual(off.last_error, "")
                self.assertEqual(off.last_request, {"kinds": ["disputed"], "auto_report": False})
                self.assertEqual(plain.list_reports(), [])
                self.assertEqual(plain.latest_scans()[0]["alerts_new"], 1)

    def test_scan_runner_reports_worker_exceptions(self):
        with Store(":memory:") as store:
            runner = server.ScanRunner(store, client_factory=lambda: (_ for _ in ()).throw(RuntimeError("factory boom")))
            self.assertTrue(runner.trigger(["disputed"]))
            runner.join(timeout=5)
            self.assertIn("factory boom", runner.last_error)
            self.assertFalse(runner.running)
            with self.assertRaises(ValueError):
                runner.trigger(["bogus"])

    def test_scan_endpoint_options_validation_and_auto_report_toggle(self):
        # invalid options never start a scan
        for body in ({"pages": 0}, {"pages": True}, {"pages": "abc"}, {"max_candidates": 101},
                     {"max_markets": 0}, {"history_pages": 1.5}, {"auto_report": "maybe"},
                     {"condition": "x" * 121}):
            status, payload = self.post("/api/scan", {"kinds": ["disputed"], **body})
            self.assertEqual(status, 400, body)
            self.assertFalse(payload["started"])
        self.assertEqual(self.get("/api/scans")["scans"], [])
        self.assertEqual(self.get("/api/scans")["last_request"], {})
        # explicit auto_report=false: string integers are accepted, echoed back, no case is generated
        status, payload = self.post("/api/scan", {"kinds": ["disputed"], "pages": "1",
                                                   "history_pages": 2, "auto_report": False})
        self.assertEqual(status, 202, payload)
        self.assertFalse(payload["auto_report"])
        self.assertEqual(payload["options"], {"pages": 1, "history_pages": 2})
        self.assertNotIn("自动生成取证案卷", payload["note"])
        self.assertIn("不自动生成案卷", payload["note"])
        self.server.RequestHandlerClass.scanner.join(timeout=5)
        self.assertEqual(self.server.RequestHandlerClass.scanner.last_error, "")
        scans = self.get("/api/scans")
        self.assertEqual(scans["scans"][0]["status"], "ok")
        self.assertEqual(scans["scans"][0]["alerts_new"], 1)
        self.assertNotIn("/case/", scans["scans"][0]["summary"])
        self.assertEqual(scans["last_request"], {"kinds": ["disputed"], "pages": 1,
                                                 "history_pages": 2, "auto_report": False})
        self.assertEqual(self.get("/api/reports")["reports"], [])
        # a second pass with the same (non-hex) fixture wallet reports the failed case without breaking the scan
        status, payload = self.post("/api/scan", {"kinds": ["disputed"], "auto_report": True})
        self.assertEqual(status, 202, payload)
        self.assertTrue(payload["auto_report"])
        self.assertIn("自动生成取证案卷", payload["note"])
        self.server.RequestHandlerClass.scanner.join(timeout=5)
        summary = self.get("/api/scans")["scans"][0]["summary"]
        self.assertIn("新增 0 条", summary)
        self.assertEqual(self.get("/api/reports")["reports"], [])


class ServerMonitorTests(unittest.TestCase):
    """allow_scan=True: POST /api/monitor drives the same watch_loop as the CLI."""

    def setUp(self):
        self.store = Store(":memory:")
        self.enterContext(observed_fixture())
        self.client = _disputed_fixture_client()
        self.gate = threading.Event()
        self.gate.set()
        self.server = server.make_server(self.store, "127.0.0.1", 0, allow_scan=True,
                                         client_factory=self._factory, quiet=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _factory(self):
        self.gate.wait(timeout=5)
        return self.client

    def tearDown(self):
        self.gate.set()
        server.stop_background(self.server, timeout=3)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()

    def post(self, path, body=None, *, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode("utf-8"))
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST", data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def get(self, path):
        with self.opener.open(f"http://127.0.0.1:{self.port}{path}", timeout=10) as response:
            return json.loads(response.read())

    def html(self, path="/"):
        with self.opener.open(f"http://127.0.0.1:{self.port}{path}", timeout=10) as response:
            return response.read().decode("utf-8")

    def wait_for(self, predicate, timeout=8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_monitor_start_heartbeat_conflicts_and_stop(self):
        data = self.get("/api/monitor")
        self.assertFalse(data["in_process"])
        self.assertFalse(data["active"])
        self.assertEqual(data["monitor"], {})
        health = self.get("/api/health")
        self.assertTrue(health["monitor_api_enabled"])
        self.assertFalse(health["monitor_in_process"])
        self.assertFalse(health["monitor_running"])
        # validation errors never start a loop or write a heartbeat
        status, payload = self.post("/api/monitor", {"action": "bogus"})
        self.assertEqual(status, 400)
        self.assertFalse(payload["started"])
        status, payload = self.post("/api/monitor", {"kinds": "disputed"})
        self.assertEqual((status, payload["error"]), (400, "kinds_must_be_list"))
        status, payload = self.post("/api/monitor", {"kinds": ["bogus"]})
        self.assertEqual(status, 400)
        self.assertIn("未知扫描类型", payload["error"])
        for bad in ({"interval": 0}, {"interval": 86401}, {"interval": True}, {"interval": "abc"},
                    {"pages": 0}, {"pages": True}, {"auto_report": "maybe"}):
            status, payload = self.post("/api/monitor", {"kinds": ["disputed"], **bad})
            self.assertEqual(status, 400, bad)
            self.assertFalse(payload["started"])
        status, payload = self.post("/api/monitor", raw=b"{not json")
        self.assertEqual((status, payload["error"]), (400, "invalid_json"))
        status, payload = self.post("/api/monitor", raw=b"[1, 2]")
        self.assertEqual((status, payload["error"]), (400, "invalid_json"))
        self.assertIsNone(self.store.get_meta("monitor"))
        self.assertEqual(self.store.latest_scans(), [])

        # start → 202, the first pass runs immediately and writes the CLI heartbeat
        status, payload = self.post("/api/monitor", {"kinds": ["disputed"], "interval": 60,
                                                     "pages": 1, "auto_report": False})
        self.assertEqual(status, 202, payload)
        self.assertTrue(payload["started"])
        self.assertTrue(payload["running"])
        self.assertEqual(payload["kinds"], ["disputed"])
        self.assertEqual(payload["interval"], 60)
        self.assertFalse(payload["auto_report"])
        self.assertEqual(payload["options"], {"pages": 1})
        self.assertIn("每 60 秒扫一轮", payload["note"])
        self.assertIn("不自动生成案卷", payload["note"])
        self.assertTrue(self.wait_for(lambda: (self.store.get_meta("monitor") or {}).get("ticks", 0) >= 1))
        data = self.get("/api/monitor")
        self.assertTrue(data["in_process"])
        self.assertTrue(data["active"])
        self.assertFalse(data["foreign"])
        self.assertFalse(data["stopping"])
        self.assertTrue(data["monitor_running"])
        hb = data["monitor"]
        self.assertTrue(hb["running"])
        self.assertEqual(hb["pid"], os.getpid())
        self.assertEqual(hb["ticks"], 1)
        self.assertEqual(hb["interval"], 60)
        self.assertEqual(hb["kinds"], ["disputed"])
        self.assertIsNotNone(hb["last_tick_at"])
        self.assertEqual(data["last_request"],
                         {"kinds": ["disputed"], "pages": 1, "auto_report": False, "interval": 60})
        self.assertEqual(data["error"], "")
        health = self.get("/api/health")
        self.assertTrue(health["monitor_running"])
        self.assertTrue(health["monitor_in_process"])
        self.assertEqual(health["alerts"], 1)
        scans = self.get("/api/scans")
        self.assertTrue(scans["monitor_running"])
        self.assertTrue(scans["monitor"]["running"])
        self.assertFalse(scans["scan_running"])
        self.assertEqual([s["kind"] for s in scans["scans"]], ["disputed"])
        self.assertEqual(scans["scans"][0]["status"], "ok")
        page = self.html()
        self.assertIn("监控进程运行中", page)
        self.assertIn("自动监控运行中", page)
        self.assertIn("已扫 1 轮", page)
        self.assertIn("最近心跳 ", page)

        # a second start while running → 409 running; manual scan → 409 monitor_running
        status, payload = self.post("/api/monitor", {"action": "start"})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "running")
        self.assertFalse(payload["started"])
        self.assertIn("自动监控已在运行", payload["hint"])
        status, payload = self.post("/api/scan", {"kinds": ["disputed"]})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "monitor_running")
        self.assertFalse(payload["started"])
        self.assertIn("停止自动监控", payload["note"])
        self.assertEqual(len(self.get("/api/scans")["scans"]), 1)  # rejected scan never started
        # action=status is a read-only alias of GET /api/monitor
        status, payload = self.post("/api/monitor", {"action": "status"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["in_process"])

        # stop → the waiting loop wakes immediately, heartbeat says stopped, manual scan works again
        status, payload = self.post("/api/monitor", {"action": "stop"})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["stopped"])
        self.assertTrue(self.wait_for(lambda: not self.get("/api/monitor")["in_process"]))
        data = self.get("/api/monitor")
        self.assertFalse(data["active"])
        self.assertFalse(data["stopping"])
        self.assertFalse(data["monitor"]["running"])
        self.assertIsNotNone(data["monitor"]["stopped_at"])
        self.assertEqual(data["monitor"]["ticks"], 1)
        self.assertFalse(self.get("/api/health")["monitor_running"])
        self.assertIn("监控进程未运行", self.html())
        status, payload = self.post("/api/monitor", {"action": "stop"})
        self.assertEqual(status, 200)
        self.assertFalse(payload["stopped"])
        self.assertIn("未在本进程运行", payload["note"])
        status, payload = self.post("/api/scan", {"kinds": ["disputed"]})
        self.assertEqual(status, 202, payload)
        self.server.RequestHandlerClass.scanner.join(timeout=5)
        self.assertEqual(len(self.get("/api/scans")["scans"]), 2)

        # a fresh start after stop works and reports generated cases
        status, payload = self.post("/api/monitor", {"kinds": ["disputed"], "interval": "30"})
        self.assertEqual(status, 202, payload)
        self.assertEqual(payload["interval"], 30)
        self.assertTrue(payload["auto_report"])
        self.assertIn("自动生成取证案卷", payload["note"])
        server.stop_background(self.server, timeout=3)

    def test_monitor_conflicts_with_scan_busy_and_foreign_process(self):
        scanner = self.server.RequestHandlerClass.scanner
        # a one-shot scan is running (blocked in the client factory) → 409 scan_running
        self.gate.clear()
        status, payload = self.post("/api/scan", {"kinds": ["disputed"]})
        self.assertEqual(status, 202, payload)
        status, payload = self.post("/api/monitor", {"action": "start", "kinds": ["disputed"]})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["error"], "scan_running")
        self.assertIn("一次性扫描在运行", payload["hint"])
        self.gate.set()
        scanner.join(timeout=5)
        self.assertFalse(scanner.running)
        # the report lock is held (e.g. an investigate request) → 409 busy
        self.assertTrue(scanner.report_lock.acquire(blocking=False))
        try:
            status, payload = self.post("/api/monitor", {"action": "start"})
            self.assertEqual(status, 409, payload)
            self.assertEqual(payload["error"], "busy")
            self.assertIn("正在占用数据源", payload["hint"])
        finally:
            scanner.report_lock.release()
        self.assertFalse(self.get("/api/monitor")["in_process"])
        # a live monitor owned by another process (CLI) → 409 foreign, shown as foreign
        other_pid = os.getpid() + 424242
        self.store.set_meta("monitor", {"running": True, "pid": other_pid, "ticks": 7, "interval": 120,
                                        "kinds": ["disputed", "accumulation"], "last_tick_at": "2026-12-22T10:00:00Z"})
        with patch.object(server, "_pid_alive", return_value=True):
            status, payload = self.post("/api/monitor", {"action": "start"})
            self.assertEqual(status, 409, payload)
            self.assertEqual(payload["error"], "foreign")
            self.assertTrue(payload["monitor_running"])
            self.assertIn("另一个监控进程", payload["hint"])
            data = self.get("/api/monitor")
            self.assertTrue(data["foreign"])
            self.assertTrue(data["active"])
            self.assertFalse(data["in_process"])
            status, payload = self.post("/api/monitor", {"action": "stop"})
            self.assertEqual(status, 200)
            self.assertFalse(payload["stopped"])  # cannot stop another process's loop
            self.assertIn("未在本进程运行", payload["note"])
            self.assertTrue(self.get("/api/monitor")["foreign"])
            self.assertTrue(self.get("/api/health")["monitor_running"])
            page = self.html()
            self.assertIn("监控进程运行中", page)
        # once the foreign process is gone the stale heartbeat no longer blocks a start
        with patch.object(server, "_pid_alive", return_value=False):
            self.assertFalse(self.get("/api/monitor")["foreign"])
            status, payload = self.post("/api/monitor", {"action": "start", "kinds": ["disputed"], "interval": 60})
            self.assertEqual(status, 202, payload)
        self.assertTrue(self.wait_for(lambda: (self.store.get_meta("monitor") or {}).get("ticks") == 1))

    def test_monitor_pass_blocks_investigate_only_while_scanning(self):
        blocker = threading.Event()
        entered = threading.Event()
        base = self.client

        class SlowClient:
            def disputed_markets(self):
                entered.set()
                blocker.wait(timeout=5)
                return base.disputed_markets()

            def trades(self, **kw):
                return base.trades(**kw)

        self.server.RequestHandlerClass.monitor_runner.client_factory = lambda: SlowClient()
        status, payload = self.post("/api/monitor", {"kinds": ["disputed"], "interval": 60, "auto_report": False})
        self.assertEqual(status, 202, payload)
        self.assertTrue(entered.wait(timeout=5))
        # while the pass holds the report lock, interactive investigate answers 409
        status, payload = self.post("/api/investigate", {"wallet": "0x" + "ab" * 20, "condition": "0xdisp"})
        self.assertEqual(status, 409, payload)
        self.assertIn("已有扫描或取证任务运行中", payload["error"])
        blocker.set()
        self.assertTrue(self.wait_for(lambda: (self.store.get_meta("monitor") or {}).get("ticks") == 1))
        # between passes the lock is free again: investigate gets past the lock (validation 400 here)
        status, payload = self.post("/api/investigate", {"wallet": "not-a-wallet"})
        self.assertEqual(status, 400, payload)
        self.assertIn("钱包地址", payload["error"])

    def test_manual_scan_running_renders_disabled_monitor_start(self):
        self.gate.clear()
        status, payload = self.post("/api/scan", {"kinds": ["disputed"]})
        self.assertEqual(status, 202, payload)
        page = self.html()
        self.assertIn("扫描中…", page)
        self.assertRegex(page, r'<button id="monitor-start-btn" class="btn primary" disabled>开始自动监控</button>')
        self.gate.set()
        self.server.RequestHandlerClass.scanner.join(timeout=5)


class MonitorRunnerUnitTests(unittest.TestCase):
    def test_runner_surfaces_loop_exception_and_stop_background_clears_it(self):
        with Store(":memory:") as store, observed_fixture():
            scanner = server.ScanRunner(store, client_factory=_disputed_fixture_client)
            runner = server.MonitorRunner(store, scanner=scanner, client_factory=_disputed_fixture_client,
                                          log=lambda _: None)
            with patch("polymarket_radar.monitor.watch_loop", side_effect=RuntimeError("loop boom")):
                self.assertEqual(runner.start(["disputed"], {"interval": 60}), (True, ""))
                runner.join(timeout=5)
            self.assertFalse(runner.running)
            self.assertIn("loop boom", runner.last_error)
            hb = store.get_meta("monitor")
            self.assertFalse(hb["running"])
            self.assertIn("error", hb)
            self.assertIsNotNone(hb["stopped_at"])
            # a clean run can be stopped through stop_background()
            self.assertEqual(runner.start(["disputed"], {"interval": 60}), (True, ""))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not (store.get_meta("monitor") or {}).get("ticks"):
                time.sleep(0.02)
            self.assertEqual(store.get_meta("monitor")["ticks"], 1)
            self.assertEqual(runner.last_error, "")
            fake_server = SimpleNamespace(monitor_runner=runner,
                                          RequestHandlerClass=SimpleNamespace(scanner=scanner))
            server.stop_background(fake_server, timeout=3)
            self.assertFalse(runner.running)
            with self.assertRaises(ValueError):
                runner.start(["bogus"])
            with self.assertRaises(ValueError):
                runner.start(["disputed"], {"interval": 0})
            self.assertEqual(runner.start(["disputed"], {"interval": 60}), (True, ""))
            server.stop_background(fake_server, timeout=3)
            self.assertFalse(runner.running)
            self.assertFalse(runner.stop())  # not running any more

    def test_pid_alive_and_clean_monitor_options(self):
        self.assertTrue(server._pid_alive(os.getpid()))
        for bad in (0, -1, True, None, "123", 1.5):
            self.assertFalse(server._pid_alive(bad), bad)
        self.assertEqual(server.clean_monitor_options({"interval": "30", "pages": "2"}), {"pages": 2, "interval": 30})
        self.assertEqual(server.clean_monitor_options(None), {})
        for bad in ({"interval": 0}, {"interval": 86401}, {"interval": True}, {"interval": "x"},
                    {"interval": 1.5}, {"pages": 51}, []):
            with self.assertRaises(ValueError):
                server.clean_monitor_options(bad)


class InvestigateEndpointTests(unittest.TestCase):
    """POST /api/investigate from the web form: chain/pages options and validation."""

    def setUp(self):
        from polymarket_radar import investigate

        self.wallet = "0x" + "ab" * 20
        self.rows = [_trade(1000 + i * 60, 2500, wallet=self.wallet) for i in range(3)]
        self.client = _report_client(FakeClient(
            markets=[Market.from_gamma(_market_row())],
            condition_trades={"0xdisp": TradeBatch(self.rows, 1, True)},
        ), self.wallet, self.rows)
        self.chain = patch.object(investigate, "chain_for", return_value={})
        self.chain_mock = self.chain.start()
        self.addCleanup(self.chain.stop)
        self.enterContext(observed_fixture())
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.server = server.make_server(self.store, "127.0.0.1", 0, allow_scan=True,
                                         client_factory=lambda: self.client, quiet=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def post(self, body):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/investigate", method="POST", data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_validation_errors_do_not_touch_the_store(self):
        for body in ({"wallet": "not-a-wallet"}, {"wallet": self.wallet, "pages": 0},
                     {"wallet": self.wallet, "pages": 51}, {"wallet": self.wallet, "pages": True},
                     {"wallet": self.wallet, "pages": "abc"}, {"wallet": self.wallet, "alert_id": "missing"}):
            status, payload = self.post(body)
            self.assertEqual(status, 400, body)
            self.assertIn("error", payload)
        self.assertEqual(self.store.list_reports(), [])
        status, payload = self.post(None)
        self.assertEqual(status, 400, payload)

    def test_chain_false_skips_onchain_and_pages_is_forwarded(self):
        status, payload = self.post({"wallet": self.wallet, "condition": "0xdisp", "chain": False, "pages": 2})
        self.assertEqual(status, 200, payload)
        case_id = payload["case_id"]
        self.assertTrue(case_id.startswith("wallet-"))
        self.chain_mock.assert_not_called()
        report = self.store.get_report(case_id)
        self.assertEqual(report["meta"]["wallet"], self.wallet)
        self.assertIn("本次没有可用的链上资金记录，不表示没有入金。", report["meta"]["gaps"])
        self.assertEqual([r["case_id"] for r in self.store.list_reports()], [case_id])
        # default (no chain flag) does call the chain tracer; no_chain is accepted as an alias
        status, payload = self.post({"wallet": self.wallet, "condition": "0xdisp", "no_chain": True})
        self.assertEqual(status, 200, payload)
        self.chain_mock.assert_not_called()
        status, payload = self.post({"wallet": self.wallet, "condition": "0xdisp", "pages": "1"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.chain_mock.call_count, 1)

    def test_conflict_while_a_scan_holds_the_report_lock(self):
        scanner = self.server.RequestHandlerClass.scanner
        self.assertTrue(scanner.report_lock.acquire(blocking=False))
        try:
            status, payload = self.post({"wallet": self.wallet, "condition": "0xdisp"})
            self.assertEqual(status, 409, payload)
            self.assertIn("已有扫描或取证任务运行中", payload["error"])
        finally:
            scanner.report_lock.release()
        self.assertEqual(self.store.list_reports(), [])


# ---------------------------------------------------------------------------
# CLI (offline paths only)
# ---------------------------------------------------------------------------


class CliCasesTests(unittest.TestCase):
    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_case_json_outputs_report(self):
        code, out, err = self.run_main(["case", "nvidia", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["case_id"], "nvidia")
        self.assertEqual(report["alert"]["score"], 71)
        self.assertEqual(err, "")

    def test_case_markdown_and_text(self):
        code, out, _ = self.run_main(["case", "uma", "--markdown"])
        self.assertEqual(code, 0)
        self.assertIn("# ", out)
        self.assertIn("108,135", out)
        code, out, _ = self.run_main(["case", "uma"])
        self.assertEqual(code, 0)
        self.assertIn("已实现", out)
        self.assertIn("Tron", out)

    def test_case_out_directory_and_db(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "radar.db"
            out_dir = Path(directory) / "reports"
            code, out, err = self.run_main(["case", "all", "--json", "--out", str(out_dir), "--db", str(db)])
            self.assertEqual(code, 0)
            summary = json.loads(out)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["cases"], ["nvidia", "uma"])
            self.assertTrue(summary["saved_to_db"])
            self.assertEqual([Path(p).name for p in summary["out"]], ["nvidia.json", "uma.json"])
            for path in summary["out"]:
                report = json.loads(Path(path).read_text(encoding="utf-8"))
                self.assertIn(report["case_id"], ("nvidia", "uma"))
            with Store(db) as store:
                self.assertEqual(sorted(m["case_id"] for m in store.list_reports()), ["nvidia", "uma"])
                self.assertEqual(store.get_report("uma")["alert"]["score"], 100)
            # single case + --out writes a single file (not a directory)
            single = Path(directory) / "single.md"
            code, out, _ = self.run_main(["case", "nvidia", "--markdown", "--out", str(single), "--quiet"])
            self.assertEqual(code, 0)
            self.assertTrue(single.read_text(encoding="utf-8").startswith("# "))
            self.assertEqual(out, "")

    def test_case_unknown_id_returns_two(self):
        code, out, err = self.run_main(["case", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("未知案例", err)
        self.assertEqual(out, "")

    def test_export_writes_six_files_and_database(self):
        with tempfile.TemporaryDirectory() as directory:
            out_dir = Path(directory) / "exp"
            db = Path(directory) / "radar.db"
            code, out, _ = self.run_main(["export", "--out-dir", str(out_dir), "--db", str(db)])
            self.assertEqual(code, 0)
            names = sorted(p.name for p in out_dir.iterdir())
            self.assertEqual(names, ["nvidia.json", "nvidia.md", "nvidia.txt", "uma.json", "uma.md", "uma.txt"])
            self.assertEqual(len(out.splitlines()), 6)
            with Store(db) as store:
                self.assertEqual(store.count_alerts(), 2)
                self.assertEqual(len(store.list_reports()), 2)

    def test_validation_rejects_bad_numbers(self):
        cases = [
            (["disputed", "--run-once", "--min-notional", "-1"], "金额须>0"),
            (["disputed", "--run-once", "--min-notional", "abc"], "有效数字"),
            (["disputed", "--run-once", "--max-price", "1.5"], "价格须在"),
            (["disputed", "--run-once", "--min-price", "0.9", "--disputed-max-price", "0.5"], "disputed-max-price"),
            (["disputed", "--run-once", "--min-score", "101"], "min_score"),
            (["disputed", "--run-once", "--window-minutes", "0"], "窗口"),
            (["disputed", "--run-once", "--pages", "0"], "pages"),
            (["disputed", "--run-once", "--interval", "0"], "间隔"),
            (["monitor", "--once", "--kinds", "nope"], "未知扫描类型"),
            (["scan", "--min-notional", "0"], "金额须>0"),
        ]
        for argv, needle in cases:
            code, _, err = self.run_main(argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(needle, err, argv)

    def test_help_exits_zero(self):
        for argv in (["--help"], ["case", "--help"], ["serve", "--help"], ["disputed", "--help"], ["monitor", "--help"]):
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    cli.main(argv)
            self.assertEqual(ctx.exception.code, 0, argv)

    def test_disputed_run_once_with_fake_monitor_and_json(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "radar.db"
            outcome = monitor.ScanOutcome(kind="disputed", scan_id=1, status="ok", started_at=10, finished_at=12,
                                          markets_scanned=3, candidates=2,
                                          alerts=[{"alert_id": "x", "score": 88, "wallet_name": "", "outcome": "No",
                                                   "notional": 9000.0, "vwap": 0.7, "as_of_utc": "2026-12-06T21:00:00Z",
                                                   "market": "Q"}],
                                          new_alert_ids=["x"], summary="争议市场 3 个，候选 2 个，警报 1 条（新增 1 条）")
            with patch("polymarket_radar.monitor.run_scan_once", return_value=[outcome]) as run:
                code, out, _ = self.run_main(["disputed", "--run-once", "--json", "--db", str(db), "--quiet"])
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(payload[0]["kind"], "disputed")
            self.assertEqual(payload[0]["alerts_total"], 1)
            kwargs = run.call_args.kwargs
            self.assertEqual(kwargs["kinds"], ("disputed",))
            self.assertIsInstance(kwargs["disputed_config"], DisputedConfig)
            self.assertTrue(db.exists())
            # non-json human output path
            with patch("polymarket_radar.monitor.run_scan_once", return_value=[outcome]):
                code, out, _ = self.run_main(["disputed", "--run-once", "--db", str(db)])
            self.assertEqual(code, 0)
            self.assertIn("[disputed] 成功", out)
            self.assertIn("新", out)
            failed = monitor.ScanOutcome(kind="disputed", scan_id=2, status="failed", started_at=10, finished_at=11,
                                         error="boom", summary="采集失败: boom")
            with patch("polymarket_radar.monitor.run_scan_once", return_value=[failed]):
                code, out, _ = self.run_main(["disputed", "--run-once", "--db", str(db), "--quiet"])
            self.assertEqual(code, 1)
            self.assertIn("失败", out)
            self.assertIn("boom", out)

    def test_monitor_once_calls_watch_loop_with_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "radar.db"
            seen = {}

            def fake_watch(store, **kwargs):
                seen["store_path"] = store.path
                seen.update(kwargs)
                return 0

            with patch("polymarket_radar.monitor.watch_loop", side_effect=fake_watch):
                code, _, _ = self.run_main(["monitor", "--once", "--kinds", "disputed,accumulation",
                                            "--interval", "30", "--db", str(db), "--condition", "0xc"])
            self.assertEqual(code, 0)
            self.assertEqual(seen["kinds"], ("disputed", "accumulation"))
            self.assertEqual(seen["interval"], 30)
            self.assertTrue(seen["once"])
            self.assertEqual(seen["condition"], "0xc")
            self.assertEqual(seen["store_path"], str(db))
            self.assertIsInstance(seen["radar_config"], RadarConfig)
            self.assertIsInstance(seen["disputed_config"], DisputedConfig)
            self.assertTrue(callable(seen["notify"]))

    def test_serve_populates_empty_db_then_calls_server(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "radar.db"
            with patch("polymarket_radar.server.serve", return_value=0) as serve:
                code, _, err = self.run_main(["serve", "--db", str(db), "--port", "9999", "--quiet"])
            self.assertEqual(code, 0)
            self.assertTrue(serve.called)
            args, kwargs = serve.call_args
            self.assertEqual(args[1:], ("127.0.0.1", 9999))
            self.assertFalse(kwargs["allow_scan"])
            with Store(db) as store:
                self.assertEqual(len(store.list_reports()), 2)
            # second start: reports exist → no regeneration, allow_scan passed through
            with patch("polymarket_radar.server.serve", return_value=0) as serve, \
                 patch("polymarket_radar.monitor.populate_case_reports") as pop:
                code, _, _ = self.run_main(["serve", "--db", str(db), "--allow-scan", "--quiet"])
            self.assertEqual(code, 0)
            pop.assert_not_called()
            self.assertTrue(serve.call_args.kwargs["allow_scan"])
            # --refresh-cases regenerates
            with patch("polymarket_radar.server.serve", return_value=0), \
                 patch("polymarket_radar.monitor.populate_case_reports", return_value=[]) as pop:
                code, _, _ = self.run_main(["serve", "--db", str(db), "--refresh-cases", "--quiet"])
            pop.assert_called_once()
            self.assertFalse(pop.call_args.kwargs["refresh_live"])


class CliOfflineReplayTests(unittest.TestCase):
    def test_nvidia_offline_json_still_works(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["nvidia", "--offline", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn("Jensen Huang", text)

    def test_scan_once_and_watch_once_offline_via_mocked_client(self):
        # cmd_scan_once/cmd_watch use cmd_scan(client=PolymarketClient()) → patch the client class
        rows = [{"proxy_wallet": "0xabc00001", "side": "BUY", "token_id": "yes", "condition_id": "0xmkt",
                 "size": 80000, "price": 0.05, "timestamp": 100_000, "transaction_hash": "0xh1",
                 "title": "Low odds", "slug": "low", "outcome": "Yes", "name": "acc"}]
        old = {"proxy_wallet": "0xabc00001", "side": "BUY", "token_id": "other", "condition_id": "0xother",
               "size": 1000, "price": 0.5, "timestamp": 1, "transaction_hash": "0xh0",
               "title": "Other", "slug": "other", "outcome": "Yes", "name": "acc"}

        class MockClient:
            def __init__(self, *a, **k):
                pass

            def trades(self, *, wallet=None, condition=None, max_pages=100, page_size=1000):
                from polymarket_radar.models import Trade as T
                if wallet:
                    return TradeBatch([T.from_api(old), T.from_api(rows[0])], 1, True)
                return TradeBatch([T.from_api(rows[0])], 1, True)

        with patch("polymarket_radar.cli.PolymarketClient", MockClient):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["scan", "--condition", "0xmkt", "--json", "--pages", "1"])
            self.assertEqual(code, 0)
            alerts = json.loads(out.getvalue())
            self.assertEqual(alerts[0]["kind"], "accumulation")
            self.assertEqual(alerts[0]["wallet"], "0xabc00001")
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            with patch("polymarket_radar.cli.PolymarketClient", MockClient):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli.main(["watch", "--condition", "0xmkt", "--once", "--json", "--state", str(state),
                                     "--pages", "1"])
                self.assertEqual(code, 0)
                self.assertTrue(state.exists())
                self.assertIn("emitted_alert_ids", json.loads(state.read_text(encoding="utf-8")))

    def test_nvidia_offline_text_still_runs(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["nvidia", "--offline"])
        self.assertEqual(code, 0)
        self.assertIn("71,568", out.getvalue())


if __name__ == "__main__":
    unittest.main()
