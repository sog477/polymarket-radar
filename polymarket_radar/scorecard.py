"""Offline course evaluation. Keep the historical cohorts and the matched replay separate."""
from __future__ import annotations

import csv
import gzip
import json
import math
import random
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from statistics import mean, median
from urllib.parse import urlsplit

from . import cases, follow
from .models import Trade, iso_utc
from .states import States

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / 'study'
SPLIT, STOP = 1796083200, 1797669139  # same UTC boundaries as study/run.py
PERIODS = {'train': '训练期', 'blind': '首轮盲测', 'extra': '追加盲测',
           'combined': '两段留出', 'all': '全期'}


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def ratio(a, b):
    return a / b if b else None


def wilson(k, n):
    if not 0 <= k <= n:
        raise ValueError('invalid binomial counts')
    if not n:
        return None
    p, z = k / n, 1.96
    center = p + z*z/(2*n)
    radius = z * math.sqrt(p*(1-p)/n + z*z/(4*n*n))
    d = 1 + z*z/n
    return [max(0, (center-radius)/d), min(1, (center+radius)/d)]


def auc(pairs):
    positive = [s for s, win in pairs if win]
    negative = [s for s, win in pairs if not win]
    return ratio(sum((a > b) + 0.5*(a == b) for a in positive for b in negative),
                 len(positive)*len(negative))


def ranking(rows):
    """Paired, class-stratified bootstrap: both rankings see the same resampled signals."""
    pairs = [(int(r['异常分']), float(r['窗口金额']), float(r['四小时净收益率'][:-1]) > 0)
             for r in rows if r['四小时净收益率']]
    wins = [v for v in pairs if v[2]]
    losses = [v for v in pairs if not v[2]]
    if not wins or not losses:
        return None
    score, amount = (auc([(v[i], v[2]) for v in pairs]) for i in (0, 1))
    def credit(a, b):
        return (a > b) + 0.5 * (a == b)
    delta = [[credit(w[0], l[0]) - credit(w[1], l[1]) for l in losses] for w in wins]
    rng = random.Random(20261219)
    draws = []
    for _ in range(2000):
        sample = rng.choices(delta, k=len(wins))
        cols = rng.choices(range(len(losses)), k=len(losses))
        draws.append(sum(row[j] for row in sample for j in cols) / (len(wins)*len(losses)))
    draws.sort()
    return dict(n=len(pairs), score=score, amount=amount, delta=score-amount,
                delta_ci=[draws[49], draws[1949]])


def cohort(rows, days, delay, cutoff):
    daily = Counter(r['信号UTC'][:10] for r in rows)
    entries = [r for r in rows if r['入场参考价']]
    priced = [r for r in entries if r['四小时净收益率']]
    settled = [int(r['最终兑付']) for r in entries if r['最终兑付']]
    returns = [float(r['四小时净收益率'].removesuffix('%')) / 100 for r in priced]
    wins = sum(x > 0 for x in returns)
    n = len(priced)
    changes = [float(r['退出参考价']) - float(r['入场参考价']) for r in priced]
    gaps = [float(r['入场参考价']) / float(r['窗口均价']) - 1 for r in entries]
    waits = [delay + int(r['入场等待秒']) for r in entries]
    return dict(days=days, active_days=len(daily), max_daily=max(daily.values(), default=0),
                signals=len(rows), wallets=len({r['钱包'] for r in rows}), daily=len(rows)/days,
                statuses=dict(Counter(r['状态'] for r in rows)), entries=len(entries), priced=n,
                wins=wins, hit=ratio(wins, n), hit_ci=wilson(wins, n),
                nonprofit=ratio(n-wins, n), nonprofit_ci=wilson(n-wins, n),
                mean=mean(returns) if n else None, up=sum(x > 0 for x in changes),
                tail_up=sum(x > cutoff for x in changes), settlement_n=len(settled),
                settlement_payouts=sum(settled), score_auc=auc([(int(r['异常分']), x > 0)
                                                            for r, x in zip(priced, returns)]),
                entry_gap_median=median(gaps) if gaps else None,
                entry_above=sum(x > 0 for x in gaps), entry_over_10pct=sum(x > .10 for x in gaps),
                entry_delay_median=median(waits) if waits else None)


