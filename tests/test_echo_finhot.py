"""Offline integration tests for EchoMarket discovery and evidence triage."""
import argparse
import csv
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from polymarket_radar import cli
from polymarket_radar.echo import app, collect, review, sources, watchlist
from polymarket_radar.echo.engine import clock


def market(slug='early', event='23', change=.12):
    return dict(slug=slug, conditionId='condition-'+slug, question='Example?', active=True,
                events=[dict(id=event, slug='example')], volume24hr=4000,
                outcomes=['Yes', 'No'], outcomePrices=['0.45', '0.55'], oneDayPriceChange=change)


class MarketLinkTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.event_by_slug.return_value = dict(id=23, slug='example', markets=[market(), market('late')])
        self.url = 'https://polymarket.com/zh/event/example'

    def test_choose_then_resolve(self):
        with self.assertRaises(collect.ChooseMarket) as caught:
            collect.resolve(self.url, self.client)
        self.assertEqual([m['slug'] for m in caught.exception.choices], ['early', 'late'])
        m, e = collect.resolve(self.url+'/late?ref=42', self.client)
        self.assertEqual((m.condition_id, e['id']), ('condition-late', 23))
        with self.assertRaises(ValueError):
            collect.resolve(self.url+'/another', self.client)

    def test_url_rejected_before_fetch(self):
        for value in ('http://polymarket.com/event/example', 'https://polymarket.com.example.org/event/example',
                      self.url+'/late/extra', self.url+'/%2f', 'https://example.com'):
            with self.assertRaises(ValueError):
                collect.resolve(value, self.client)
        self.assertFalse(self.client.mock_calls)

    def test_invalid_outcome_returns_options_before_trades(self):
        with patch.object(collect, 'PolymarketClient', return_value=self.client):
            result = app.request(dict(mode='live', slug=self.url+'/early', outcome='Maybe'), True)
        self.assertEqual(list(result['choices'][0]['outcomes']), ['Yes', 'No'])
        self.client.trades.assert_not_called()

    def test_offline_deny_network(self):
        for body in [dict(mode='live'), dict(mode='scan'), dict(mode='demo', query='A')]:
            with self.assertRaises(PermissionError):
                app.request(body)

    def test_disable_discovery(self):
        with patch.object(app, 'live', return_value=app.builtin('demo')), patch.object(app, 'enrich') as enrich:
            app.request(dict(mode='live', auto=False), True)
            enrich.assert_not_called()
            app.request(dict(mode='live'), True)
            enrich.assert_called_once()

    def test_invalid_cli_flags(self):
        with patch.object(app, 'live') as live:
            self.assertEqual(cli.main(['echo', '--live', 'example', '--trades-only', '--query', 'x']), 2)
            live.assert_not_called()


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.data = app.builtin('demo')
        self.data.update(title='Bitcoin', documents=[])
        self.ts = self.data['trades'][0]['timestamp']
        self.doc = dict(title='比特币', url='https://example.org/story', ts=self.ts)

    def test_keywords(self):
        words = sources.terms('Howard Lutnick out as Secretary of Commerce by February 28, 2027?')
        self.assertEqual(words, ['Howard', 'Lutnick', 'Secretary', 'Commerce'])
        self.assertFalse(sources.relevant(dict(title='Markets rise as deals roll out'), words))
        self.assertTrue(sources.relevant(dict(title='Odds of Lutnick leaving'), words))
        self.assertTrue(sources.relevant(self.doc, ['bitcoin']))
        self.assertFalse(sources.relevant(dict(title='unfed'), ['fed']))

    def test_financial_rows(self):
        cfg = dict(itemsPath='data.news', titlePaths=['name'], urlTemplate='https://example.org/{docId}',
                   publishedAtPath='stamp')
        src = dict(kind='json', name='test', config=cfg)
        item = dict(name='Title', stamp='2026-12-01 08:00', docId=2, uri='https://example.org/item')
        raw = json.dumps(dict(data=dict(news=[item, dict(item, stamp='2026-12-01')])))
        rows = list(sources.financial_rows(src, raw))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['ts'], clock('2026-12-01T00:00:00Z'))
        self.assertEqual(rows[0]['precision'], 'minute')
        self.assertTrue(rows[0]['url'].endswith('/2'))
        cfg.update(urlTemplate='{raw:uri}', allowUrlPrefixes=['https://example.org/'])
        self.assertEqual(next(sources.financial_rows(src, raw))['url'], item['uri'])

    def test_rss_timezone_cache_and_dtd(self):
        src = next(s for s in sources.FINHOT if s['id'] == 'rss-stats-zxfb')
        xml = (b'<rss><item><title>Report</title><link>https://example.org/1</link>'
               b'<pubDate>2026-12-15 10:00:05</pubDate></item></rss>')
        with patch.object(sources, 'CACHE', {}), patch.object(sources, 'get', return_value=xml) as get:
            self.assertEqual(sources.financial(src)[0]['ts'], clock('2026-12-15T02:00:05Z'))
            sources.financial(src)
            get.assert_called_once()
        with self.assertRaises(ValueError):
            list(collect.feed(b'<!DOCTYPE rss>'+xml, 'test'))

    def test_comments_scope_and_links(self):
        row = dict(parentEntityType='Event', parentEntityID=12, parentCommentID='7', id=8,
                   createdAt='2026-12-01T00:00:00Z', body='See https://example.org/report.')
        with patch.object(sources, 'get', return_value=json.dumps([row, dict(row, parentEntityID=13)])) as get:
            docs = sources.comments('12', 'example')
            self.assertEqual(len(docs), 1)
            self.assertFalse(docs[0]['reviewed'])
            self.assertEqual(docs[0]['links'], ['https://polymarket.com/event/example?comment=7',
                                               'https://example.org/report'])
            get.assert_called_once()

    def test_local_db_read_only_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sources, 'get') as get:
            path = Path(tmp) / 'news.db'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE documents(source,title,content,url,published_at)')
            for i, stamp in enumerate(['2026-12-01 15:00', '2026-12-01 16:00', '2026-12-01']):
                db.execute('INSERT INTO documents VALUES (?,?,?,?,?)', ('local','比特币','',f'https://example.org/{i}',stamp))
            db.commit()
            db.close()
            original = path.read_bytes()
            sources.enrich(self.data, online=False, db=path, cutoff='2026-12-01T07:30:00Z')
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual([d['precision'] for d in self.data['documents']], ['minute'])
            get.assert_not_called()
            missing = path.with_name('missing.db')
            sources.enrich(self.data, online=False, db=missing)
            self.assertIn('error', self.data['channels'][-1])
            self.assertFalse(missing.exists())

    def test_channel_failure_and_cap(self):
        with patch.object(sources, 'FINHOT', []), patch.object(sources, 'reddit', side_effect=TimeoutError('timeout')), \
                patch.object(sources, 'fetch', return_value=[self.doc]*200):
            sources.enrich(self.data)
        self.assertEqual(len(self.data['documents']), 500)
        self.assertEqual(self.data['channels'][2]['truncated'], 100)
        self.assertEqual(self.data['channels'][-1]['error'], 'timeout')

    def test_opposite_outcome_not_used_for_discovery_window(self):
        self.data['trades'].append(dict(self.data['trades'][0], outcome='No', timestamp=self.ts-200000))
        with patch.object(sources, 'local', return_value=[dict(self.doc, ts=self.ts-150000)]):
            sources.enrich(self.data, online=False, db='stub')
        self.assertFalse(self.data['documents'])


