"""关注度评分：信息覆盖 × 新鲜度 × 行情确认。

关注度衡量“多少独立信源在说 + 说得多新 + 市场是否用真金白银确认”，
不是全网人数，也不是买卖信号。缺失行情时自动降级并把覆盖率写进结果。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..models import Document, DocAnalysis, MarketSnapshot
from ..taxonomy import tier_weight
from ..textutil import clamp, weighted_available_mean
from ..timeutil import decay, hours_between, parse_dt


@dataclass
class MarketConfirmation:
    score: float | None
    components: dict[str, float | None]
    coverage: float
    notes: list[str] = field(default_factory=list)


@dataclass
class AttentionResult:
    score: float
    subscores: dict[str, float | None]
    weights: dict[str, float]
    coverage: float
    market: MarketConfirmation
    notes: list[str] = field(default_factory=list)
    doc_count: int = 0
    source_count: int = 0


def _market_component(value: float | None, transform) -> float | None:
    if value is None:
        return None
    try:
        return clamp(transform(float(value))) * 100.0
    except (TypeError, ValueError):
        return None


def market_confirmation(market: MarketSnapshot | None) -> MarketConfirmation:
    if market is None or not market.has_market_data:
        return MarketConfirmation(
            score=None,
            components={},
            coverage=0.0,
            notes=["没有行情数据，关注度仅由信息面构成"],
        )

    # 先判断有没有“实质确认”分量：直接的价格/成交/板块字段，或非零龙虎榜机构净买。
    # 未涨停（limit_up=False）和上榜单但机构净买≈0 只是 0 值观察，单独存在时不能
    # 生成 0 分的行情确认（否则会把关注度拖低并抬高覆盖率）。
    substantive = any(
        v is not None
        for v in (
            market.turnover_percentile,
            market.volume_ratio,
            market.pct_chg,
            market.sector_up_ratio,
        )
    ) or (market.lhb_institution_net_ratio is not None and abs(market.lhb_institution_net_ratio) > 0.001)
    substantive = substantive or market.limit_up is True
    if not substantive:
        return MarketConfirmation(
            score=None,
            components={},
            coverage=0.0,
            notes=["缺少可用于行情确认的价格/成交字段，关注度未计入行情确认"],
        )

    limit_score = None
    if market.limit_up is not None:
        if market.limit_up:
            limit_score = min(100.0, 75.0 + 8.0 * max(0, market.limit_up_streak or 1))
        else:
            limit_score = 0.0

    sector_score = None
    if market.sector_up_ratio is not None:
        up = clamp(market.sector_up_ratio)
        sector_score = max(up, 1.0 - up) * 100.0

    lhb_score = None
    if market.lhb_institution_net_ratio is not None:
        lhb_score = 100.0 if abs(market.lhb_institution_net_ratio) > 0.001 else 0.0

    components = {
        "turnover": _market_component(market.turnover_percentile, lambda v: v),
        "volume_ratio": _market_component(market.volume_ratio, lambda v: (v - 1.0) / 4.0),
        "price_move": _market_component(market.pct_chg, lambda v: abs(v) / 9.5),
        "sector_breadth": sector_score,
        "limit_up": limit_score,
        "lhb": lhb_score,
    }
    weights = {
        "turnover": 0.35,
        "volume_ratio": 0.15,
        "price_move": 0.25,
        "sector_breadth": 0.15,
        "limit_up": 0.05,
        "lhb": 0.05,
    }
    score, coverage = weighted_available_mean([(components[k], weights[k]) for k in components])
    notes: list[str] = []
    if coverage < 0.6:
        notes.append("行情字段不完整，已按可用字段重新归一化")
    if market.pct_chg is not None and market.turnover_pct is None:
        notes.append("缺少换手率，行情确认的置信度下调")
    return MarketConfirmation(
        score=round(score, 1) if score is not None else None,
        components={k: (round(v, 1) if v is not None else None) for k, v in components.items()},
        coverage=round(coverage, 3),
        notes=notes,
    )


def _hot_rank_score(markets: Iterable[MarketSnapshot]) -> float | None:
    ranks = [m.hot_rank for m in markets if m and m.hot_rank and 1 <= m.hot_rank <= 100]
    if not ranks:
        return None
    rank = min(ranks)
    return max(0.0, min(100.0, 100.0 * (1.0 - (rank - 1) / 100.0)))


def compute_attention(
    documents: list[Document],
    analyses: list[DocAnalysis],
    markets: list[MarketSnapshot] | None,
    now,
) -> AttentionResult:
    markets = markets or []
    notes: list[str] = []
    n = len(documents)

    source_best: dict[str, tuple[float, float]] = {}
    for doc in documents:
        age = max(0.0, hours_between(doc.published_at, now))
        weight = tier_weight(doc.tier)
        previous = source_best.get(doc.source)
        if previous is None or age < previous[0]:
            source_best[doc.source] = (age, weight)

    coverage_raw = sum(weight * decay(age, 24.0) for age, weight in source_best.values())
    breadth = 100.0 * (1.0 - math.exp(-coverage_raw / 1.8)) if source_best else None
    volume = 100.0 * (1.0 - math.exp(-n / 4.0)) if n else None

    freshness = None
    if documents:
        freshness = 100.0 * sum(
            decay(max(0.0, hours_between(doc.published_at, now)), 24.0) for doc in documents
        ) / n

    market = market_confirmation(markets[0] if markets else None)
    hot_rank = _hot_rank_score(markets)

    if any(parse_dt(doc.published_at) > parse_dt(now) for doc in documents):
        notes.append("存在晚于截止时间的材料，已按 0 小时新鲜度处理")

    subscores: dict[str, float | None] = {
        "source_breadth": round(breadth, 1) if breadth is not None else None,
        "coverage_volume": round(volume, 1) if volume is not None else None,
        "freshness": round(freshness, 1) if freshness is not None else None,
        "market_confirmation": market.score,
        "hot_rank": round(hot_rank, 1) if hot_rank is not None else None,
    }
    weights = {
        "source_breadth": 0.20,
        "coverage_volume": 0.10,
        "freshness": 0.10,
        "market_confirmation": 0.45,
        "hot_rank": 0.15,
    }
    score, coverage = weighted_available_mean([(subscores[k], weights[k]) for k in weights])

    if market.score is None:
        snapshot = markets[0] if markets else None
        if snapshot is not None and snapshot.has_market_data:
            notes.append("缺少价格/成交确认：关注度只反映资讯覆盖，不代表市场真实热度")
        else:
            notes.append("未接行情：关注度只反映资讯覆盖，不代表市场真实热度")
    if hot_rank is None:
        notes.append("未进入人气榜或缺少热榜数据")
    if coverage < 0.7:
        notes.append("关注度字段覆盖率偏低，分数置信度下调")

    return AttentionResult(
        score=round(score, 1) if score is not None else 0.0,
        subscores=subscores,
        weights=weights,
        coverage=round(coverage, 3),
        market=market,
        notes=notes,
        doc_count=n,
        source_count=len(source_best),
    )


def attention_to_dict(result: AttentionResult) -> dict[str, Any]:
    return {
        "score": result.score,
        "subscores": result.subscores,
        "weights": result.weights,
        "coverage": result.coverage,
        "market_coverage": result.market.coverage,
        "market_components": result.market.components,
        "notes": result.notes + result.market.notes,
        "doc_count": result.doc_count,
        "source_count": result.source_count,
    }
