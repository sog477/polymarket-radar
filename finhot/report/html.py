"""自包含 HTML 看板：无外部字体、脚本或图片，可直接离线打开。"""

from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import urlparse

from ..textutil import clip_text
from ..timeutil import parse_dt

CSS = r"""
:root {
  --paper: #F4F6F2;
  --panel: #FBFCF8;
  --ink: #121A20;
  --ink-2: #536269;
  --ink-3: #7C8A8F;
  --rule: #D6DDD6;
  --rule-strong: #9AA79A;
  --up: #B93A2B;
  --up-soft: #F3DDD8;
  --down: #2E6B57;
  --down-soft: #DDEAE2;
  --amber: #A9660A;
  --amber-soft: #F4EAD6;
  --teal: #1F4E5F;
  --serif: "Songti SC", "STSong", "SimSun", "Noto Serif CJK SC", serif;
  --sans: "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Segoe UI", sans-serif;
  --num: "Bahnschrift", "DIN Alternate", "Arial Narrow", sans-serif;
}
* { box-sizing: border-box; }
html { color-scheme: light; }
body {
  margin: 0;
  background: var(--paper);
  color: var(--ink);
  font-family: var(--sans);
  font-size: 14px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
}
a { color: inherit; text-decoration-color: var(--rule-strong); text-underline-offset: 3px; }
a:hover { text-decoration-color: var(--ink); }
.page { max-width: 1240px; margin: 0 auto; padding: 36px 32px 56px; }
.masthead {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 48px;
  align-items: end;
  padding-bottom: 22px;
  border-bottom: 2px solid var(--ink);
}
.brand { display: flex; align-items: baseline; gap: 14px; margin-bottom: 26px; }
.brand-mark { width: 10px; height: 10px; background: var(--up); display: inline-block; }
.brand-name { font-family: var(--num); font-size: 26px; font-weight: 700; letter-spacing: 0.02em; }
.brand-cn { font-family: var(--serif); font-size: 14px; color: var(--ink-2); letter-spacing: 0.08em; }
.masthead h1 {
  font-family: var(--serif);
  font-size: clamp(32px, 4.2vw, 52px);
  line-height: 1.12;
  font-weight: 600;
  margin: 0 0 14px;
  letter-spacing: -0.01em;
}
.dek { font-size: 14px; color: var(--ink-2); max-width: 56ch; margin: 0; }
.masthead-meta { border-left: 1px solid var(--rule); padding-left: 22px; }
.meta-row {
  display: flex; justify-content: space-between; gap: 16px;
  padding: 7px 0; border-bottom: 1px solid var(--rule); font-size: 12px;
}
.meta-row:last-child { border-bottom: none; }
.meta-row span { color: var(--ink-3); }
.meta-row strong { font-weight: 600; text-align: right; }
.mode-stamp {
  display: inline-block; margin-top: 12px; padding: 4px 8px;
  border: 1px solid var(--amber); color: var(--amber);
  font-size: 11px; letter-spacing: 0.04em;
}
.signal-strip {
  display: grid; grid-template-columns: repeat(5, 1fr);
  border-bottom: 1px solid var(--rule);
}
.signal { padding: 18px 18px 16px; border-left: 1px solid var(--rule); }
.signal:first-child { border-left: none; padding-left: 0; }
.signal-label { display: block; font-size: 11px; color: var(--ink-3); }
.signal-value {
  display: block; font-family: var(--num); font-size: 30px; line-height: 1.1;
  font-weight: 600; margin: 4px 0 2px; font-variant-numeric: tabular-nums;
}
.signal-note { font-size: 11px; color: var(--ink-3); }
.layout {
  display: grid; grid-template-columns: minmax(0, 1fr) 300px;
  gap: 56px; margin-top: 34px; align-items: start;
}
.section-head {
  display: flex; align-items: baseline; justify-content: space-between;
  gap: 20px; margin-bottom: 4px;
}
.section-head h2 { font-family: var(--serif); font-size: 24px; margin: 0; font-weight: 600; }
.section-head p { margin: 0; font-size: 11px; color: var(--ink-3); }
.event {
  display: grid; grid-template-columns: 64px minmax(0, 1fr);
  gap: 22px; padding: 26px 0 30px; border-top: 1px solid var(--rule);
}
.event:last-child { border-bottom: 1px solid var(--rule); }
.event-rank {
  font-family: var(--num); font-size: 38px; line-height: 1;
  color: var(--ink-3); font-variant-numeric: tabular-nums;
}
.event-rank em {
  display: block; font-style: normal; font-family: var(--sans);
  font-size: 10.5px; color: var(--ink-3); margin-top: 8px; letter-spacing: 0.08em;
}
.event-head {
  display: grid; grid-template-columns: minmax(0, 1fr) 210px;
  gap: 26px; align-items: start;
}
.event h3 {
  font-family: var(--serif); font-size: clamp(20px, 2.2vw, 25px);
  line-height: 1.25; font-weight: 600; margin: 0 0 8px;
}
.event-meta { display: flex; flex-direction: column; gap: 1px; font-size: 11.5px; color: var(--ink-3); line-height: 1.7; }
.event-meta .meta-line { display: block; }
.event-meta .sep { display: inline-block; width: 1px; height: 0.9em; margin: 0 8px; background: var(--rule); vertical-align: -0.05em; }
.event-meta .meta-time { white-space: nowrap; }
.dir-pos { color: var(--up); font-weight: 600; }
.dir-neg { color: var(--down); font-weight: 600; }
.dir-neutral { color: var(--ink-2); font-weight: 600; }
.attention { border-left: 1px solid var(--rule); padding-left: 18px; }
.attention-score { font-family: var(--num); font-variant-numeric: tabular-nums; line-height: 1; }
.attention-score .num { font-size: 38px; font-weight: 600; }
.attention-score .den { font-size: 13px; color: var(--ink-3); margin-left: 4px; }
.attention-label { font-size: 11px; color: var(--ink-3); margin-top: 4px; }
.ruler {
  position: relative; height: 14px; margin-top: 12px;
  border-bottom: 1px solid var(--rule-strong);
  background: repeating-linear-gradient(90deg, transparent 0, transparent calc(25% - 1px), var(--rule) calc(25% - 1px), var(--rule) 25%);
}
.ruler i { position: absolute; top: -3px; bottom: 0; width: 2px; background: var(--ink); transform: translateX(-1px); }
.ruler i::after {
  content: ""; position: absolute; top: -4px; left: -3px;
  width: 8px; height: 8px; background: var(--ink); transform: rotate(45deg);
}
.ruler-scale {
  display: flex; justify-content: space-between;
  font-family: var(--num); font-size: 9.5px; color: var(--ink-3); margin-top: 3px;
}
.event blockquote {
  margin: 18px 0 0; padding: 0 0 0 16px; border-left: 2px solid var(--ink);
  font-family: var(--serif); font-size: 15px; line-height: 1.7;
  color: var(--ink-2); max-width: 74ch;
}
.spectrum {
  margin: 22px 0 0; padding: 14px 0 16px;
  border-top: 1px dotted var(--rule-strong); border-bottom: 1px dotted var(--rule-strong);
}
.spectrum-head {
  display: flex; justify-content: space-between; align-items: baseline;
  margin-bottom: 12px; font-size: 10.5px; color: var(--ink-3);
}
.spectrum-head strong { font-weight: 600; color: var(--ink-2); }
.spectrum-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 22px; }
.group-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
.group-name { font-size: 12px; font-weight: 600; }
.group-value { font-family: var(--num); font-size: 17px; font-variant-numeric: tabular-nums; }
.group-track {
  position: relative; height: 10px; margin-top: 7px;
  background: #E9EDE7; overflow: hidden;
}
.group-track::before {
  content: ""; position: absolute; left: 50%; top: -3px; bottom: -3px;
  width: 1px; background: var(--rule-strong); z-index: 2;
}
.group-bar { position: absolute; top: 0; height: 10px; }
.group-bar.pos { left: 50%; background: var(--up); }
.group-bar.neg { right: 50%; background: var(--down); }
.group-meta { margin-top: 6px; font-size: 10.5px; color: var(--ink-3); }
.is-empty .group-track {
  background: repeating-linear-gradient(90deg, #E9EDE7 0, #E9EDE7 4px, transparent 4px, transparent 8px);
}
.is-empty .group-value { color: var(--ink-3); }
.event-metrics { display: flex; flex-wrap: wrap; margin: 14px 0 0; }
.event-metrics span {
  font-size: 11.5px; color: var(--ink-2);
  padding: 0 14px; border-left: 1px solid var(--rule);
}
.event-metrics span:first-child { padding-left: 0; border-left: none; }
.event-metrics b { font-weight: 600; color: var(--ink); margin-right: 6px; }
.alerts { list-style: none; margin: 14px 0 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.alert {
  padding: 7px 10px; border-left: 3px solid var(--amber);
  background: var(--amber-soft); font-size: 12px; line-height: 1.5;
}
.alert .lvl { font-weight: 700; color: var(--amber); margin-right: 6px; }
.alert.risk { border-left-color: #8C2F22; background: #F7E4DE; }
.alert.risk .lvl { color: #8C2F22; }
.alert.info { border-left-color: var(--teal); background: #E5EFF0; }
.alert.info .lvl { color: var(--teal); }
.fold { margin-top: 14px; border-top: 1px solid var(--rule); }
.fold summary {
  cursor: pointer; padding: 10px 0 8px; font-size: 12px; font-weight: 600;
  color: var(--ink); list-style: none; display: flex;
  justify-content: space-between; align-items: baseline;
}
.fold summary::-webkit-details-marker { display: none; }
.fold summary::after { content: "展开"; font-weight: 400; font-size: 10.5px; color: var(--ink-3); }
.fold[open] summary::after { content: "收起"; }
.fold-count { font-weight: 400; color: var(--ink-3); margin-left: 6px; }
.evidence { list-style: none; margin: 0 0 8px; padding: 0; }
.evidence li { padding: 10px 0; border-top: 1px dotted var(--rule); }
.ev-head { display: flex; justify-content: space-between; gap: 12px; align-items: baseline; }
.ev-tag { font-size: 10.5px; border: 1px solid var(--rule-strong); padding: 1px 5px; color: var(--ink-2); }
.ev-tag.retail { border-color: #D8A79E; color: #8C3B2E; }
.ev-tag.institution { border-color: #A9BED0; color: #2C5D7C; }
.ev-tag.state { border-color: #D6C08D; color: #7A5A18; }
.ev-tag.media { border-color: #C3C9CE; color: #5B6B73; }
.ev-weight { font-family: var(--num); font-size: 10.5px; color: var(--ink-3); }
.evidence q {
  display: block; margin: 6px 0 4px; font-family: var(--serif);
  font-size: 13.5px; line-height: 1.7; color: var(--ink-2); quotes: "“" "”";
}
.ev-src { display: flex; gap: 8px; font-size: 10.5px; color: var(--ink-3); }
.ev-kind { color: var(--ink-3); margin-left: 4px; font-weight: 400; }
.sources { margin: 4px 0 0; padding-left: 18px; }
.sources li {
  padding: 6px 0; font-size: 11.5px; line-height: 1.6;
  color: var(--ink-2); border-bottom: 1px dotted var(--rule);
}
.sources li:last-child { border-bottom: none; }
.sources a { color: var(--ink); font-weight: 600; }
.sources .src-meta { display: block; color: var(--ink-3); font-size: 10.5px; margin-top: 2px; }
.score-table { width: 100%; border-collapse: collapse; font-size: 11.5px; margin: 4px 0 10px; }
.score-table th {
  text-align: left; font-weight: 400; font-size: 10.5px;
  color: var(--ink-3); padding: 0 0 6px; border-bottom: 1px solid var(--rule);
}
.score-table td { padding: 5px 0; border-bottom: 1px dotted var(--rule); }
.score-table td:nth-child(2), .score-table td:nth-child(3) {
  font-family: var(--num); text-align: right; font-variant-numeric: tabular-nums;
}
.score-table .mini-bar { display: inline-block; height: 5px; background: var(--ink-3); vertical-align: middle; }
.sidebar { position: sticky; top: 24px; }
.side-block { border-top: 2px solid var(--ink); padding-top: 12px; margin-bottom: 30px; }
.side-block h2 { font-family: var(--serif); font-size: 17px; margin: 0 0 10px; font-weight: 600; }
.reading-list { margin: 0; padding-left: 0; list-style: none; }
.reading-list li { position: relative; padding-left: 14px; font-size: 12px; line-height: 1.65; color: var(--ink-2); margin-bottom: 8px; }
.reading-list li::before {
  content: ""; position: absolute; left: 0; top: 0.68em;
  width: 5px; height: 5px; background: var(--rule-strong);
}
.group-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.group-table th {
  text-align: left; font-weight: 400; font-size: 10.5px;
  color: var(--ink-3); padding: 0 0 6px; border-bottom: 1px solid var(--rule);
}
.group-table td { padding: 6px 0; border-bottom: 1px dotted var(--rule); }
.group-table td:nth-child(2) {
  font-family: var(--num); text-align: right; font-variant-numeric: tabular-nums;
}
.group-table td:nth-child(3) { text-align: right; color: var(--ink-3); font-size: 11px; }
.pos-text { color: var(--up); }
.neg-text { color: var(--down); }
.risk-list { list-style: none; margin: 0; padding: 0; }
.risk-list li { padding: 8px 0; border-bottom: 1px dotted var(--rule); font-size: 11.5px; line-height: 1.6; }
.risk-list li:last-child { border-bottom: none; }
.risk-list .risk-title { display: block; font-weight: 600; color: var(--ink); }
.risk-list .risk-text { color: var(--ink-2); }
.risk-list .risk-level { color: var(--amber); font-weight: 600; }
.method p { font-size: 11.5px; color: var(--ink-2); line-height: 1.7; margin: 0 0 8px; }
.method .small { font-size: 10.5px; color: var(--ink-3); }
footer {
  margin-top: 40px; padding-top: 16px; border-top: 1px solid var(--rule);
  display: flex; justify-content: space-between; gap: 20px;
  font-size: 10.5px; color: var(--ink-3);
}
.summary-note {
  margin: 18px 0 0; padding: 12px 14px;
  border: 1px solid var(--rule); background: var(--panel);
  font-size: 11.5px; color: var(--ink-2); line-height: 1.65;
}
.summary-note strong { color: var(--ink); }
.focusable:focus-visible, summary:focus-visible, a:focus-visible {
  outline: 2px solid var(--teal); outline-offset: 2px;
}
@media (max-width: 980px) {
  .page { padding: 24px 18px 40px; }
  .masthead { grid-template-columns: 1fr; gap: 20px; }
  .masthead-meta { border-left: none; padding-left: 0; display: grid; grid-template-columns: repeat(2, 1fr); gap: 0 16px; }
  .signal-strip { grid-template-columns: repeat(2, 1fr); }
  .signal { border-top: 1px solid var(--rule); }
  .signal:nth-child(-n+2) { border-top: none; }
  .signal:nth-child(odd) { border-left: none; padding-left: 0; }
  .layout { grid-template-columns: 1fr; gap: 34px; }
  .sidebar { position: static; }
  .event { grid-template-columns: 38px minmax(0, 1fr); gap: 14px; }
  .event-rank { font-size: 28px; }
  .event-head { grid-template-columns: 1fr; gap: 14px; }
  .attention { border-left: none; padding-left: 0; max-width: 100%; }
  .spectrum-grid { grid-template-columns: repeat(2, 1fr); gap: 16px; }
  .event-metrics span { padding: 4px 12px 4px 0; border-left: none; }
  footer { flex-direction: column; gap: 4px; }
}
@media print {
  body { background: #fff; }
  .page { max-width: none; padding: 0; }
  .sidebar { position: static; }
  .event, .side-block, .fold { break-inside: avoid; }
  .fold:not([open]) { display: block; }
  a { text-decoration: none; }
}
@media (prefers-reduced-motion: reduce) {
  * { scroll-behavior: auto !important; transition: none !important; animation: none !important; }
}
"""

