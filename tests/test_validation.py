"""Regression checks on the archived event cohorts. No network or DuckDB required."""

import csv
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

from polymarket_radar.detector import RadarConfig, score_candidate

HERE = Path(__file__).resolve().parents[1] / "study" / "validation"
sys.path.insert(0, str(HERE))
try:
    import calibration as cal
    import robustness as rob
    import score as projection
finally:
    sys.path.pop(0)


class ValidationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = list(rob.datasets())
        cls.model = json.loads((HERE / "locked.json").read_text())
        cls.metrics = json.loads((HERE / "robustness.json").read_text())

    def test_locked_fit(self):
        self.assertEqual(cal.digest(), self.model["checks"])
        refit = cal.train_models()
        self.assertEqual(refit["n"], 190)
        self.assertAlmostEqual(refit["cutoff"], self.model["cutoff"])
        for mode in cal.MODELS:
            for a, b in zip(
                refit["models"][mode]["beta"],
                self.model["models"][mode]["beta"],
                strict=True,
            ):
                self.assertAlmostEqual(a, b, places=8)

    def test_no_training_on_future(self):
        with self.assertRaises(ValueError):
            cal.fit([cal.load("blind")[0]], "price")

    def test_no_overlap_across_folds(self):
        for level, expected in [(60, 780), (80, 133)]:
            data = [x for x in self.rows if x["threshold"] == level]
            for key in ("wallet", "tx", "event_id"):
                self.assertEqual(len({x[key] for x in data}), expected)
                self.assertEqual(len(data), expected)

    def test_chronology(self):
        for r in self.rows:
            start, end = {
                "train": (1704067200, 1751328000),
                "blind": (1751328000, 1764547200),
                "extra": (1764547200, 1769904000),
            }[r["block"]]
            self.assertLessEqual(start, r["t"])
            self.assertLess(r["t"] + cal.P["embargo_seconds"], end)
            if r["entry_ts"]:
                self.assertTrue(60 <= r["entry_ts"] - r["t"] <= 1860)
            if r["exit_ts"]:
                self.assertTrue(14400 <= r["exit_ts"] - r["entry_ts"] <= 16200)
                self.assertLess(r["exit_ts"], end)

    def test_match_core_detector(self):
        for r in self.rows:
            self.assertGreaterEqual(r["score"], r["threshold"])
            self.assertEqual(
                r["score"],
                score_candidate(
                    Decimal(r["amount"]) / 1000000,
                    Decimal(r["amount"]) / r["shares"],
                    Decimal(r["mkt"]) / r["turnover"],
                    Decimal(r["t"] - r["first_t"]) / 3600,
                    r["hashes"],
                    RadarConfig(),
                ),
            )

    def test_separate_first_crossings(self):
        times = {r["event_id"]: r["t"] for r in self.rows if r["threshold"] == 60}
        delays = [
            r["t"] - times[r["event_id"]]
            for r in self.rows
            if r["threshold"] == 80 and r["event_id"] in times
        ]
        self.assertGreater(max(delays), 0)
        self.assertGreaterEqual(min(delays), 0)

    def test_no_label_in_features(self):
        r = self.rows[0]
        for mode in cal.MODELS:
            self.assertEqual(
                cal.variables(r, mode),
                cal.variables(
                    dict(r, final=None, entry_px=1.0, exit_px=0.0, net=-1), mode
                ),
            )

    def test_missing_exits(self):
        for level in ("60", "80"):
            s = self.metrics[level]["combined"]["main"]
            self.assertEqual(
                s["entries"], s["n"] + s["fallback_count"] + s["undecided"]
            )
            self.assertLessEqual(s["fallback_bounds"][0], s["fallback_known"])
            self.assertGreaterEqual(s["fallback_bounds"][1], s["fallback_known"])
        self.assertIsNone(cal.outcome({"entry_px": 0.05, "exit_px": None}))

    def test_projection(self):
        a = json.loads((HERE / "example.json").read_text())
        r = next(x for x in self.rows if x["tx"] == a["transaction_hashes"][0])
        self.assertAlmostEqual(
            projection.project(a, self.model)["proxy_probabilities"]["full"],
            r["prediction"]["full"],
        )
        for bad in (
            dict(history_complete=False),
            dict(first_alert_at=0),
            dict(kind="dispute"),
        ):
            with self.assertRaises(ValueError):
                projection.project(dict(a, **bad), self.model)

    def test_report_alignment(self):
        with (HERE / "radar-signals.csv").open(encoding="utf-8-sig") as f:
            lines = list(csv.reader(f))
        self.assertTrue(all(len(row) == len(lines[0]) for row in lines))
        self.assertEqual(len(lines), 1 + len(self.rows))
        for level in ("60", "80"):
            xs = [
                r
                for r in self.rows
                if r["threshold"] == int(level) and r["block"] != "train"
            ]
            actual = rob.summarize(xs)
            for key, value in actual.items():
                self.assertEqual(self.metrics[level]["combined"]["main"][key], value)
