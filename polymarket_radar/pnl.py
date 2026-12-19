"""Latent vs realized P&L for one wallet in one outcome token.

Everything is computed from observed fills, redemption activity and price marks;
the sources of each number are spelled out in the returned dictionary.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .models import PricePoint, Trade


def price_at(prices: list[PricePoint], timestamp: int) -> PricePoint | None:
    """Last price point at or before ``timestamp`` (None if none precedes it)."""
    best: PricePoint | None = None
    for point in prices:
        if point.timestamp <= timestamp:
            best = point
        else:
            break
    return best


def compute_pnl(
    *,
    trades: list[Trade],
    wallet: str,
    condition_id: str,
    token_id: str,
    activity: list[dict[str, Any]] | None = None,
    positions: list[dict[str, Any]] | None = None,
    prices: list[PricePoint] | None = None,
    marks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    wallet = wallet.lower()
    token_id = str(token_id)
    condition_id = condition_id.lower()
    buys = [t for t in trades if t.wallet == wallet and t.condition_id == condition_id
            and t.token_id == token_id and t.side == "BUY"]
    sells = [t for t in trades if t.wallet == wallet and t.condition_id == condition_id
             and t.token_id == token_id and t.side == "SELL"]
    buy_shares = sum((t.size for t in buys), Decimal("0"))
    buy_cost = sum((t.notional for t in buys), Decimal("0"))
    sell_shares = sum((t.size for t in sells), Decimal("0"))
    sell_proceeds = sum((t.notional for t in sells), Decimal("0"))
    avg_cost = buy_cost / buy_shares if buy_shares else Decimal("0")

    redemptions = [
        row for row in (activity or [])
        if str(row.get("type") or "").upper() == "REDEEM"
        and str(row.get("condition_id") or "").lower() == condition_id
        and str(row.get("token_id") or token_id) == token_id
    ]
    redeemed_shares = sum((Decimal(str(row.get("size") or 0)) for row in redemptions), Decimal("0"))
    redeemed_value = sum((Decimal(str(row.get("usdc_size") or 0)) for row in redemptions), Decimal("0"))
    redeemed_ts = [int(row["timestamp"]) for row in redemptions if row.get("timestamp")]

    sold_cost = sell_shares * avg_cost
    redeemed_cost = min(redeemed_shares, max(buy_shares - sell_shares, Decimal("0"))) * avg_cost
    realized = sell_proceeds + redeemed_value - sold_cost - redeemed_cost
    remaining = max(buy_shares - sell_shares - redeemed_shares, Decimal("0"))
    remaining_cost = remaining * avg_cost

    api_row = None
    for row in positions or []:
        if str(row.get("condition_id") or "").lower() == condition_id and str(row.get("token_id")) == token_id:
            api_row = row
            break
    mark_price: Decimal | None = None
    if api_row is not None and api_row.get("current_price") is not None:
        mark_price = Decimal(str(api_row["current_price"]))
    mark_value = remaining * mark_price if mark_price is not None else None
    unrealized = mark_value - remaining_cost if mark_value is not None else None

    latent_marks: list[dict[str, Any]] = []
    ordered_prices = sorted(prices or [], key=lambda p: p.timestamp)
    for mark in marks or []:
        ts = int(mark["timestamp"])
        point = price_at(ordered_prices, ts)
        if point is None:
            continue
        shares_held = Decimal(str(mark.get("shares", buy_shares)))
        mark_cost = Decimal(str(mark["avg_cost"])) if mark.get("avg_cost") is not None else avg_cost
        value = shares_held * point.price
        cost = shares_held * mark_cost
        latent_marks.append({
            "label": mark.get("label", ""),
            "timestamp": ts,
            "price": float(point.price),
            "price_timestamp": point.timestamp,
            "shares": float(shares_held),
            "avg_cost": float(mark_cost),
            "value_usdc": float(value),
            "cost_usdc": float(cost),
            "pnl_usdc": float(value - cost),
            "pnl_pct": float((value - cost) / cost * 100) if cost else None,
            "basis": "price_history",
        })

    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "token_id": token_id,
        "buy_fills": len(buys),
        "buy_shares": float(buy_shares),
        "buy_cost_usdc": float(buy_cost),
        "avg_cost": float(avg_cost),
        "sell_fills": len(sells),
        "sell_shares": float(sell_shares),
        "sell_proceeds_usdc": float(sell_proceeds),
        "sell_vwap": float(sell_proceeds / sell_shares) if sell_shares else None,
        "first_sell_at": min((t.timestamp for t in sells), default=None),
        "last_sell_at": max((t.timestamp for t in sells), default=None),
        "redeemed_shares": float(redeemed_shares),
        "redeemed_value_usdc": float(redeemed_value),
        "redeemed_at": min(redeemed_ts) if redeemed_ts else None,
        "remaining_shares": float(remaining),
        "remaining_cost_usdc": float(remaining_cost),
        "realized_pnl_usdc": float(realized),
        "mark_price": None if mark_price is None else float(mark_price),
        "mark_value_usdc": None if mark_value is None else float(mark_value),
        "unrealized_pnl_usdc": None if unrealized is None else float(unrealized),
        "api_position": None if api_row is None else {
            "current_size": api_row.get("current_size"),
            "current_price": api_row.get("current_price"),
            "current_value": api_row.get("current_value"),
            "total_cost_usdc": api_row.get("total_cost_usdc"),
            "realized_pnl": api_row.get("realized_pnl"),
            "unrealized_pnl": api_row.get("unrealized_pnl"),
            "avg_price": api_row.get("avg_price"),
        },
        "latent_marks": latent_marks,
        "notes": [
            "已实现盈亏 = 卖出所得 + 赎回所得 − 已卖出/已赎回份额的移动平均成本",
            "未实现盈亏 = 剩余份额 × 当前标记价 − 剩余份额成本（无持仓接口数据时为 None）",
            "latent_marks 用价格历史在给定时间点的最近价对全部买入份额做盯市，不含卖出/赎回",
        ],
    }
