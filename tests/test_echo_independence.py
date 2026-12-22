"""Independent evidence is an auditable inventory, not a probability."""
import unittest
from polymarket_radar.echo import app


def primary(i, relation='support', origin=None, **extra):
    row = dict(ts=1796111300+i*60, kind='primary', title='Original record '+str(i),
               url='https://records.example/'+str(i), reviewed=True,
               origin=origin or 'origin-'+str(i), relation=relation)
    row.update(extra)
    return row


class IndependenceTests(unittest.TestCase):
    def setUp(self):
        self.data = app.builtin('demo')

    def result(self, cutoff=None):
        return app.annotate(app.analyze(self.data, cutoff))

    def test_baseline_and_original_verdict(self):
        r = self.result()
        self.assertEqual(r['status'], 'trace')
        self.assertEqual(r['independence']['document_counts']['dependent'], 4)
        self.assertEqual(r['independence']['counts']['support'], 0)

    def test_deduplicate_origin_and_conflicts(self):
        self.data['documents'] += [primary(0, origin='group'), primary(1, origin='group'),
                                   primary(2, 'counter', origin='group'), primary(3, 'context')]
        a = self.result()['independence']
        self.assertEqual(a['counts'], dict(support=0, counter=0, context=1, conflict=1))
        self.assertEqual(len(next(g for g in a['groups'] if g['origin'] == 'group')['documents']), 3)

    def test_unknown_unreviewed_or_unresolved_excluded(self):
        self.data['documents'] = [primary(0, 'unknown'), primary(1, 'unknown', reviewed=False),
                                  primary(2, links=['https://missing.example/file'])]
        a = self.result()['independence']
        self.assertEqual(a['document_counts'], dict(dependent=0, uncertain=2, eligible=0, unclassified=1))
        self.assertFalse(a['groups'])

    def test_mixed_article_does_not_remove_original(self):
        original = primary(0)
        self.data['documents'].append(original)
        self.data['documents'].append(dict(ts=1796112500, kind='news', reviewed=True,
                                           title='Both sources', url='https://news.example/both',
                                           links=[original['url'], self.data['documents'][0]['url']]))
        a = self.result()['independence']
        item = next(d for d in a['documents'] if self.result()['documents'][d['id']]['title'] == 'Both sources')
        self.assertEqual(item['state'], 'dependent')
        self.assertEqual(a['counts']['support'], 1)

    def test_unreviewed_bridge_is_uncertain(self):
        self.data['documents'][1]['reviewed'] = False
        self.data['documents'][2]['reviewed'] = True
        a = self.result()['independence']
        self.assertEqual(a['documents'][1]['state'], 'uncertain')
        self.assertEqual(a['documents'][2]['state'], 'uncertain')

    def test_ambiguous_time_excluded(self):
        original = primary(0)
        original.update(precision='minute', ts=1796111300,
                        links=['https://records.example/1'])
        other = primary(1, ts=1796111310)
        self.data['documents'] = [original, other]
        a = self.result()['independence']
        self.assertEqual(a['document_counts']['uncertain'], 1)
        self.assertEqual(a['counts']['support'], 1)

    def test_cutoff_and_empty(self):
        self.data['documents'] = [primary(0), primary(1)]
        a = self.result(1796111330)['independence']
        self.assertEqual(a['counts']['support'], 1)
        self.data['documents'] = []
        self.assertEqual(sum(self.result()['independence']['counts'].values()), 0)

    def test_english_prediction_market_quote_is_only_a_candidate(self):
        self.data['documents'] = [dict(
            ts=1796111300, kind='news', title='Prediction market odds jump after report',
            url='https://news.example/odds', reviewed=False,
            text='A prediction market put the chance at 63% after the announcement.')]
        r = self.result()
        d = r['documents'][0]
        self.assertTrue(d['candidate'])
        self.assertEqual(d['review']['quotes'], [63.0])
        self.assertEqual(r['independence']['documents'][0]['state'], 'uncertain')
        self.assertEqual(sum(r['independence']['counts'].values()), 0)

    def test_kalshi_odds_without_percent_is_flagged_not_counted(self):
        self.data['documents'] = [dict(
            ts=1796111300, kind='news',
            title='Prediction market odds of Lutnick leaving Commerce fall after Senate hearing',
            url='https://news.example/howard-lutnick-kalshi-odds', reviewed=False,
            text='Lawmakers questioned the commerce secretary. The president defended him.')]
        r = self.result()
        d = r['documents'][0]
        self.assertFalse(d['candidate'])
        self.assertIn('其他平台', ' '.join(d['review']['flags']))
        self.assertEqual(r['independence']['documents'][0]['state'], 'uncertain')
        self.assertEqual(r['counts']['candidates'], 0)

    def test_unrelated_prediction_market_story_is_not_a_candidate(self):
        self.data['documents'] = [dict(
            ts=1796111300, kind='news',
            title='Prediction markets whiff on Time Person of the Year after winner is revealed',
            url='https://news.example/person-of-the-year', reviewed=False,
            text='The chief executive had just a 1% chance of receiving the honor. '
                 'The mayor had more than 90% odds.')]
        r = self.result()
        d = r['documents'][0]
        self.assertFalse(d['candidate'])
        self.assertIn('核查是否指向同一预测市场', d['review']['flags'])
        self.assertEqual(r['independence']['documents'][0]['state'], 'uncertain')

    def test_real_case(self):
        a = app.annotate(app.analyze(app.builtin('satoshi')))['independence']
        self.assertEqual(a['counts'], dict(support=0, counter=1, context=1, conflict=0))
        self.assertIn('无证据不等于事件不真实', a['caveat'])

    def test_real_case_candidate_layer_is_empty(self):
        # Archived Satoshi materials are all human-reviewed, so nothing enters the auto layer.
        a = app.annotate(app.analyze(app.builtin('satoshi')))['independence']
        self.assertTrue(all(n == 0 for n in a['candidates']['counts'].values()))
        b = app.annotate(app.analyze(app.builtin('demo')))['independence']
        self.assertTrue(all(n == 0 for n in b['candidates']['counts'].values()))