class ReviewTests(unittest.TestCase):
    def test_unreviewed_cross_platform(self):
        data = app.builtin('demo')
        data['documents'] = [dict(data['documents'][0], reviewed=False, title='此前赔率',
                                  url='https://example.org/kalshi-odds', direct=False, quote=None)]
        r = review.annotate(app.analyze(data))
        self.assertEqual(r['status'], 'insufficient')
        self.assertEqual(r['review_order'], [0])
        info = r['documents'][0]['review']
        self.assertEqual(info['quotes'], [27])
        self.assertIn('其他平台', ' '.join(info['flags']))
        self.assertIn('回顾价', ' '.join(info['flags']))

    def test_ancestors_and_similar_titles(self):
        data = app.builtin('demo')
        result = review.annotate(app.analyze(data))
        self.assertEqual(result['status'], 'trace')
        self.assertEqual(result['documents'][3]['review']['ancestors'], [0, 1, 2])
        for d in data['documents']:
            d.update(title='这是一段重复发布的同一份收购公告', links=[])
        result = review.annotate(app.analyze(data))
        self.assertEqual(result['lineage'], [])
        self.assertEqual(result['documents'][1]['review']['similar'], 0)

    def test_only_completed_contiguous_history(self):
        points = [[60*i, 20, 10] for i in range(16)]
        points[-2][1:] = [25, 20]
        self.assertEqual(review.changes(points, 60), [dict(t=900, change=5, threshold=1, buy_ratio=2, history=12)])
        self.assertFalse(review.changes(points[:-1], 60))
        self.assertFalse(review.changes(points[:5]+points[6:], 60))


class WatchTests(unittest.TestCase):
    def test_rank_unique_and_valid(self):
        rows = [market(), market('later', change=-.2), market('missing','24',None), market('next','25',.3)]
        self.assertEqual([m['change_pp'] for m in watchlist.rank(rows)], [30, -20])
        self.assertFalse(watchlist.news_focus(dict(event_slug='highest-temperature-in-x',question='Hot?')))

    def test_scan_cli_preserves_labels(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(watchlist, 'scan', return_value=dict(
                observed=1, markets=watchlist.rank([market()]))) as scan:
            self.assertEqual(cli.main(['echo-scan','--pages','5','--out',tmp]), 0)
            scan.assert_called_once_with(5)
            path = Path(tmp) / 'review.csv'
            with path.open(encoding='utf-8-sig') as f:
                self.assertEqual(next(csv.DictReader(f))['label'], '')
            path.write_text('reviewed', encoding='utf8')
            watchlist.write_sample(dict(markets=[]), Path(tmp))
            self.assertEqual(path.read_text(encoding='utf8'), 'reviewed')

    def test_comment_counts_and_rate_limit(self):
        rows = watchlist.rank([market()])*3
        with patch.object(watchlist.time, 'sleep'), patch.object(watchlist, 'comments', side_effect=[
                [dict(text='Polymarket 50% https://example.org')], HTTPError('url',429,'slow',{},None)]):
            results = watchlist.comment_sample(rows)['results']
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], dict(event_id='23', parsed=1, with_market_percent=1, with_url=1))
        self.assertIn('429', results[1]['error'])


