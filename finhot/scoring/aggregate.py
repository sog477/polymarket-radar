"""把关注度、群体态度、分歧度和阶段合成为一份可解释的事件评分。"""

from __future__ import annotations

from typing import Any, Sequence

from ..models import (
    Document,
    DocAnalysis,
    Event,
    EventScore,
    Evidence,
    GroupScore,
    MarketSnapshot,
)
from ..taxonomy import PARTICIPANT_ORDER
from ..textutil import clamp
from ..timeutil import hours_between, iso
from .attention import AttentionResult, attention_to_dict, compute_attention
from .attitude import (
    aggregate_groups,
    build_alerts,
    collect_evidence,
    compute_dispersion,
    compute_emotion_heat,
    compute_mood,
    groups_to_dict,
)
from .stage import classify_stage


def _analysis_confidence(analyses: Sequence[DocAnalysis]) -> float:
    if not analyses:
        return 0.0
    return sum(a.confidence for a in analyses) / len(analyses)


def _score_confidence(
    attention: AttentionResult,
    groups: dict[str, GroupScore],
    evidence: Sequence[Evidence],
    analyses: Sequence[DocAnalysis],
) -> float:
    group_coverage = len(groups) / len(PARTICIPANT_ORDER)
    source_diversity = clamp(attention.source_count / 4.0)
    market_coverage = 1.0 if attention.market.score is not None else 0.0
    market_depth = attention.market.coverage
    quote_ratio = (
        sum(1 for e in evidence if e.kind != "text" or e.quote) / len(evidence) if evidence else 0.0
    )
    analyzer_quality = 1.0
    if analyses and all(a.analyzer.startswith("heuristic") for a in analyses):
        analyzer_quality = 0.9

    confidence = (
        0.05
        + 0.15 * attention.coverage
        + 0.15 * market_coverage
        + 0.10 * market_depth
        + 0.20 * group_coverage
        + 0.15 * source_diversity
        + 0.10 * quote_ratio
        + 0.10 * _analysis_confidence(analyses)
    )
    return round(clamp(confidence * analyzer_quality, 0.05, 0.95), 3)


def score_event(
    event: Event,
    documents: Sequence[Document],
    market: MarketSnapshot | None,
    prior_attention: float | None,
    now,
) -> tuple[EventScore, list[Evidence], AttentionResult]:
    analyses: list[DocAnalysis] = []
    for doc in documents:
        if doc.analysis:
            analyses.append(DocAnalysis.from_dict(doc.analysis))

    attention = compute_attention(list(documents), analyses, [market] if market else [], now)
    evidence = collect_evidence(documents, analyses, market, now)
    groups = aggregate_groups(evidence)
    dispersion = compute_dispersion(groups)
    mood = compute_mood(groups)
    emotion_heat, heat_components = compute_emotion_heat(
        groups, attention.score, dispersion, market
    )

    if prior_attention is None and market:
        prior_attention = market.prior_attention
    age_hours = max(0.0, hours_between(event.first_published_at, now))
    freshness = attention.subscores.get("freshness")
    confidence = _score_confidence(attention, groups, evidence, analyses)
    stage, stage_reason = classify_stage(
        attention=attention.score,
        prior_attention=prior_attention,
        freshness=freshness,
        emotion_heat=emotion_heat,
        age_hours=age_hours,
        confidence=confidence,
    )
    alerts = build_alerts(
        event=event,
        groups=groups,
        mood=mood,
        attention=attention.score,
        dispersion=dispersion,
        confidence=confidence,
        market=market,
    )

    detail: dict[str, Any] = {
        "attention": attention_to_dict(attention),
        "group_evidence": {
            group: {
                "count": score.evidence_count,
                "sources": score.source_count,
                "confidence": score.confidence,
            }
            for group, score in groups.items()
        },
        "emotion_heat_components": heat_components,
        "analysis_confidence": round(_analysis_confidence(analyses), 3),
        "prior_attention": prior_attention,
        "age_hours": round(age_hours, 2),
        "doc_count": len(documents),
        "analyzers": sorted({a.analyzer for a in analyses}),
        "warnings": [w for a in analyses for w in a.warnings][:8],
    }
    rank_score = attention.score * (0.55 + 0.45 * confidence)

    return (
        EventScore(
            event_id=event.id,
            computed_at=iso(now),
            attention=attention.score,
            groups=groups,
            dispersion=dispersion,
            emotion_heat=emotion_heat,
            mood=mood,
            stage=stage,
            stage_reason=stage_reason,
            confidence=confidence,
            alerts=alerts,
            detail=detail,
            rank_score=round(rank_score, 1),
        ),
        evidence,
        attention,
    )
