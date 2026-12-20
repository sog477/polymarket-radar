"""Deterministic tests; real NVIDIA fixture is a regression, not a fabricated label."""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from polymarket_radar.cli import (
    EXPECTED_NVIDIA_HASHES, FIXTURE, cmd_scan, cmd_watch, main, read_fixture,
)
from polymarket_radar.client import PolymarketClient, TradeBatch
from polymarket_radar.detector import RadarConfig, detect_accumulation, find_candidates
from polymarket_radar.models import Trade


def trade(ts, amount, price="0.05", wallet="0xabc", condition="0xmarket",
          token="yes", tx=None, title="Test", side="BUY"):
    price = Decimal(price)
    return Trade(
        wallet=wallet, side=side, token_id=token, condition_id=condition,
        size=Decimal(amount) / price, price=price, timestamp=ts,
        transaction_hash=tx or f"0x{ts}", title=title, slug="test", outcome="Yes",
    )


class DetectorTests(unittest.TestCase):
    def test_nvidia_real_snapshot_catches_all_published_hashes(self):
        trades, _ = read_fixture(FIXTURE)
        alerts = detect_accumulation(trades)
        alert = next(a for a in alerts if "Jensen Huang" in a.market)
        self.assertTrue(EXPECTED_NVIDIA_HASHES.issubset(alert.transaction_hashes))
        self.assertEqual(alert.trade_count, 5)  # Includes the article's omitted small fill.
        self.assertEqual(alert.shares, Decimal("71568.221490"))
        self.assertEqual(alert.notional, Decimal("4651.9343968651215507"))
        self.assertEqual(alert.first_alert_at, 1795398871)
        self.assertLess(alert.concentration, Decimal("0.90"))

    def test_single_large_low_price_buy_can_alert(self):
        alerts = detect_accumulation([trade(100_000, 1500)])
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].trade_count, 1)

    def test_small_and_high_price_trades_do_not_alert(self):
        self.assertEqual(detect_accumulation([trade(1, 500), trade(2, 3000, "0.8")]), [])

    def test_window_is_rolling_and_outcomes_do_not_mix(self):
        rows = [trade(0, 600), trade(3600, 600), trade(7201, 600), trade(7300, 3000, token="no")]
        alerts = detect_accumulation(rows)
        self.assertEqual(len(alerts), 2)
        yes = next(a for a in alerts if a.token_id == "yes")
        self.assertEqual(yes.trade_count, 2)
        self.assertEqual(yes.window_start_at, 3600)

    def test_incomplete_history_never_claims_fresh_wallet(self):
        rows = [trade(1_000_000, 1000), trade(1_000_100, 1000)]
        alerts = detect_accumulation(rows, history_complete=False)
        self.assertEqual(alerts, [])  # Observable evidence alone scores below 60, below the final threshold.
        candidates = find_candidates(rows)
        self.assertEqual(len(candidates), 1)
        self.assertIsNone(candidates[0].observed_age_hours)
        self.assertIsNone(candidates[0].concentration)
        self.assertFalse(candidates[0].history_complete)

    def test_candidate_screening_does_not_apply_final_history_gates(self):
        cfg = RadarConfig(min_concentration=Decimal("0.90"), min_score=100)
        candidates = find_candidates([trade(100, 1000)], cfg)
        self.assertEqual(len(candidates), 1)
        self.assertIsNone(candidates[0].concentration)

    def test_strong_concentration_filter_is_explicit_and_optional(self):
        rows = [trade(1, 2000, condition="other"), trade(100, 2000), trade(200, 2000)]
        cfg = RadarConfig(min_concentration=Decimal("0.90"))
        self.assertTrue(all(a.condition_id == "other" for a in detect_accumulation(rows, cfg)))

    def test_duplicate_fill_does_not_double_count(self):
        rows = [trade(100, 2000), trade(100, 2000)]
        batch = TradeBatch(rows, 1, True)
        unique = {t.key: t for t in batch.trades}
        alert = detect_accumulation(list(unique.values()))[0]
        self.assertEqual(alert.notional, Decimal("2000"))