class ChineseSearchTests(unittest.TestCase):
    def test_chinese_query_terms_and_google_locale(self):
        from urllib.parse import parse_qs, urlsplit
        self.assertEqual(sources.terms('英伟达恢复中国AI芯片出货'), ['英伟达', '恢复', '中国', 'AI', '芯片', '出货'])
        self.assertEqual(sources.query_keywords('黄金 4000 美元'), ['黄金', '美元', '4000'])
        self.assertEqual(sources.query_keywords('美联储 1月 利率 决议'), ['美联储', '利率', '决议', '1月'])
        plan = sources.english_query('美联储 1月 利率 决议')
        self.assertEqual(plan['translated'], 'january fed interest rate decision')
        self.assertEqual(plan['mapping'][0], ['1 月', 'january'])
        seen = {}

        def fake_urlopen(req, timeout=0):
            seen['url'] = req.full_url
            raise OSError('stop')
        with patch.object(collect.urllib.request, 'urlopen', side_effect=fake_urlopen):
            with self.assertRaises(OSError):
                collect.fetch('Google News', '英伟达 中国')
            q = parse_qs(urlsplit(seen['url']).query)
            self.assertEqual((q['hl'], q['gl'], q['ceid']), (['zh-CN'], ['CN'], ['CN:zh-Hans']))
            with self.assertRaises(OSError):
                collect.fetch('Google News', 'Satoshi Bitcoin')
            q = parse_qs(urlsplit(seen['url']).query)
            self.assertEqual((q['hl'], q['gl'], q['ceid']), (['en-US'], ['US'], ['US:en']))

    def test_focused_vs_broad_noise_screen(self):
        words = sources.query_keywords('英伟达 恢复 中国 AI 芯片 出货')
        # Generic words alone are not a focused hit, even when many of them appear.
        self.assertEqual(sources.query_match(dict(title='中国 AI 产业政策与经济增长', text=''), words)['level'], 'broad')
        self.assertFalse(sources.relevant(dict(title='中国 AI 产业政策与经济增长', text=''), words))
        self.assertTrue(sources.relevant(dict(title='英伟达获准恢复对华 AI 芯片出货', text=''), words))
        self.assertTrue(sources.relevant(dict(title='NVIDIA resumes China AI chip shipments', text=''), words))
        # A query made only of broad words still matches them (no specific word exists).
        only = sources.query_keywords('中国 AI')
        self.assertEqual(sources.query_match(dict(title='中国 AI 产业观察', text=''), only)['level'], 'focused')
        # Commas in numbers and alias groups work.
        gold = sources.query_keywords('黄金 4000 美元')
        self.assertTrue(sources.relevant(dict(title='金价重返 4,000 美元', text=''), gold))
        self.assertTrue(sources.relevant(dict(title='Gold (XAUUSD) hit $4,000', text=''), gold))
        self.assertEqual(sources.query_match(dict(title='女子卖金元宝缩水4000元', text=''), gold)['level'], 'broad')
        # A month alone is a time marker, not a subject: January sports news is not a Fed story.
        fed = sources.query_keywords('美联储 1月 利率 决议')
        self.assertFalse(sources.relevant(dict(title='2024年1月转会窗：切尔西签下新援', text=''), fed))
        self.assertTrue(sources.relevant(dict(title='美联储1月利率决议维持不变', text=''), fed))

    def test_multi_topic_requires_two_subject_groups(self):
        # Multi-topic queries need at least two subject words in the same story; the
        # enrich channel summary reports how many were dropped for only one match.
        self.data = app.builtin('demo')
        self.data.update(title='Fed', documents=[], channels=[])
        self.data.pop('event_id', None)
        ts = self.data['trades'][0]['timestamp']
        docs = [
            dict(source='news', kind='news', title='美联储1月利率决议：维持利率不变', url='https://example.org/a', ts=ts),
            dict(source='news', kind='news', title='美联储官员讲话', url='https://example.org/b', ts=ts),
            dict(source='news', kind='news', title='1月转会窗：切尔西签下新援', url='https://example.org/c', ts=ts),
            dict(source='news', kind='news', title='中国 AI 产业政策观察', url='https://example.org/d', ts=ts),
            # One subject word plus the named month is enough; a month alone is not.
            dict(source='news', kind='news', title='美联储1月加息展望', url='https://example.org/e', ts=ts),
        ]
        with patch.object(sources, 'FINHOT', []), patch.object(sources, 'reddit', return_value=[]), \
                patch.object(sources, 'fetch', side_effect=lambda ch, q: docs if ch == 'Google News' else []):
            sources.enrich(self.data, query='美联储 1月 利率 决议')
        self.assertEqual([d['url'] for d in self.data['documents']],
                         ['https://example.org/a', 'https://example.org/e'])
        gn = self.data['channels'][0]
        self.assertEqual((gn['name'], gn['required'], gn['kept']), ('Google News', 2, 2))
        self.assertEqual(gn['screened'], dict(focused=2, near=0, broad=1, none=1, off_topic=1, missing_number=0))
        self.assertEqual((gn['window'], gn['dropped']), (5, 3))
        self.assertIn('只命中 美联储', gn['examples'][0]['reason'])
        self.assertEqual(gn['examples'][1]['reason'], '只含泛词 1月')
        self.assertEqual(gn['examples'][2]['reason'], '未命中主题词')

    def test_topic_search_filters_and_ranks(self):
        from urllib.error import HTTPError
        from polymarket_radar.echo import topics

        def option(slug, question, price, change=None, volume=0):
            return dict(conditionId='0x' + slug[:8], slug=slug, question=question, outcomes=['Yes', 'No'],
                        outcomePrices=[str(price), str(1 - price)], oneDayPriceChange=change, volume24hr=volume)

        def event(eid, slug, title, markets, closed=False, active=True, v24=100):
            return dict(id=eid, slug=slug, title=title, markets=markets, closed=closed, active=active, volume24hr=v24)

        payload = dict(events=[
            event(1, 'nvidia-resumes-china-ai-chip-shipments-by', 'NVIDIA resumes China AI chip shipments by...?', [
                option('nvidia-by-june', 'Will NVIDIA resume China AI chip shipments by June 30, 2027?', .4, None, 50),
                option('nvidia-by-december', 'Will NVIDIA resume China AI chip shipments by December 31, 2027?', .5, .08, 500),
            ], v24=1000),
            event(2, 'nvidia-above-price', 'NVIDIA above $200 by December?', [option('nvda-200', 'NVIDIA above $200?', .3)]),
            event(3, 'fed-updown-15m-1', 'Fed Up or Down', [option('fed-up', 'Fed Up or Down?', .5)]),
            event(4, 'closed-one', 'NVIDIA closed', [option('closed-m', 'NVIDIA closed?', .5)], closed=True),
            event(5, 'exact-score-foo', 'NVIDIA exact score', [option('score-m', 'Exact score?', .5)]),
        ])
        client = Mock()
        client._get.return_value = payload
        found = topics.search('英伟达 恢复 中国 AI 芯片 出货', client=client)
        args, kwargs = client._get.call_args
        self.assertIn('public-search', args[0])
        self.assertIn('nvidia+resume+china+ai+chip+shipment', args[0])
        self.assertEqual(found['observed_events'], 5)
        self.assertEqual(len(found['candidates']), 1)
        c = found['candidates'][0]
        self.assertEqual(c['selected']['slug'], 'nvidia-by-december')  # subject words weigh more than 'by'
        self.assertEqual(found['removed'], dict(closed=1, excluded=1, off_topic=2, no_market=0))
        self.assertEqual(found['translation'][0], ['英伟达', 'nvidia'])
        # Near misses are shown so a user can see what was dropped and why.
        self.assertEqual([m['event_slug'] for m in found['near_misses']],
                         ['nvidia-above-price', 'exact-score-foo'])
        self.assertEqual(found['near_misses'][0]['reason'], '只命中 nvidia（1/2 个主题词）')
        # Glossary aliases: a Chinese shorthand maps to an English topic and keeps both subjects.
        self.assertEqual(sources.english_query('俄乌 停火'),
                         dict(translated='ukraine ceasefire',
                              mapping=[['俄乌', 'ukraine'], ['停火', 'ceasefire']]))
        self.assertEqual(sources.english_query('美国政府 停摆')['translated'], 'shutdown')
        self.assertEqual(sources.english_query('中美 关税')['translated'], 'china tariff')
        # An unmapped Chinese phrase is reported, never guessed.
        self.assertEqual(topics.search('量子纠缠 商业 突破', client=client)['unmapped'][0], '量子纠缠')
        # 404 from public-search is treated as no matches, other failures propagate.
        client._get.side_effect = Exception('boom')
        with self.assertRaises(Exception):
            topics.search('黄金 4000 美元', client=client)

    def test_topic_request_gated_and_offline_deny(self):
        for body in [dict(mode='topics', query='英伟达'), dict(mode='topic', query='英伟达')]:
            with self.assertRaises(PermissionError):
                app.request(body)
        found = dict(input='英伟达 恢复 中国 AI 芯片 出货', query='nvidia resume china ai chip shipment',
                     translation=[['英伟达', 'nvidia']], keywords=['英伟达'], unmapped=[], removed={},
                     observed_events=1, candidates=[dict(event_slug='e', title='NVIDIA?', screening='focused',
                                                          selected=dict(slug='nvidia-by-december', question='NVIDIA?',
                                                                        outcomes=['Yes', 'No'], price=50.0,
                                                                        change_pp=8.0, volume_24h=500.0, url='u',
                                                                        score=6))])
        data = app.builtin('demo')
        data.update(event_slug='e', event_id=None)
        data.pop('event_id', None)
        def fake_enrich(d, q, cutoff=None):
            d.update(query=q, collected='now', documents=[dict(
                ts=d['trades'][0]['timestamp'], kind='news', title='NVIDIA resumes shipments',
                url='https://example.org/a', source='X', reviewed=False)],
                channels=[dict(name='Google News', total=5, window=2, kept=1, truncated=0,
                               screened=dict(focused=1, broad=1, none=0), dropped=1, examples=[])])
            return d

        fake_enrich = Mock(side_effect=fake_enrich)
        with patch.object(app.topics, 'search', return_value=found), \
                patch.object(app, 'live', return_value=data) as live, patch.object(app, 'enrich', fake_enrich):
            out = app.request(dict(mode='topic', query='英伟达 恢复 中国 AI 芯片 出货', slug='nvidia-by-december',
                                   outcome='Yes'), True)
        live.assert_called_once_with('nvidia-by-december', 'Yes', 3)
        fake_enrich.assert_called_once()
        r = out['result']
        self.assertEqual(r['topic']['event_slug'], 'e')
        self.assertEqual(r['topic']['input'], '英伟达 恢复 中国 AI 芯片 出货')
        # Capture-time candidate details are saved with the snapshot for offline replays.
        self.assertEqual(r['topic']['selected']['slug'], 'nvidia-by-december')
        self.assertEqual(r['topic']['selected']['price'], 50.0)
        self.assertEqual(r['topic']['candidates'][0]['selected']['matched'], [])
        self.assertEqual(r['topic']['candidates'][0]['title'], 'NVIDIA?')
        self.assertEqual(r['channels'][0]['screened']['broad'], 1)
        with patch.object(app.topics, 'search', return_value=dict(found, candidates=[])):
            self.assertIn('topics', app.request(dict(mode='topic', query='英伟达'), True))

    def test_topic_cli_text_lists_candidates(self):
        from polymarket_radar.echo import topics

        found = dict(
            input='俄乌 停火', query='ukraine ceasefire', translation=[['俄乌', 'ukraine'], ['停火', 'ceasefire']],
            unmapped=[], observed_events=2, removed=dict(closed=0, excluded=0, off_topic=1, no_market=0),
            candidates=[
                dict(event_slug='e', title='Russia x Ukraine ceasefire?', volume_24h=17922.56,
                     matched=['停火', 'ceasefire'],
                     selected=dict(slug='russia-x-ukraine-ceasefire', outcomes=['Yes', 'No'],
                                   question='Russia x Ukraine ceasefire by December 31, 2026?', price=5.5,
                                   change_pp=-0.15, volume_24h=17922.56, score=4,
                                   url='https://polymarket.com/event/e/russia-x-ukraine-ceasefire')),
                dict(event_slug='f', title='OpenAI default?', volume_24h=178.56, matched=['openai'],
                     selected=dict(slug='openai-default', outcomes=['Yes', 'No'], question='Will OpenAI default?',
                                   price=6.5, change_pp=None, volume_24h=178.56, score=2,
                                   url='https://polymarket.com/event/f/openai-default')),
            ],
            candidates_total=2, note='仅候选发现，不代表准确率。',
            near_misses=[dict(event_slug='x', title='Ukraine election?', reason='只命中 ukraine（1/2 个主题词）')],
        )
        out = io.StringIO()
        with patch.object(topics, 'search', return_value=found), redirect_stdout(out):
            rc = topics.run(argparse.Namespace(topic='俄乌 停火', json=False))
        text = out.getvalue()
        self.assertEqual(rc, 0)
        # The selected option is a contract with an outcomes list, not a single 'outcome' field.
        self.assertIn('1. Russia x Ukraine ceasefire by December 31, 2026?', text)
        self.assertIn('[Yes 5.5¢ · -0.15pp · 事件 24h 成交 $17922.56]', text)
        self.assertIn('[Yes 6.5¢ · 涨跌缺失 · 事件 24h 成交 $178.56]', text)
        self.assertIn('被字面筛选剔除的近似事件：', text)
        self.assertIn('Ukraine election?（只命中 ukraine（1/2 个主题词））', text)
        self.assertIn('仅候选发现', text)
        self.assertNotIn('错误', text)
        out = io.StringIO()
        with patch.object(topics, 'search', return_value=found), redirect_stdout(out):
            self.assertEqual(topics.run(argparse.Namespace(topic='俄乌 停火', json=True)), 0)
        self.assertEqual(json.loads(out.getvalue()), found)

    def test_topic_snapshot_keeps_capture_time_candidates(self):
        import gzip
        import tempfile
        from polymarket_radar.echo import topics
        from tools import collect_cn_cases as cc

        def option(slug, question, price, change, volume):
            return dict(slug=slug, question=question, outcomes=['Yes', 'No'], price=price,
                        change_pp=change, volume_24h=volume, score=6, matched=['黄金', 'gold'],
                        url='https://polymarket.com/event/e/' + slug)
        found = dict(
            input='黄金 4000 美元', query='gold dollar 4000', translation=[['黄金', 'gold']],
            keywords=['黄金'], unmapped=[], removed=dict(closed=0, excluded=0, off_topic=0, no_market=0),
            observed_events=3, candidates_total=2, note='候选发现。',
            near_misses=[dict(event_slug='x', title='What will Gold hit?', reason='未出现数字 4000')],
            candidates=[
                dict(event_slug='e1', title='Gold in December?', screening='focused', volume_24h=10.0,
                     selected=option('g-1', 'Will Gold hit $4,000 in December?', 6.5, -1.5, 58.01)),
                dict(event_slug='e2', title='Gold week?', screening='focused', volume_24h=1.0,
                     selected=option('g-2', 'Will Gold hit $4,000 next week?', 8.5, None, 0.0)),
            ])
        meta = topics.topic_meta(found, 'g-1')
        self.assertTrue(topics.has_topic(dict(topic=meta)))
        self.assertEqual((meta['event_slug'], meta['screening'], meta['selected']['price']), ('e1', 'focused', 6.5))
        self.assertEqual([c['selected']['slug'] for c in meta['candidates']], ['g-1', 'g-2'])
        self.assertIsNone(meta['candidates'][1]['selected']['change_pp'])
        # A snapshot saved by an older build only had candidate slugs: not reusable offline as-is.
        old = dict(candidates=[dict(event_slug='e1', title='Gold?', screening='focused', selected='g-1')])
        self.assertFalse(topics.has_topic(dict(topic=old)))
        self.assertFalse(topics.has_topic({}))

        data = app.builtin('demo')
        data.update(query='黄金 4000 美元', topic=meta, collected='2026-12-20T14:24:29+00:00')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'gold-4000'
            folder.mkdir()
            (folder / 'snapshot.json.gz').write_bytes(
                gzip.compress(json.dumps(data, ensure_ascii=False).encode(), mtime=0))
            with patch.object(cc, 'OUT', root), \
                    patch.object(cc.topics, 'search', side_effect=AssertionError('network')) as search, \
                    patch.object(cc.collect, 'live', side_effect=AssertionError('network')) as live:
                entry = cc.collect_case(cc.CASES[3], skip_existing=True)
                summary = cc.summarize(entry)
            search.assert_not_called()
            live.assert_not_called()
            self.assertTrue(entry['reused'])
            # The later live API would return other numbers; the snapshot's capture-time ones stay.
            self.assertEqual((summary['selected']['price'], summary['selected']['change_pp'],
                              summary['selected']['volume_24h']), (6.5, -1.5, 58.01))
            self.assertEqual([(c['price'], c['change_pp'], c['chosen']) for c in summary['candidates']],
                             [(6.5, -1.5, True), (8.5, None, False)])
            self.assertEqual(summary['near_misses'][0]['reason'], '未出现数字 4000')
            report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['topic']['selected']['volume_24h'], 58.01)
            self.assertEqual(summary['snapshot_sha256'],
                             hashlib.sha256((folder / 'snapshot.json.gz').read_bytes()).hexdigest())

            # A snapshot without the full topic metadata is refreshed once from Gamma and saved
            # with the details; the saved trades are not fetched again.
            old_folder = root / 'old'
            old_folder.mkdir()
            bare = app.builtin('demo')
            bare.update(query='黄金 4000 美元', topic=old, collected='2026-12-20T14:24:29+00:00')
            (old_folder / 'snapshot.json.gz').write_bytes(
                gzip.compress(json.dumps(bare, ensure_ascii=False).encode(), mtime=0))
            with patch.object(cc, 'OUT', root), \
                    patch.object(cc.topics, 'search', return_value=found) as search, \
                    patch.object(cc.collect, 'live', side_effect=AssertionError('network')):
                entry = cc.collect_case(dict(cc.CASES[3], key='old'), skip_existing=True)
                summary = cc.summarize(entry)
            search.assert_called_once_with('黄金 4000 美元')
            self.assertEqual(summary['selected']['price'], 6.5)
            upgraded = json.loads(gzip.open(old_folder / 'snapshot.json.gz', 'rt', encoding='utf-8').read())
            self.assertTrue(topics.has_topic(upgraded))
            self.assertEqual(upgraded['topic']['selected']['slug'], 'g-1')
            self.assertEqual(len(upgraded['trades']), len(bare['trades']))

    def test_page_carries_topics_and_path(self):
        r = app.annotate(app.analyze(app.builtin('demo')))
        r['topic'] = dict(input='中国 GDP 四季度', query='china gdp q4', event_slug='china-gdp',
                          translation=[['中国', 'china']], unmapped=['四季度'])
        html = app.page([r], True, [dict(input='中国 GDP 四季度', query='china gdp q4', translation=[], candidates=[])])
        for marker in ('topicInput', 'topicGo', 'topicRes', 'topicPath', '中文主题路径', '字面筛选'):
            self.assertIn(marker, html)
        self.assertIn('china gdp q4', html)
        # Topic candidates carry outcomes[0]; the page must not read a nonexistent selected.outcome.
        self.assertNotRegex(html, r'\bo\.outcome\b')
        self.assertIn('o.outcomes[0]', html)
        self.assertIn('近似命中', html)

    def test_glossary_phrase_aliases(self):
        kw = sources.query_keywords('中国 GDP 四季度')
        self.assertEqual(kw, ['中国', 'GDP', '四季度'])
        hit = sources.query_match(dict(title='China gross domestic product rose in the fourth-quarter', text=''), kw)
        self.assertTrue(hit['focused'])
        self.assertEqual(hit['specific_groups'], ['gdp', 'q4'])
        self.assertEqual(sources.query_match(dict(title='中国4季度GDP增速', text=''), kw)['specific_groups'],
                         ['gdp', 'q4'])
        # "我国" belongs to the China alias group but is still a generic word.
        self.assertTrue(sources._weak('我国'))
        self.assertEqual(sources.query_match(dict(title='我国经济稳中向好', text=''), kw)['level'], 'broad')
        self.assertEqual(sources.english_query('我国 GDP 四季度')['translated'], 'china gdp q4')
        for title in ('Ukraine truce holds', 'Ukraine and Russia agree ceasefires', '俄乌休战谈判', '停战协议'):
            self.assertEqual(sources.query_match(dict(title=title, text=''), ['停火'])['matched'], ['停火'])

    def test_enrich_bilingual_jobs_dated_google_and_number_gate(self):
        self.data = app.builtin('demo')
        self.data.update(title='Gold', documents=[], channels=[])
        self.data.pop('event_id', None)
        ts = self.data['trades'][0]['timestamp']
        lo = min(t['timestamp'] for t in self.data['trades']) - 86400
        hi = max(t['timestamp'] for t in self.data['trades']) + 86400
        from datetime import UTC, datetime
        span = 'after:%s before:%s' % (datetime.fromtimestamp(lo, UTC).strftime('%Y-%m-%d'),
                                       datetime.fromtimestamp(hi, UTC).strftime('%Y-%m-%d'))
        calls, zh_docs, en_docs = [], [], []
        zh_docs[:] = [
            dict(source='news', kind='news', title='金价走高 机构看多', url='https://example.org/a', ts=ts),
            dict(source='news', kind='news', title='金价重返 4,000 美元', url='https://example.org/b', ts=ts),
        ]
        en_docs[:] = [dict(source='news', kind='news', title='Gold (XAUUSD) hit $4,000', url='https://example.org/c', ts=ts)]

        def fake_fetch(channel, q):
            calls.append((channel, q))
            if channel == 'Google News':
                return list(zh_docs)
            if channel == 'Google News · 英文':
                return list(en_docs)
            return []

        with patch.object(sources, 'FINHOT', []), patch.object(sources, 'fetch', side_effect=fake_fetch), \
                patch.object(sources, 'reddit', return_value=[]):
            sources.enrich(self.data, query='黄金 4000 美元')
        # Google News gets a window date operator; the English side reuses the glossary translation.
        self.assertIn(('Google News', '黄金 4000 美元 ' + span), calls)
        self.assertIn(('Google News · 英文', 'gold dollar 4000 ' + span), calls)
        self.assertIn(('Bing News · 英文', 'gold dollar 4000'), calls)
        self.assertEqual(self.data['query'], '黄金 4000 美元')
        names = [c['name'] for c in self.data['channels']]
        self.assertEqual(names[:4], ['Google News', 'Bing News', 'Hacker News', 'Reddit'])
        self.assertEqual(names[-2:], ['Google News · 英文', 'Bing News · 英文'])
        gn = self.data['channels'][0]
        # "金价走高 机构看多" names gold but not the number 4000 in the query.
        self.assertEqual(gn['screened']['missing_number'], 1)
        self.assertEqual(gn['examples'][0]['reason'], '未出现数字 4000')
        self.assertEqual(gn['kept'], 1)
        self.assertEqual(sorted(d['url'] for d in self.data['documents']),
                         ['https://example.org/b', 'https://example.org/c'])
        self.assertEqual(len(self.data['documents']), 2)

    def test_near_matches_require_qualifier_and_rank_below_core(self):
        self.data = app.builtin('demo')
        self.data.update(title='China GDP', documents=[], channels=[])
        self.data.pop('event_id', None)
        ts = self.data['trades'][0]['timestamp']
        docs = [
            dict(source='news', kind='news', title='美国三季度GDP增长4.3%', url='https://example.org/us', ts=ts),
            dict(source='news', kind='news', title='2026年前三季度中国GDP同比增长4.6%', url='https://example.org/near', ts=ts),
            dict(source='news', kind='news', title='前三季度GDP增长4.6% 四季度经济有望延续改善', url='https://example.org/core', ts=ts),
        ]
        with patch.object(sources, 'FINHOT', []), patch.object(sources, 'reddit', return_value=[]), \
                patch.object(sources, 'fetch', side_effect=lambda ch, q: docs if ch == 'Google News' else []):
            sources.enrich(self.data, query='中国 GDP 四季度')
        # Core hit first; the near hit (GDP + generic qualifier 中国) is kept and flagged.
        self.assertEqual([d['url'] for d in self.data['documents']],
                         ['https://example.org/core', 'https://example.org/near'])
        self.assertEqual(self.data['documents'][1]['match'], 'near')
        self.assertNotIn('match', self.data['documents'][0])
        gn = self.data['channels'][0]
        self.assertEqual(gn['screened'], dict(focused=1, near=1, broad=0, none=0, off_topic=1, missing_number=0))
        self.assertEqual((gn['kept'], gn['dropped']), (2, 1))
        self.assertIn('只命中 GDP（1/2 个主题词）', gn['examples'][0]['reason'])
        r = review.annotate(app.analyze(self.data))
        self.assertEqual(r['counts']['near'], 1)
        self.assertEqual(r['review_order'], [0, 1])
        near = r['documents'][1]['review']
        self.assertIn('近似命中', ' '.join(near['flags']))
        self.assertNotIn('近似命中', ' '.join(r['documents'][0]['review']['flags']))
        # Reports without near matches keep the old counts shape.
        self.assertNotIn('near', app.analyze(app.builtin('demo'))['counts'])

    def test_fetch_retries_transient_errors_only(self):
        rss = b'<rss><channel><item><title>Story</title><link>https://example.org/1</link>' \
              b'<pubDate>Sun, 20 Dec 2026 08:00:00 GMT</pubDate></item></channel></rss>'

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n):
                return rss
        ok = Response()
        with patch.object(collect.time, 'sleep') as sleep:
            with patch.object(collect.urllib.request, 'urlopen',
                              side_effect=[HTTPError('u', 429, 'slow', {}, None), ok]) as urlopen:
                rows = collect.fetch('Google News', 'Starbase')
            self.assertEqual([r['title'] for r in rows], ['Story'])
            self.assertEqual(urlopen.call_count, 2)
            sleep.assert_called_once()
            # A named English-side label still uses the Google News feed with its own name.
            seen = {}

            def capture(req, timeout=0):
                seen['url'] = req.full_url
                return ok
            with patch.object(collect.urllib.request, 'urlopen', side_effect=capture):
                labeled = collect.fetch('Google News · 英文', 'Satoshi Bitcoin')
            self.assertEqual(seen['url'].split('?')[0], 'https://news.google.com/rss/search')
            self.assertIn('hl=en-US', seen['url'])
            self.assertEqual(labeled[0]['source'], 'Google News · 英文')
            for error in (HTTPError('u', 403, 'no', {}, None), OSError('stop')):
                sleep.reset_mock()
                with patch.object(collect.urllib.request, 'urlopen', side_effect=error) as urlopen:
                    with self.assertRaises(type(error)):
                        collect.fetch('Google News', 'Starbase')
                self.assertEqual(urlopen.call_count, 1)
                sleep.assert_not_called()
            sleep.reset_mock()
            with patch.object(collect.urllib.request, 'urlopen',
                              side_effect=URLError('eof')) as urlopen:
                with self.assertRaises(URLError):
                    collect.fetch('Bing News', 'Starbase')
            self.assertEqual(urlopen.call_count, 4)
            self.assertEqual(sleep.call_count, 3)

    def test_refresh_materials_keeps_trades_and_topic(self):
        import gzip
        from polymarket_radar.echo import topics
        from tools import collect_cn_cases as cc

        found = dict(input='英伟达 恢复 中国 AI 芯片 出货', query='nvidia resume china ai chip shipment',
                     translation=[['英伟达', 'nvidia']], keywords=['英伟达'], unmapped=[], removed={},
                     observed_events=1, candidates_total=1, note='候选发现。',
                     candidates=[dict(event_slug='e1', title='NVIDIA?', screening='focused',
                                      selected=dict(slug='nv-1', question='NVIDIA?', outcomes=['Yes', 'No'],
                                                    price=51.5, change_pp=9.0, volume_24h=700.7, score=6,
                                                    matched=['英伟达', 'nvidia'], url='https://polymarket.com/e/nv-1'))])
        meta = topics.topic_meta(found, 'nv-1')
        data = app.builtin('demo')
        data.update(query='英伟达 恢复 中国 AI 芯片 出货', topic=meta, collected='2026-12-20T14:23:27+00:00',
                    documents=[dict(ts=data['trades'][0]['timestamp'], kind='news', title='old',
                                    url='https://example.org/old', source='old', reviewed=False)],
                    channels=[dict(name='old', total=1)])
        trades = len(data['trades'])
        ts = data['trades'][0]['timestamp']
        updated = {}

        def fake_enrich(d, q, cutoff=None):
            updated['query'] = q
            updated['cleared'] = (d['documents'], d['channels'])
            d['documents'] = [dict(ts=ts, kind='news', title='新一代国产 AI 芯片', url='https://example.org/new',
                                   source='news', reviewed=False, match='near')]
            d['channels'] = [dict(name='Google News', total=1, window=1, kept=1, truncated=0, dropped=0,
                                  required=2, examples=[],
                                  screened=dict(focused=0, near=1, broad=0, none=0, off_topic=0, missing_number=0))]
            d['collected'] = '2026-12-21T00:00:00+00:00'
            return d
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'nvidia-china'
            folder.mkdir()
            (folder / 'snapshot.json.gz').write_bytes(
                gzip.compress(json.dumps(data, ensure_ascii=False).encode(), mtime=0))
            with patch.object(cc, 'OUT', root), patch.object(cc.sources, 'enrich', side_effect=fake_enrich) as enrich, \
                    patch.object(cc.topics, 'search', side_effect=AssertionError('network')), \
                    patch.object(cc.collect, 'live', side_effect=AssertionError('network')):
                entry = cc.collect_case(cc.CASES[0], refresh_materials=True, wait=0)
                summary = cc.summarize(entry)
            enrich.assert_called_once()
            self.assertEqual(updated['query'], '英伟达 恢复 中国 AI 芯片 出货')
            self.assertEqual(updated['cleared'], ([], []))
            self.assertTrue(entry['refreshed'])
            self.assertEqual([d['match'] for d in summary['documents']], ['near'])
            self.assertEqual(summary['counts']['near'], 1)
            self.assertEqual(summary['selected']['price'], 51.5)
            self.assertEqual(summary['channels'][0]['screened']['near'], 1)
            saved = json.loads(gzip.open(folder / 'snapshot.json.gz', 'rt', encoding='utf-8').read())
            self.assertEqual(len(saved['trades']), trades)
            self.assertEqual(saved['topic']['selected']['slug'], 'nv-1')
            self.assertEqual(len(saved['documents']), 1)