def news(i, title, **extra):
    row = dict(ts=1796111300 + i * 60, kind='news', title=title, source='Outlet ' + str(i),
               url='https://news.example/' + str(i), text='', reviewed=False)
    row.update(extra)
    return row


class CandidateLayerTests(unittest.TestCase):
    """The automatic candidate layer is a review aid; it never counts as evidence."""

    def setUp(self):
        self.data = app.builtin('demo')

    def result(self, docs):
        self.data['documents'] = docs
        return app.annotate(app.analyze(self.data))

    def test_layer_does_not_change_manual_counts(self):
        r = self.result([news(0, 'Nvidia halts China chip shipments'),
                         news(1, 'Nvidia halts China chip shipments, Reuters reports')])
        a = r['independence']
        self.assertEqual(a['counts'], dict(support=0, counter=0, context=0, conflict=0))
        self.assertEqual(a['document_counts'], dict(dependent=0, uncertain=2, eligible=0, unclassified=0))
        self.assertEqual(a['candidates']['version'], 'independence-clusters-1')
        self.assertEqual(a['candidates']['threshold'], 0.30)
        self.assertIn('不计入', a['candidates']['caveat'])
        self.assertIn('不是相关性', a['candidates']['caveat'])
        self.assertEqual(len(a['candidates']['groups']), 1)

    def test_odds_wording_idioms_comments_and_near_matches(self):
        r = self.result([
            news(0, 'Prediction market odds jump after report',
                 text='A prediction market put the chance at 63% after the announcement.'),
            news(1, 'NVIDIA resumes China AI chip sales by ...?'),
            news(2, 'Trader placed a $10K bet against NVIDIA resuming sales'),
            news(3, 'Kalshi odds of shutdown fall'),
            news(4, 'Trump win odds hit 80% after debate'),
            news(5, 'State Street sees 65% probability of gold above $4,000'),
            news(6, 'Two plans at odds as 50% of voters back one'),
            news(7, 'Shutdown odds shrink as talks resume'),
            news(8, 'Nvidia halts China chip shipments', kind='post'),
            news(9, 'Nvidia halts China chip shipments', source='Polymarket · 事件评论 #1'),
            news(10, 'Nvidia halts China chip shipments', match='near'),
            news(11, 'Nvidia halts China chip shipments', kind='post', match='near'),
            news(12, 'Will China invade Taiwan?', url='https://polymarket.com/event/china-taiwan'),
        ])
        c = r['independence']['candidates']
        self.assertEqual(c['counts'], dict(uncertain=13, comments=3, near=1, odds=5, wording=2,
                                           pooled=2, groups=0, grouped=0, singletons=2,
                                           with_primary=0, with_upstream=0))
        kinds = {x['id']: x['kind'] for x in c['excluded']}
        self.assertEqual(kinds, {0: 'odds', 1: 'odds', 2: 'odds', 3: 'odds', 4: 'wording', 5: 'wording',
                                 8: 'comment', 9: 'comment', 10: 'near', 11: 'comment', 12: 'odds'})
        self.assertEqual(c['singletons'], [6, 7])
        # The manual inventory is unchanged: everything unreviewed is still uncertain.
        self.assertEqual(r['independence']['document_counts']['uncertain'], 13)
        self.assertEqual(sum(r['independence']['counts'].values()), 0)
        reasons = {x['id']: '；'.join(x['reasons']) for x in c['excluded']}
        self.assertIn('预测题面式标题', reasons[1])
        self.assertIn('下注/押注措辞', reasons[2])
        self.assertIn('预测市场', reasons[3])
        self.assertIn('机构预测概率', reasons[4])
        self.assertNotIn('下注', reasons[4])
        # "at odds" is an idiom, not a betting reference; a bare "odds" without a number is pooled.
        self.assertEqual(c['singletons'], [6, 7])

    def test_average_linkage_does_not_chain(self):
        r = self.result([news(0, 'Alpha bravo charlie'),
                         news(1, 'Alpha bravo charlie foxtrot golf hotel'),
                         news(2, 'Foxtrot golf hotel')])
        c = r['independence']['candidates']
        self.assertEqual([g['documents'] for g in c['groups']], [[0, 1]])
        self.assertEqual(c['singletons'], [2])
        self.assertEqual((c['counts']['groups'], c['counts']['grouped']), (1, 2))

    def test_primary_and_upstream_hints(self):
        r = self.result([
            news(0, '2026年四季度中国GDP同比增长5.2%', source='国家统计局',
                 url='https://data.stats.gov.cn/easyquery.htm?id=1'),
            news(1, '国家统计局：2026年四季度中国GDP同比增长5.2%', source='Bing News · 中文'),
        ])
        g = r['independence']['candidates']['groups'][0]
        self.assertEqual(g['documents'], [0, 1])
        self.assertEqual((g['size'], g['source_count'], g['first']), (2, 2, 0))
        self.assertEqual(g['sources'], ['Bing News · 中文', '国家统计局'])
        why = g['primary'][0]['why']
        self.assertEqual(g['primary'][0]['id'], 0)
        self.assertIn('T1', why)
        self.assertIn('data.stats.gov.cn', why)
        self.assertEqual(r['independence']['candidates']['counts']['with_primary'], 1)

        r = self.result([
            news(0, 'Nvidia halts production of China-specific chips', source='Reuters',
                 url='https://www.reuters.com/technology/nvidia-chips'),
            news(1, 'Nvidia halts production of China-specific chips, Reuters reports',
                 source='Bing News · 英文'),
        ])
        g = r['independence']['candidates']['groups'][0]
        self.assertEqual(g['documents'], [0, 1])
        self.assertEqual(g['upstream'], [dict(name='Reuters/路透', documents=[1], in_group=[0])])
        self.assertEqual(r['independence']['candidates']['counts']['with_upstream'], 1)
        self.assertFalse(g['primary'])

    def test_template_carries_auto_candidate_section(self):
        r = self.result([news(0, 'Nvidia halts China chip shipments'),
                         news(1, 'Nvidia halts China chip shipments, Reuters reports')])
        html = app.page([r])
        for marker in ('自动候选同事件簇（待人工核实，不计入上方证据组）', '候选簇 ', '待人工核实',
                       '旧报告没有自动候选同事件簇', '可计入的原始来源组'):
            self.assertIn(marker, html)


if __name__ == '__main__':
    unittest.main()
