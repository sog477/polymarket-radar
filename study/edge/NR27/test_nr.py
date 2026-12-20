import unittest, math
from pathlib import Path
from replay import *


class TestNR(unittest.TestCase):
    def test_buy(self):
        q, c, fee, f = fill([[0.1, 10], [0.2, 40]], 3, math.inf, 0, 0)
        self.assertAlmostEqual(q, 20)
        self.assertAlmostEqual(c, 3)
        self.assertEqual(len(f), 2)

    def test_cross(self):
        x = dict(
            bids_json="[[0.9,10]]", asks_json="[[0.8,10]]", best_bid=0.9, best_ask=0.8
        )
        self.assertIsNone(asks(x))

    def test_cap(self):
        q, c, fee, f = fill([[0.05, 9999]], 100, 5, 0.05, 0.001)
        self.assertEqual(q, 5)
        self.assertGreater(fee, 0)

    def test_unknown(self):
        m = dict(gamma=None, closed=1, prices="['.001','.999']", y="1", n="0")
        self.assertIsNone(label(m, "1"))

    def test_incomplete(self):
        s = dict(
            isyes=False,
            p1=0.3,
            p2=0.4,
            eid="e",
            t=1,
            c1="a",
            c2="b",
            tok1="0",
            tok2="0",
        )
        s["1_60"] = dict(
            bids_json="[]", asks_json="[[0.3,10]]", best_ask=0.3, best_bid=None
        )
        m = dict(gamma=None, slug="s", closed=1, prices="['1','0']", y="1", n="0")
        r = play("d", s, dict(a=m, b=m), 100, 60)
        self.assertTrue(
            r["missing"] > 0 and r["worst"] < r["low"] < 0 and r["paired_floor"] is None
        )

    def test_selection(self):
        a = json.loads(Path("objects.json").read_text(encoding="utf8"))
        self.assertEqual(list(a), DAYS)
        for d in DAYS:
            with gzip.open(d + ".json.gz") as f:
                x = json.load(f)
            for r in x["A"]:
                self.assertLess(r["joint"], 1)
            for r in x["B"]:
                self.assertGreaterEqual(r["x2"] - r["old2"], 0.03 - 1e-10)
                self.assertGreaterEqual(r["old1"] - r["x1"], 0.03 - 1e-10)


if __name__ == "__main__":
    unittest.main()
