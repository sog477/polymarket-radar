"""把评分结果整理成报告数据（Markdown / HTML 共用）。"""

from __future__ import annotations

import statistics
from typing import Any

from ..models import EventBundle
from ..taxonomy import PARTICIPANT_ORDER, PARTICIPANTS, TIER_LABELS, tier_weight
from ..textutil import clip_text, score_bar, signed_bar
from ..timeutil import iso, now_cst, parse_dt

ATTENTION_SUBLABELS = {
    "source_breadth": "信息广度",
    "coverage_volume": "材料数量",
    "freshness": "新鲜度",
    "market_confirmation": "行情确认",
    "hot_rank": "人气榜",
}
MARKET_COMPONENT_LABELS = {
    "turnover": "成交额分位",
    "volume_ratio": "量比",
    "price_move": "价格波动",
    "sector_breadth": "板块同向",
    "limit_up": "涨停",
    "lhb": "龙虎榜",
}
STAGE_LABELS = {
    "首发": "首发",
    "发酵": "发酵",
    "高潮": "高潮",
    "退潮": "退潮",
    "平稳": "平稳",
    "信号不足": "信号不足",
}
ALERT_ICONS = {"risk": "🚨", "warn": "⚠️", "info": "ℹ️"}
ALERT_LEVEL_LABELS = {"risk": "风险", "warn": "提示", "info": "信息"}


def attention_level(score: float) -> str:
    if score < 25:
        return "冰点"
    if score < 40:
        return "低"
    if score < 55:
        return "中"
    if score < 70:
        return "高"
    if score < 85:
        return "很高"
    return "沸腾"


def dispersion_level(score: float | None) -> str:
    if score is None:
        return "无法判断"
    if score < 30:
        return "低"
    if score < 55:
        return "中"
    if score < 70:
        return "偏高"
    return "高"


def confidence_level(score: float) -> str:
    if score < 0.4:
        return "低"
    if score < 0.6:
        return "中"
    if score < 0.8:
        return "较高"
    return "高"


def _fmt(value: float | None, digits: int = 1, suffix: str = "") -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}{suffix}"


def _fmt_stance(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}"


def _fmt_time(value: str | None, with_date: bool = True) -> str:
    if not value:
        return "—"
    try:
        dt = parse_dt(value)
        return dt.strftime("%m-%d %H:%M" if with_date else "%H:%M")
    except Exception:  # noqa: BLE001
        return value


def _md(text: str) -> str:
    return str(text or "").replace("|", "｜").replace("\n", " ").strip()


def _group_rows(bundle: EventBundle) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for group in PARTICIPANT_ORDER:
        score = bundle.score.groups.get(group)
        if score is None:
            rows.append(
                {
                    "group": group,
                    "label": PARTICIPANTS.get(group, group),
                    "stance": None,
                    "stance_text": "—",
                    "intensity": None,
                    "confidence": 0.0,
                    "confidence_text": "—",
                    "evidence_count": 0,
                    "source_count": 0,
                    "bar": "",
                    "note": "没有足够证据",
                }
            )
        else:
            rows.append(
                {
                    "group": group,
                    "label": PARTICIPANTS.get(group, group),
                    "stance": score.stance,
                    "stance_text": _fmt_stance(score.stance),
                    "intensity": score.intensity,
                    "confidence": score.confidence,
                    "confidence_text": f"{score.confidence:.2f}",
                    "evidence_count": score.evidence_count,
                    "source_count": score.source_count,
                    "bar": signed_bar(score.stance, 10),
                    "note": "",
                }
            )
    return rows