STAGE_CLASS = {
    "首发": "stage-start",
    "发酵": "stage-ferment",
    "高潮": "stage-peak",
    "退潮": "stage-ebb",
    "平稳": "stage-flat",
    "信号不足": "stage-unknown",
}


def _e(value: Any) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def _fmt(value: Any, digits: int = 1) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_stance(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):+.2f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_dt(value: Any) -> str:
    if not value:
        return "—"
    try:
        return parse_dt(value).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return str(value)


def _safe_url(url: str) -> str:
    try:
        parsed = urlparse(url or "")
        return url if parsed.scheme in {"http", "https"} else ""
    except Exception:  # noqa: BLE001
        return ""


def _sign_class(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number > 0.05:
        return "pos-text"
    if number < -0.05:
        return "neg-text"
    return ""


def _stance_word(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "证据不足"
    if number >= 0.5:
        return "强偏多"
    if number >= 0.15:
        return "偏多"
    if number > -0.15:
        return "中性"
    if number > -0.5:
        return "偏空"
    return "强偏空"


def _bar_width(value: Any) -> float:
    try:
        return min(50.0, abs(float(value)) * 50.0)
    except (TypeError, ValueError):
        return 0.0


def _direction_class(direction: float) -> str:
    if direction >= 0.15:
        return "dir-pos"
    if direction <= -0.15:
        return "dir-neg"
    return "dir-neutral"


def _event_meta(event: dict[str, Any], documents: list[dict[str, Any]], direction_label: str = "") -> str:
    bits = [_e(event.get("event_type"))]
    if event.get("theme"):
        bits.append(_e(event["theme"]))
    bits.append(_e(event.get("entity_display")))
    bits.append(f'<span class="{_direction_class(float(event.get("direction", 0)))}">{_e(direction_label)}</span>')
    first = _fmt_dt(event.get("first_published_at"))
    last = _fmt_dt(event.get("last_published_at"))
    time_text = f"{first[5:]} → {last[5:]}" if first != "—" and last != "—" else "时间未知"
    second = [
        f"{len(documents)} 个来源 / {event.get('doc_count', 0)} 篇材料",
        f'<span class="meta-time">{time_text}</span>',
    ]
    sep = '<span class="sep"></span>'
    return (
        f'<span class="meta-line">{sep.join(bits)}</span>'
        f'<span class="meta-line">{sep.join(second)}</span>'
    )


def _spectrum(event: dict[str, Any]) -> str:
    parts = [
        '<div class="spectrum">',
        '<div class="spectrum-head"><strong>群体态度</strong><span>−1 空（绿） · 0 · +1 多（红，A股习惯）</span></div>',
        '<div class="spectrum-grid">',
    ]
    for row in event["group_rows"]:
        stance = row.get("stance")
        if stance is None:
            parts.append(
                f'<div class="group is-empty">'
                f'<div class="group-top"><span class="group-name">{_e(row["label"])}</span><span class="group-value">—</span></div>'
                f'<div class="group-track"></div>'
                f'<div class="group-meta">证据不足</div>'
                f"</div>"
            )
            continue
        direction = "pos" if float(stance) >= 0 else "neg"
        width = _bar_width(stance)
        parts.append(
            f'<div class="group">'
            f'<div class="group-top"><span class="group-name">{_e(row["label"])}</span>'
            f'<span class="group-value {_sign_class(stance)}">{_fmt_stance(stance)}</span></div>'
            f'<div class="group-track"><span class="group-bar {direction}" style="width:{width:.1f}%"></span></div>'
            f'<div class="group-meta">置信 {_fmt(row.get("confidence"), 2)}，{row.get("evidence_count", 0)} 条证据</div>'
            f"</div>"
        )
    parts.append("</div></div>")
    return "".join(parts)


def _alerts(event: dict[str, Any]) -> str:
    alerts = event.get("alerts") or []
    if not alerts:
        return ""
    parts = ['<ul class="alerts">']
    for alert in alerts:
        level = alert.get("level", "warn")
        parts.append(
            f'<li class="alert { _e(level) }"><span class="lvl">{_e(alert.get("level_label", "提示"))}</span>{_e(alert.get("text"))}</li>'
        )
    parts.append("</ul>")
    return "".join(parts)


def _evidence(event: dict[str, Any], open_by_default: bool) -> str:
    items = event.get("evidence") or []
    if not items:
        return ""
    parts = [f'<details class="fold"{" open" if open_by_default else ""}>']
    parts.append(f'<summary>证据链<span class="fold-count">{len(items)} 条</span></summary>')
    parts.append('<ul class="evidence">')
    for item in items[:6]:
        group = item.get("group", "")
        parts.append(
            f'<li><div class="ev-head">'
            f'<span class="ev-tag {_e(group)}">{_e(item.get("group_label"))}<span class="ev-kind">{_e(item.get("kind_label"))}</span></span>'
            f'<span class="ev-weight">权重 {_e(item.get("weight_text"))}</span></div>'
            f'<q>{_e(clip_text(item.get("quote") or item.get("note") or "", 160))}</q>'
            f'<div class="ev-src"><span>{_e(item.get("source"))}</span><span>{_e(item.get("time"))}</span></div></li>'
        )
    parts.append("</ul></details>")
    return "".join(parts)


def _score_table(event: dict[str, Any]) -> str:
    rows = event.get("attention_rows") or []
    if not rows:
        return ""
    parts = ['<details class="fold"><summary>评分构成<span class="fold-count">5 个维度</span></summary>']
    parts.append('<table class="score-table"><thead><tr><th>维度</th><th>得分</th><th>权重</th></tr></thead><tbody>')
    for row in rows:
        value = _fmt(row.get("value"), 1) if row.get("available") else "—"
        width = max(0.0, min(60.0, float(row.get("value") or 0) * 0.6))
        parts.append(
            f'<tr><td>{_e(row.get("label"))} <span class="mini-bar" style="width:{width:.1f}px"></span></td>'
            f'<td>{value}</td><td>{_e(row.get("weight_text"))}</td></tr>'
        )
    parts.append("</tbody></table></details>")
    return "".join(parts)


def _sources(event: dict[str, Any]) -> str:
    docs = event.get("documents") or []
    if not docs:
        return ""
    parts = [f'<details class="fold"><summary>来源<span class="fold-count">{len(docs)} 篇</span></summary><ol class="sources">']
    for doc in docs[:8]:
        title = _e(doc.get("title"))
        url = _safe_url(doc.get("url", ""))
        title_html = f'<a href="{_e(url)}" rel="noreferrer">{title}</a>' if url else title
        parts.append(
            f'<li>{title_html}<span class="src-meta">{_e(doc.get("source"))} / {_e(doc.get("tier"))} '
            f'{_e(doc.get("tier_label"))} / {_e(doc.get("time"))}</span></li>'
        )
    parts.append("</ol></details>")
    return "".join(parts)


def _event_html(event: dict[str, Any], index: int) -> str:
    ev = event["event"]
    score = event["score"]
    stage = event.get("stage", "—")
    mood = score.get("mood")
    mood_text = "—" if mood is None else f"{float(mood):+.2f}"
    dispersion = score.get("dispersion")
    heat = score.get("emotion_heat")
    markers = {
        "emotion_heat": _fmt(heat, 1),
        "dispersion": _fmt(dispersion, 1),
        "confidence": _fmt(score.get("confidence"), 2),
    }
    alert_html = _alerts(event)
    quote = ev.get("summary") or ""
    return f"""
<article class="event">
  <div class="event-rank"><span>{index:02d}</span><em>{_e(stage)}</em></div>
  <div class="event-body">
    <div class="event-head">
      <div>
        <h3>{_e(ev.get("title"))}</h3>
        <div class="event-meta">{_event_meta(ev, event.get("documents") or [], event.get("event_direction", ""))}</div>
      </div>
      <div class="attention">
        <div class="attention-score"><span class="num">{_fmt(score.get("attention"), 1)}</span><span class="den">/100</span></div>
        <div class="attention-label">关注度 {_e(event.get("heat_label"))}</div>
        <div class="ruler"><i style="left:{max(0.0, min(100.0, float(score.get("attention") or 0))):.1f}%"></i></div>
        <div class="ruler-scale"><span>0</span><span>50</span><span>100</span></div>
      </div>
    </div>
    <blockquote>{_e(quote)}</blockquote>
    {_spectrum(event)}
    <div class="event-metrics">
      <span><b>情绪</b>{mood_text} {_e(event.get("mood_label"))}</span>
      <span><b>分歧</b>{markers["dispersion"]} {_e(event.get("dispersion_label"))}</span>
      <span><b>烈度</b>{markers["emotion_heat"]}</span>
      <span><b>阶段</b>{_e(stage)}</span>
      <span><b>置信</b>{markers["confidence"]} {_e(event.get("confidence_label"))}</span>
    </div>
    {alert_html}
    {_evidence(event, open_by_default=index == 1)}
    {_score_table(event)}
    {_sources(event)}
  </div>
</article>
"""


def _reading_points(data: dict[str, Any]) -> list[str]:
    overview = data["overview"]
    events = data["events"]
    points: list[str] = []
    stage_counts = overview.get("stage_counts") or {}
    stage_order = ["首发", "发酵", "高潮", "退潮", "平稳", "信号不足"]
    stage_text = "、".join(f"{s} {stage_counts[s]}" for s in stage_order if stage_counts.get(s))
    if overview["total_events"]:
        suffix = f"阶段：{stage_text}。" if stage_text else ""
        points.append(
            f"共 {overview['total_events']} 个事件，平均关注度 {overview['avg_attention']:.1f}；"
            f"{overview['high_attention']} 个达到高关注（≥65）。{suffix}"
        )
    if events:
        top = events[0]
        top_name = top["event"].get("entity_display") or top["event"].get("title")
        points.append(
            f"关注度最高：{clip_text(top_name, 24)}，{top['score']['attention']:.1f} 分，"
            f"阶段为{top['stage']}。"
        )
    gap = overview.get("biggest_gap")
    if gap:
        points.append(f"分歧最大：{clip_text(gap['title'], 24)}，分歧度 {gap['dispersion']:.1f}。")
    state_events = []
    for event in events:
        for row in event["group_rows"]:
            if row["group"] == "state" and row["stance"] is not None:
                state_events.append((event["event"].get("entity_display") or event["event"].get("title"), row["stance"]))
    if state_events:
        name, stance = min(state_events, key=lambda item: item[1])
        points.append(f"国家/政策态度最负：{clip_text(name, 22)}（{stance:+.2f}）。")
    points.append("先看阶段与分歧，再看关注度；高关注不等于可买。")
    return points[:5]


def _risk_items(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    items: list[tuple[str, dict[str, Any]]] = []
    seen: set[str] = set()
    for event in data["events"]:
        name = event["event"].get("entity_display") or event["event"].get("title")
        for alert in event.get("alerts", []):
            if alert.get("level") not in {"risk", "warn"}:
                continue
            text = alert.get("text", "")
            if text in seen:
                continue
            seen.add(text)
            items.append((name, alert))
    priority = {"risk": 0, "warn": 1}
    items.sort(key=lambda item: priority.get(item[1].get("level", ""), 2))
    return items[:4]


def _sidebar(data: dict[str, Any]) -> str:
    overview = data["overview"]
    points = _reading_points(data)
    risks = _risk_items(data)

    group_rows = []
    for group, value in (overview.get("group_medians") or {}).items():
        group_rows.append(
            f'<tr><td>{_e(group)}</td><td class="{_sign_class(value)}">{value:+.2f}</td>'
            f'<td>{_e(_stance_word(value))}</td></tr>'
        )
    group_table = (
        '<table class="group-table"><thead><tr><th>群体</th><th>中位</th><th>解读</th></tr></thead><tbody>'
        + "".join(group_rows)
        + "</tbody></table>"
        if group_rows
        else '<p class="small">暂无足够证据。</p>'
    )

    risk_html = ""
    if risks:
        parts = ['<ul class="risk-list">']
        for name, alert in risks:
            level = "风险" if alert.get("level") == "risk" else "提示"
            parts.append(
                f'<li><span class="risk-title">{_e(clip_text(name, 26))}</span>'
                f'<span class="risk-level">{level}</span> '
                f'<span class="risk-text">{_e(alert.get("text"))}</span></li>'
            )
        parts.append("</ul>")
        risk_html = "".join(parts)
    else:
        risk_html = '<p class="small">暂无强提示。</p>'

    method = data.get("methodology", {})
    return f"""
<aside class="sidebar">
  <section class="side-block">
    <h2>今日读法</h2>
    <ul class="reading-list">{"".join(f"<li>{_e(point)}</li>" for point in points)}</ul>
  </section>
  <section class="side-block">
    <h2>群体中位数</h2>
    {group_table}
    <p class="small" style="margin-top:8px;color:var(--ink-3);font-size:10.5px;">跨事件中位数，不按证据量加权。</p>
  </section>
  <section class="side-block">
    <h2>风险雷达</h2>
    {risk_html}
  </section>
  <section class="side-block method">
    <h2>口径</h2>
    <p>{_e(method.get("attention", ""))}</p>
    <p>{_e(method.get("attitude", ""))}</p>
    <p class="small">{_e(method.get("limits", ""))}</p>
  </section>
</aside>
"""


def render_html(data: dict[str, Any]) -> str:
    meta = data["meta"]
    overview = data["overview"]
    events = data["events"]
    is_demo = bool(meta.get("is_demo"))

    title = meta.get("title", "FinHot 金融事件情绪雷达")
    if is_demo:
        title += " · 演示报告"
    mode_label = "演示数据" if is_demo else "实盘采集"
    analyzer = meta.get("analyzer", "")
    if analyzer.startswith("llm:"):
        analyzer_label = f"LLM（{analyzer.split(':', 1)[1]}）"
    elif analyzer == "report":
        analyzer_label = "已保存评分"
    elif analyzer.startswith("heuristic_fallback"):
        analyzer_label = "规则分析（LLM 失败回退）"
    else:
        analyzer_label = "规则分析"

    top_event = events[0]["event"] if events else {}
    top_name = top_event.get("entity_display") or top_event.get("title") or "暂无事件"
    if is_demo:
        dek = (
            "演示数据。用虚构公司与虚构行情展示：同一件事，散户、机构、国家/政策、媒体"
            "各自是什么态度，以及关注度处在哪个发酵阶段。"
        )
    else:
        dek = (
            f"从 {overview.get('total_docs', 0)} 篇材料中归并出 {overview.get('total_events', 0)} 个事件。"
            "关注度衡量信息覆盖与行情确认，群体态度由文本证据与资金行为共同加权。"
        )

    if events:
        hero_title = "今日事件情绪图景"
    else:
        hero_title = "今天还没有可评分的事件"

    stats = meta.get("stats") or {}
    errors = meta.get("errors") or []

    event_html = "\n".join(_event_html(event, index) for index, event in enumerate(events, start=1))
    if not event_html:
        event_html = '<p class="summary-note">没有事件。先运行 <strong>python -m finhot.cli demo</strong> 或采集真实信源。</p>'

    error_html = ""
    if errors:
        error_html = (
            '<details class="fold" style="margin-top:24px;"><summary>采集/分析错误'
            f'<span class="fold-count">{len(errors)} 条</span></summary><ul class="reading-list">'
            + "".join(f"<li>{_e(error)}</li>" for error in errors[:10])
            + "</ul></details>"
        )

    demo_banner = ""
    if is_demo:
        demo_banner = (
            f'<div class="summary-note"><strong>{_e(meta.get("label") or "演示数据")}</strong>。'
            f'{_e(meta.get("note") or "")}</div>'
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title>
<style>{CSS}</style>
</head>
<body>
<div class="page">
  <header class="masthead">
    <div>
      <div class="brand"><span class="brand-mark"></span><span class="brand-name">FinHot</span><span class="brand-cn">金融事件情绪雷达</span></div>
      <h1>{_e(hero_title)}</h1>
      <p class="dek">{_e(dek)}</p>
      {demo_banner}
    </div>
    <div class="masthead-meta">
      <div class="meta-row"><span>数据截止</span><strong>{_e(_fmt_dt(meta.get("as_of")))}</strong></div>
      <div class="meta-row"><span>模式</span><strong>{mode_label}</strong></div>
      <div class="meta-row"><span>分析器</span><strong>{_e(analyzer_label)}</strong></div>
      <div class="meta-row"><span>生成时间</span><strong>{_e(_fmt_dt(meta.get("generated_at")))}</strong></div>
      <div class="mode-stamp">{"演示数据，非真实行情" if is_demo else "实盘采集"}</div>
    </div>
  </header>

  <section class="signal-strip" aria-label="今日概览">
    <div class="signal"><span class="signal-label">事件</span><strong class="signal-value">{overview.get("total_events", 0)}</strong><span class="signal-note">已归并并评分</span></div>
    <div class="signal"><span class="signal-label">平均关注度</span><strong class="signal-value">{overview.get("avg_attention", 0):.1f}</strong><span class="signal-note">0–100</span></div>
    <div class="signal"><span class="signal-label">高关注</span><strong class="signal-value">{overview.get("high_attention", 0)}</strong><span class="signal-note">≥65 分</span></div>
    <div class="signal"><span class="signal-label">平均置信</span><strong class="signal-value">{overview.get("avg_confidence", 0):.2f}</strong><span class="signal-note">证据覆盖率</span></div>
    <div class="signal"><span class="signal-label">行情覆盖</span><strong class="signal-value">{overview.get("market_coverage", 0) * 100:.0f}%</strong><span class="signal-note">有行情确认的事件</span></div>
  </section>

  <main class="layout">
    <section class="events">
      <div class="section-head"><h2>事件评分</h2><p>按关注度 × 置信度排序 ｜ 最高：{_e(clip_text(top_name, 28))}</p></div>
      {event_html}
    </section>
    {_sidebar(data)}
  </main>

  <footer>
    <span>FinHot 个人研究工具</span><span>不构成投资建议</span>
    <span>材料 {stats.get("documents", 0)} 篇 ｜ 分析 {stats.get("analyzed", 0)} 篇 ｜ 事件 {stats.get("events", 0)} 个 ｜ 生成 {_e(_fmt_dt(meta.get("generated_at")))}</span>
  </footer>
  {error_html}
</div>
</body>
</html>
"""
