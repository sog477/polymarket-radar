import json
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from polymarket_radar.cli import main
from polymarket_radar.depth import paper, rebuild, sweep, totals
from polymarket_radar.depth_cli import index_books, read_json, run_group
from polymarket_radar.detector import burst_score, detect_accumulation
from polymarket_radar.models import Trade
from polymarket_radar.strategy import category, evidence, history_stats, liquidity

S = {
    "ts": 100,
    "score": 80,
    "wallet": "w",
    "kind": "accumulation",
    "slug": "ceo-of-firm",
    "condition_id": "m",
    "token_id": "y",
    "vwap": 0.1,
}
END = {"timestamp": 2100, "prices": {"y": "0"}}
ROOT = Path(__file__).resolve().parents[1]


def snap(t=160, bids=((".09", 1000),), asks=((".1", 1000),)):
    return [t * 1000 - 100, 1, 1, t * 1000 - 90, "book", False, bids, asks]


def trade(ts, cid="old", tx="tx", size=100000, side="BUY"):
    return Trade("w", side, "y", cid, D(size), D(".1"), ts, tx, slug="ceo-of-firm")


class Depth(unittest.TestCase):
    def setUp(self):
        self.books = {
            ("m", "y", 160): rebuild([snap()], 160),
            ("m", "y", 1960): rebuild([snap(1960, bids=[])], 1960),
        }

    def sim(self, settle=END, stop=3000):
        return paper(S, self.books, settle, stake=100, fee=0, stop=stop)

    def test_late_receive_and_future_venue(self):
        for ts, rx in [(159950, 160001), (160001, 159998), (160000, 160000)]:
            event = [ts, 2, 2, rx, "price_change", False, ".09", ".1", "BUY", ".09", "222"]
            self.assertEqual(rebuild([snap(), event], 160)["bid_top"], 1000)

    def test_stale(self):
        self.assertIsNone(rebuild([snap()], 221))

    def test_changes_replace_remove_and_sort(self):
        a = [159951, 1, 3, 159960, "price_change", False, ".09", ".1", "BUY", ".09", "100"]
        b = [159952, 2, 4, 159962, "price_change", False, ".09", "1", "SELL", ".1", "0"]
        book = rebuild([b, snap(), a], 160)
        self.assertEqual((book["bid_top"], book["ask_size"]), (100, 0))

    def test_crossed(self):
        with self.assertRaises(ValueError):
            rebuild([snap(bids=[(".11", 1)])], 160)

    def test_bad_top(self):
        with self.assertRaises(ValueError):
            rebuild([snap(), [159951, 1, 3, 159960, "best_bid_ask", False, ".08", ".1"]], 160)

    def test_no_base(self):
        self.assertIsNone(rebuild([[159950, 1, 3, 159960, "best_bid_ask", False, ".08", ".1"]], 160))

    def test_cash_walk(self):
        b = rebuild([snap(asks=[(".2", 500), (".1", 100)])], 160)
        r = sweep(b, 100, 0, buy=True)
        self.assertEqual(r["units"], 550)
        self.assertEqual(r["slippage"], D(100) / 550 - D(".1"))
        self.assertEqual(sweep(b, 1000, 0, buy=True)["unfilled"], 890)

    def test_fee_per_level(self):
        b = rebuild([snap(asks=[(".1", 100), (".2", 200)])], 160)
        self.assertEqual(sweep(b, 100, ".05", buy=True)["fees"], D("2.05"))

    def test_empty_bids_loss(self):
        r = self.sim()
        self.assertEqual(
            (r["status"], r["exit_reason"], r["net_return"]), ("settled", "empty_bids", -1)
        )

    def test_partial_sale_redeems_remainder(self):
        self.books["m", "y", 1960] = rebuild([snap(1960, bids=[(".08", 400)])], 1960)
        r = self.sim({"timestamp": 2100, "prices": {"y": 1}})
        self.assertEqual((r["pnl"], r["residual"]), (532, 600))
        self.assertEqual(r["exit_reason"], "partial_exit")

    def test_partial_purchase(self):
        self.books["m", "y", 160] = rebuild([snap(asks=[(".1", 250)])], 160)
        r = self.sim()
        self.assertEqual((r["pnl"], r["net_return"], r["deployed_return"]), (-25, D("-.25"), -1))

    def test_missing_not_empty(self):
        del self.books["m", "y", 1960]
        self.assertEqual(self.sim()["status"], "assumed_hold")
        self.assertEqual(self.sim({})["status"], "open")
        del self.books["m", "y", 160]
        self.assertEqual(self.sim()["status"], "missing_entry")

    def test_censored_not_dropped(self):
        for cutoff in [1800, 2100]:
            r = self.sim(stop=cutoff)
            stats = totals([r, self.sim()])
            self.assertEqual((stats["entered"], stats["open"], stats["roi"]), (2, 1, None))
            self.assertEqual(stats["roi_bounds"], [-1, 4])

    def test_late_label(self):
        self.assertEqual(self.sim(dict(END, known_at=3500))["status"], "open")

    def test_empty_is_no_trade(self):
        self.assertIsNone(totals([])["win_rate"])
        self.assertIsNone(totals([])["roi"])

    def test_conflict_cutoff(self):
        for when, expected in [(130, "conflict"), (161, "settled")]:
            r = run_group(
                [S, dict(S, ts=when, token_id="n")],
                {},
                {"m": dict(END, fee=0)},
                [],
                self.books,
                3000,
                budget=100,
                baseline=True,
                fixed_hold=1800,
            )
            self.assertEqual(r["orders"][0]["status"], expected)

    def test_price_rise(self):
        m = liquidity(self.books["m", "y", 160], 100, 0, ".05")
        self.assertEqual(m["chase"], 1)
        self.assertEqual(m["tradability"], 0)

    def test_real_slices(self):
        b = index_books(read_json(ROOT / "study/depth-events.json.gz"))
        self.assertEqual(len(b), 38)
        self.assertTrue(all(b.values()))
        self.assertEqual(sum(v["best_bid"] is None for v in b.values()), 1)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)
            (f / "trades").write_text(json.dumps({"histories": {"w": [trade(100, "m").to_row()]}}))
            (f / "markets").write_text(json.dumps({"m": dict(END, fee=0)}))
            (f / "b.jsonl").write_text(
                "".join(
                    json.dumps({"condition_id": "m", "token_id": "y", "event": snap(t)}) + "\n"
                    for t in [160, 1960]
                )
            )
            code = main(
                [
                    "depth-test",
                    "--input",
                    str(f / "trades"),
                    "--books",
                    str(f / "b.jsonl"),
                    "--markets",
                    str(f / "markets"),
                    "--stop",
                    "3000",
                    "--hold",
                    "1800",
                    "--threshold",
                    "60",
                    "--out",
                    str(f / "out"),
                ]
            )
            self.assertEqual(code, 0)
            self.assertEqual(read_json(f / "out")["runs"]["100"]["stats"]["entered"], 1)