def _event_data(bundle: EventBundle) -> dict[str, Any]:
    event = bundle.event
    score = bundle.score
    detail = score.detail or {}
    attention = detail.get("attention", {})
    subscores = attention.get("subscores", {}) or {}
    weights = attention.get("weights", {}) or {}
    market_data = bundle.market.to_dict() if bundle.market else None

    attention_rows = []
    for key, label in ATTENTION_SUBLABELS.items():
        value = subscores.get(key)
        attention_rows.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "value_text": _fmt(value, 1),
                "weight": weights.get(key),
                "weight_text": f"{weights.get(key, 0) * 100:.0f}%",
                "bar": score_bar(value or 0, 16) if value is not None else "",
                "available": value is not None,
            }
        )

    evidence_rows = []
    for item in sorted(bundle.evidence, key=lambda e: (-e.weight, e.kind))[:6]:
        evidence_rows.append(
            {
                "group": item.group,
                "group_label": PARTICIPANTS.get(item.group, item.group),
                "kind": item.kind,
                "kind_label": "文本" if item.kind == "text" else "行为",
                "stance": item.stance,
                "stance_text": _fmt_stance(item.stance),
                "weight": item.weight,
                "weight_text": f"{item.weight:.2f}",
                "source": item.source,
                "quote": clip_text(item.quote, 110),
                "time": _fmt_time(item.published_at),
                "note": item.note,
            }
        )

    documents = []
    for doc in sorted(
        bundle.documents,
        key=lambda d: (-tier_weight(d.tier), -parse_dt(d.published_at).timestamp()),
    )[:8]:
        documents.append(
            {
                "id": doc.id,
                "source": doc.source,
                "tier": doc.tier,
                "tier_label": TIER_LABELS.get(doc.tier, doc.tier),
                "title": doc.title,
                "url": doc.url,
                "time": _fmt_time(doc.published_at),
                "group": doc.group,
                "group_label": PARTICIPANTS.get(doc.group, doc.group),
            }
        )

    event_dict = event.to_dict()
    event_dict["entity_display"] = (
        f"{event.primary_name}({event.primary_code})"
        if event.primary_code
        else (event.primary_name or event.theme or "—")
    )

    market_summary = []
    if bundle.market:
        m = bundle.market
        if m.pct_chg is not None:
            market_summary.append(f"涨跌 {m.pct_chg:+.2f}%")
        if m.turnover_pct is not None:
            market_summary.append(f"换手 {m.turnover_pct:.1f}%")
        if m.turnover_percentile is not None:
            market_summary.append(f"成交额分位 {m.turnover_percentile * 100:.0f}%")
        if m.volume_ratio is not None:
            market_summary.append(f"量比 {m.volume_ratio:.2f}")
        if m.limit_up:
            market_summary.append(f"{m.limit_up_streak or 1}连板")
        if m.hot_rank is not None:
            market_summary.append(f"人气榜 #{m.hot_rank}")
        if m.sector_up_ratio is not None:
            market_summary.append(f"板块上涨占比 {m.sector_up_ratio * 100:.0f}%")
        if m.retail_net_ratio is not None:
            market_summary.append(f"小单净流入 {m.retail_net_ratio * 100:+.1f}%")
        if m.institution_net_ratio is not None:
            market_summary.append(f"大单净流入 {m.institution_net_ratio * 100:+.1f}%")
        if m.lhb_institution_net_ratio:
            market_summary.append(f"龙虎榜机构净买 {m.lhb_institution_net_ratio * 100:+.1f}%")
        if m.margin_change_5d is not None:
            market_summary.append(f"融资余额5日 {m.margin_change_5d * 100:+.1f}%")

    return {
        "event": event_dict,
        "score": score.to_dict(),
        "attention": attention,
        "attention_rows": attention_rows,
        "market_components": attention.get("market_components", {}) or {},
        "group_rows": _group_rows(bundle),
        "evidence": evidence_rows,
        "documents": documents,
        "market": market_data,
        "market_summary": " · ".join(market_summary),
        "market_warnings": bundle.market.warnings if bundle.market else [],
        "heat_label": attention_level(score.attention),
        "mood_label": _mood_label(score.mood, score.dispersion),
        "dispersion_label": dispersion_level(score.dispersion),
        "confidence_label": confidence_level(score.confidence),
        "attention_bar": score_bar(score.attention, 22),
        "stage": score.stage,
        "stage_reason": score.stage_reason,
        "alerts": [
            {
                **alert,
                "icon": ALERT_ICONS.get(alert.get("level", ""), "•"),
                "level_label": ALERT_LEVEL_LABELS.get(alert.get("level", ""), alert.get("level", "")),
            }
            for alert in score.alerts
        ],
        "event_direction": _direction_label(event.direction),
    }


def _mood_label(mood: float | None, dispersion: float | None) -> str:
    from ..scoring.attitude import mood_label

    return mood_label(mood, dispersion)


def _direction_label(direction: float) -> str:
    if direction >= 0.5:
        return "强利好"
    if direction >= 0.15:
        return "偏利好"
    if direction > -0.15:
        return "中性/不确定"
    if direction > -0.5:
        return "偏利空"
    return "强利空"


