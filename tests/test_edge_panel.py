import unittest, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "study" / "edge"))
import replay_edge as e
import wallets as w


class ResearchPanel(unittest.TestCase):
    def setUp(self):
        self.s = dict(
            k="token1", closed=True, outcome_prices="['0','1']", F0=[[], [[0.2, 1000]]]
        )

    def test_opposite_token(self):
        self.assertEqual(e.payout(self.s, "R"), 1)

    def test_no_rounding(self):
        self.assertIsNone(e.payout(dict(self.s, outcome_prices="['.001','.999']"), "F"))

    def test_no_entry(self):
        self.assertEqual(e.order(self.s, "R", 100, 60, 0.05)["status"], "missing_entry")

    def test_missing_exit_redemption(self):
        r = e.order(self.s, "F", 100, 60, 0.05)
        self.assertEqual((r["status"], r["roi"]), ("missing_exit", -1))

    def test_remainder(self):
        r = e.order(dict(self.s, F1800=[[[0.4, 50]], []]), "F", 100, 60, 0)
        self.assertAlmostEqual(r["roi"], -0.8)

    def test_open(self):
        r = e.order(dict(self.s, closed=False), "F", 100, 60, 0)
        self.assertEqual((r["lower"], r["upper"], r["roi"]), (-1, 4, None))

    def test_cross(self):
        self.assertIsNone(e.book([[[0.6, 1]], [[0.5, 1]]]))

    def test_sweep(self):
        s = {
            "F-360": [[], [[0.2, 100]]],
            "F-240": [[], [[0.2, 10]]],
            "F-60": [[], [[0.3, 100]]],
            "first2": 60,
            "last3": 60,
            "net": 30,
            "selfsell": 0,
            "size_": 120,
        }
        self.assertTrue(e.features(s)["swept"])
        self.assertFalse(e.features(dict(s, last3=0))["swept"])

    def test_refill(self):
        s = {
            "F-360": [[], [[0.2, 100]]],
            "F-240": [[], [[0.2, 10]]],
            "F-60": [[], [[0.2, 95]]],
            "first2": 60,
            "last3": 60,
            "net": 30,
            "selfsell": 0,
            "size_": 120,
        }
        self.assertTrue(e.features(s)["refill"])
        self.assertFalse(e.features(s)["swept"])

    def test_split(self):
        h, test = w.split(
            [
                dict(eid=1, ts=w.CUT - 30, w="a", exit_ts=w.CUT + 1500),
                dict(eid=1, ts=w.CUT + 1),
                dict(eid=2, ts=w.CUT + 1),
            ]
        )
        self.assertFalse(h)
        self.assertEqual([r["eid"] for r in test], [2])

    def test_no_expost_label(self):
        self.assertIsNone(w.proxy(dict(entry=0.1)))

    def test_single_winner_rejected(self):
        rs = [
            dict(day="a", spent=100, roi=x, lower=x, upper=x, status="sold")
            for x in [-1, 3]
        ]
        summary = e.stats(rs, ["a", "b"])
        self.assertEqual(summary["drop_best"], -1)
        self.assertFalse(e.pass_gate(summary))

    def test_gate_no_trade(self):
        self.assertFalse(e.pass_gate(e.stats([], ["a"])))

    def test_uma_cut(self):
        rows = e.read("umaprints")
        self.assertEqual(len(set(r["eid"] for r in rows)), 123)
        self.assertTrue(
            all(
                not r["ts"] or r["t"] + 60 <= r["ts"] < r["settle"]
                for r in rows
                if r["settle"]
            )
        )

    def test_pair_timing(self):
        for r in e.read("fund"):
            self.assertLessEqual(abs(r["ts1"] - r["ts2"]), 3600)
            self.assertNotEqual(r["w1"], r["w2"])
            for k in ("1", "2"):
                self.assertLessEqual(r["ft" + k], r["first" + k])
                self.assertLessEqual(r["first" + k], r["ts" + k])

    def test_two_buyers_same_hash(self):
        from confirm import confirm

        a = dict(eid=1, m=2, k=1, w="a", ts=1, tx="a")
        self.assertFalse(list(confirm([a, dict(a, w="b", ts=10)], {"a", "b"})))

    def test_pair_expiry(self):
        from confirm import confirm

        a = dict(eid=1, m=2, k=1, w="a", ts=1, tx="a")
        self.assertFalse(list(confirm([a, dict(a, w="b", ts=182, tx="b")], {"a", "b"})))
        self.assertEqual(
            len(list(confirm([a, dict(a, w="b", ts=181, tx="b")], {"a", "b"}))), 1
        )

    def test_unknown_trades_are_not_free(self):
        r = dict(entry=0.2, sold=None, m=1, k="token1")
        meta = {"1": dict(closed=True, token1="t", cid="c", outcome_prices="['0','1']")}
        self.assertEqual(w.full(r, meta, {}), -1)

    def test_no_exit_not_skipped(self):
        s = e.stats(
            [
                dict(
                    status="missing_exit",
                    day="x",
                    spent=100,
                    roi=None,
                    lower=-1,
                    upper=2,
                )
            ],
            ["x"],
        )
        self.assertEqual((s["closed"], s["entered"], s["lower"]), (0, 1, -1))

    def test_snapshot_boundaries(self):
        rows = [r for r in e.read("outlier") if r["asset_id"].startswith("322374")]
        self.assertEqual(
            [r["minute_ts"] + 60 - 1783687120 for r in rows][:2], [20, 140]
        )

    def test_official_payout(self):
        r = e.order(dict(self.s, verified=1), "F", 100, 60, 0)
        self.assertEqual(r["roi"], 4)
