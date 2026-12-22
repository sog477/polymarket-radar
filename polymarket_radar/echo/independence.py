"""Conservative, auditable evidence inventory; not a probability or a truth detector."""
from collections import defaultdict

from .clusters import candidates as cluster_candidates


def assess(documents):
    """Partition visible sources and count reviewed primary origin groups by stance.

    Edges are document references, not claim-level dependencies. A document linking
    both an odds source and a primary record is excluded as a whole; the original
    primary record can still be counted on its own if it meets the criteria.

    ``candidates`` is a separate automatic review aid for the materials still marked
    uncertain (odds stripping, title-similarity clusters). It never changes the
    manual ``counts`` / ``document_counts`` / ``groups`` / ``documents`` above.
    """
    states, reasons, groups = [], [], defaultdict(list)
    for doc in documents:
        parents = doc['parents']
        confirmed = doc['direct'] or (doc['reviewed'] and any(states[p] == 'dependent' for p in parents))
        uncertain = (not doc['reviewed'] or doc['candidate'] or doc['relay_hint'] or
                     doc['unresolved'] or doc['ambiguous_time'] or
                     any(states[p] == 'uncertain' for p in parents))
        if confirmed:
            state = 'dependent'
            reason = '已核实直接报价或链接指向已知依赖来源'
        elif uncertain:
            state = 'uncertain'
            reason = '未核实、疑似引用、上游缺失或时间顺序不明'
        elif doc['kind'] == 'primary' and doc['origin'] and doc['relation'] != 'unknown':
            state = 'eligible'
            reason = '已核实原始材料，未见已知赔率依赖；独立性仍需核查'
            groups[doc['origin']].append(doc)
        else:
            state = 'unclassified'
            reason = '非已标注立场的原始证据，不能自动计入独立支持或反证'
        states.append(state)
        reasons.append(reason)

    grouped = []
    for origin, docs in sorted(groups.items()):
        stances = sorted({d['relation'] for d in docs})
        grouped.append(dict(origin=origin, documents=[d['id'] for d in docs],
                            stance=stances[0] if len(stances) == 1 else 'conflict',
                            stances=stances))
    counts = {key: sum(g['stance'] == key for g in grouped)
              for key in ('support', 'counter', 'context', 'conflict')}
    caveat = ('仅统计案卷中人工核实、已标注立场且未见已知赔率依赖的原始来源组；未发现依赖不等于已证明独立。不同组也可能共享隐含来源。无证据不等于事件不真实；不计算概率。')
    assisted = sum(str(d.get('reviewed_by', '')).startswith('ai:') for d in documents)
    if assisted:
        caveat += f'本清单含 {assisted} 条 AI 判读（reviewed_by 以 ai: 开头），不是人工核实，请抽查原文后再引用。'
    return dict(version='independence-1', document_counts={
                    state: states.count(state) for state in ('dependent', 'uncertain', 'eligible', 'unclassified')},
                groups=grouped, counts=counts,
                documents=[dict(id=d['id'], state=states[d['id']], reason=reasons[d['id']]) for d in documents],
                candidates=cluster_candidates(documents, states),
                caveat=caveat)
