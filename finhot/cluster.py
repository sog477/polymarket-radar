"""事件归并：把同一事件的多篇报道合并，保留不同事件的身份。

MVP 是确定性归并，不依赖 LLM：
- 同一主体 + 同一事件类型 + 72 小时内 + 标题相似/同题材 → 合并；
- 若两边都有金额数字且没有交集，且标题不够相似 → 视为不同合同/订单，不合并。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .models import Document, DocAnalysis, Event
from .taxonomy import tier_weight
from .textutil import clip_text, jaccard
from .timeutil import hours_between, iso, parse_dt

_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")


@dataclass
class _Draft:
    docs: list[Document] = field(default_factory=list)
    analyses: list[DocAnalysis] = field(default_factory=list)
    event_type: str = "其他"
    themes: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)
    last_published: str = ""

    def add(self, doc: Document, analysis: DocAnalysis) -> None:
        self.docs.append(doc)
        self.analyses.append(analysis)
        if analysis.theme:
            self.themes.append(analysis.theme)
        if analysis.primary_code:
            self.codes.append(analysis.primary_code)
        if analysis.primary_name:
            self.names.append(analysis.primary_name)
        self.titles.append(analysis.title or doc.title)
        published = iso(doc.published_at)
        if not self.last_published or parse_dt(published) > parse_dt(self.last_published):
            self.last_published = published


def _numbers(analysis: DocAnalysis) -> set[str]:
    text = " ".join([analysis.title, analysis.summary] + [f.get("text", "") for f in analysis.facts])
    return {n.rstrip("%") for n in _NUM_RE.findall(text) if len(n.rstrip("%")) >= 2}


def _entity_overlap(draft: _Draft, analysis: DocAnalysis) -> bool | None:
    """True 匹配，False 冲突，None 信息不足。"""
    code = analysis.primary_code
    name = analysis.primary_name
    if code and draft.codes:
        return code in draft.codes
    if name and draft.names:
        for existing in draft.names:
            if existing and (existing in name or name in existing):
                return True
        return None if not draft.codes else False
    return None


def _should_merge(draft: _Draft, doc: Document, analysis: DocAnalysis) -> bool:
    if not draft.docs:
        return False
    if hours_between(draft.last_published, doc.published_at) > 72:
        return False

    title = analysis.title or doc.title
    similarity = max((jaccard(title, t) for t in draft.titles), default=0.0)
    theme_match = bool(analysis.theme and analysis.theme in draft.themes)

    if analysis.event_type != draft.event_type:
        # 情绪社区的“其他”帖只要同题材，允许并入已有主线事件。
        if not (analysis.event_type == "其他" and theme_match):
            return False

    entity = _entity_overlap(draft, analysis)
    if entity is False:
        return False

    # 同一份合同/订单/减持计划的金额是强身份；两边金额完全不重合时不要硬并。
    # 政策与海外映射是“主线型”事件，不做金额身份约束。
    identity_types = {"重大合同", "并购重组", "股东减持", "增持回购", "再融资", "对外投资", "业绩预告"}
    if analysis.event_type in identity_types:
        new_numbers = _numbers(analysis)
        old_numbers: set[str] = set()
        for a in draft.analyses:
            old_numbers |= _numbers(a)
        if new_numbers and old_numbers and not (new_numbers & old_numbers) and similarity < 0.5:
            return False

    if analysis.event_type in {"政策支持", "海外映射"} and theme_match:
        return True
    if analysis.event_type == "其他" and (theme_match or entity is True):
        return True
    if entity is True:
        if analysis.event_type in identity_types:
            return True
        return similarity >= 0.08 or theme_match
    if theme_match and similarity >= 0.18:
        return True
    return similarity >= 0.4


def _weighted_mode(values: list[tuple[str, float]]) -> str:
    totals: dict[str, float] = defaultdict(float)
    for value, weight in values:
        if value:
            totals[value] += weight
    if not totals:
        return ""
    return max(totals.items(), key=lambda kv: kv[1])[0]


def _make_event(draft: _Draft) -> Event:
    docs = sorted(draft.docs, key=lambda d: parse_dt(d.published_at))
    weighted = [
        (d, a, max(0.1, tier_weight(d.tier) * (0.5 + 0.5 * a.confidence)))
        for d, a in zip(draft.docs, draft.analyses)
    ]
    canonical_doc, canonical_analysis, _ = max(
        weighted,
        key=lambda item: (tier_weight(item[0].tier), item[1].confidence, -parse_dt(item[0].published_at).timestamp()),
    )

    entity_weights: dict[tuple[str, str], float] = defaultdict(float)
    for d, a, w in weighted:
        if a.primary_code or a.primary_name:
            entity_weights[(a.primary_code, a.primary_name)] += w
    primary_code, primary_name = ("", "")
    if entity_weights:
        (primary_code, primary_name), _ = max(entity_weights.items(), key=lambda kv: kv[1])

    themes = [(a.theme, w) for _, a, w in weighted]
    theme = _weighted_mode(themes)

    total_w = sum(w for _, _, w in weighted)
    direction = sum(a.direction * w for _, a, w in weighted) / total_w if total_w else 0.0
    surprise = sum(a.surprise * w for _, a, w in weighted) / total_w if total_w else 0.3
    magnitude = max((a.magnitude for _, a, _ in weighted), default=0.3)
    credibility = max((a.credibility for _, a, _ in weighted), default=0.4)

    # 以最早一篇材料作为事件稳定锚点：同一事件后续新增报道不会改变 ID，
    # 同一天同一公司的不同合同/订单则因为最早材料不同而自然分开。
    identity = "|".join(
        [
            docs[0].id,
            canonical_analysis.event_type,
            primary_code or primary_name or theme,
        ]
    )
    event_id = "evt_" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]

    aliases = []
    for d, a, _ in weighted:
        for candidate in (a.title or d.title, d.title):
            candidate = clip_text(candidate, 80)
            if candidate and candidate not in aliases:
                aliases.append(candidate)

    meta = {
        "doc_ids": [d.id for d in docs],
        "sources": [d.source for d in docs],
        "tiers": [d.tier for d in docs],
        "doc_titles": [d.title for d in docs],
        "aliases": aliases[:8],
        "stage_hints": [a.stage_hint for _, a, _ in weighted],
        "warnings": [w for _, a, _ in weighted for w in a.warnings][:8],
        "analyzers": sorted({a.analyzer for _, a, _ in weighted}),
        "entity_names": sorted({n for _, a, _ in weighted for e in a.entities for n in [e.get("name", "")] if n}),
        "event_signature": identity,
    }

    return Event(
        id=event_id,
        event_type=canonical_analysis.event_type,
        title=canonical_analysis.title or canonical_doc.title,
        summary=canonical_analysis.summary or clip_text(canonical_doc.content, 160),
        theme=theme,
        primary_name=primary_name,
        primary_code=primary_code,
        direction=round(direction, 3),
        magnitude=round(magnitude, 3),
        surprise=round(surprise, 3),
        credibility=round(credibility, 3),
        first_published_at=iso(docs[0].published_at),
        last_published_at=iso(docs[-1].published_at),
        doc_count=len(docs),
        meta=meta,
    )


def build_events(documents: list[Document]) -> tuple[list[Event], dict[str, str]]:
    pairs: list[tuple[Document, DocAnalysis]] = []
    for doc in documents:
        if not doc.analysis:
            continue
        analysis = DocAnalysis.from_dict(doc.analysis)
        if analysis.is_event:
            pairs.append((doc, analysis))
    pairs.sort(key=lambda pair: parse_dt(pair[0].published_at))

    drafts: list[_Draft] = []
    for doc, analysis in pairs:
        target = next((d for d in drafts if _should_merge(d, doc, analysis)), None)
        if target is None:
            target = _Draft(event_type=analysis.event_type)
            drafts.append(target)
        target.add(doc, analysis)

    events: list[Event] = []
    doc_event_map: dict[str, str] = {}
    for draft in drafts:
        event = _make_event(draft)
        events.append(event)
        for doc in draft.docs:
            doc_event_map[doc.id] = event.id

    events.sort(key=lambda e: parse_dt(e.first_published_at), reverse=True)
    return events, doc_event_map
