"""Markdown 日报渲染。"""

from __future__ import annotations

from typing import Any

from .builder import (
    ALERT_LEVEL_LABELS,
    MARKET_COMPONENT_LABELS,
    STAGE_LABELS,
    confidence_level,
    dispersion_level,
)


def _fmt(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _stance_text(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 0.5:
        return f"{value:+.2f} 强偏多"
    if value >= 0.15:
        return f"{value:+.2f} 偏多"
    if value > -0.15:
        return f"{value:+.2f} 中性"
    if value > -0.5:
        return f"{value:+.2f} 偏空"
    return f"{value:+.2f} 强偏空"


def _analyzer_label(analyzer: str) -> str:
    if analyzer == "report":
        return "已保存评分（仅重新渲染报告）"
    if analyzer.startswith("llm:"):
        return f"LLM（{analyzer.split(':', 1)[1]}）"
    if analyzer.startswith("heuristic_fallback"):
        return "规则分析（LLM 调用失败后回退）"
    return "规则分析（未启用 LLM）"


def _stage_order(stage_counts: dict[str, int]) -> list[tuple[str, int]]:
    order = ["首发", "发酵", "高潮", "退潮", "平稳", "信号不足"]
    return [(s, stage_counts[s]) for s in order if s in stage_counts]


def _source_line(doc: dict[str, Any]) -> str:
    title = str(doc.get("title") or "").replace("|", "｜")
    if doc.get("url"):
        return f"[{title}]({doc['url']})"
    return title


def render_markdown(data: dict[str, Any]) -> str:
    meta = data["meta"]
    overview = data["overview"]
    events = data["events"]
    lines: list[str] = []

    title = meta["title"]
    if meta.get("is_demo"):
        title += " · 演示报告"
    lines.append(f"# {title}")
    lines.append("")
    lines.append(
        f"> 数据截止 **{meta['as_of']}** ｜ 模式：**{'演示数据' if meta.get('is_demo') else '实盘采集'}** ｜ "
        f"分析器：{_analyzer_label(meta['analyzer'])} ｜ 生成：{meta['generated_at']}"
    )
    lines.append("")
    if meta.get("is_demo"):
        lines.append(f"> **{meta.get('label') or '演示数据'}**。{meta.get('note') or ''}")
        lines.append("")

    stats = meta.get("stats") or {}
    if stats:
        lines.append(
            f"> 材料 {stats.get('documents', 0)} 篇 → 已分析 {stats.get('analyzed', 0)} 篇 → "
            f"事件 {stats.get('events', 0)} 个 → 评分 {stats.get('scores', 0)} 条；"
            f"行情覆盖率 {overview.get('market_coverage', 0) * 100:.0f}%。"
        )
        lines.append("")

    lines.append("## 一、今日总览")
    lines.append("")
    if not events:
        lines.append("今天没有可评分的事件。")
        lines.append("")
    else:
        stage_text = " · ".join(f"{STAGE_LABELS.get(s, s)} {n}" for s, n in _stage_order(overview["stage_counts"]))
        lines.append(
            f"今日共 **{overview['total_events']}** 个事件，平均关注度 **{overview['avg_attention']:.1f}**，"
            f"其中 **{overview['high_attention']}** 个进入高关注（≥65）；平均置信度 **{overview['avg_confidence']:.2f}**。"
        )
        lines.append("")
        if stage_text:
            lines.append(f"**阶段分布**：{stage_text}。")
            lines.append("")
        lines.append(
            "关注度衡量的是“多少独立信源在说 + 说得多新 + 行情是否确认”，"
            "它不是全网人数，也不是买卖信号。"
        )
        lines.append("")

        if overview["group_medians"]:
            lines.append("**各群体态度中位数**")
            lines.append("")
            lines.append("| 群体 | 中位态度 | 解读 |")
            lines.append("|---|---:|---|")
            for group, value in overview["group_medians"].items():
                lines.append(f"| {group} | {value:+.2f} | {_stance_text(value).split(' ', 1)[1]} |")
            lines.append("")

        if overview["top_risk"]:
            lines.append("**最值得注意**")
            lines.append("")
            for item in overview["top_risk"]:
                lines.append(
                    f"- **{item['title']}**（关注度 {item['attention']:.1f}）— {item['alert']}"
                )
            if overview["biggest_gap"]:
                gap = overview["biggest_gap"]
                lines.append(
                    f"- **分歧最大**：{gap['title']}，分歧度 {gap['dispersion']:.1f}（{dispersion_level(gap['dispersion'])}）。"
                )
            lines.append("")

    lines.append("## 二、事件评分")
    lines.append("")

    for index, event in enumerate(events, start=1):
        ev = event["event"]
        score = event["score"]
        lines.append(f"### {index}. {ev['title']}")
        lines.append("")
        meta_bits = [
            f"`{ev['event_type']}`",
            f"题材 `{ev['theme']}`" if ev.get("theme") else "",
            f"实体 {ev['entity_display']}",
            f"事件方向 {event['event_direction']}",
            f"{len(event['documents'])} 个来源 / {ev.get('doc_count', 0)} 篇材料",
            f"{ev['first_published_at'][5:16].replace('T', ' ')} → {ev['last_published_at'][5:16].replace('T', ' ')}",
        ]
        lines.append(" ｜ ".join(bit for bit in meta_bits if bit))
        lines.append("")
        if ev.get("summary"):
            lines.append(f"> {ev['summary']}")
            lines.append("")

        lines.append("| 指标 | 数值 | 解读 |")
        lines.append("|---|---:|---|")
        lines.append(
            f"| 关注度 | **{score['attention']:.1f} / 100** | {event['heat_label']} |"
        )
        lines.append(f"| 群体情绪 | {_fmt(score.get('mood'), 2)} | {event['mood_label']} |")
        lines.append(
            f"| 分歧度 | {_fmt(score.get('dispersion'), 1)} | {event['dispersion_label']} |"
        )
        lines.append(f"| 情绪烈度 | {_fmt(score.get('emotion_heat'), 1)} | 0–100，越高越极端 |")
        lines.append(f"| 阶段 | **{STAGE_LABELS.get(score['stage'], score['stage'])}** | {score.get('stage_reason', '')} |")
        lines.append(
            f"| 置信度 | {score['confidence']:.2f} | {confidence_level(score['confidence'])} |"
        )
        lines.append("")
        lines.append(f"`{event['attention_bar']}`")
        lines.append("")
        lines.append(f"*阶段判断：{score.get('stage_reason', '')}*")
        lines.append("")

        lines.append("**关注度构成**")
        lines.append("")
        lines.append("| 维度 | 得分 | 权重 | 图示 |")
        lines.append("|---|---:|---:|---|")
        for row in event["attention_rows"]:
            value = row["value_text"] if row["available"] else "—（缺数据）"
            lines.append(
                f"| {row['label']} | {value} | {row['weight_text']} | `{row['bar']}` |"
            )
        lines.append("")

        if event["market_components"]:
            lines.append("**行情确认明细**")
            lines.append("")
            lines.append("| 信号 | 得分 |")
            lines.append("|---|---:|")
            for key, value in event["market_components"].items():
                if value is not None:
                    lines.append(f"| {MARKET_COMPONENT_LABELS.get(key, key)} | {value:.1f} |")
            lines.append("")

        lines.append("**群体态度**")
        lines.append("")
        lines.append("| 群体 | 态度 | 强度 | 置信 | 证据 | 方向条 |")
        lines.append("|---|---:|---:|---:|---|---|")
        for row in event["group_rows"]:
            if row["stance"] is None:
                lines.append(f"| {row['label']} | — | — | — | 证据不足 |  |")
            else:
                lines.append(
                    f"| {row['label']} | **{row['stance_text']}** | {row['intensity']:.2f} | "
                    f"{row['confidence_text']} | {row['evidence_count']} 条 / {row['source_count']} 源 | `{row['bar']}` |"
                )
        lines.append("")

        if event["alerts"]:
            lines.append("**提示**")
            lines.append("")
            for alert in event["alerts"]:
                lines.append(f"- {alert['icon']} **{alert['level_label']}**：{alert['text']}")
            lines.append("")

        if event["evidence"]:
            lines.append("**证据链（按权重）**")
            lines.append("")
            for item in event["evidence"][:5]:
                quote = item["quote"] or item["note"]
                lines.append(
                    f"- [{item['group_label']}·{item['kind_label']}] “{quote}” —— "
                    f"{item['source']}（{item['time']}，权重 {item['weight_text']}）"
                )
            lines.append("")

        if event["market_summary"]:
            lines.append(f"**行情**：{event['market_summary']}")
            lines.append("")
        elif event["market"] is None:
            lines.append("**行情**：未接行情，关注度仅基于信息面。")
            lines.append("")
        if event["market_warnings"]:
            lines.append("**行情数据提示**：" + "；".join(event["market_warnings"][:4]))
            lines.append("")

        lines.append("**来源**")
        lines.append("")
        for doc in event["documents"][:6]:
            lines.append(
                f"- {_source_line(doc)} —— {doc['source']}（{doc['tier']} {doc['tier_label']}，{doc['time']}）"
            )
        lines.append("")
        lines.append("---")
        lines.append("")

    lines.append("## 三、方法与边界")
    lines.append("")
    methodology = data.get("methodology", {})
    lines.append(f"- **关注度**：{methodology.get('attention', '')}")
    lines.append(f"- **群体态度**：{methodology.get('attitude', '')}")
    lines.append(f"- **分歧度**：{methodology.get('dispersion', '')}")
    lines.append(f"- **阶段**：{methodology.get('stage', '')}")
    lines.append(f"- **局限**：{methodology.get('limits', '')}")
    lines.append("")
    lines.append("> 本报告用于个人研究与信息整理，不构成投资建议。")
    lines.append("")

    if meta.get("errors"):
        lines.append("## 附：采集/分析错误")
        lines.append("")
        for error in meta["errors"][:10]:
            lines.append(f"- {error}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"
