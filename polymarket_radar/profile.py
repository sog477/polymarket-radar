"""Wallet profiling from observed trades, activity, positions and chain metadata."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .models import Trade, WalletProfile


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def activity_counts(activity: list[dict[str, Any]] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in activity or []:
        kind = str(row.get("type") or "UNKNOWN").upper()
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items()))


def redemption_rows(activity: list[dict[str, Any]] | None, condition_id: str) -> list[dict[str, Any]]:
    rows = [
        row for row in (activity or [])
        if str(row.get("type") or "").upper() == "REDEEM"
        and str(row.get("condition_id") or "").lower() == condition_id.lower()
    ]
    return sorted(rows, key=lambda row: int(row.get("timestamp") or 0))


def wallet_turnover(trades: list[Trade], wallet: str, *, until: int | None = None) -> dict[str, Any]:
    """Observed turnover of one wallet: totals, per-market split, first/last trade.

    ``until`` restricts to fills with ``timestamp <= until`` (point-in-time view).
    """
    wallet = wallet.lower()
    mine = [t for t in trades if t.wallet == wallet and (until is None or t.timestamp <= until)]
    total = sum((t.notional for t in mine), Decimal("0"))
    by_market: dict[str, Decimal] = {}
    titles: dict[str, str] = {}
    for t in mine:
        by_market[t.condition_id] = by_market.get(t.condition_id, Decimal("0")) + t.notional
        titles.setdefault(t.condition_id, t.title)
    return {
        "trade_count": len(mine),
        "first_trade_at": min((t.timestamp for t in mine), default=None),
        "last_trade_at": max((t.timestamp for t in mine), default=None),
        "total_turnover": total,
        "market_count": len(by_market),
        "turnover_by_market": by_market,
        "titles": titles,
    }


def profile_wallet(
    trades: list[Trade],
    wallet: str,
    condition_id: str,
    *,
    signal_at: int,
    history_complete: bool = True,
    chain: dict[str, Any] | None = None,
    activity: list[dict[str, Any]] | None = None,
    positions: list[dict[str, Any]] | None = None,
    position_value: Decimal | None = None,
) -> WalletProfile:
    """Build a WalletProfile as of ``signal_at`` using only observed evidence.

    ``observed_age_hours`` is measured from the first observed trade; it is not
    contract birth. ``funding_age_hours`` uses the first on-chain pUSD inflow
    (earliest observed funding) and is None when chain evidence is absent.
    """
    wallet = wallet.lower()
    condition_id = condition_id.lower()
    chain = chain or {}
    cutoff = signal_at if signal_at and signal_at > 0 else None
    summary = wallet_turnover(trades, wallet, until=cutoff)
    total = summary["total_turnover"]
    target_total = summary["turnover_by_market"].get(condition_id, Decimal("0"))
    concentration = target_total / total if history_complete and total > 0 else None
    first_trade_at = summary["first_trade_at"]
    observed_age = (
        Decimal(signal_at - first_trade_at) / Decimal("3600")
        if history_complete and first_trade_at is not None and signal_at >= first_trade_at
        else None
    )
    inflows = chain.get("pusd_inflows") or chain.get("inflows") or []
    inflow_times = [int(x["timestamp"]) for x in inflows if x.get("timestamp") is not None]
    first_funding_at = min(inflow_times) if inflow_times else None
    funding_age = (
        Decimal(signal_at - first_funding_at) / Decimal("3600")
        if first_funding_at is not None and signal_at >= first_funding_at
        else None
    )
    name = next((t.name for t in trades if t.wallet == wallet and t.name), "")

    inspection = chain.get("inspection") or {}
    signer = chain.get("signer") or inspection.get("signer")
    kind = chain.get("kind") or inspection.get("kind") or "unknown"
    signer_tx = inspection.get("signer_tx_count")
    signer_bal = inspection.get("signer_balance_wei")
    signer_code = inspection.get("signer_has_code")
    pusd_balance = _dec(chain.get("pusd_balance"))
    if pusd_balance is None and inspection.get("pusd_balance") is not None:
        pusd_balance = _dec(inspection.get("pusd_balance"))

    target_position_size: Decimal | None = None
    target_position_value: Decimal | None = None
    realized_pnl: Decimal | None = None
    total_position_value: Decimal | None = position_value
    if positions is not None:
        total_position_value = sum((_dec(p.get("current_value")) or Decimal("0") for p in positions), Decimal("0"))
        realized_pnl = sum((_dec(p.get("realized_pnl")) or Decimal("0") for p in positions), Decimal("0"))
        for row in positions:
            if str(row.get("condition_id") or "").lower() == condition_id:
                target_position_size = _dec(row.get("current_size"))
                target_position_value = _dec(row.get("current_value"))
                break

    return WalletProfile(
        wallet=wallet,
        name=name,
        proxy_kind=str(kind),
        signer=signer,
        signer_tx_count=int(signer_tx) if signer_tx is not None else None,
        signer_balance_wei=int(signer_bal) if signer_bal is not None else None,
        signer_has_code=signer_code,
        proxy_created_at=chain.get("proxy_created_at"),
        first_trade_at=first_trade_at,
        first_funding_at=first_funding_at,
        observed_age_hours=observed_age,
        funding_age_hours=funding_age,
        total_turnover=total,
        target_turnover=target_total,
        target_concentration=concentration,
        market_count=summary["market_count"],
        trade_count=summary["trade_count"],
        pusd_balance=pusd_balance,
        position_value=total_position_value,
        target_position_size=target_position_size,
        target_position_value=target_position_value,
        realized_pnl=realized_pnl,
    )


def market_breakdown(trades: list[Trade], wallet: str, *, until: int | None = None) -> list[dict[str, Any]]:
    """Per-market observed turnover for one wallet (sorted largest first)."""
    wallet = wallet.lower()
    grouped: dict[str, dict[str, Any]] = {}
    for t in trades:
        if t.wallet != wallet or (until is not None and t.timestamp > until):
            continue
        row = grouped.setdefault(
            t.condition_id,
            {"condition_id": t.condition_id, "title": t.title, "slug": t.slug,
             "notional": Decimal("0"), "shares": Decimal("0"), "fills": 0},
        )
        row["notional"] += t.notional
        row["shares"] += t.size
        row["fills"] += 1
    rows = sorted(grouped.values(), key=lambda r: r["notional"], reverse=True)
    total = sum((r["notional"] for r in rows), Decimal("0"))
    for row in rows:
        row["share"] = float(row["notional"] / total) if total else 0.0
        row["notional"] = float(row["notional"])
        row["shares"] = float(row["shares"])
    return rows
