"""Two-sided forensic report: "patterns suggesting a leak" vs "what tempers it".

The report never asserts insider trading. Each side is a list of evidence
items with stable codes; external article claims are kept separate from values
recomputed by this system.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from . import analysis
from .models import (
    Alert,
    EvidenceItem,
    ForensicReport,
    FundingTrace,
    Market,
    OrderBook,
    PricePoint,
    TimelineEvent,
    Trade,
    WalletProfile,
    iso_utc,
)
from .pnl import compute_pnl
from .profile import activity_counts, market_breakdown, profile_wallet


@dataclass
class CaseBundle:
    case_id: str
    title: str
    market: Market
    wallet: str
    wallet_trades: list[Trade]
    context_trades: list[Trade]
    prices: list[PricePoint]
    events: list[TimelineEvent] = field(default_factory=list)
    onchain_events: list[TimelineEvent] = field(default_factory=list)
    alert: Alert | None = None
    activity: list[dict[str, Any]] | None = None
    positions: list[dict[str, Any]] | None = None
    position_value: Decimal | None = None
    book: OrderBook | None = None
    funding: FundingTrace | None = None
    chain: dict[str, Any] | None = None
    article: dict[str, Any] = field(default_factory=dict)
    history_complete: bool = True
    context_complete: bool = True
    marks: list[dict[str, Any]] = field(default_factory=list)
    generated_at: str | None = None


def _h(hours: Decimal | None) -> str:
    if hours is None:
        return "未知"
    if hours < 1:
        return f"{hours * 60:.0f} 分钟"
    return f"{hours:.1f} 小时"


def _duration(seconds: int) -> str:
    sign = "后" if seconds >= 0 else "前"
    value = abs(seconds)
    if value >= 86400:
        return f"{value // 86400} 天 {value % 86400 // 3600} 小时{sign}"
    if value >= 3600:
        return f"{value // 3600} 小时 {value % 3600 // 60} 分{sign}"
    if value >= 60:
        return f"{value // 60} 分 {value % 60} 秒{sign}"
    return f"{value} 秒{sign}"


def compute_facts(bundle: CaseBundle) -> dict[str, Any]:
    market = bundle.market
    wallet = bundle.wallet.lower()
    token_id = bundle.alert.token_id if bundle.alert else (
        market.token_for(bundle.alert.outcome) if bundle.alert else None
    )
    if not token_id:
        # Default: outcome the wallet bought most in this market.
        bought: dict[str, Decimal] = {}
        for t in bundle.wallet_trades:
            if t.condition_id == market.condition_id and t.side == "BUY":
                bought[t.token_id] = bought.get(t.token_id, Decimal("0")) + t.notional
        token_id = max(bought, key=bought.get) if bought else (market.token_ids[0] if market.token_ids else "")
    outcome = market.outcome_for_token(token_id) or (bundle.alert.outcome if bundle.alert else "")
    target = [
        t for t in bundle.wallet_trades
        if t.condition_id == market.condition_id and t.token_id == token_id
    ]
    buys = [t for t in target if t.side == "BUY"]
    sells = [t for t in target if t.side == "SELL"]
    window_seconds = bundle.article.get("window_seconds", 7200)
    alert_at = bundle.alert.as_of if bundle.alert else (buys[-1].timestamp if buys else None)
    window_start = bundle.alert.window_start_at if bundle.alert else (
        max(buys[0].timestamp, alert_at - window_seconds) if buys and alert_at else None
    )
    if bundle.alert:
        window_buys = [
            t for t in buys
            if t.transaction_hash in set(bundle.alert.transaction_hashes)
        ]
    else:
        window_buys = [t for t in buys if window_start is not None and window_start <= t.timestamp <= alert_at]
    first_buy_at = min((t.timestamp for t in buys), default=None)
    last_buy_at = max((t.timestamp for t in buys), default=None)
    prior_buys = [t for t in buys if window_start is not None and t.timestamp < window_start]

    profile: WalletProfile = profile_wallet(
        bundle.wallet_trades,
        wallet,
        market.condition_id,
        signal_at=alert_at or 0,
        history_complete=bundle.history_complete or bundle.alert is None,
        chain=bundle.chain,
        activity=bundle.activity,
        positions=bundle.positions,
        position_value=bundle.position_value,
    )

    # External events and their timing relative to the wallet's activity.
    external = [e for e in bundle.events if e.kind != "background"]
    notice_events = [e for e in external if e.kind == "notice"]
    announcement_events = [e for e in external if e.kind in {"announcement", "press_release", "resolution", "official_statement"}]
    event_gaps: list[dict[str, Any]] = []
    for event in sorted(external, key=lambda e: e.timestamp):
        gap: dict[str, Any] = {
            "timestamp": event.timestamp,
            "timestamp_utc": iso_utc(event.timestamp),
            "kind": event.kind,
            "title": event.title,
        }
        if last_buy_at is not None:
            gap["seconds_after_last_buy"] = event.timestamp - last_buy_at
            gap["text_after_last_buy"] = _duration(event.timestamp - last_buy_at)
        if first_buy_at is not None:
            gap["seconds_after_first_buy"] = event.timestamp - first_buy_at
        if profile.first_funding_at is not None:
            gap["seconds_after_first_funding"] = event.timestamp - profile.first_funding_at
        event_gaps.append(gap)
    after_last_buy = [
        g for g in event_gaps
        if g.get("seconds_after_last_buy", -1) > 0 and g["kind"] in {
            "announcement", "press_release", "resolution", "official_statement", "clarification"
        }
    ]
    leading = min(after_last_buy, key=lambda g: g["seconds_after_last_buy"]) if after_last_buy else None
    pre_notice_funding: list[dict[str, Any]] = []
    for event in notice_events:
        if profile.first_funding_at is not None and profile.first_funding_at < event.timestamp:
            pre_notice_funding.append({
                "event": event.title,
                "event_at": event.timestamp,
                "first_funding_at": profile.first_funding_at,
                "seconds_before": event.timestamp - profile.first_funding_at,
                "text": _duration(profile.first_funding_at - event.timestamp),
            })

    # Order flow context.
    hour = 3600
    signal_flow = analysis._flow(window_buys)
    pre_signal = analysis.side_flow(
        bundle.context_trades, token_id,
        (window_start or (alert_at or 0)) - hour, window_start or (alert_at or 0),
        exclude_wallet=wallet,
    ) if alert_at else None
    during_signal = analysis.side_flow(
        bundle.context_trades, token_id, window_start or 0, (alert_at or 0) + 1,
        exclude_wallet=wallet,
    ) if alert_at else None
    post_signal = analysis.side_flow(
        bundle.context_trades, token_id, alert_at or 0, (alert_at or 0) + hour,
        exclude_wallet=wallet,
    ) if alert_at else None
    buckets = analysis.flow_buckets(
        bundle.context_trades,
        [t for t in bundle.context_trades if t.token_id == token_id],
        start=((window_start or 0) - 2 * hour),
        end=((alert_at or 0) + 3 * hour),
        bucket_seconds=hour,
        wallet=wallet,
    ) if alert_at else []
    same_minute = None
    if alert_at is not None:
        minute_start = alert_at // 60 * 60
        same_minute = analysis.side_flow(
            bundle.context_trades, token_id, minute_start, minute_start + 60, exclude_wallet=wallet
        )
    top_before = []
    if alert_at is not None:
        top = analysis.side_flow(
            bundle.context_trades, token_id, (alert_at - 3 * hour), alert_at, exclude_wallet=wallet
        )
        top_before = top["top_buy_wallets"]

    # Other large same-side buyers in the lookback before the signal (excluding target wallet).
    lookback_seconds = int(bundle.article.get("prior_lookback_hours", 24) * 3600)
    prior_buyers: list[dict[str, Any]] = []
    if alert_at is not None:
        rows = [
            t for t in bundle.context_trades
            if t.token_id == token_id and t.side == "BUY" and t.wallet != wallet
            and alert_at - lookback_seconds <= t.timestamp < (window_start or alert_at)
        ]
        grouped: dict[str, dict[str, Any]] = {}
        for t in rows:
            row = grouped.setdefault(t.wallet, {
                "wallet": t.wallet, "name": t.name, "notional": Decimal("0"),
                "shares": Decimal("0"), "fills": 0, "first_at": t.timestamp, "last_at": t.timestamp,
                "max_price": t.price, "min_price": t.price,
            })
            row["notional"] += t.notional
            row["shares"] += t.size
            row["fills"] += 1
            row["first_at"] = min(row["first_at"], t.timestamp)
            row["last_at"] = max(row["last_at"], t.timestamp)
            row["max_price"] = max(row["max_price"], t.price)
            row["min_price"] = min(row["min_price"], t.price)
        prior_buyers = sorted(grouped.values(), key=lambda r: r["notional"], reverse=True)[:5]
        for row in prior_buyers:
            row["vwap"] = float(row["notional"] / row["shares"]) if row["shares"] else None
            row["notional"] = float(row["notional"])
            row["shares"] = float(row["shares"])
            row["max_price"] = float(row["max_price"])
            row["min_price"] = float(row["min_price"])

    # Price around the signal.
    price_marks: list[dict[str, Any]] = []
    if alert_at is not None:
        ordered = sorted(bundle.prices, key=lambda p: p.timestamp)
        for label, ts in (
            ("信号前 1 小时", alert_at - hour),
            ("信号开始", window_start or alert_at),
            ("信号结束", alert_at),
            ("信号后 1 小时", alert_at + hour),
        ):
            point = analysis.price_at(ordered, ts)
            if point is not None:
                price_marks.append({"label": label, "at": ts, "at_utc": iso_utc(ts),
                                    "price": float(point.price), "price_timestamp": point.timestamp})
        # Largest moves within [window_start - 2h, alert_at + 3h].
        moves = analysis.price_moves(
            ordered, (window_start or alert_at) - 2 * hour, alert_at + 3 * hour, limit=8
        )
    else:
        moves = []
    post_window_prices = [
        {"timestamp": g["timestamp"], "timestamp_utc": g["timestamp_utc"], "kind": g["kind"],
         "price": float(analysis.price_at(bundle.prices, g["timestamp"]).price)}
        for g in event_gaps
        if analysis.price_at(bundle.prices, g["timestamp"]) is not None
    ]
    # Chart series: enough context before the signal and after it (includes the
    # press release / clarification moves) without shipping the whole history.
    price_series_data: list[dict[str, Any]] = []
    if alert_at is not None:
        series = analysis.price_series(
            bundle.prices, (window_start or alert_at) - 4 * hour, alert_at + 12 * hour
        )
        if len(series) > 320:
            step = len(series) / 300
            sampled = [series[int(i * step)] for i in range(300)]
            if sampled[-1]["timestamp"] != series[-1]["timestamp"]:
                sampled.append(series[-1])
            series = sampled
        price_series_data = series

    # P&L.
    pnl = compute_pnl(
        trades=bundle.wallet_trades,
        wallet=wallet,
        condition_id=market.condition_id,
        token_id=token_id,
        activity=bundle.activity,
        positions=bundle.positions,
        prices=bundle.prices,
        marks=bundle.marks,
    )

    # Funding shape.
    funding = bundle.funding
    mints = [hop for hop in (funding.hops if funding else []) if hop.kind in {"deposit", "mint"}]
    deposit_hops = [hop for hop in (funding.hops if funding else []) if hop.kind == "deposit"]
    large_deposit_at = max((hop.timestamp for hop in deposit_hops if hop.timestamp), default=None)
    large_deposit_amount = max((hop.amount for hop in deposit_hops), default=None)

    # Liquidity absorption (live simulation + claims + subsequent flow).
    signal_notional = sum((t.notional for t in window_buys), Decimal("0")) or (
        bundle.alert.notional if bundle.alert else Decimal("0")
    )
    signal_shares = sum((t.size for t in window_buys), Decimal("0")) or (
        bundle.alert.shares if bundle.alert else Decimal("0")
    )
    absorption = analysis.liquidity_absorption(
        book=bundle.book,
        signal_spend=signal_notional,
        outcome=outcome,
        article_claims=bundle.article.get("liquidity_claim"),
        context_trades=bundle.context_trades,
        signal_at=alert_at if bundle.alert else None,
        signal_shares=signal_shares,
        exclude_wallet=wallet,
        token_id=token_id,
    )

    # Theme concentration from titles (point-in-time, up to the signal).
    keywords = [k.lower() for k in bundle.article.get("theme_keywords", [])]
    theme_share = None
    if keywords:
        as_of_rows = [
            t for t in bundle.wallet_trades
            if t.wallet == wallet and (alert_at is None or t.timestamp <= alert_at)
        ]
        total = sum((t.notional for t in as_of_rows), Decimal("0"))
        themed = sum(
            (t.notional for t in as_of_rows if any(k in t.title.lower() for k in keywords)),
            Decimal("0"),
        )
        theme_share = float(themed / total) if total else None

    facts: dict[str, Any] = {
        "token_id": token_id,
        "outcome": outcome,
        "alert_at": alert_at,
        "window_start": window_start,
        "window_buys": window_buys,
        "signal_flow": signal_flow,
        "first_buy_at": first_buy_at,
        "last_buy_at": last_buy_at,
        "prior_buys": prior_buys,
        "profile": profile,
        "event_gaps": event_gaps,
        "leading_event": leading,
        "pre_notice_funding": pre_notice_funding,
        "pre_signal_flow": pre_signal,
        "during_signal_flow": during_signal,
        "post_signal_flow": post_signal,
        "flow_buckets": buckets,
        "same_minute_flow": same_minute,
        "top_before": top_before,
        "prior_buyers": prior_buyers,
        "price_marks": price_marks,
        "price_moves": moves,
        "price_series": price_series_data,
        "post_event_prices": post_window_prices,
        "pnl": pnl,
        "absorption": absorption,
        "theme_share": theme_share,
        "large_deposit_at": large_deposit_at,
        "large_deposit_amount": large_deposit_amount,
    }
    return facts


def _evidence(facts: dict[str, Any], bundle: CaseBundle) -> tuple[list[EvidenceItem], list[EvidenceItem]]:
    article = bundle.article
    thresholds = article.get("thresholds", {})
    fresh_hours = Decimal(str(thresholds.get("fresh_wallet_hours", 168)))
    profile: WalletProfile = facts["profile"]
    funding: FundingTrace | None = bundle.funding
    pnl = facts["pnl"]
    alert = bundle.alert
    suspicion: list[EvidenceItem] = []
    tempering: list[EvidenceItem] = []

    # ---------------- suspicion side ----------------
    age = profile.funding_age_hours if profile.funding_age_hours is not None else profile.observed_age_hours
    if age is not None and age <= fresh_hours:
        basis = "首笔链上 pUSD 入金" if profile.funding_age_hours is not None else "首笔已观察成交"
        suspicion.append(EvidenceItem(
            "suspicion", "fresh_wallet", "钱包极新",
            f"以{basis}计，距信号仅 {_h(age)}"
            + (f"；首笔已观察成交距信号 {_h(profile.observed_age_hours)}" if profile.observed_age_hours is not None else ""),
        ))
    if alert is not None and alert.vwap <= Decimal("0.20"):
        suspicion.append(EvidenceItem(
            "suspicion", "low_odds_contrarian", "重注低概率一侧",
            f"信号窗口买入 VWAP {alert.vwap:.4f}，对应市场隐含概率约 {alert.vwap * 100:.1f}%",
        ))
    elif alert is not None and article.get("contrarian_claim"):
        claim = article["contrarian_claim"]
        suspicion.append(EvidenceItem(
            "suspicion", "contradicts_oracle_vote", "与外部裁决倾向相反的重注",
            f"{claim}；同时本钱包在 {facts['outcome']} 方向投入 {alert.notional:,.2f} USDC（VWAP {alert.vwap:.4f}）",
        ))
    signal_flow = facts["signal_flow"]
    if signal_flow["notional"]:
        fills = signal_flow["fills"]
        suspicion.append(EvidenceItem(
            "suspicion", "burst_size", "短时集中大额买入",
            f"{fills} 笔成交合计 {signal_flow['shares']:,.2f} 份 / {signal_flow['notional']:,.2f} USDC，"
            f"集中在 {window_span_text(facts)}",
        ))
    concentration = profile.target_concentration
    if concentration is not None and concentration >= Decimal("0.5"):
        suspicion.append(EvidenceItem(
            "suspicion", "single_market_concentration", "成交高度集中于单一市场",
            f"截至信号，该钱包已观察成交额中 {concentration * 100:.1f}% 在本市场",
        ))
    theme_share = facts["theme_share"]
    if theme_share is not None and theme_share >= 0.8:
        suspicion.append(EvidenceItem(
            "suspicion", "monotheme", "主题高度集中",
            f"按标题关键词统计，{theme_share * 100:.1f}% 的已观察成交额属于同一主题（关键词 {article.get('theme_keywords')}）",
        ))
    if funding:
        deposits = [h for h in funding.hops if h.kind == "deposit"]
        if len(deposits) >= 2 and deposits[0].amount * 5 < deposits[-1].amount:
            suspicion.append(EvidenceItem(
                "suspicion", "probe_then_fund", "小额试探后大额加码",
                f"先入金 {deposits[0].amount:,.2f} USDC，随后入金 {deposits[-1].amount:,.2f} USDC"
                f"（{deposits[0].timestamp_utc if hasattr(deposits[0], 'timestamp_utc') else iso_utc(deposits[0].timestamp or 0)} → "
                f"{iso_utc(deposits[-1].timestamp or 0)}）",
            ))
    leading = facts["leading_event"]
    if leading and leading["seconds_after_last_buy"] <= 3600:
        suspicion.append(EvidenceItem(
            "suspicion", "timing_tight", "买入紧贴公开消息",
            f"最后一笔买入 {leading['text_after_last_buy']}出现公开事件「{leading['title']}」"
            f"（{leading['timestamp_utc']}）",
        ))
    for entry in facts["pre_notice_funding"]:
        minutes = entry["seconds_before"] / 60
        suspicion.append(EvidenceItem(
            "suspicion", "pre_notice_funding", "公开通知前已入金",
            f"首笔链上入金（{iso_utc(entry['first_funding_at'])}）早于「{entry['event']}」"
            f"（{iso_utc(entry['event_at'])}）{entry['seconds_before']} 秒（约 {minutes:.1f} 分钟）",
        ))
    if profile.signer and profile.proxy_kind == "minimal_proxy":
        if profile.signer_tx_count == 0:
            suspicion.append(EvidenceItem(
                "suspicion", "signer_zero_tx", "签名 EOA 零交易、资金来源不可由 EOA 直接解释",
                f"代理钱包 {profile.wallet} 的签名地址 {profile.signer} 交易数为 0"
                f"（余额 {profile.signer_balance_wei or 0} wei，无代码），gas 由 Polymarket relayer 代付；"
                "资金来源只能沿代理钱包的 pUSD 铸造路径追查",
            ))
        else:
            suspicion.append(EvidenceItem(
                "suspicion", "proxy_signer", "代理钱包结构",
                f"代理钱包 {profile.wallet}（{profile.proxy_kind}）的签名 EOA 为 {profile.signer}，"
                f"该 EOA 已发出 {profile.signer_tx_count} 笔交易",
            ))
    if funding and funding.relay_used:
        tron_hops = [h for h in funding.hops if h.chain == "Tron" and h.kind == "transfer"]
        bridge_hop = next((h for h in funding.hops if h.chain == "Relay"), None)
        if tron_hops:
            source = tron_hops[0].from_address
            target_tx = tron_hops[0].tx_hash
            delivered = next(
                (h for h in funding.hops if h.kind == "deposit" and h.timestamp), None
            )
            delta = ""
            if delivered and delivered.timestamp and tron_hops[0].timestamp:
                delta = f"，Tron 转出到 Polygon 交付仅 {delivered.timestamp - tron_hops[0].timestamp} 秒"
            suspicion.append(EvidenceItem(
                "suspicion", "cross_chain_tron_relay", "跨链资金路径：Tron → Relay → Polygon",
                f"入金来自 Tron 地址 {source}（{tron_hops[0].amount:,.2f} {tron_hops[0].asset}）"
                f"{delta}"
                + (f"；{bridge_hop.note}" if bridge_hop and bridge_hop.note else ""),
            ))
            # Does the Tron source look like a pass-through wallet? Pair each
            # outbound transfer with an equal-amount inbound transfer just before it.
            tron_evidence = (bundle.chain or {}).get("tron") or {}
            out_rows = [r for r in tron_evidence.get("transfers") or [] if r.get("from") == source]
            in_rows = [r for r in tron_evidence.get("transfers") or [] if r.get("to") == source]
            pairs: list[tuple[dict[str, Any], dict[str, Any], int]] = []
            used: set[int] = set()
            for out in sorted(out_rows, key=lambda r: r.get("timestamp") or 0):
                out_amount = Decimal(str(out.get("amount") or "0"))
                candidates = [
                    (i, row) for i, row in enumerate(in_rows)
                    if i not in used
                    and Decimal(str(row.get("amount") or "0")) == out_amount
                    and 0 <= (out.get("timestamp") or 0) - (row.get("timestamp") or 0) <= 600
                ]
                if candidates:
                    i, row = max(candidates, key=lambda pair: pair[1].get("timestamp") or 0)
                    used.add(i)
                    pairs.append((row, out, int(out["timestamp"]) - int(row["timestamp"])))
            if pairs:
                kinds = "、".join(
                    f"{Decimal(str(out['amount'])):,.2f} USDT（转入后 {gap} 秒转出）" for _, out, gap in pairs
                )
                complete = len(pairs) == len(out_rows)
                suspicion.append(EvidenceItem(
                    "suspicion", "tron_passthrough",
                    "Tron 源地址呈过账特征" + ("（每笔转出均有等额前置转入）" if complete else ""),
                    f"源地址 {source} 在观察窗口内 {len(pairs)}/{len(out_rows)} 笔转出在 10 分钟内收到完全相同金额的转入："
                    f"{kinds}；资金来源与用途在 Tron 侧仅一步之隔",
                ))
    if article.get("background_suspicion"):
        for entry in article["background_suspicion"]:
            suspicion.append(EvidenceItem("suspicion", entry.get("code", "case_context"), entry["title"], entry["detail"]))

    # ---------------- tempering side ----------------
    if profile.observed_age_hours is not None and profile.observed_age_hours > Decimal("24"):
        prior = facts["prior_buys"]
        if prior:
            tempering.append(EvidenceItem(
                "tempering", "prior_small_buys", "并非空降新号：此前已在同市场小额建仓",
                f"首笔已观察成交在信号前 {_h(profile.observed_age_hours)}；信号前已在本市场买入 {len(prior)} 笔、"
                f"合计 {sum((t.notional for t in prior), Decimal('0')):,.2f} USDC，"
                "更像持续建仓而非一次性精准下注",
            ))
        else:
            tempering.append(EvidenceItem(
                "tempering", "not_brand_new", "钱包并非全新",
                f"首笔已观察成交距信号 {_h(profile.observed_age_hours)}",
            ))
    prior_buyers = facts["prior_buyers"]
    lookback_hours = bundle.article.get("prior_lookback_hours", 24)
    if prior_buyers:
        top = prior_buyers[0]
        if top["notional"] >= 5000:
            display = top["name"] if top["name"] and not top["name"].lower().startswith("0x") else "(无名)"
            others = "；".join(
                f"{'、'.join((row['name'] if row['name'] and not row['name'].lower().startswith('0x') else '(无名)', row['wallet'][:12] + '…'))}"
                f" {row['notional']:,.0f} USDC @ {row['vwap']:.4f}"
                for row in prior_buyers[1:3]
            )
            tempering.append(EvidenceItem(
                "tempering", "prior_same_side_buyers", "信号前已有其他大额同向买家",
                f"{display} {top['wallet']} 在信号前 {lookback_hours} 小时内买入本方向 "
                f"{top['notional']:,.2f} USDC（{top['fills']} 笔，VWAP {top['vwap']:.4f}，"
                f"{iso_utc(top['first_at'])}）"
                + (f"；其次：{others}" if others else ""),
            ))
    pre = facts["pre_signal_flow"]
    if pre and pre["buys"]["fills"] >= 5:
        tempering.append(EvidenceItem(
            "tempering", "market_already_priced", "信号前市场已有大量同方向成交",
            f"信号前 1 小时，除目标钱包外市场已有 {pre['buys']['fills']} 笔 / {pre['buys']['wallets']} 个钱包买入 "
            f"{facts['outcome']}，合计 {pre['buys']['notional']:,.2f} USDC，VWAP {pre['buys']['vwap']:.4f}",
        ))
    if facts["price_marks"]:
        first_mark = facts["price_marks"][0]
        if first_mark["price"] >= 0.30:
            tempering.append(EvidenceItem(
                "tempering", "not_low_odds", "买入价并非极端低概率",
                f"{first_mark['label']}（{first_mark['at_utc']}）该方向价格已为 {first_mark['price']:.4f}，"
                "说明市场此前已部分定价该方向",
            ))
    notice_events = [e for e in bundle.events if e.kind == "notice"]
    if notice_events and facts["last_buy_at"] is not None:
        late = [e for e in notice_events if e.timestamp <= facts["last_buy_at"]]
        for event in late:
            after_notice = sum((t.notional for t in facts["window_buys"] if t.timestamp >= event.timestamp), Decimal("0"))
            after_notice_shares = sum((t.size for t in facts["window_buys"] if t.timestamp >= event.timestamp), Decimal("0"))
            share_text = ""
            if signal_flow["notional"]:
                share_text = (
                    f"；信号窗口 {signal_flow['notional']:,.2f} USDC 中有 {after_notice:,.2f} USDC"
                    f"（{after_notice / Decimal(str(signal_flow['notional'])) * 100:.1f}%，{after_notice_shares:,.2f} 份）在通知后买入"
                )
            tempering.append(EvidenceItem(
                "tempering", "post_notice_actions", "主要建仓发生在公开通知之后",
                f"「{event.title}」发布于 {iso_utc(event.timestamp)}；最后一笔买入在 "
                f"{iso_utc(facts['last_buy_at'])}，距通知发布 {_duration(facts['last_buy_at'] - event.timestamp)}"
                f"{share_text}；其间任何交易者都可按公开信息操作",
            ))
    same_minute = facts["same_minute_flow"]
    if same_minute and same_minute["buys"]["fills"] >= 3 and same_minute["buys"]["notional"] >= 1000:
        buys = same_minute["buys"]
        other_side_note = ""
        other_token = None
        for token in bundle.market.token_ids:
            if token != facts["token_id"]:
                other_token = token
        if other_token:
            opposite = analysis.side_flow(bundle.context_trades, other_token, same_minute["window"][0], same_minute["window"][1])
            if opposite["buys"]["notional"] > 1000:
                other_side_note = (
                    f"；同一分钟反向结果也有 {opposite['buys']['fills']} 笔买入 / {opposite['buys']['notional']:,.2f} USDC "
                    f"（{opposite['buys']['wallets']} 个钱包）"
                )
        tempering.append(EvidenceItem(
            "tempering", "same_minute_buyers", "信号同分钟还有其他大额买家",
            f"目标钱包最后一次成交所在分钟，其它钱包在相同方向买入 {buys['fills']} 笔 / "
            f"{buys['notional']:,.2f} USDC（{buys['wallets']} 个钱包）{other_side_note}",
        ))
    post = facts["post_signal_flow"]
    if post and post["sells"]["fills"] > 0 and post["sells"]["notional"] >= 1000:
        tempering.append(EvidenceItem(
            "tempering", "post_signal_sellers", "信号后同方向出现大量卖出",
            f"信号后 1 小时，其他钱包卖出 {post['sells']['fills']} 笔 / {post['sells']['shares']:,.2f} 份 / "
            f"{post['sells']['notional']:,.2f} USDC（{post['sells']['wallets']} 个钱包），说明同一价位存在大量对手盘",
        ))
    if article.get("background_tempering"):
        for entry in article["background_tempering"]:
            tempering.append(EvidenceItem("tempering", entry.get("code", "case_context"), entry["title"], entry["detail"]))
    if funding and funding.origin_summary:
        tempering.append(EvidenceItem(
            "tempering", "funding_not_identity", "链上资金路径不能证明身份关联",
            f"追踪结果：{funding.origin_summary}。Relay 是公开跨链桥、Tron 是常见 USDT 网络；"
            "本系统没有发现（也无法从公开数据证明）该路径与 Polymarket 员工或 UMA 投票人的链上关联",
        ))
    tempering.append(EvidenceItem(
        "tempering", "not_proof", "规则信号不是内幕证据",
        "以上全部为公开数据上的异常与时间相关性；内幕交易需要身份、信息传递与主观故意的证据，本系统不作此判断",
    ))
    return suspicion, tempering


def window_span_text(facts: dict[str, Any]) -> str:
    rows = facts["window_buys"]
    if not rows:
        return "未知窗口"
    start = min(t.timestamp for t in rows)
    end = max(t.timestamp for t in rows)
    return f"{_duration(end - start).replace('后', '')}（{iso_utc(start)} → {iso_utc(end)}）"


def build_report(bundle: CaseBundle) -> ForensicReport:
    facts = compute_facts(bundle)
    suspicion, tempering = _evidence(facts, bundle)
    timeline = analysis.build_timeline(
        events=bundle.events,
        wallet_trades=[
            t for t in bundle.wallet_trades
            if t.condition_id == bundle.market.condition_id and t.token_id == facts["token_id"]
        ],
        price_points=bundle.prices,
        extra=bundle.onchain_events,
        price_token=facts["token_id"],
    )
    limitations = [
        "公开接口不提供历史订单簿快照：吸收比例只能引用外部主张或做当前盘口模拟，不能重算当时盘口",
        "公共 Polygon RPC 无历史归档状态：无法查询代理合约部署区块与部署时间；“钱包年龄”以首笔链上入金/首笔已观察成交为准",
        "Polymarket 市场页的澄清通知、UMA 投票实时快照等不是公开 API 可追溯数据，作为带来源的外部时间线事件记录，并与本系统重算值分栏展示",
        "钱包历史来自 Data API v2 /trades（taker_only=false，含 maker/taker），若 API 漏记或分页未拉全则以 history_complete 标记",
        "本报告是公开数据上的异常与时间相关性梳理，不构成内幕交易、欺诈或身份判断，也不构成投资建议",
    ]
    sources = [
        {"name": "Polymarket Data API v2 /trades", "url": "https://data-api.polymarket.com/v2/trades"},
        {"name": "Polymarket Data API v2 /prices-history", "url": "https://data-api.polymarket.com/v2/prices-history"},
        {"name": "Polymarket Data API v2 /activity & /positions", "url": "https://data-api.polymarket.com/v2/activity"},
        {"name": "Polymarket Gamma API", "url": "https://gamma-api.polymarket.com/markets"},
        {"name": "Polymarket CLOB /book", "url": "https://clob.polymarket.com/book"},
        {"name": "Polygon RPC (publicnode / drpc / 1rpc)", "url": "https://polygonscan.com/address/" + bundle.wallet},
        {"name": "Relay status API", "url": "https://api.relay.link/intents/status/v3"},
        {"name": "TronGrid / Tronscan", "url": "https://tronscan.org"},
        {"name": "UMA Voting v2 subgraph (Goldsky)", "url": "https://vote.uma.xyz"},
    ]
    sources.extend(bundle.article.get("sources", []))
    generated_at = bundle.generated_at or datetime.now(UTC).isoformat().replace("+00:00", "Z")
    meta = {
        "wallet": bundle.wallet,
        "token_id": facts["token_id"],
        "outcome": facts["outcome"],
        "history_complete": bundle.history_complete,
        "context_complete": bundle.context_complete,
        "context_trades": len(bundle.context_trades),
        "alert_at": facts["alert_at"],
        "alert_at_utc": iso_utc(facts["alert_at"]) if facts["alert_at"] else None,
        "event_gaps": facts["event_gaps"],
        "leading_event": facts["leading_event"],
        "pre_notice_funding": facts["pre_notice_funding"],
        "price_marks": facts["price_marks"],
        "price_moves": facts["price_moves"],
        "price_series": facts["price_series"],
        "signal_window": [facts["window_start"], facts["alert_at"]] if facts["alert_at"] is not None else None,
        "post_event_prices": facts["post_event_prices"],
        "prior_buyers": facts["prior_buyers"],
        "prior_buys_count": len(facts["prior_buys"]),
        "prior_buys_notional": float(sum((t.notional for t in facts["prior_buys"]), Decimal("0"))),
        "theme_share": facts["theme_share"],
        "same_minute_flow": facts["same_minute_flow"],
        "article_claims": bundle.article.get("claims", []),
        "article_facts": bundle.article.get("facts", {}),
        "background": bundle.article.get("background", []),
        "platform_status": bundle.article.get("platform_status"),
        "case_notes": bundle.article.get("notes", []),
        "market_breakdown": market_breakdown(bundle.wallet_trades, bundle.wallet),
        "activity_counts": activity_counts(bundle.activity),
        "profile_markets_before_signal": market_breakdown(
            bundle.wallet_trades, bundle.wallet, until=facts["alert_at"]
        ) if facts["alert_at"] is not None else [],
        "window_fills": [
            {
                "timestamp": t.timestamp, "timestamp_utc": iso_utc(t.timestamp), "side": t.side,
                "shares": float(t.size), "price": float(t.price), "notional": float(t.notional),
                "tx_hash": t.transaction_hash, "outcome": t.outcome,
            }
            for t in sorted(facts["window_buys"], key=lambda t: t.timestamp)
        ],
        "book_available": bundle.book is not None,
        "article_url": bundle.article.get("article_url"),
    }
    order_flow = {
        "signal_window": facts["signal_flow"],
        "pre_signal_hour": facts["pre_signal_flow"],
        "during_signal_window": facts["during_signal_flow"],
        "post_signal_hour": facts["post_signal_flow"],
        "same_minute": facts["same_minute_flow"],
        "hourly_buckets": facts["flow_buckets"],
        "top_buy_wallets_before_signal": facts["top_before"],
        "prior_large_buyers_24h": facts["prior_buyers"],
    }
    return ForensicReport(
        case_id=bundle.case_id,
        title=bundle.title,
        generated_at=generated_at,
        market=bundle.market,
        alert=bundle.alert,
        profile=facts["profile"],
        funding=bundle.funding,
        order_flow=order_flow,
        liquidity=facts["absorption"],
        timeline=timeline,
        suspicion=suspicion,
        tempering=tempering,
        pnl=facts["pnl"],
        limitations=limitations,
        sources=sources,
        meta=meta,
    )


def compare_claims(claims: list[dict[str, Any]], observed: dict[str, Any]) -> list[dict[str, Any]]:
    """Attach observed values to article claims: status in match/close/differs/unverified."""
    checked: list[dict[str, Any]] = []
    for claim in claims:
        item = dict(claim)
        key = claim.get("observed_key")
        if key and key in observed:
            item["observed"] = observed[key]
        if "status" not in item:
            item["status"] = "unverified" if item.get("observed") in (None, "", "—") else "info"
        checked.append(item)
    return checked
