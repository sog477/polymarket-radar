"""Chinese topic search: deterministic glossary translation -> public Gamma search."""
from datetime import UTC, datetime
import json
import math
import re
from urllib.parse import urlencode

from ..client import GAMMA_API, PolymarketClient
from ..models import Market
from .collect import SLUG
from .sources import (GENERIC, GROUPS, _ALIAS_INDEX, _weak, english_query,
                      min_groups, query_groups, query_keywords, query_match)

ZH_ALIASES = {alias for group in GROUPS for alias in group if not alias.isascii()}
EXCLUDED = re.compile(
    r'^(?:[a-z0-9]{2,9}-[a-z0-9]{2,9}-[a-z0-9]{2,9}-20\d\d-\d\d-\d\d|'
    r'(?:highest|lowest)-temperature-|.*-updown-\d|.*up-or-down-on-|'
    r'.*over/under|.*exact score:)', re.I)


def _num(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _score(matched, weights):
    """Count each alias group once (so 黄金 and its translation gold do not double count)."""
    best = {}
    for key in matched:
        k = key.casefold()
        if k in GENERIC:
            continue
        group = ('word', k) if _weak(key) else _ALIAS_INDEX.get(k, (k,))[0]
        best[group] = max(best.get(group, 0), weights.get(k, 1))
    return sum(best.values())


def _options(event, keys, weights=None):
    out, slug = [], event.get('slug') or ''
    title = str(event.get('title') or '')
    weights = weights or {}
    for raw in event.get('markets') or []:
        if not isinstance(raw, dict) or not raw.get('conditionId'):
            continue
        m = Market.from_gamma(dict(raw, events=[dict(slug=slug)]))
        if not SLUG.fullmatch(m.slug) or not SLUG.fullmatch(m.event_slug):
            continue
        if len(m.outcomes) != 2 or len(m.outcome_prices) != 2:
            continue
        price = _num(str(m.outcome_prices[0]))
        if price is None or not 0 < price < 1:
            continue
        change = _num(raw.get('oneDayPriceChange'))
        volume = _num(raw.get('volume24hr')) or 0.0
        # Include the event title: options of one series ("...CPI YoY be 3.4%?") often
        # share the topic only in the event title.
        hits = query_match(dict(title=title + ' ' + m.question, text=''), keys)
        out.append(dict(
            slug=m.slug, question=m.question, outcomes=m.outcomes, price=round(price * 100, 3),
            change_pp=round(change * 100, 3) if change is not None else None,
            volume_24h=round(volume, 2),
            url=f'https://polymarket.com/event/{m.event_slug}/{m.slug}',
            score=_score(hits['matched'], weights), matched=hits['matched'][:6]))
    return out


def search(text, *, client=None, limit=6):
    """Translate, search active events, screen noise, rank contracts for human review.

    This only finds candidate markets. Rankings and price changes are not evidence
    of manipulation, and untranslated terms are reported rather than guessed.
    """
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 160:
        raise ValueError('请输入 1 到 160 字的主题词')
    text = text.strip()
    plan = english_query(text)
    keywords = query_keywords(text)
    unmapped = [t for t in keywords if t not in ZH_ALIASES and not t.isascii()]
    client = client or PolymarketClient(timeout=12, retries=1)
    params = dict(q=plan['translated'], limit_per_type=20, events_status='active')
    payload = client._get(GAMMA_API + '/public-search?' + urlencode(params), what='Gamma 市场搜索')
    events = payload.get('events') if isinstance(payload, dict) else None
    events = events if isinstance(events, list) else []
    if not plan['mapping'] and not keywords:
        events = []
    translated_keys = [w for w in plan['translated'].split() if len(w) > 2]
    keys = keywords + [w for w in translated_keys if w.lower() not in {k.lower() for k in keywords}]
    # Earlier query words (usually the subject) weigh a little more when options tie.
    weights = {k.casefold(): len(keywords) - i + 1 for i, k in enumerate(keywords)}
    topic_groups = query_groups(keywords)
    required = min_groups(keywords)
    numbers = [k for k in keywords if re.fullmatch(r'\d+(?:\.\d+)?', k)]
    candidates, removed = [], dict(closed=0, excluded=0, off_topic=0, no_market=0)
    near_misses = []

    def miss(event, title, reason):
        if len(near_misses) < 6:
            near_misses.append(dict(event_slug=event['slug'], title=title[:120], reason=reason))

    for event in events[:40]:
        if not isinstance(event, dict) or not SLUG.fullmatch(event.get('slug') or ''):
            removed['excluded'] += 1
            continue
        title = str(event.get('title') or '')
        if event.get('closed'):
            removed['closed'] += 1
            continue
        if event.get('active') is False or EXCLUDED.search(event['slug'] + ' ' + title):
            removed['excluded'] += 1
            continue
        questions = ' '.join(str(raw.get('question') or '') for raw in event.get('markets') or []
                             if isinstance(raw, dict))[:4000]
        # Screen on title, slug and contract questions, not long descriptions that mention many topics.
        screen = query_match(dict(title=title + ' ' + event['slug'].replace('-', ' ') + ' ' + questions,
                                  text=''), keys)
        if keys and not screen['focused']:
            removed['off_topic'] += 1
            miss(event, title, '只含泛词 ' + '/'.join(screen['matched'][:3]) if screen['matched']
                 else '未命中主题词')
            continue
        overlap = set(screen['specific_groups']) & set(topic_groups)
        if required and len(overlap) < required:
            # Subject-only matches (e.g. "NVIDIA above $200" for a China chip query) are too loose.
            removed['off_topic'] += 1
            seen_groups = []
            for k in screen['specific']:
                g = _ALIAS_INDEX.get(k.casefold(), (k.casefold(),))[0]
                if g not in seen_groups:
                    seen_groups.append(g)
            miss(event, title, '只命中 %s（%d/%d 个主题词）' % (
                '/'.join(seen_groups[:3]) or '时间词', len(overlap), required))
            continue
        if numbers:
            seen_numbers = query_match(dict(title=title + ' ' + event['slug'].replace('-', ' ') + ' ' + questions,
                                            text=''), numbers)['matched']
            if not seen_numbers:
                # "黄金 4000 美元" should not surface a gold market with no 4000 threshold at all.
                removed['off_topic'] += 1
                miss(event, title, '未出现数字 ' + '/'.join(numbers))
                continue
        options = _options(event, keys, weights)
        if not options:
            removed['no_market'] += 1
            continue
        options.sort(key=lambda o: (-o['score'], -(o['volume_24h'] or 0), o['slug']))
        candidates.append(dict(
            event_id=str(event.get('id') or ''), event_slug=event['slug'], title=title[:200],
            url=f"https://polymarket.com/event/{event['slug']}",
            volume_24h=round(_num(event.get('volume24hr')) or 0.0, 2),
            options=len(options), selected=options[0], screening=screen['level'],
            matched=screen['matched'][:8]))
    candidates.sort(key=lambda x: (-x['selected']['score'], -x['volume_24h'], x['event_slug']))
    return dict(
        version='echo-topic-1', collected=datetime.now(UTC).isoformat(), input=text,
        query=plan['translated'], translation=plan['mapping'], keywords=keywords,
        unmapped=unmapped, observed_events=len(events), candidates=candidates[:limit],
        candidates_total=len(candidates), removed=removed, near_misses=near_misses,
        note='按词表把中文主题翻译为英文关键词后搜索公开活跃市场（标题、slug 与合约问题），'
             '再做字面筛选；主题里写明的数字（如 4000、2027）要求事件确实出现。'
             '不调用大模型，可能漏掉改写或无词表词；候选排名仅按词面命中权重与 24 小时成交额，'
             '不代表事件真实性、操纵风险或预测准确率。')


def topic_meta(found, slug=None):
    """Capture-time topic metadata saved in a snapshot (and copied to report["topic"]).

    Keeps the short candidate list with each candidate's selected contract, including
    the price / daily change / 24h volume seen at search time, so an offline recompute
    shows the same numbers instead of whatever the live API returns later. `slug`
    picks the investigated contract; an unknown or missing slug leaves `selected` empty.
    """
    candidates = []
    for c in (found.get('candidates') or [])[:6]:
        o = c.get('selected') or {}
        candidates.append(dict(
            event_slug=c.get('event_slug') or '', title=c.get('title') or '',
            screening=c.get('screening') or '',
            selected=dict(
                slug=o.get('slug') or '', question=o.get('question') or '',
                outcomes=list(o.get('outcomes') or []), price=o.get('price'),
                change_pp=o.get('change_pp'), volume_24h=o.get('volume_24h'),
                url=o.get('url') or '', score=o.get('score'), matched=list(o.get('matched') or [])),
        ))
    chosen = next((c for c in candidates if c['selected']['slug'] == slug), None) if slug else None
    return dict(
        input=found.get('input') or '', query=found.get('query') or '',
        translation=list(found.get('translation') or []), keywords=list(found.get('keywords') or []),
        unmapped=list(found.get('unmapped') or []), removed=dict(found.get('removed') or {}),
        observed_events=found.get('observed_events') or 0,
        candidates_total=found.get('candidates_total', len(found.get('candidates') or [])),
        note=found.get('note') or '',
        near_misses=[dict(m) for m in (found.get('near_misses') or [])[:6]],
        event_slug=chosen['event_slug'] if chosen else '',
        screening=chosen['screening'] if chosen else '',
        selected=chosen['selected'] if chosen else None,
        candidates=candidates,
    )


def has_topic(data):
    """True when a snapshot's topic metadata carries the capture-time candidate details."""
    t = data.get('topic') if isinstance(data, dict) else None
    return (isinstance(t, dict) and isinstance(t.get('selected'), dict)
            and isinstance(t.get('candidates'), list) and bool(t['candidates'])
            and all(isinstance(c, dict) and isinstance(c.get('selected'), dict) for c in t['candidates']))


def run(args):
    found = search(args.topic)
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return 0
    print(f"中文主题：{found['input']}")
    print(f"英文检索：{found['query']}　词表：{'、'.join(a + '→' + b for a, b in found['translation']) or '无'}")
    if found['unmapped']:
        print('未映射词（不猜译）：' + '、'.join(found['unmapped']))
    print(f"活跃事件 {found['observed_events']} 个，筛选后 {len(found['candidates'])} 个候选；排除统计 {found['removed']}")
    for i, c in enumerate(found['candidates'], 1):
        o = c['selected']
        direction = (o.get('outcomes') or ['Yes'])[0]
        change = '涨跌缺失' if o.get('change_pp') is None else f"{o['change_pp']:+.2f}pp"
        print(f"{i}. {o['question']}  [{direction} {o['price']}¢ · {change} · 事件 24h 成交 ${c['volume_24h']}]")
        print(f"   {o['url']}  · 词面命中 {c['matched']}")
    if found['near_misses']:
        print('被字面筛选剔除的近似事件：')
        for m in found['near_misses']:
            print(f"  - {m['title'] or m['event_slug']}（{m['reason']}）")
    print(found['note'])
    return 0


def register(sub):
    p = sub.add_parser('echo-topics', help='中文主题→英文市场候选检索（联网；只做候选发现与字面筛选）')
    p.add_argument('topic')
    p.add_argument('--json', action='store_true')
    p.set_defaults(func=run)