def validation():
    folder = STUDY / 'validation'
    protocol = read(folder / 'protocol.json')
    archive = read(folder / 'robustness.json')
    start, split, stop = (date.fromisoformat(protocol[k]) for k in ('start', 'split', 'stop'))
    end = date(2026, 2, 1)  # extension.py, exclusive
    spans = dict(train=(start, split), blind=(split, stop), extra=(stop, end),
                 combined=(split, end), all=(start, end))
    with (folder / 'radar-signals.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        block = next(k for k in ('train', 'blind', 'extra') if PERIODS[k] == r['期间'])
        lo, hi = spans[block]
        if not lo.isoformat() <= r['信号UTC'][:10] < hi.isoformat() or int(r['异常分']) < int(r['实验门槛']):
            raise ValueError('信号期间或分数与门槛不符')
    # Exploratory outcome independent of the rule score, defined on training data only.
    training = sorted(float(r['退出参考价']) - float(r['入场参考价']) for r in rows
                      if r['期间'] == PERIODS['train'] and r['实验门槛'] == '60' and r['退出参考价'])
    cutoff = training[math.ceil(.95 * len(training)) - 1]
    results = {}
    for level in ('60', '80'):
        groups = results[level] = {}
        for period, (lo, hi) in spans.items():
            selected = [r for r in rows if r['实验门槛'] == level
                        and lo.isoformat() <= r['信号UTC'][:10] < hi.isoformat()]
            s = groups[period] = cohort(selected, (hi-lo).days, protocol['entry_delay'], cutoff)
            if s['signals'] != s['wallets']:
                raise ValueError('同一门槛内钱包重复')
            if period == 'all':
                continue
            ref = archive[level][period]['main']
            if (s['signals'], s['entries'], s['priced'], s['wins']) != (
                    ref['signals'], ref['entries'], ref['n'], ref['wins']) or not math.isclose(
                        s['mean'], ref['mean'], abs_tol=1e-6):
                raise ValueError(f'CSV 与归档不一致：{level}/{period}')
            for key in ('mean_ci', 'zero_cost', 'exit_loss_stress', 'brier', 'ex_best'):
                s[key] = ref[key]
    ranking_oos = ranking([r for r in rows if r['期间'] != PERIODS['train'] and r['实验门槛'] == '60'])
    return dict(protocol=protocol, end=end.isoformat(), training_n=len(training),
                training_p95_change=cutoff, ranking=ranking_oos, cohorts=results)


def classify(results, keep):
    """Compare filtering to accepting all at identical timestamps, excluding missing labels."""
    priced = [r for r in results if r['status'] == 'priced']
    accepted = [r for r in results if keep(r)]
    base, filtered = follow.summary(results), follow.summary(accepted)
    tp, fp = filtered['wins'], filtered['priced'] - filtered['wins']
    fn = base['wins'] - tp
    tn = len(priced) - tp - fp - fn
    return dict(stats=filtered, tp=tp, fp=fp, fn=fn, tn=tn, recall=ratio(tp, tp+fn),
                proxy_fpr=ratio(fp, fp+tn), precision_delta=tp/(tp+fp) - base['win_rate']
                if tp+fp else None, reduction=1-len(accepted)/len(results) if results else None)


def before(signal, prints, tolerance=900):
    """Last other-wallet print strictly before each boundary. Never use the alert second."""
    ticks = follow.price_series((ts, p) for ts, p, w in prints if w != signal['wallet'])
    def prior(t):
        return next((p for ts, p in reversed(ticks) if t-tolerance <= ts < t), None)
    now, past = prior(signal['ts']), prior(signal['ts']-3600)
    return float(now/past-1) if past and now is not None else None


def replay():
    with gzip.open(STUDY / 'broad.json.gz', 'rt', encoding='utf8') as f:
        data = json.load(f)
    prints, seen = defaultdict(list), set()
    for t in map(Trade.from_api, data['quotes']):
        if (t.condition_id, t.key) not in seen:
            seen.add((t.condition_id, t.key))
            prints[t.condition_id, t.token_id].append((t.timestamp, t.price, t.wallet))
    tapes = {k: follow.price_series((ts, p) for ts, p, w in ticks) for k, ticks in prints.items()}
    starts, large = {}, []
    for t in sorted(map(Trade.from_api, data['feed']), key=lambda x: (x.timestamp, x.transaction_hash, x.wallet)):
        if t.side != 'BUY' or t.notional < 10000:
            continue
        signal = dict(ts=t.timestamp, wallet=t.wallet, condition_id=t.condition_id, token_id=t.token_id)
        if (t.condition_id, t.token_id) in tapes:
            large.append(signal)
        if 0 < t.price <= Decimal('0.20'):
            starts.setdefault((t.wallet, t.condition_id, t.token_id), signal)
    histories = data['histories']
    hits = []
    for (wallet, cid, token), s in starts.items():
        if not histories[wallet]:
            continue
        trades = [Trade.from_api(r) for r in histories[wallet] if int(r['timestamp']) < STOP]
        for hit in follow.crossings(trades, States(), (60, 80), s['ts']):
            if (hit['condition_id'], hit['token_id']) == (cid, token):
                hits.append(hit)

    def paper(s):
        return follow.simulate(s, tapes.get((s['condition_id'], s['token_id']), []),
                               SPLIT if s['ts'] < SPLIT else STOP)

    # Do not classify a missing history as a rejection, or a later crossing as an earlier alert.
    pool = [paper(s) for (w, c, t), s in starts.items() if histories[w] and (c, t) in tapes]
    matched = {'base': classify(pool, lambda s: True)}
    policies = {'large': follow.summary(map(paper, follow.orders(large)))}
    pre = {}
    for level in (60, 80):
        selected = [s for s in hits if s['threshold'] == level]
        def key(s):
            return s['wallet'], s['condition_id'], s['token_id'], s['ts']
        crossings = {key(s) for s in selected}
        matched[str(level)] = classify(pool, lambda s: key(s) in crossings)
        first = list(follow.orders(selected))
        policies[str(level)] = follow.summary(map(paper, first))
        changes = [before(s, prints[s['condition_id'], s['token_id']]) for s in first]
        known = [x for x in changes if x is not None]
        pre[str(level)] = dict(total=len(first), n=len(known), up=sum(x > 0 for x in known),
                               down=sum(x < 0 for x in known), median=median(known) if known else None)
    return dict(feed=len(data['feed']), tapes=len(tapes), screened=len(starts),
                wallets=len(histories), verified=sum(bool(h) for h in histories.values()),
                matched=matched, policies=policies, pre_alert=pre)


def evidence():
    reports = {}
    for name, spec in cases.CASE_SPECS.items():
        r = cases.case_report(spec).to_dict()
        a = r['alert']
        reports[name] = dict(score=a['score'], first=iso_utc(a['first_alert_at']), peak=iso_utc(a['as_of']),
                             kind=a['kind'], marks=r['meta']['price_marks'],
                             support=[e['code'] for e in r['suspicion']],
                             counter=[e['code'] for e in r['tempering']],
                             domains=sorted({urlsplit(x['url']).netloc for x in r['sources'] if x.get('url')}))
    return reports


def build_report():
    v, broad, reports = validation(), replay(), evidence()
    edge = read(STUDY / 'edge/results.json')
    nr = read(STUDY / 'edge/NR27/results.json')['performance']
    depth = read(STUDY / 'depth-results.json')
    gates = dict(edge_pass=sum(r['pass_screen'] for r in edge.values()), edge_n=len(edge),
                 nr_pass=sum(r['pass_gate'] for r in nr.values()), nr_n=len(nr),
                 roi80={k: r['new80']['stats']['roi'] for k, r in depth.items()})
    criteria = {
        '双向案卷：两案各有支持、反证及至少两个来源域名': len(reports) == 2 and all(
            r['support'] and r['counter'] and len(r['domains']) >= 2 for r in reports.values()),
        '时序复核：两档均有独立钱包的告警前价格对照': all(
            s['n'] > 0 for s in broad['pre_alert'].values()),
        '增量价值：异常分相对金额排序的 AUC 差值区间下限大于零': v['ranking']['delta_ci'][0] > 0,
        '外部差异：至少三款同类工具按同一任务盲评且至少一项独有': None,
    }
    return dict(validation=v, broad=broad, cases=reports, gates=gates,
                originality=dict(criteria=criteria, demonstrated=sum(x is True for x in criteria.values()),
                                 total=len(criteria)),
                insider_ground_truth=False, insider_fpr=None, verified_insider_precision=None)


def command(args):
    from .scorecard_report import render_markdown
    report = build_report()
    raw = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    for path, text in [(args.out, raw), (args.md, render_markdown(report))]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf8', newline='\n')
    print(raw if args.json else f'统计评价：{args.md}\n机器可读结果：{args.out}')
    return 0


def register(sub):
    p = sub.add_parser('scorecard', help='离线重算告警评价、大额买入对照与课程验收报告')
    p.add_argument('--out', type=Path, default=ROOT / 'reports/polymarket-radar/scorecard.json')
    p.add_argument('--md', type=Path, default=ROOT / 'docs/statistical-evaluation.md')
    p.add_argument('--json', action='store_true', help='同时把完整 JSON 输出到终端')
    p.set_defaults(func=command)