class ClientTests(unittest.TestCase):
    def test_client_requests_maker_rows_and_full_wallet_history(self):
        client = PolymarketClient(retries=0, pause=0)
        payload = {"data": [], "pagination": {"has_more": False, "next_cursor": None}}
        with patch.object(client, "_get", return_value=payload) as get:
            batch = client.trades(wallet="0xdf8616e18da2ad636713f4bf4367794e810606bb")
        self.assertTrue(batch.complete)
        url = get.call_args.args[0]
        self.assertIn("taker_only=false", url)
        self.assertIn("start=1", url)
        self.assertIn("filter_type=CASH", url)

    def test_cursor_pagination_and_incomplete_page_limit(self):
        client = PolymarketClient(retries=0, pause=0)
        row = {
            "proxy_wallet": "0xabc", "side": "BUY", "token_id": "1", "condition_id": "0xm",
            "size": 2, "price": 0.1, "timestamp": 1, "transaction_hash": "0xh",
        }
        pages = [
            {"data": [row], "pagination": {"has_more": True, "next_cursor": "a+b/"}},
            {"data": [], "pagination": {"has_more": False, "next_cursor": None}},
        ]
        with patch.object(client, "_get", side_effect=pages) as get:
            batch = client.trades(max_pages=1)
        self.assertFalse(batch.complete)
        with patch.object(client, "_get", side_effect=pages) as get:
            batch = client.trades(max_pages=2)
        self.assertTrue(batch.complete)
        self.assertIn("cursor=a%2Bb%2F", get.call_args_list[1].args[0])


class CliTests(unittest.TestCase):
    @staticmethod
    def scan_args(**overrides):
        values = dict(
            condition="0xmarket", pages=1, max_candidates=2,
            window_minutes=120, min_notional=Decimal("1000"),
            max_price=Decimal("0.20"), min_trades=1,
            min_concentration=Decimal("0"),
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_scan_enriches_partial_candidate_with_full_wallet_history(self):
        partial = trade(100_000, 1500, wallet="0xnew")
        older = trade(1, 1000, wallet="0xnew", condition="other", token="other-yes")
        low_score = trade(100_000, 2000, wallet="0xother", token="other-token")
        low_score_older = trade(1, 20_000, wallet="0xother", condition="other")
        fresh_wallet = trade(100_200, 1500, wallet="0xfresh", condition="fresh", token="fresh-yes")
        market = TradeBatch([partial, low_score, fresh_wallet], 1, False)
        histories = {
            "0xnew": TradeBatch([older, partial], 1, True),
            "0xother": TradeBatch([low_score_older, low_score], 1, True),
        }

        class FakeClient:
            def trades(self, *, wallet=None, **kwargs):
                return histories[wallet] if wallet else market

        self.assertEqual(cmd_scan(self.scan_args(), FakeClient()), [])  # 53 without the single-fill bonus
        alerts = cmd_scan(self.scan_args(min_score=50), FakeClient())
        self.assertEqual({a.wallet for a in alerts}, {"0xnew"})
        target = alerts[0]
        self.assertTrue(target.history_complete)
        self.assertEqual(target.concentration, Decimal("1500") / Decimal("2500"))
        self.assertIn("候选筛查可能不完整", target.caveats[-1])

    def test_condition_scan_does_not_return_other_markets_from_wallet_history(self):
        partial = trade(100_000, 1500, wallet="0xnew")
        other = trade(100_100, 9000, wallet="0xnew", condition="other", token="other-yes")
        batches = [TradeBatch([partial], 1, True), TradeBatch([partial, other], 1, True)]

        class FakeClient:
            def trades(self, **kwargs):
                return batches.pop(0)

        alerts = cmd_scan(self.scan_args(), FakeClient())
        self.assertEqual([a.condition_id for a in alerts], ["0xmarket"])

    def test_offline_nvidia_command_succeeds(self):
        self.assertEqual(main(["nvidia", "--offline", "--json"]), 0)

    def test_watch_persists_and_deduplicates_alert_ids(self):
        alert = detect_accumulation([trade(100_000, 1500)])[0]
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state.json"
            args = self.scan_args(condition=None, state=state, interval=120, once=True, json=True)
            with patch("polymarket_radar.cli.cmd_scan", return_value=[alert]) as scan:
                self.assertEqual(cmd_watch(args), 0)
                saved = json.loads(state.read_text(encoding="utf-8"))
                self.assertEqual(saved["emitted_alert_ids"], [alert.alert_id])
                self.assertEqual(cmd_watch(args), 0)
            self.assertEqual(scan.call_count, 2)
            self.assertEqual(len(saved["emitted_alert_ids"]), 1)

    def test_fixture_is_real_and_complete(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertTrue(payload["meta"]["complete"])
        self.assertIn("Data API v2", payload["meta"]["source"])
        self.assertEqual(len(payload["data"]), 79)


if __name__ == "__main__":
    unittest.main()
