"""发酵阶段判定：首发 → 发酵 → 高潮 → 退潮。

阶段描述的是“注意力的生命周期”，不区分利好利空：
利空同样可以走向高潮（恐慌峰值）。判断顺序刻意把“退潮”放在“高潮”之前，
避免热度刚见顶回落时仍被标成高潮。
"""

from __future__ import annotations


def classify_stage(
    attention: float,
    prior_attention: float | None,
    freshness: float | None,
    emotion_heat: float | None,
    age_hours: float,
    confidence: float,
) -> tuple[str, str]:
    if confidence < 0.35:
        return "信号不足", "证据覆盖率低，暂不判断阶段"

    if prior_attention is not None and attention - prior_attention <= -8:
        return (
            "退潮",
            f"关注度较上一快照下降 {prior_attention - attention:.1f} 分，热度正在回落",
        )

    if age_hours > 72 and (freshness or 0) < 30:
        return "退潮", "事件已超过 72 小时且新材料明显减少"

    if attention >= 75 and (emotion_heat or 0) >= 55:
        return (
            "高潮",
            f"关注度 {attention:.1f} 且情绪烈度 {emotion_heat:.1f}，处于注意力峰值区",
        )

    if prior_attention is not None and attention - prior_attention >= 6:
        return (
            "发酵",
            f"关注度较上一快照上升 {attention - prior_attention:.1f} 分，仍在扩散",
        )

    if age_hours <= 8 and attention >= 35:
        return "首发", "事件发生不足 8 小时，注意力正在形成"

    if (freshness or 0) >= 45:
        return "发酵", "新材料仍在持续出现，但尚未达到高潮阈值"

    if attention < 35 and age_hours > 24:
        return "平稳", "关注度偏低且缺少新增材料"

    return "平稳", "各项指标处于常态区间"