class Rules(unittest.TestCase):
    def test_burst(self):
        self.assertEqual([burst_score(n) for n in range(7)], [0, 0, 3, 6, 9, 10, 10])

    def test_single_tx_multiple_fills(self):
        a = detect_accumulation([trade(1, size=40000), trade(2, size=60000)])[0]
        self.assertEqual(a.score, detect_accumulation([trade(1)])[0].score)

    def test_categories(self):
        for slug, cat in [
            ("atp-player", "sports"),
            ("ucl-bay", "sports"),
            ("cs2-team", "esports"),
            ("btc-updown-5m", "fast_price"),
            ("nobel-peace", "award"),
            ("", "unknown"),
        ]:
            self.assertEqual(category(dict(S, slug=slug)), cat)

    def test_delayed_publication(self):
        events = [{"condition_id": "m", "timestamp": 99, "known_at": 161, "kind": "notice"}]
        self.assertEqual(evidence(S, None, {}, events)["information"], 75)
        self.assertEqual(evidence(S, None, {}, events, 61)["information"], 60)

    def test_history_no_future_or_self(self):
        history = [trade(1), trade(2, "m"), trade(105, "future"), trade(1, "late")]
        prior = {"timestamp": 90, "prices": {"y": 1}}
        r = history_stats(history, S, {"old": prior, "m": prior, "late": dict(prior, known_at=100)})
        self.assertEqual((r["observed"], r["assessed"], r["wins"], r["alert_assessed"]), (2, 1, 1, 1))

    def test_unknown_history(self):
        self.assertIsNone(history_stats([], S, {})["win_rate"])
        self.assertIsNone(evidence(S, None, {}, [])["wallet_history"])


class ArchivedStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import runpy
        import sys
        from unittest.mock import patch

        from polymarket_radar.models import jsonable

        with patch.object(sys, "path", [str(ROOT / "study"), *sys.path]):
            context = runpy.run_path(str(ROOT / "study/run_depth.py"))
            cls.report = {str(n): jsonable(context["study"](n)) for n in (100, 1000)}

    def test_original_full_accounting(self):
        for n, expected in [("100", -315.26704), ("1000", -3558.17363)]:
            r = self.report[n]["old80"]["stats"]
            self.assertEqual(r["statuses"], {"sold": 6, "settled": 1})
            self.assertAlmostEqual(r["pnl"], expected, places=4)

    def test_no_trades_is_not_break_even(self):
        for n in ("100", "1000"):
            r = self.report[n]["filtered80"]["stats"]
            self.assertEqual((r["signals"], r["entered"], r["roi"]), (6, 0, None))

    def test_case_profiles(self):
        c = self.report["100"]
        self.assertLess(c["nvidia"]["fixed"]["stats"]["roi"], 0)
        self.assertGreater(c["nvidia"]["filtered"]["stats"]["roi"], 0)
        self.assertEqual(c["uma"]["filtered"]["orders"][0]["scores"]["public_penalty"], 15)
        self.assertEqual(c["satoshi"]["filtered"]["orders"][0]["scores"]["public_penalty"], 0)
