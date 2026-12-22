"""Regression checks for independent, offline course metrics."""
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from polymarket_radar import cli, scorecard as card
from polymarket_radar.scorecard_report import render_markdown


class MetricsTest(unittest.TestCase):
    def test_zero_wins_does_not_mean_zero_upper_bound(self):
        self.assertIsNone(card.wilson(0, 0))
        self.assertAlmostEqual(card.wilson(0, 34)[1], .101518, places=6)
        self.assertAlmostEqual(card.wilson(34, 34)[0], .898482, places=6)
        with self.assertRaises(ValueError):
            card.wilson(2, 1)

    def test_auc_ties_and_single_class(self):
        self.assertEqual(card.auc([(1, True), (1, False), (0, False)]), .75)
        self.assertIsNone(card.auc([(3, False)]))
        self.assertIsNone(card.ranking([]))

    def test_missing_prices_not_counted_as_negatives(self):
        results = [dict(status='no_exit'), dict(status='no_entry')]
        s = card.classify(results, lambda r: True)
        self.assertEqual(s['fp'] + s['tn'] + s['tp'] + s['fn'], 0)
        self.assertIsNone(s['proxy_fpr'])
        self.assertIsNone(s['precision_delta'])

    def test_strictly_prior_other_wallet_prices_only(self):
        signal = dict(ts=5000, wallet='a')
        prints = [(1399, .2, 'b'), (1400, .4, 'b'), (4997, .3, 'b'),
                  (4999, .8, 'a'), (5000, .9, 'b'), (5001, .99, 'b')]
        self.assertAlmostEqual(card.before(signal, prints), .5)
        self.assertIsNone(card.before(signal, prints[1:]))
        self.assertIsNone(card.before(signal, prints, tolerance=2))


class ArchiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = card.build_report()
        cls.v = cls.report['validation']
        cls.broad = cls.report['broad']
        cls.a, cls.b = (cls.v['cohorts'][k]['combined'] for k in ('60', '80'))

    def test_zero_alert_days_in_denominator(self):
        self.assertEqual((self.a['days'], self.a['active_days']), (215, 163))
        self.assertAlmostEqual(self.a['daily'], 367 / 215)
        self.assertAlmostEqual(self.b['daily'], 50 / 215)
        self.assertEqual(self.v['cohorts']['60']['all']['signals'], 780)
        self.assertEqual(self.v['cohorts']['80']['all']['signals'], 133)

    def test_independent_tail_threshold_and_outcomes(self):
        self.assertEqual(self.v['training_n'], 190)
        self.assertAlmostEqual(self.v['training_p95_change'], .099726)
        for s, expected in [(self.a, (292, 157, 55, 9, 29)), (self.b, (44, 34, 8, 0, 0))]:
            self.assertEqual(tuple(s[k] for k in ('entries', 'priced', 'up', 'tail_up', 'wins')), expected)
        self.assertEqual((self.b['settlement_payouts'], self.b['settlement_n']), (0, 43))
        self.assertIsNone(self.report['insider_fpr'])
        self.assertAlmostEqual(self.a['nonprofit'], 128/157)

    def test_ranking_on_identical_records(self):
        rank = self.v['ranking']
        self.assertEqual(rank['n'], 157)
        self.assertAlmostEqual(rank['amount'], .55953664)
        self.assertAlmostEqual(rank['score'], .44127155)
        self.assertLess(rank['delta_ci'][0], 0)
        self.assertGreater(rank['delta_ci'][1], 0)

    def test_no_retroactive_credit_for_later_crossing(self):
        m = self.broad['matched']
        self.assertEqual([m[k]['stats']['signals'] for k in ('base', '60', '80')], [17, 11, 4])
        self.assertEqual([m['60'][k] for k in ('tp', 'fp', 'fn', 'tn')], [2, 4, 1, 2])
        self.assertEqual(m['80']['proxy_fpr'], 1/6)
        self.assertEqual(m['60']['precision_delta'], 0)
        self.assertEqual(self.broad['policies']['large']['statuses']['conflict'], 9)

    def test_replay_matches_archived_current_rule(self):
        ref = card.read(card.STUDY / 'rescored.json')['broad']['scenarios']['base']
        for level in ('60', '80'):
            actual = self.broad['policies'][level]
            self.assertEqual(actual['statuses'], ref[level]['stats']['statuses'])
            self.assertAlmostEqual(actual['mean_return'], ref[level]['stats']['mean_return'])

    def test_pre_alert_coverage_separate_from_entry_delay(self):
        pre = self.broad['pre_alert']['60']
        self.assertEqual((pre['n'], pre['up'], pre['down']), (7, 4, 3))
        self.assertEqual((self.a['entry_delay_median'], self.b['entry_delay_median']), (163, 105))
        self.assertEqual((self.a['entry_over_10pct'], self.b['entry_over_10pct']), (61, 13))

    def test_case_reproduction_and_gates(self):
        self.assertEqual({k: r['score'] for k, r in self.report['cases'].items()}, {'nvidia': 71, 'uma': 100})
        self.assertEqual(self.report['gates']['edge_pass'], 0)
        self.assertEqual(self.report['gates']['nr_pass'], 0)
        self.assertEqual(self.report['originality']['demonstrated'], 2)

    def test_cli_emits_both_formats(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(card, 'build_report', return_value=self.report):
            md, raw = Path(tmp)/'report.md', Path(tmp)/'output'/'report.json'
            with redirect_stdout(StringIO()) as stream:
                self.assertEqual(cli.main(['scorecard', '--out', str(raw), '--md', str(md), '--json']), 0)
            self.assertEqual(json.loads(stream.getvalue()), json.loads(raw.read_text(encoding='utf8')))
            text = md.read_text(encoding='utf8')
            self.assertEqual(text, render_markdown(self.report))
            self.assertIn('这不是 FPR', text)
            self.assertIn('CC BY-NC', text)
