"""群体态度、分歧度与情绪烈度。

每个分数都由一条条可追溯的证据加权得到：
- 文本证据：某篇材料代表哪个群体、态度方向、措辞强度、原文引文。
- 行为证据：小单/大单资金流、龙虎榜机构净买、融资余额变化等行情代理。
没有证据的群体返回“证据不足”，绝不自动填 0。
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Sequence

from ..models import Document, DocAnalysis, Event, Evidence, GroupScore, MarketSnapshot
from ..taxonomy import PARTICIPANT_ORDER, PARTICIPANTS, tier_weight
from ..textutil import clamp, weighted_available_mean, weighted_std
from ..timeutil import decay, hours_between, iso


def _tanh_stance(value: float, scale: float) -> float:
    return math.tanh(value * scale)


def _flow_note(label: str, value: float) -> str:
    return f"{label} {value * 100:+.1f}%"


def collect_evidence(
    documents: Sequence[Document],
    analyses: Sequence[DocAnalysis],
    market: MarketSnapshot | None,
    now,
) -> list[Evidence]:
    evidence: list[Evidence] = []

    for doc, analysis in zip(documents, analyses):
        group = analysis.speaker_group or doc.group
        if group not in PARTICIPANTS or analysis.stance is None:
            continue
        age = max(0.0, hours_between(doc.published_at, now))
        weight = tier_weight(doc.tier) * decay(age, 48.0) * (0.55 + 0.45 * analysis.confidence)
        if group == "media":
            weight *= 0.85
        if not analysis.stance_quote:
            weight *= 0.55
        evidence.append(
            Evidence(
                group=group,
                kind="text",
                stance=round(clamp(analysis.stance, -1.0, 1.0), 3),
                intensity=round(clamp(analysis.intensity), 3),
                weight=round(weight, 4),
                source=doc.source,
                quote=analysis.stance_quote or analysis.summary,
                published_at=doc.published_at,
                note=analysis.stance_note or "文本态度",
            )
        )

    if market is not None:
        if market.retail_net_ratio is not None:
            ratio = market.retail_net_ratio
            evidence.append(
                Evidence(
                    group="retail",
                    kind="behavior",
                    stance=round(_tanh_stance(ratio, 6.0), 3),
                    intensity=round(clamp(abs(ratio) * 8.0 + 0.2), 3),
                    weight=0.35,
                    source="行情数据",
                    quote=_flow_note("小单净流入占成交额", ratio),
                    published_at=iso(now),
                    note="散户资金流代理",
                )
            )
        if market.institution_net_ratio is not None:
            ratio = market.institution_net_ratio
            evidence.append(
                Evidence(
                    group="institution",
                    kind="behavior",
                    stance=round(_tanh_stance(ratio, 6.0), 3),
                    intensity=round(clamp(abs(ratio) * 8.0 + 0.2), 3),
                    weight=0.45,
                    source="行情数据",
                    quote=_flow_note("大单+超大单净流入占成交额", ratio),
                    published_at=iso(now),
                    note="机构资金流代理",
                )
            )
        if market.lhb_institution_net_ratio is not None:
            ratio = market.lhb_institution_net_ratio
            evidence.append(
                Evidence(
                    group="institution",
                    kind="behavior",
                    stance=round(_tanh_stance(ratio, 10.0), 3),
                    intensity=round(clamp(abs(ratio) * 12.0 + 0.15), 3),
                    weight=0.30,
                    source="龙虎榜",
                    quote=_flow_note("机构席位净买占成交额", ratio),
                    published_at=iso(now),
                    note="龙虎榜机构席位代理",
                )
            )
        if market.margin_change_5d is not None:
            change = market.margin_change_5d
            evidence.append(
                Evidence(
                    group="institution",
                    kind="behavior",
                    stance=round(_tanh_stance(change, 5.0), 3),
                    intensity=round(clamp(abs(change) * 6.0 + 0.1), 3),
                    weight=0.15,
                    source="融资融券",
                    quote=_flow_note("融资余额5日变化", change),
                    published_at=iso(now),
                    note="杠杆资金方向代理",
                )
            )

    return evidence


def aggregate_groups(evidence: Sequence[Evidence]) -> dict[str, GroupScore]:
    grouped: dict[str, list[Evidence]] = defaultdict(list)
    for item in evidence:
        if item.stance is not None:
            grouped[item.group].append(item)

    result: dict[str, GroupScore] = {}
    for group, items in grouped.items():
        total_w = sum(item.weight for item in items)
        if total_w < 0.12:
            continue
        stance = sum((item.stance or 0.0) * item.weight for item in items) / total_w
        intensity = sum(item.intensity * item.weight for item in items) / total_w
        sources = len({item.source for item in items})
        confidence = clamp(total_w / 0.9) * (0.75 + 0.25 * min(1.0, sources / 2.0))
        result[group] = GroupScore(
            group=group,
            stance=round(stance, 3),
            intensity=round(intensity, 3),
            confidence=round(min(0.95, confidence), 3),
            evidence_count=len(items),
            source_count=sources,
        )
    return result


def compute_dispersion(groups: dict[str, GroupScore]) -> float | None:
    if len(groups) < 2:
        return None
    items = [(g.stance, max(0.1, g.confidence)) for g in groups.values()]
    std = weighted_std([v for v, _ in items], [w for _, w in items])
    if std is None:
        return None
    return round(100.0 * clamp(std / 0.9), 1)


def compute_mood(groups: dict[str, GroupScore]) -> float | None:
    if not groups:
        return None
    total_w = sum(max(0.1, g.confidence) for g in groups.values())
    if total_w < 0.25:
        return None
    mood = sum(g.stance * max(0.1, g.confidence) for g in groups.values()) / total_w
    return round(clamp(mood, -1.0, 1.0), 3)


def mood_label(mood: float | None, dispersion: float | None = None) -> str:
    if mood is None:
        return "证据不足"
    if dispersion is not None and dispersion >= 65:
        if mood > 0.2:
            return "偏多但分歧大"
        if mood < -0.2:
            return "偏空但分歧大"
        return "分歧严重"
    if mood >= 0.5:
        return "强偏多"
    if mood >= 0.15:
        return "偏多"
    if mood > -0.15:
        return "中性"
    if mood > -0.5:
        return "偏空"
    return "强偏空"


def _hot_rank_bucket(rank: int | None) -> float | None:
    if not rank or rank < 1 or rank > 100:
        return None
    return 100.0 * (1.0 - (rank - 1) / 100.0)


def compute_emotion_heat(
    groups: dict[str, GroupScore],
    attention: float,
    dispersion: float | None,
    market: MarketSnapshot | None,
) -> tuple[float | None, dict[str, float | None]]:
    retail = groups.get("retail")
    retail_heat = None
    if retail:
        retail_heat = 100.0 * clamp(
            (abs(retail.stance) * 0.6 + retail.intensity * 0.4) * (0.6 + 0.4 * retail.confidence)
        )

    turnover = None
    hot = None
    limit = None
    if market:
        if market.turnover_percentile is not None:
            turnover = clamp(market.turnover_percentile) * 100.0
        hot = _hot_rank_bucket(market.hot_rank)
        if market.limit_up is True:
            limit = min(100.0, 75.0 + 8.0 * max(0, market.limit_up_streak or 1))
        elif market.limit_up is False and (turnover is not None or hot is not None):
            # “未涨停”只有在同一快照已有其它热度字段时才算 0 值观察；
            # 单独出现（例如只有涨停池查询成功、其它行情全失败）不生成假的 0。
            limit = 0.0

    components = {
        "retail_extremity": retail_heat,
        "dispersion": dispersion,
        "turnover": turnover,
        "hot_rank": hot,
        "limit_up": limit,
    }
    weights = {
        "retail_extremity": 0.40,
        "dispersion": 0.15,
        "turnover": 0.20,
        "hot_rank": 0.15,
        "limit_up": 0.10,
    }
    score, _ = weighted_available_mean([(components[k], weights[k]) for k in components])
    return (round(score, 1) if score is not None else None), {
        k: (round(v, 1) if v is not None else None) for k, v in components.items()
    }


def _severity_rank(level: str) -> int:
    return {"risk": 0, "warn": 1, "info": 2}.get(level, 3)


def build_alerts(
    event: Event,
    groups: dict[str, GroupScore],
    mood: float | None,
    attention: float,
    dispersion: float | None,
    confidence: float,
    market: MarketSnapshot | None,
) -> list[dict[str, str]]:
    alerts: list[dict[str, str]] = []

    def add(code: str, level: str, text: str) -> None:
        alerts.append({"code": code, "level": level, "text": text})

    retail = groups.get("retail")
    institution = groups.get("institution")
    state = groups.get("state")

    if market is None or not market.has_market_data:
        add("no_market_data", "warn", "未接行情：关注度只基于资讯覆盖，不能当作市场热度")
    if confidence < 0.45:
        add("thin_evidence", "warn", "证据不足，态度分与关注度仅供参考")
    if dispersion is not None and dispersion >= 65:
        add("high_dispersion", "warn", "群体分歧较大，情绪方向不稳定")
    if state and state.stance < -0.3 and state.confidence >= 0.3:
        add("state_negative", "risk", f"政策/监管信号偏紧（国家态度 {state.stance:+.2f}）")
    if retail and retail.stance > 0.55 and attention >= 65:
        add("retail_hot", "warn", f"散户情绪偏热（{retail.stance:+.2f}），注意拥挤与追高风险")
    if retail and institution and retail.stance * institution.stance < 0 and abs(retail.stance - institution.stance) >= 0.3:
        add("retail_institution_gap", "warn", "散户与机构态度明显背离，分歧可能放大波动")
    if institution and institution.stance > 0.2 and retail and retail.stance < -0.2:
        add("institution_retail_inverse", "warn", "机构偏多而散户偏空，注意信息来源差异")
    if event.direction * (institution.stance if institution else 0) < -0.15:
        add("institution_conflict", "warn", "机构态度与事件方向相反，利好/利空可能已被消化")
    if mood is not None and mood < -0.45 and attention >= 60:
        add("negative_consensus", "risk", "负面情绪共振，谨慎对待抄底叙事")
    stage_hints = event.meta.get("stage_hints") or []
    if "rumor" in stage_hints:
        add("rumor", "warn", "事件仍处传闻阶段，未经第一方材料确认")
    if attention >= 70 and confidence < 0.5:
        add("high_attention_low_confidence", "warn", "关注度很高但证据不足，可能是噪声或单一来源放大")

    alerts.sort(key=lambda item: _severity_rank(item["level"]))
    return alerts[:5]


def groups_to_dict(groups: dict[str, GroupScore]) -> dict[str, Any]:
    ordered = {key: groups[key] for key in PARTICIPANT_ORDER if key in groups}
    for key in groups:
        if key not in ordered:
            ordered[key] = groups[key]
    return {k: v.to_dict() for k, v in ordered.items()}
