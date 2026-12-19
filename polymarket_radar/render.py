"""Chinese text and Markdown rendering of a forensic report (dict in, string out).

The CLI prints ``report_text``; ``--markdown`` / ``--out`` exports
``report_markdown``. The web workbench builds its own HTML (see ``webui``),
but reuses the same labels and formatting helpers from here.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .models import iso_utc

KIND_LABELS = {
    "accumulation": "低赔率累积",
    "disputed_whale": "争议市场重注",
}
SIDE_LABELS = {"suspicion": "可疑迹象", "tempering": "削弱因素"}
CHAIN_LABELS = {"Tron": "Tron", "Polygon": "Polygon", "Relay": "Relay"}
HOP_KIND_LABELS = {
    "transfer": "转账", "transfer_in": "转入", "deposit": "存款", "mint": "铸造", "bridge": "跨链",
}
TIMELINE_KIND_LABELS = {
    "background": "背景", "announcement": "公告", "press_release": "新闻稿", "resolution": "结算",
    "official_statement": "官方声明", "notice": "通知", "clarification": "澄清",
    "oracle_request": "UMA 请求", "onchain": "链上", "wallet_fill": "成交", "price_move": "价格",
    "market_activity": "市场活动",
}
CLAIM_STATUS_LABELS = {
    "match": "一致", "close": "接近", "differs": "不一致", "unverified": "无法核验",
    "outdated": "已过时", "new": "新进展", "info": "信息",
}


def fmt_num(value: Any, digits: int = 2, *, dash: str = "—") -> str:
    if value is None or value == "":
        return dash
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.{digits}f}"


def fmt_pct(value: Any, digits: int = 1, *, dash: str = "—", already_pct: bool = False) -> str:
    if value is None or value == "":
        return dash
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not already_pct:
        number *= 100
    return f"{number:.{digits}f}%"


def fmt_utc(ts: Any, *, dash: str = "—") -> str:
    if ts is None or ts == "":
        return dash
    try:
        return iso_utc(int(ts))
    except (TypeError, ValueError, OSError):
        return str(ts)


def short_hash(value: str | None, head: int = 10, tail: int = 6) -> str:
    if not value:
        return "—"
    value = str(value)
    if len(value) <= head + tail + 1:
        return value
    return f"{value[:head]}…{value[-tail:]}"


def event_line(kind: str) -> str:
    return TIMELINE_KIND_LABELS.get(kind, kind)


def claim_label(status: str | None) -> str:
    return CLAIM_STATUS_LABELS.get(str(status or ""), str(status or "—"))


def headline(report: dict[str, Any]) -> str:
    """One-sentence rule-alert summary (never an accusation)."""
    alert = report.get("alert")
    market = report.get("market") or {}
    profile = report.get("profile") or {}
    if not alert:
        return f"未形成最终告警：{market.get('question', '')}"
    name = profile.get("name") or "(无名)"
    return (
        f"[规则告警 {alert['score']}/100 · {KIND_LABELS.get(alert.get('kind'), alert.get('kind'))}] "
        f"钱包 {name}（{short_hash(alert.get('wallet'), 8, 6)}）在「{market.get('question', '')}」"
        f"的 {alert.get('outcome')} 方向 {alert.get('trade_count')} 笔买入 "
        f"{fmt_num(alert.get('notional'))} USDC（{fmt_num(alert.get('shares'), 2)} 份，"
        f"VWAP {fmt_num(alert.get('vwap'), 4)}），信号结束于 {alert.get('as_of_utc')}"
    )


def _kv(rows: list[tuple[str, str]], *, indent: str = "  ") -> list[str]:
    return [f"{indent}{key}: {value}" for key, value in rows]


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------


def report_text(report: dict[str, Any], *, width: int = 78) -> str:
    lines: list[str] = []
    add = lines.append
    rule = "═" * width
    thin = "─" * width
    alert = report.get("alert")
    market = report.get("market") or {}
    profile = report.get("profile") or {}
    funding = report.get("funding")
    pnl = report.get("pnl") or {}
    flow = report.get("order_flow") or {}
    liq = report.get("liquidity") or {}
    meta = report.get("meta") or {}

    add(rule)
    add(str(report.get("title") or report.get("case_id")))
    add(
        f"案例 {report.get('case_id')} | 生成 {report.get('generated_at')} | "
        f"钱包历史完整={meta.get('history_complete')} | 市场流水完整={meta.get('context_complete')}"
        f"（{fmt_num(meta.get('context_trades'), 0)} 行）"
    )
    add(rule)

    add("")
    add("■ 一句话结论")
    add("  " + headline(report))
    add("  规则信号 ≠ 内幕证据。以下同时列出支持怀疑与削弱怀疑的证据，结论由读者判断。")

    # ------------------------------------------------------------------ market
    add("")
    add("■ 市场")
    add(f"  问题: {market.get('question')}")
    add(f"  condition: {market.get('condition_id')}")
    add(f"  slug: {market.get('slug')} | 状态: {'closed' if market.get('closed') else 'open'}"
        f" | UMA: {market.get('uma_status') or '—'}")
    add(f"  交易量 {fmt_num(market.get('volume'))} | 流动性 {fmt_num(market.get('liquidity'))}"
        f" | 结束 {market.get('end_date') or '—'}")
    outcomes = market.get("outcomes") or []
    prices = market.get("outcome_prices") or []
    if outcomes:
        add("  结果价格: " + " | ".join(
            f"{name} {fmt_num(price, 4)}" for name, price in zip(outcomes, prices)
        ))
    if meta.get("platform_status"):
        add(f"  平台状态: {meta['platform_status']}")
    if market.get("slug"):
        add(f"  https://polymarket.com/market/{market['slug']}")

    # ------------------------------------------------------------------ alert
    add("")
    add("■ 告警（检测器输出）")
    if alert:
        add(f"  alert_id: {alert.get('alert_id')} | 类型: {KIND_LABELS.get(alert.get('kind'), alert.get('kind'))}"
            f" | 评分: {alert.get('score')}/100")
        add(f"  钱包: {profile.get('name') or '(无名)'} {alert.get('wallet')}")
        add(f"  结果: {alert.get('outcome')} | token: {short_hash(alert.get('token_id'), 12, 6)}")
        add(f"  窗口: {alert.get('window_start_at_utc')} → {alert.get('as_of_utc')}"
            f" | 首次达标: {alert.get('first_alert_at_utc')}")
        add(f"  买入 {alert.get('trade_count')} 笔 | {fmt_num(alert.get('shares'), 4)} 份 | "
            f"{fmt_num(alert.get('notional'))} USDC | VWAP {fmt_num(alert.get('vwap'), 6)}")
        add(f"  市场集中度: {fmt_pct(alert.get('concentration'))} | 已观察年龄: "
            f"{fmt_num(alert.get('observed_age_hours'))} 小时 | 历史完整: {alert.get('history_complete')}")
        add("  依据:")
        for reason in alert.get("reasons") or []:
            add(f"    - {reason}")
        add("  检测器自带的限制:")
        for caveat in alert.get("caveats") or []:
            add(f"    - {caveat}")
    else:
        add("  （未触发最终阈值）")

    window_fills = meta.get("window_fills") or []
    if window_fills:
        add("")
        add("  信号窗口成交明细:")
        for row in window_fills:
            add(f"    {row['timestamp_utc']}  {row['side']:<4} {fmt_num(row['shares'], 4):>14} 份 @ "
                f"{fmt_num(row['price'], 4)}  = {fmt_num(row['notional']):>12} USDC  tx {short_hash(row['tx_hash'], 10, 6)}")

    # ------------------------------------------------------------------ profile
    add("")
    add("■ 钱包画像")
    add(f"  名称: {profile.get('name') or '(无名)'} | {profile.get('wallet')}")
    add(f"  代理类型: {profile.get('proxy_kind')} | 签名 EOA: {profile.get('signer') or '—'}"
        f"（交易数 {profile.get('signer_tx_count')}，余额 {profile.get('signer_balance_wei')} wei，"
        f"有代码={profile.get('signer_has_code')}）")
    add(f"  首笔成交: {fmt_utc(profile.get('first_trade_at'))} | 首笔链上入金: "
        f"{fmt_utc(profile.get('first_funding_at'))}")
    add(f"  已观察年龄(成交): {fmt_num(profile.get('observed_age_hours'))} 小时 | "
        f"入金年龄: {fmt_num(profile.get('funding_age_hours'))} 小时")
    add(f"  已观察成交额: {fmt_num(profile.get('total_turnover'))} USDC（本市场 "
        f"{fmt_num(profile.get('target_turnover'))}，占 {fmt_pct(profile.get('target_concentration'))}）"
        f" | 市场数 {profile.get('market_count')} | 成交 {profile.get('trade_count')} 笔")
    add(f"  pUSD 余额: {fmt_num(profile.get('pusd_balance'), 4)} | 持仓市值: "
        f"{fmt_num(profile.get('position_value'))} | 本市场剩余持仓: {fmt_num(profile.get('target_position_size'), 4)} 份"
        f"（{fmt_num(profile.get('target_position_value'))} USDC） | API realized_pnl: {fmt_num(profile.get('realized_pnl'))}")
    counts = meta.get("activity_counts") or {}
    if counts:
        add("  activity 行统计: " + " | ".join(f"{k} {v}" for k, v in counts.items()))
    breakdown = meta.get("market_breakdown") or []
    if breakdown:
        add("  参与市场（按已观察成交额）:")
        for row in breakdown[:6]:
            add(f"    - {fmt_pct(row.get('share')):>6}  {fmt_num(row.get('notional')):>14} USDC  "
                f"{row.get('fills')} 笔  {str(row.get('title'))[:64]}")

    # ------------------------------------------------------------------ funding
    add("")
    add("■ 资金路径")
    if funding:
        add(f"  结论: {funding.get('origin_summary')}")
        add(f"  资金 hops {len(funding.get('hops') or [])} 条 | 铸造 {funding.get('mint_count')} 次 | "
            f"非铸造转入 {funding.get('other_inflow_count')} 笔 | Relay={funding.get('relay_used')}")
        for i, hop in enumerate(funding.get("hops") or [], 1):
            when = hop.get("timestamp_utc") or "?"
            add(f"  {i:>2}. [{hop.get('chain')}/{HOP_KIND_LABELS.get(hop.get('kind'), hop.get('kind'))}] {when} "
                f"{short_hash(hop.get('from_address'), 10, 4)} → {short_hash(hop.get('to_address'), 10, 4)} "
                f"{fmt_num(hop.get('amount'), 6)} {hop.get('asset')}")
            add(f"      {hop.get('note')}  tx {short_hash(hop.get('tx_hash'), 12, 8)}")
        for caveat in funding.get("caveats") or []:
            add(f"  ! {caveat}")
    else:
        add("  （无链上资金证据）")

    # ------------------------------------------------------------------ pnl
    add("")
    add("■ 盈亏（已实现 vs 浮动）")
    add(f"  买入 {pnl.get('buy_fills')} 笔 / {fmt_num(pnl.get('buy_shares'), 4)} 份 / {fmt_num(pnl.get('buy_cost_usdc'))} USDC"
        f"，均价 {fmt_num(pnl.get('avg_cost'), 6)}")
    add(f"  卖出 {pnl.get('sell_fills')} 笔 / {fmt_num(pnl.get('sell_shares'), 4)} 份 / 所得 {fmt_num(pnl.get('sell_proceeds_usdc'))} USDC"
        f"（VWAP {fmt_num(pnl.get('sell_vwap'), 4)}，{fmt_utc(pnl.get('first_sell_at'))} → {fmt_utc(pnl.get('last_sell_at'))}）")
    add(f"  赎回 {fmt_num(pnl.get('redeemed_shares'), 4)} 份 → {fmt_num(pnl.get('redeemed_value_usdc'))} USDC"
        f"（{fmt_utc(pnl.get('redeemed_at'))}）")
    add(f"  剩余 {fmt_num(pnl.get('remaining_shares'), 4)} 份（成本 {fmt_num(pnl.get('remaining_cost_usdc'))}）"
        f" | 标记价 {fmt_num(pnl.get('mark_price'), 4)} | 未实现 {fmt_num(pnl.get('unrealized_pnl_usdc'))}")
    add(f"  已实现盈亏: {fmt_num(pnl.get('realized_pnl_usdc'))} USDC")
    if pnl.get("api_position"):
        api = pnl["api_position"]
        add(f"  API 持仓口径: size={api.get('current_size')} cur={api.get('current_price')} "
            f"value={api.get('current_value')} realized_pnl={api.get('realized_pnl')}")
    marks = pnl.get("latent_marks") or []
    if marks:
        add("  浮动盈亏（按价格历史盯市，全部信号份额）:")
        for mark in marks:
            add(f"    - {mark['label']}: 价 {fmt_num(mark['price'], 4)} → 市值 {fmt_num(mark['value_usdc'])}"
                f"，成本 {fmt_num(mark['cost_usdc'])}，浮动 {fmt_num(mark['pnl_usdc'])} USDC"
                f"（{fmt_num(mark['pnl_pct'])}%，{fmt_utc(mark['price_timestamp'])}）")
    for note in pnl.get("notes") or []:
        add(f"  · {note}")

    # ------------------------------------------------------------------ liquidity
    add("")
    add("■ 订单流与流动性")
    for label, key in (
        ("信号前 1 小时（其他钱包）", "pre_signal_hour"),
        ("信号窗口内（其他钱包）", "during_signal_window"),
        ("信号后 1 小时（其他钱包）", "post_signal_hour"),
        ("信号最后一分钟（其他钱包）", "same_minute"),
    ):
        block = flow.get(key)
        if not block:
            continue
        buys, sells = block.get("buys") or {}, block.get("sells") or {}
        add(f"  {label}: 买 {buys.get('fills', 0)} 笔/{buys.get('wallets', 0)} 人/{fmt_num(buys.get('notional'))} USDC"
            f"（VWAP {fmt_num(buys.get('vwap'), 4)}） | 卖 {sells.get('fills', 0)} 笔/{sells.get('wallets', 0)} 人/"
            f"{fmt_num(sells.get('notional'))} USDC（VWAP {fmt_num(sells.get('vwap'), 4)}）")
    add(f"  信号窗口自身: {fmt_num((flow.get('signal_window') or {}).get('fills'), 0)} 笔 / "
        f"{fmt_num((flow.get('signal_window') or {}).get('notional'))} USDC / VWAP "
        f"{fmt_num((flow.get('signal_window') or {}).get('vwap'), 4)}")
    sim = liq.get("simulated")
    if sim:
        sweep = sim.get("sweep") or {}
        summary = sim.get("book_summary") or {}
        add(f"  当前盘口模拟扫单（非当时盘口）: 用 {fmt_num(sweep.get('spend_usdc'))} USDC 吃卖单 → "
            f"{fmt_num(sweep.get('filled_shares'))} 份，VWAP {fmt_num(sweep.get('vwap'), 4)}，"
            f"吃穿 {sweep.get('levels_used')}/{sweep.get('eligible_levels')} 档，占卖盘 "
            f"{fmt_pct(sweep.get('consumed_pct_of_asks'))}；盘口 best bid {fmt_num(summary.get('best_bid'), 3)} / "
            f"best ask {fmt_num(summary.get('best_ask'), 3)}，卖盘合计 {fmt_num(summary.get('ask_usdc'))} USDC")
    else:
        add("  当前盘口模拟: 不可用（市场已关闭或无订单簿）")
    if liq.get("article_claimed_pct") is not None:
        add(f"  原文主张吸收比例: {fmt_pct(liq.get('article_claimed_pct'))}（无法用历史盘口重算，仅引用）")
    sub = liq.get("subsequent_flow")
    if sub:
        b, s = sub.get("buys") or {}, sub.get("sells") or {}
        add(f"  信号后 1 小时其他钱包（同结果）: 买 {b.get('fills')} 笔/{b.get('wallets')} 人/{fmt_num(b.get('notional'))} USDC"
            f"（VWAP {fmt_num(b.get('vwap'), 4)}） | 卖 {s.get('fills')} 笔/{s.get('wallets')} 人/{fmt_num(s.get('notional'))} USDC")
    if liq.get("target_share_of_observed_buys_pct") is not None:
        add(f"  目标钱包占“自身买入 + 随后 1 小时其他钱包同向买入”份额: "
            f"{fmt_num(liq.get('target_share_of_observed_buys_pct'), 1)}%")
    for caveat in liq.get("caveats") or []:
        add(f"  ! {caveat}")
    buckets = flow.get("hourly_buckets") or []
    if buckets:
        add("  每小时买卖（目标钱包 / 其他钱包）:")
        for bucket in buckets:
            buy, sell = bucket.get("buy") or {}, bucket.get("sell") or {}
            mine_b, mine_s = bucket.get("wallet_buy") or {}, bucket.get("wallet_sell") or {}
            add(f"    {bucket['start_utc'][5:16]}  买 {fmt_num(buy.get('notional')):>12} / 卖 {fmt_num(sell.get('notional')):>11}"
                f" | 目标钱包 买 {fmt_num(mine_b.get('notional')):>11} / 卖 {fmt_num(mine_s.get('notional')):>10}")

    # ------------------------------------------------------------------ price
    add("")
    add("■ 价格")
    for mark in meta.get("price_marks") or []:
        add(f"  {mark['label']}: {fmt_num(mark['price'], 4)}（{mark['at_utc']}，取自 {fmt_utc(mark.get('price_timestamp'))}）")
    if meta.get("post_event_prices"):
        add("  事件时点价格: " + " | ".join(
            f"{event_line(row['kind'])} {row['timestamp_utc'][5:16]} {fmt_num(row['price'], 4)}"
            for row in meta["post_event_prices"]
        ))
    for move in (meta.get("price_moves") or [])[:6]:
        add(f"  价格跳变 {move['from_utc']} → {move['to_utc']}: {fmt_num(move['from_price'], 4)} → "
            f"{fmt_num(move['to_price'], 4)}（{fmt_num(move['pct_change'])}%）")

    # ------------------------------------------------------------------ timing
    add("")
    add("■ 事件时差（相对最后一笔买入）")
    for gap in meta.get("event_gaps") or []:
        add(f"  {gap['timestamp_utc']} [{event_line(gap['kind'])}] {gap['text_after_last_buy']}  {gap['title'][:56]}")
    leading = meta.get("leading_event")
    if leading:
        add(f"  最近的前瞻事件: {leading['title']}（最后一笔买入后 {leading['seconds_after_last_buy']} 秒）")
    for entry in meta.get("pre_notice_funding") or []:
        add(f"  首笔入金早于通知: {entry['text']}（{entry['seconds_before']} 秒）")

    # ------------------------------------------------------------------ timeline
    add("")
    add(f"■ 时间线（{len(report.get('timeline') or [])} 条）")
    for event in report.get("timeline") or []:
        add(f"  {event['timestamp_utc']}  [{event_line(event['kind'])}] {event['title']}")
        if event.get("detail") and event["kind"] not in {"wallet_fill", "price_move"}:
            add(f"      {event['detail'][:112]}")

    # ------------------------------------------------------------------ evidence
    suspicion = report.get("suspicion") or []
    tempering = report.get("tempering") or []
    add("")
    add(f"■ 支持“可能存在信息优势”的迹象（{len(suspicion)}）")
    for i, item in enumerate(suspicion, 1):
        add(f"  {i:>2}. [{item['code']}] {item['title']}")
        add(f"      {item['detail']}")
    add("")
    add(f"■ 削弱指控 / 可用公开信息解释的因素（{len(tempering)}）")
    for i, item in enumerate(tempering, 1):
        add(f"  {i:>2}. [{item['code']}] {item['title']}")
        add(f"      {item['detail']}")

    # ------------------------------------------------------------------ claims
    claims = meta.get("article_claims") or []
    if claims:
        add("")
        add("■ 原文主张 vs 本系统复核")
        for claim in claims:
            add(f"  · {claim.get('item')} [{claim_label(claim.get('status'))}]")
            add(f"      原文: {claim.get('article')}")
            add(f"      复核: {claim.get('observed')}")

    # ------------------------------------------------------------------ limits
    add("")
    add("■ 不可逾越的数据缺口（如实披露）")
    for item in report.get("limitations") or []:
        add(f"  - {item}")
    for note in meta.get("case_notes") or []:
        add(f"  - {note}")

    add("")
    add("■ 数据来源")
    for source in report.get("sources") or []:
        add(f"  - {source.get('name')}: {source.get('url')}")
    add("")
    add(thin)
    add("本报告由公开数据自动生成，只读、不下单；不构成内幕交易认定或投资建议。")
    add(thin)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def _md_cell(value: Any) -> str:
    return str(value if value is not None else "—").replace("|", "\\|").replace("\n", " ")


def report_markdown(report: dict[str, Any]) -> str:
    out: list[str] = []
    add = out.append
    alert = report.get("alert")
    market = report.get("market") or {}
    profile = report.get("profile") or {}
    funding = report.get("funding")
    pnl = report.get("pnl") or {}
    flow = report.get("order_flow") or {}
    liq = report.get("liquidity") or {}
    meta = report.get("meta") or {}

    add(f"# {report.get('title')}")
    add("")
    add(f"- 案例：`{report.get('case_id')}`")
    add(f"- 生成时间：{report.get('generated_at')}")
    add(f"- 钱包历史完整：{meta.get('history_complete')}；市场流水完整：{meta.get('context_complete')}"
        f"（{meta.get('context_trades')} 行）")
    add(f"- 原文：{meta.get('article_url') or '—'}")
    add("")
    add("> " + headline(report))
    add(">")
    add("> 规则信号 ≠ 内幕证据；下列正反证据并列，结论由读者判断。")
    add("")
    add("## 市场")
    add("")
    add(f"- 问题：{market.get('question')}")
    add(f"- condition：`{market.get('condition_id')}`")
    add(f"- slug：`{market.get('slug')}`；closed={market.get('closed')}；UMA={market.get('uma_status')}")
    add(f"- 交易量 {fmt_num(market.get('volume'))}；流动性 {fmt_num(market.get('liquidity'))}；结束 {market.get('end_date')}")
    if market.get("slug"):
        add(f"- 链接：https://polymarket.com/market/{market['slug']}")
    add("")
    add("## 告警")
    add("")
    if alert:
        add(f"- alert_id `{alert.get('alert_id')}`；类型 {KIND_LABELS.get(alert.get('kind'), alert.get('kind'))}；评分 **{alert.get('score')}/100**")
        add(f"- 钱包 {profile.get('name') or '(无名)'} `{alert.get('wallet')}`")
        add(f"- 窗口 {alert.get('window_start_at_utc')} → {alert.get('as_of_utc')}；首次达标 {alert.get('first_alert_at_utc')}")
        add(f"- {alert.get('trade_count')} 笔 / {fmt_num(alert.get('shares'), 4)} 份 / {fmt_num(alert.get('notional'))} USDC / VWAP {fmt_num(alert.get('vwap'), 6)}")
        add("- 依据：" + "；".join(alert.get("reasons") or []))
    else:
        add("未触发最终阈值。")
    fills = meta.get("window_fills") or []
    if fills:
        add("")
        add("| 时间 | 方向 | 份额 | 价格 | USDC | tx |")
        add("|---|---|---:|---:|---:|---|")
        for row in fills:
            add(f"| {row['timestamp_utc']} | {row['side']} | {fmt_num(row['shares'], 4)} | {fmt_num(row['price'], 4)} | "
                f"{fmt_num(row['notional'])} | `{short_hash(row['tx_hash'], 10, 6)}` |")
    add("")
    add("## 钱包画像")
    add("")
    add("| 项目 | 值 |")
    add("|---|---|")
    for key, value in (
        ("名称", profile.get("name") or "(无名)"),
        ("代理钱包", profile.get("wallet")),
        ("代理类型", profile.get("proxy_kind")),
        ("签名 EOA", f"{profile.get('signer')}（交易数 {profile.get('signer_tx_count')}，有代码={profile.get('signer_has_code')}）"),
        ("首笔成交", fmt_utc(profile.get("first_trade_at"))),
        ("首笔链上入金", fmt_utc(profile.get("first_funding_at"))),
        ("已观察年龄（成交）", f"{fmt_num(profile.get('observed_age_hours'))} 小时"),
        ("入金年龄", f"{fmt_num(profile.get('funding_age_hours'))} 小时"),
        ("已观察成交额", f"{fmt_num(profile.get('total_turnover'))} USDC"),
        ("本市场占比", fmt_pct(profile.get("target_concentration"))),
        ("市场数 / 成交数", f"{profile.get('market_count')} / {profile.get('trade_count')}"),
        ("pUSD 余额", fmt_num(profile.get("pusd_balance"), 4)),
        ("持仓市值", fmt_num(profile.get("position_value"))),
        ("API realized_pnl", fmt_num(profile.get("realized_pnl"))),
    ):
        add(f"| {key} | {_md_cell(value)} |")
    add("")
    add("## 资金路径")
    add("")
    if funding:
        add(f"**结论：** {funding.get('origin_summary')}")
        add("")
        add("| # | 时间 | 链/类型 | 从 | 到 | 金额 | 说明 | tx |")
        add("|---:|---|---|---|---|---:|---|---|")
        for i, hop in enumerate(funding.get("hops") or [], 1):
            add(f"| {i} | {hop.get('timestamp_utc') or '?'} | {hop.get('chain')}/{HOP_KIND_LABELS.get(hop.get('kind'), hop.get('kind'))} | "
                f"`{short_hash(hop.get('from_address'), 10, 4)}` | `{short_hash(hop.get('to_address'), 10, 4)}` | "
                f"{fmt_num(hop.get('amount'), 6)} {hop.get('asset')} | {_md_cell(hop.get('note'))} | `{short_hash(hop.get('tx_hash'), 12, 8)}` |")
        add("")
        for caveat in funding.get("caveats") or []:
            add(f"- ⚠ {caveat}")
    else:
        add("无链上资金证据。")
    add("")
    add("## 盈亏")
    add("")
    add(f"- 买入 {pnl.get('buy_fills')} 笔 / {fmt_num(pnl.get('buy_shares'), 4)} 份 / {fmt_num(pnl.get('buy_cost_usdc'))} USDC，均价 {fmt_num(pnl.get('avg_cost'), 6)}")
    add(f"- 卖出 {pnl.get('sell_fills')} 笔 / {fmt_num(pnl.get('sell_shares'), 4)} 份 / 所得 {fmt_num(pnl.get('sell_proceeds_usdc'))} USDC（VWAP {fmt_num(pnl.get('sell_vwap'), 4)}）")
    add(f"- 赎回 {fmt_num(pnl.get('redeemed_shares'), 4)} 份 → {fmt_num(pnl.get('redeemed_value_usdc'))} USDC（{fmt_utc(pnl.get('redeemed_at'))}）")
    add(f"- 剩余 {fmt_num(pnl.get('remaining_shares'), 4)} 份；标记价 {fmt_num(pnl.get('mark_price'), 4)}；未实现 {fmt_num(pnl.get('unrealized_pnl_usdc'))}")
    add(f"- **已实现盈亏 {fmt_num(pnl.get('realized_pnl_usdc'))} USDC**")
    marks = pnl.get("latent_marks") or []
    if marks:
        add("")
        add("| 时点 | 价格 | 市值 | 成本 | 浮动盈亏 | 幅度 |")
        add("|---|---:|---:|---:|---:|---:|")
        for mark in marks:
            add(f"| {mark['label']} | {fmt_num(mark['price'], 4)} | {fmt_num(mark['value_usdc'])} | {fmt_num(mark['cost_usdc'])} | "
                f"{fmt_num(mark['pnl_usdc'])} | {fmt_num(mark['pnl_pct'])}% |")
    add("")
    add("## 订单流与流动性")
    add("")
    add("| 窗口（其他钱包） | 买入笔数/人数/USDC | 买 VWAP | 卖出笔数/人数/USDC | 卖 VWAP |")
    add("|---|---:|---:|---:|---:|")
    for label, key in (
        ("信号前 1 小时", "pre_signal_hour"),
        ("信号窗口内", "during_signal_window"),
        ("信号后 1 小时", "post_signal_hour"),
        ("信号最后一分钟", "same_minute"),
    ):
        block = flow.get(key)
        if not block:
            continue
        b, s = block.get("buys") or {}, block.get("sells") or {}
        add(f"| {label} | {b.get('fills', 0)} / {b.get('wallets', 0)} / {fmt_num(b.get('notional'))} | {fmt_num(b.get('vwap'), 4)} | "
            f"{s.get('fills', 0)} / {s.get('wallets', 0)} / {fmt_num(s.get('notional'))} | {fmt_num(s.get('vwap'), 4)} |")
    add("")
    sim = liq.get("simulated")
    if sim:
        sweep = sim["sweep"]
        add(f"- 当前盘口模拟扫单（非当时盘口）：{fmt_num(sweep.get('spend_usdc'))} USDC → {fmt_num(sweep.get('filled_shares'))} 份，"
            f"VWAP {fmt_num(sweep.get('vwap'), 4)}，吃穿 {sweep.get('levels_used')}/{sweep.get('eligible_levels')} 档，"
            f"占卖盘 {fmt_pct(sweep.get('consumed_pct_of_asks'))}")
    if liq.get("article_claimed_pct") is not None:
        add(f"- 原文主张吸收比例：{fmt_pct(liq.get('article_claimed_pct'))}（无历史盘口，无法重算）")
    sub = liq.get("subsequent_flow")
    if sub:
        b, s = sub["buys"], sub["sells"]
        add(f"- 信号后 1 小时其他钱包（同结果）：买 {b['fills']} 笔/{b['wallets']} 人/{fmt_num(b['notional'])} USDC；"
            f"卖 {s['fills']} 笔/{s['wallets']} 人/{fmt_num(s['notional'])} USDC")
    if liq.get("target_share_of_observed_buys_pct") is not None:
        add(f"- 目标钱包占“自身买入 + 随后 1 小时同向买入”份额：{fmt_num(liq.get('target_share_of_observed_buys_pct'), 1)}%")
    for caveat in liq.get("caveats") or []:
        add(f"- ⚠ {caveat}")
    add("")
    add("## 价格与时点")
    add("")
    for mark in meta.get("price_marks") or []:
        add(f"- {mark['label']}：{fmt_num(mark['price'], 4)}（{mark['at_utc']}）")
    if meta.get("post_event_prices"):
        add("- 事件时点价格：" + "；".join(
            f"{event_line(row['kind'])} {row['timestamp_utc'][5:16]} = {fmt_num(row['price'], 4)}"
            for row in meta["post_event_prices"]
        ))
    add("")
    add("### 事件时差（相对最后一笔买入）")
    add("")
    add("| 事件时间 | 类型 | 相对最后买入 | 事件 |")
    add("|---|---|---|---|")
    for gap in meta.get("event_gaps") or []:
        add(f"| {gap['timestamp_utc']} | {event_line(gap['kind'])} | {gap['text_after_last_buy']} | {_md_cell(gap['title'])} |")
    add("")
    add(f"## 时间线（{len(report.get('timeline') or [])} 条）")
    add("")
    for event in report.get("timeline") or []:
        detail = f" — {event['detail']}" if event.get("detail") and event["kind"] not in {"wallet_fill", "price_move"} else ""
        add(f"- `{event['timestamp_utc']}` **[{event_line(event['kind'])}]** {event['title']}{detail}")
    add("")
    add(f"## 支持“可能存在信息优势”的迹象（{len(report.get('suspicion') or [])}）")
    add("")
    for i, item in enumerate(report.get("suspicion") or [], 1):
        add(f"{i}. **{item['title']}**（`{item['code']}`）— {item['detail']}")
    add("")
    add(f"## 削弱指控 / 公开信息可解释的因素（{len(report.get('tempering') or [])}）")
    add("")
    for i, item in enumerate(report.get("tempering") or [], 1):
        add(f"{i}. **{item['title']}**（`{item['code']}`）— {item['detail']}")
    claims = meta.get("article_claims") or []
    if claims:
        add("")
        add("## 原文主张 vs 本系统复核")
        add("")
        add("| 项目 | 原文 | 本系统复核 | 状态 |")
        add("|---|---|---|---|")
        for claim in claims:
            add(f"| {_md_cell(claim.get('item'))} | {_md_cell(claim.get('article'))} | {_md_cell(claim.get('observed'))} | "
                f"{claim_label(claim.get('status'))} |")
    add("")
    add("## 数据缺口与局限")
    add("")
    for item in report.get("limitations") or []:
        add(f"- {item}")
    for note in meta.get("case_notes") or []:
        add(f"- {note}")
    add("")
    add("## 数据来源")
    add("")
    for source in report.get("sources") or []:
        add(f"- [{source.get('name')}]({source.get('url')})")
    add("")
    add("---")
    add("本报告由公开数据自动生成，只读、不下单；不构成内幕交易认定或投资建议。")
    return "\n".join(out)


__all__ = [
    "CLAIM_STATUS_LABELS",
    "KIND_LABELS",
    "SIDE_LABELS",
    "TIMELINE_KIND_LABELS",
    "claim_label",
    "event_line",
    "fmt_num",
    "fmt_pct",
    "fmt_utc",
    "headline",
    "report_markdown",
    "report_text",
    "short_hash",
]