def _overview(events: list[dict[str, Any]], bundles: list[EventBundle], errors: list[str]) -> dict[str, Any]:
    if not events:
        return {
            "total_events": 0,
            "avg_attention": 0.0,
            "high_attention": 0,
            "avg_confidence": 0.0,
            "stage_counts": {},
            "group_medians": {},
            "total_docs": 0,
            "source_count": 0,
            "market_coverage": 0.0,
            "top_risk": [],
            "biggest_gap": None,
            "errors": errors,
        }

    attention_values = [e["score"]["attention"] for e in events]
    stage_counts: dict[str, int] = {}
    for event in events:
        stage = event["stage"]
        stage_counts[stage] = stage_counts.get(stage, 0) + 1

    group_values: dict[str, list[float]] = {g: [] for g in PARTICIPANT_ORDER}
    for event in events:
        for row in event["group_rows"]:
            if row["stance"] is not None:
                group_values[row["group"]].append(row["stance"])
    group_medians = {
        PARTICIPANTS.get(group, group): round(statistics.median(values), 2)
        for group, values in group_values.items()
        if values
    }

    risk_events = []
    for event in events:
        risk = next((a for a in event["alerts"] if a["level"] == "risk"), None)
        if risk:
            risk_events.append(
                {
                    "event_id": event["event"]["id"],
                    "title": event["event"]["title"],
                    "attention": event["score"]["attention"],
                    "alert": risk["text"],
                }
            )
    if not risk_events:
        risk_events = [
            {
                "event_id": event["event"]["id"],
                "title": event["event"]["title"],
                "attention": event["score"]["attention"],
                "alert": event["alerts"][0]["text"] if event["alerts"] else "关注度较高",
            }
            for event in sorted(events, key=lambda e: -e["score"]["attention"])[:3]
        ]

    gap_candidates = [e for e in events if e["score"]["dispersion"] is not None]
    biggest_gap = None
    if gap_candidates:
        event = max(gap_candidates, key=lambda e: e["score"]["dispersion"])
        biggest_gap = {
            "event_id": event["event"]["id"],
            "title": event["event"]["title"],
            "dispersion": event["score"]["dispersion"],
        }

    all_docs = {doc.id for b in bundles for doc in b.documents}
    all_sources = {doc.source for b in bundles for doc in b.documents}
    market_coverages = [
        float(e["attention"].get("market_coverage") or 0.0) for e in events
    ]

    return {
        "total_events": len(events),
        "avg_attention": round(sum(attention_values) / len(attention_values), 1),
        "high_attention": sum(1 for v in attention_values if v >= 65),
        "avg_confidence": round(sum(e["score"]["confidence"] for e in events) / len(events), 3),
        "stage_counts": stage_counts,
        "group_medians": group_medians,
        "total_docs": len(all_docs),
        "source_count": len(all_sources),
        "market_coverage": round(sum(market_coverages) / len(market_coverages), 3) if market_coverages else 0.0,
        "top_risk": risk_events[:3],
        "biggest_gap": biggest_gap,
        "errors": errors,
    }


def build_report_data(result, title: str = "FinHot 金融事件情绪雷达") -> dict[str, Any]:
    bundles = sorted(result.bundles, key=lambda b: b.score.rank_score, reverse=True)
    events = [_event_data(bundle) for bundle in bundles]
    errors = list(result.errors)
    extra = getattr(result, "extra", {}) or {}

    return {
        "meta": {
            "title": title,
            "as_of": result.as_of,
            "generated_at": iso(now_cst()),
            "mode": result.mode,
            "analyzer": result.analyzer,
            "db_path": str(result.db_path),
            "stats": result.stats,
            "errors": errors,
            "label": extra.get("fixture_label", ""),
            "note": extra.get("fixture_note", ""),
            "is_demo": result.mode == "demo",
        },
        "overview": _overview(events, bundles, errors),
        "events": events,
        "methodology": {
            "attention": "关注度 = 信息广度 20% + 材料数量 10% + 新鲜度 10% + 行情确认 45% + 人气榜 15%；缺失字段按可用项重新归一化。",
            "attitude": "群体态度 = 文本证据与行情行为证据的加权平均；没有证据的群体显示“—”，不自动填 0。",
            "dispersion": "分歧度 = 各群体态度的加权标准差，越高表示群体之间越不一致。",
            "stage": "阶段按关注度变化、事件年龄、新鲜度和情绪烈度判定，描述注意力生命周期，不区分利好利空。",
            "limits": "来源覆盖不是全网人数；情绪社区可能有水军与噪声；资金流是行为代理，不是真实席位；LLM 可能误读措辞。所有分数都不构成投资建议。",
        },
    }
