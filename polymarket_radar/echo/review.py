"""FinHot-assisted evidence triage. Never mutate the verified graph or the verdict."""
import re
from statistics import median
from urllib.parse import urlsplit

from finhot.taxonomy import infer_tier
from finhot.textutil import chinese_ngrams, quote_in_source, split_sentences
from .engine import MARKET, PERCENT
from .independence import assess

RETRO = re.compile(r'一度|回顾|此前|曾经|最高|峰值|earlier|previously|peaked|at one point|yesterday', re.I)


def excerpt(d):
    # Extract verbatim, not a generated claim. Keep quotation and percentage in one sentence.
    sentences = split_sentences(d['text']) + [d['title']]
    quoted = [s for s in sentences if MARKET.search(s) and PERCENT.search(s)]
    claim = (quoted or sentences)[0][:300]
    if not quote_in_source(claim, d['text'] + '\n' + d['title']):
        return '', []
    values = [float(m[0][:-1].strip()) for m in PERCENT.finditer(claim)] if MARKET.search(claim) else []
    return claim, list(dict.fromkeys(values))


def annotate(report):
    docs = report['documents']
    titles, pending, lineage = [], [], []
    for d in docs:
        claim, quotes = excerpt(d)
        flags = []
        tier = infer_tier(d['source'])
        host = urlsplit(d['url']).hostname or ''
        if d.get('match') == 'near':
            flags.append('近似命中：只差一个主题词，先确认是否同一话题')
        if d['candidate'] or quotes:
            flags.append('核对报价、方向与时点')
        if re.search(r'\bkalshi\b', d['title'] + ' ' + d['text'] + ' ' + d['url'], re.I):
            flags.append('涉及其他平台，先核对合约，不自动归入 Polymarket')
        elif not d['reviewed'] and re.search(r'prediction markets?|polymarket|预测市场', d['text'] + ' ' + d['title'], re.I):
            flags.append('核查是否指向同一预测市场')
        if RETRO.search(d['text'] + ' ' + d['title']):
            flags.append('疑似回顾价，不宜作现价')
        if d['relay_hint']:
            flags.append('核对上游引用')
        if d['ambiguous_time']:
            flags.append('时间顺序不明')
        if not d['reviewed'] and d['source'].startswith('Polymarket · 事件评论'):
            flags.append('事件级评论，先核对是否讨论本合约')
        if d['unresolved']:
            flags.append('引用原文未收录')
        if tier in ('T0', 'T1') or host.endswith(('.gov.cn', '.gov')):
            flags.append('检查是否为原始文件')
        if d['quote'] is not None and d['quote'] not in quotes:
            flags.append('摘录未包含所填市场报价')
        grams = chinese_ngrams(d['title'].lower())
        near = next((i for i, other in enumerate(titles) if len(grams) >= 8
                     and len(grams & other) >= .8*len(grams | other)), None)
        titles.append(grams)
        if near is not None:
            flags.append('相似标题，勿重复计证')
        ancestors = set(d['parents'])
        for parent in d['parents']:
            ancestors.update(lineage[parent])
        lineage.append(ancestors)
        d['review'] = dict(claim=claim, quotes=quotes, flags=flags, tier=tier,
                           similar=near, ancestors=sorted(ancestors))
        if not d['reviewed']:
            pending.append(d)
    pending.sort(key=lambda d: (not d['candidate'], not d['relay_hint'], not d['links'],
                                d['source'].startswith('Polymarket · 事件评论'),
                                d.get('match') == 'near', not d['review']['flags'],
                                d['review']['similar'] is not None, d['t']))
    report['review_order'] = [d['id'] for d in pending]
    report['lineage'] = [dict(earlier=p, later=d['id'], both_reviewed=bool(docs[p]['reviewed'] and d['reviewed']))
                         for d in docs for p in d['parents']]
    report['dynamic'] = changes(report['series'], report['step'])
    report['independence'] = assess(docs)
    return report


def changes(points, step):
    """Compare completed buckets with their own preceding history, excluding gaps."""
    history, events = [], []
    # First and last archive buckets can be incomplete; neither is a control or an alert.
    for prev, curr in zip(points[1:-1], points[2:-1]):
        if curr[0]-prev[0] != step:
            history.clear()
            continue
        move = curr[1] - prev[1]
        if len(history) >= 12:
            past = history[-48:]
            typical = median(x for x, _ in past)
            mad = median(abs(x-typical) for x, _ in past)
            baseline = median(b for _, b in past)
            threshold = max(1., 3 * 1.4826 * mad)
            if baseline > 0 and move - typical >= threshold and curr[2] >= 1.5*baseline:
                events.append(dict(t=curr[0]+step, change=round(move, 3),
                                   threshold=round(threshold, 3), buy_ratio=round(curr[2]/baseline, 2),
                                   history=len(past)))
        history.append((move, curr[2]))
    return events
