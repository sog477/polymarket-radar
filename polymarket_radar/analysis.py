"""Market-wide order flow, price moves, liquidity absorption and timeline correlation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .models import Market, OrderBook, PricePoint, TimelineEvent, Trade, iso_utc

ONE_HOUR = 3600


def _shares(trades: list[Trade]) -> Decimal:
    return sum((t.size for t in trades), Decimal("0"))


def _notional(trades: list[Trade]) -> Decimal:
    return sum((t.notional for t in trades), Decimal("0"))


def _vwap(trades: list[Trade]) -> Decimal | None:
    shares = _shares(trades)
    return _notional(trades) / shares if shares else None


def _flow(rows: list[Trade]) -> dict[str, Any]:
    return {
        "fills": len(rows),
        "wallets": len({t.wallet for t in rows}),
        "shares": float(_shares(rows)),
        "notional": float(_notional(rows)),
        "vwap": None if _vwap(rows) is None else float(_vwap(rows)),
    }


def side_flow(trades: list[Trade], token_id: str, start: int, end: int,
              *, exclude_wallet: str | None = None) -> dict[str, Any]:
    rows = [t for t in trades if t.token_id == token_id and start <= t.timestamp < end]
    if exclude_wallet:
        rows = [t for t in rows if t.wallet != exclude_wallet.lower()]
    buys = [t for t in rows if t.side == "BUY"]
    sells = [t for t in rows if t.side == "SELL"]
    top = sorted(buys, key=lambda t: t.notional, reverse=True)[:5]
    return {
        "window": [start, end],
        "window_utc": [iso_utc(start), iso_utc(end)],
        "buys": _flow(buys),
        "sells": _flow(sells),
        "top_buy_wallets": [
            {"wallet": t.wallet, "name": t.name, "notional": float(t.notional),
             "shares": float(t.size), "price": float(t.price), "timestamp": t.timestamp,
             "tx_hash": t.transaction_hash}
            for t in top
        ],
    }


def flow_buckets(
    trades: list[Trade],
    outcome_trades: list[Trade],
    *,
    start: int,
    end: int,
    bucket_seconds: int = 3600,
    wallet: str | None = None,
) -> list[dict[str, Any]]:
    """Hourly (or custom) BUY/SELL flow for the outcome token, with optional wallet split."""
    wallet = wallet.lower() if wallet else None
    buckets: list[dict[str, Any]] = []
    cursor = start
    while cursor < end:
        stop = min(cursor + bucket_seconds, end)
        rows = [t for t in outcome_trades if cursor <= t.timestamp < stop]
        buys = [t for t in rows if t.side == "BUY"]
        sells = [t for t in rows if t.side == "SELL"]
        bucket = {
            "start": cursor,
            "end": stop,
            "start_utc": iso_utc(cursor),
            "buy": _flow(buys),
            "sell": _flow(sells),
        }
        if wallet:
            mine = [t for t in rows if t.wallet == wallet]
            bucket["wallet_buy"] = _flow([t for t in mine if t.side == "BUY"])
            bucket["wallet_sell"] = _flow([t for t in mine if t.side == "SELL"])
        buckets.append(bucket)
        cursor = stop
    return buckets


def price_moves(prices: list[PricePoint], start: int, end: int, *, limit: int = 8,
                min_abs_change: Decimal = Decimal("0.02")) -> list[dict[str, Any]]:
    """Largest step moves (difference between consecutive recorded prices) in a window."""
    ordered = sorted(prices, key=lambda p: p.timestamp)
    moves: list[dict[str, Any]] = []
    previous: PricePoint | None = None
    for point in ordered:
        if previous is not None and start <= point.timestamp <= end:
            change = point.price - previous.price
            if abs(change) >= min_abs_change:
                moves.append({
                    "from_timestamp": previous.timestamp,
                    "to_timestamp": point.timestamp,
                    "from_utc": iso_utc(previous.timestamp),
                    "to_utc": iso_utc(point.timestamp),
                    "from_price": float(previous.price),
                    "to_price": float(point.price),
                    "abs_change": float(change),
                    "pct_change": float(change / previous.price * 100) if previous.price else None,
                })
        previous = point
    moves.sort(key=lambda m: abs(Decimal(str(m["abs_change"]))), reverse=True)
    return moves[:limit]


def price_series(prices: list[PricePoint], start: int, end: int) -> list[dict[str, Any]]:
    return [
        {"timestamp": p.timestamp, "timestamp_utc": iso_utc(p.timestamp), "price": float(p.price)}
        for p in sorted(prices, key=lambda p: p.timestamp) if start <= p.timestamp <= end
    ]


def price_at(prices: list[PricePoint], timestamp: int) -> PricePoint | None:
    """Last price point at or before ``timestamp`` (None if none precedes it)."""
    best: PricePoint | None = None
    for point in sorted(prices, key=lambda p: p.timestamp):
        if point.timestamp <= timestamp:
            best = point
        else:
            break
    return best


def liquidity_absorption(
    *,
    book: OrderBook | None,
    signal_spend: Decimal,
    outcome: str,
    article_claims: dict[str, Any] | None = None,
    context_trades: list[Trade] | None = None,
    signal_at: int | None = None,
    signal_shares: Decimal | None = None,
    exclude_wallet: str | None = None,
    horizon_seconds: int = 3600,
    token_id: str | None = None,
) -> dict[str, Any]:
    """Liquidity absorption: live book sweep simulation + honest historical gaps.

    Historical order-book depth is not available from public APIs, so the
    historical absorption can only be reported as (a) an external claim and
    (b) observed trade shares around the signal: how much of the same-side
    buying in the hour after the signal came from the target wallet itself
    versus from other wallets.
    """
    result: dict[str, Any] = {
        "outcome": outcome,
        "simulated": None,
        "article_claimed_pct": None,
        "subsequent_flow": None,
        "target_share_of_observed_buys_pct": None,
        "caveats": [
            "公开接口没有历史订单簿快照：无法用当时盘口重算“吸收了 x% 卖单流动性”；"
            "当时的吸收比例只能引用外部来源，或用当前盘口模拟与事后成交占比做旁证",
            "simulated 为当前 CLOB 盘口的假设性扫单模拟（按给定金额吃卖盘），不代表信号发生时的盘口",
        ],
    }
    if book is not None:
        result["simulated"] = {
            "book_summary": book.summary(),
            "sweep": book.buy_absorption(signal_spend),
        }
    if article_claims:
        result["article_claimed_pct"] = article_claims.get("absorbed_pct")
        if article_claims.get("source"):
            result["article_claim_source"] = article_claims["source"]
        if article_claims.get("note"):
            result["article_claim_note"] = article_claims["note"]
    if context_trades and signal_at is not None:
        exclude = exclude_wallet.lower() if exclude_wallet else None
        rows = [
            t for t in context_trades
            if signal_at < t.timestamp <= signal_at + horizon_seconds
            and (token_id is None or t.token_id == token_id)
            and (exclude is None or t.wallet != exclude)
        ]
        buys = [t for t in rows if t.side == "BUY"]
        sells = [t for t in rows if t.side == "SELL"]
        follow_shares = _shares(buys)
        result["subsequent_flow"] = {
            "window": [signal_at, signal_at + horizon_seconds],
            "window_utc": [iso_utc(signal_at), iso_utc(signal_at + horizon_seconds)],
            "buys": _flow(buys),
            "sells": _flow(sells),
            "note": (
                f"信号结束后 {horizon_seconds // 60} 分钟内其他钱包在相同结果的买入与卖出（已剔除目标钱包）；"
                "反映事后跟随/对手盘规模，不是盘口吸收比例的替代品"
            ),
        }
        if signal_shares is not None and signal_shares > 0:
            total = signal_shares + follow_shares
            result["target_share_of_observed_buys_pct"] = float(signal_shares / total * 100)
    return result


def build_timeline(
    *,
    events: list[TimelineEvent],
    wallet_trades: list[Trade],
    price_points: list[PricePoint],
    extra: list[TimelineEvent] | None = None,
    price_token: str | None = None,
) -> list[TimelineEvent]:
    """Merge curated external events with wallet fills and on-chain/price markers."""
    merged: list[TimelineEvent] = list(events) + list(extra or [])
    for t in wallet_trades:
        action = "买入" if t.side == "BUY" else "卖出"
        merged.append(TimelineEvent(
            timestamp=t.timestamp,
            kind="wallet_fill",
            title=f"钱包{action} {t.size:,.4f} 份 @ {t.price:.4f}（{t.notional:,.2f} USDC）",
            detail=f"tx {t.transaction_hash}",
            source="Polymarket Data API v2 /trades",
            url=f"https://polygonscan.com/tx/{t.transaction_hash}",
        ))
    if price_token and price_points:
        ordered = sorted(price_points, key=lambda p: p.timestamp)
        previous = None
        for point in ordered:
            if previous is not None and abs(point.price - previous.price) >= Decimal("0.05"):
                merged.append(TimelineEvent(
                    timestamp=point.timestamp,
                    kind="price_move",
                    title=f"价格 {previous.price:.4f} → {point.price:.4f}",
                    detail=f"5 分钟粒度价格历史（token {price_token[:12]}…）",
                    source="Polymarket Data API v2 /prices-history",
                ))
            previous = point
    merged.sort(key=lambda e: (e.timestamp, {"external": 0, "onchain": 1, "wallet_fill": 2, "price_move": 3}.get(e.kind, 4)))
    return merged


def gap_seconds(event_ts: int, reference_ts: int) -> int:
    return event_ts - reference_ts
