"""Rank observable 24h moves, one binary market per event. Not a feedback score."""
import csv
from datetime import UTC, datetime
import json
import math
import re
import time
from urllib.error import HTTPError
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode

from ..client import GAMMA_API, PolymarketClient
from ..models import Market
from .collect import SLUG
from .sources import comments
from .engine import MARKET, PERCENT


def news_focus(hit):
    return not re.search(r'^(?:[a-z0-9]{2,9}-[a-z0-9]{2,9}-[a-z0-9]{2,9}-20\d\d-\d\d-\d\d|'
                         r'(?:highest|lowest)-temperature-|(?:bitcoin|ethereum|solana)-(?:price|above)-|'
                         r'what-price-will-)|-updown-|\bvs\.? |over/under|exact score:',
                         hit['event_slug'] + ' ' + hit['question'], re.I)


def rank(rows):
    events, seen = {}, set()
    for row in rows:
        if row.get('closed') or not row.get('active') or not row.get('events'):
            continue
        m = Market.from_gamma(row)
        event = row['events'][0]
        event_id = str(event.get('id') or '')
        if (not event_id.isdigit() or not SLUG.fullmatch(m.event_slug) or not SLUG.fullmatch(m.slug)
                or len(m.outcomes) != 2 or len(m.outcome_prices) != 2 or not m.condition_id
                or m.condition_id in seen):
            continue
        try:
            change = float(row['oneDayPriceChange'])
            volume = float(row['volume24hr'])
            price = float(m.outcome_prices[0])
        except (TypeError, KeyError, ValueError):
            continue
        if not (0 < abs(change) <= 1 and 0 < price < 1 and 0 <= price-change <= 1
                and math.isfinite(volume) and volume > 0):
            continue
        seen.add(m.condition_id)
        hit = dict(event_id=event_id, event_slug=m.event_slug, slug=m.slug, condition_id=m.condition_id,
                   question=m.question, outcome=m.outcomes[0], price=round(price*100, 3),
                   change_pp=round(change*100, 3), volume_24h=round(volume, 2),
                   url=f'https://polymarket.com/event/{m.event_slug}/{m.slug}')
        hit['news_focus'] = news_focus(hit)
        if event_id not in events or order(hit) < order(events[event_id]):
            events[event_id] = hit
    return sorted(events.values(), key=order)


def order(row):
    return -abs(row['change_pp']), -row['volume_24h'], row['slug']


def scan(pages=3):
    if not 1 <= pages <= 10:
        raise ValueError('页数应在 1 到 10 之间')
    client = PolymarketClient(timeout=12, retries=1)
    rows = []
    for i in range(pages):
        params = dict(closed='false', active='true', limit=100, order='volume24hr', ascending='false')
        if i:
            params['offset'] = 100*i
        page = client._get(GAMMA_API + '/markets?' + urlencode(params), what='Gamma 市场列表')
        if not isinstance(page, list):
            raise ValueError('市场列表格式不符')
        rows.extend(page)
        if len(page) < 100:
            break
    return dict(collected=datetime.now(UTC).isoformat(), observed=len(rows), markets=rank(rows))


def write_sample(data, out):
    out.mkdir(exist_ok=True, parents=True)
    (out / 'markets.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')
    # Never silently erase the user's annotations when updating the daily scan.
    fields = ['event_id', 'question', 'outcome', 'url', 'reviewer', 'label', 'evidence_url', 'reason']
    path = out / 'review.csv'
    if not path.exists():
        with path.open('x', newline='', encoding='utf-8-sig') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            for market in data['markets']:
                writer.writerow({k: "'"+str(v) if str(v).lstrip().startswith(('=', '+', '-', '@')) else v
                                 for k, v in market.items()})


def comment_sample(markets):
    """One public page per event. No comment bodies, identities or human labels in the output."""
    results = []
    for hit in markets[:200]:
        if results:
            time.sleep(.35)
        row = dict(event_id=hit['event_id'])
        results.append(row)
        try:
            docs = comments(hit['event_id'], hit['event_slug'])
        except (HTTPException, OSError, TypeError, KeyError, ValueError, AttributeError, OverflowError) as exc:
            row['error'] = type(exc).__name__
            if isinstance(exc, HTTPError) and exc.code in (403, 429):
                row['error'] += ' ' + str(exc.code)
                break
            if len(results) >= 5 and all('error' in r for r in results[-5:]):
                break
            continue
        texts = [d['text'] for d in docs]
        row.update(parsed=len(docs), with_url=sum(bool(re.search(r'https?://', t, re.I)) for t in texts),
                   with_market_percent=sum(bool(MARKET.search(t) and PERCENT.search(t)) for t in texts))
    return dict(collected=datetime.now(UTC).isoformat(), requested=len(markets), results=results)


def run(args):
    data = scan(args.scan_pages)
    write_sample(data, args.out)
    if args.comments:
        sample = comment_sample(data['markets'])
        sample['scan_time'] = data['collected']
        (args.out / 'comments.json').write_text(json.dumps(sample, indent=2), encoding='utf8')
        print(f"评论抽样：{len(sample['results'])} 个事件已尝试，未作引用判定。")
    print(f"读取 {data['observed']} 条市场记录，筛出 {len(data['markets'])} 个不同事件。仅按涨跌排序，尚未核实传播。")
    for r in data['markets'][:5]:
        print(f"{r['change_pp']:+.2f} pp  {r['outcome']}  {r['question']}  {r['url']}")
    print(args.out / 'markets.json')
    return 0


def register(sub):
    p = sub.add_parser('echo-scan', help='按 24 小时价格变化列出调查候选与标注表（联网）')
    p.add_argument('--pages', dest='scan_pages', type=int, default=3, help='每页 100 条，最多 10 页')
    p.add_argument('--out', type=Path, default=Path('reports/echo') / datetime.now(UTC).strftime('%Y-%m-%d'))
    p.add_argument('--comments', action='store_true', help='额外抽查前 200 个事件的公开评论，只导出计数')
    p.set_defaults(func=run)
