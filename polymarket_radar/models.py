"""Domain objects. Money uses Decimal; timestamps are UTC epoch seconds."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


def iso_utc(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat().replace("+00:00", "Z")


def jsonable(value: Any) -> Any:
    """Recursively convert Decimal/dataclass values into JSON-safe primitives."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


def _dec(value: Any, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


@dataclass(frozen=True, slots=True)
class Trade:
    wallet: str
    side: str
    token_id: str
    condition_id: str
    size: Decimal
    price: Decimal
    timestamp: int
    transaction_hash: str
    title: str = ""
    slug: str = ""
    outcome: str = ""
    name: str = ""

    @classmethod
    def from_api(cls, row: dict[str, Any]) -> "Trade":
        return cls(
            wallet=str(row["proxy_wallet"]).lower(),
            side=str(row["side"]).upper(),
            token_id=str(row["token_id"]),
            condition_id=str(row["condition_id"]).lower(),
            size=Decimal(str(row["size"])),
            price=Decimal(str(row["price"])),
            timestamp=int(row["timestamp"]),
            transaction_hash=str(row["transaction_hash"]).lower(),
            title=str(row.get("title") or ""),
            slug=str(row.get("slug") or ""),
            outcome=str(row.get("outcome") or ""),
            name=str(row.get("name") or row.get("pseudonym") or ""),
        )

    def to_row(self) -> dict[str, Any]:
        """Serialise back into the Data API v2 /trades row shape (for fixtures)."""
        return {
            "proxy_wallet": self.wallet,
            "side": self.side,
            "token_id": self.token_id,
            "condition_id": self.condition_id,
            "size": str(self.size),
            "price": str(self.price),
            "timestamp": self.timestamp,
            "transaction_hash": self.transaction_hash,
            "title": self.title,
            "slug": self.slug,
            "outcome": self.outcome,
            "name": self.name,
        }

    @property
    def notional(self) -> Decimal:
        return self.size * self.price

    @property
    def key(self) -> str:
        """Keep separate fills in one transaction; remove exact API duplicates."""
        return "|".join(
            (
                self.transaction_hash,
                self.wallet,
                self.token_id,
                self.side,
                str(self.size),
                str(self.price),
            )
        )


@dataclass(slots=True)
class Alert:
    alert_id: str
    wallet: str
    wallet_name: str
    condition_id: str
    token_id: str
    market: str
    slug: str
    outcome: str
    score: int
    trade_count: int
    shares: Decimal
    notional: Decimal
    vwap: Decimal
    concentration: Decimal | None
    observed_age_hours: Decimal | None
    history_complete: bool
    first_seen_at: int
    window_start_at: int
    first_alert_at: int
    as_of: int
    transaction_hashes: list[str]
    reasons: list[str]
    caveats: list[str]
    kind: str = "accumulation"

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        for key in ("shares", "notional", "vwap", "concentration", "observed_age_hours"):
            value = result[key]
            result[key] = None if value is None else float(value)
        for key in ("first_seen_at", "window_start_at", "first_alert_at", "as_of"):
            result[key + "_utc"] = iso_utc(result[key])
        result["market_url"] = f"https://polymarket.com/market/{self.slug}" if self.slug else None
        result["wallet_url"] = f"https://polygonscan.com/address/{self.wallet}"
        return result


@dataclass(slots=True)
class Market:
    condition_id: str
    question: str
    slug: str
    event_slug: str
    outcomes: list[str]
    token_ids: list[str]
    volume: Decimal
    liquidity: Decimal
    end_date: str
    closed: bool
    uma_status: str | None
    resolved_by: str | None
    question_id: str | None
    created_at: str
    description: str = ""
    outcome_prices: list[Decimal] = field(default_factory=list)

    @classmethod
    def from_gamma(cls, row: dict[str, Any]) -> "Market":
        events = row.get("events") or []
        event_slug = ""
        if isinstance(events, list) and events and isinstance(events[0], dict):
            event_slug = str(events[0].get("slug") or "")
        return cls(
            condition_id=str(row.get("conditionId") or "").lower(),
            question=str(row.get("question") or ""),
            slug=str(row.get("slug") or ""),
            event_slug=event_slug,
            outcomes=[str(x) for x in _list(row.get("outcomes"))],
            token_ids=[str(x) for x in _list(row.get("clobTokenIds"))],
            volume=_dec(row.get("volume")),
            liquidity=_dec(row.get("liquidity")),
            end_date=str(row.get("endDate") or ""),
            closed=bool(row.get("closed")),
            uma_status=row.get("umaResolutionStatus"),
            resolved_by=row.get("resolvedBy"),
            question_id=row.get("questionID"),
            created_at=str(row.get("createdAt") or ""),
            description=str(row.get("description") or ""),
            outcome_prices=[_dec(x) for x in _list(row.get("outcomePrices"))],
        )

    def token_for(self, outcome: str) -> str | None:
        lowered = outcome.lower()
        for name, token in zip(self.outcomes, self.token_ids):
            if name.lower() == lowered:
                return token
        return None

    def outcome_for_token(self, token_id: str) -> str | None:
        for name, token in zip(self.outcomes, self.token_ids):
            if str(token) == str(token_id):
                return name
        return None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["volume"] = float(self.volume)
        result["liquidity"] = float(self.liquidity)
        result["outcome_prices"] = [float(p) for p in self.outcome_prices]
        return result

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "Market":
        return cls(
            condition_id=str(row.get("condition_id") or "").lower(),
            question=str(row.get("question") or ""),
            slug=str(row.get("slug") or ""),
            event_slug=str(row.get("event_slug") or ""),
            outcomes=[str(x) for x in row.get("outcomes") or []],
            token_ids=[str(x) for x in row.get("token_ids") or []],
            volume=_dec(row.get("volume")),
            liquidity=_dec(row.get("liquidity")),
            end_date=str(row.get("end_date") or ""),
            closed=bool(row.get("closed")),
            uma_status=row.get("uma_status"),
            resolved_by=row.get("resolved_by"),
            question_id=row.get("question_id"),
            created_at=str(row.get("created_at") or ""),
            description=str(row.get("description") or ""),
            outcome_prices=[_dec(x) for x in row.get("outcome_prices") or []],
        )


@dataclass(slots=True)
class PricePoint:
    timestamp: int
    price: Decimal
    resolution_seconds: int = 0


@dataclass(slots=True)
class OrderBook:
    """CLOB order book snapshot. Bids sorted best-first (desc), asks best-first (asc)."""

    token_id: str
    timestamp_ms: int
    bids: list[tuple[Decimal, Decimal]]
    asks: list[tuple[Decimal, Decimal]]
    last_trade_price: Decimal | None = None
    tick_size: Decimal | None = None

    @classmethod
    def from_clob(cls, row: dict[str, Any]) -> "OrderBook":
        def levels(items: Any, reverse: bool) -> list[tuple[Decimal, Decimal]]:
            parsed = [(_dec(x.get("price")), _dec(x.get("size"))) for x in (items or [])]
            return sorted(parsed, key=lambda level: level[0], reverse=reverse)

        tick = row.get("tick_size")
        last = row.get("last_trade_price")
        return cls(
            token_id=str(row.get("asset_id") or ""),
            timestamp_ms=int(row.get("timestamp") or 0),
            bids=levels(row.get("bids"), True),
            asks=levels(row.get("asks"), False),
            last_trade_price=_dec(last) if last not in (None, "") else None,
            tick_size=_dec(tick) if tick not in (None, "") else None,
        )

    def buy_absorption(self, spend_usdc: Decimal, limit_price: Decimal | None = None) -> dict[str, Any]:
        """Walk asks from best price upward until ``spend_usdc`` is exhausted.

        If ``limit_price`` is given, only levels priced at or below it are eligible
        (a limit order cannot sweep more expensive asks).
        """
        eligible = [level for level in self.asks if limit_price is None or level[0] <= limit_price]
        total_usdc = sum((p * s for p, s in eligible), Decimal("0"))
        remaining = spend_usdc
        shares = Decimal("0")
        cost = Decimal("0")
        levels_used = 0
        for price, size in eligible:
            if remaining <= 0:
                break
            level_cost = price * size
            if level_cost <= remaining:
                shares += size
                cost += level_cost
                remaining -= level_cost
                levels_used += 1
            else:
                partial = remaining / price
                shares += partial
                cost += remaining
                remaining = Decimal("0")
                levels_used += 1
                break
        consumed_pct = (cost / total_usdc) if total_usdc > 0 else None
        return {
            "side": "BUY",
            "spend_usdc": float(spend_usdc),
            "limit_price": None if limit_price is None else float(limit_price),
            "filled_shares": float(shares),
            "cost_usdc": float(cost),
            "vwap": float(cost / shares) if shares > 0 else None,
            "unfilled_usdc": float(remaining),
            "levels_used": levels_used,
            "eligible_levels": len(eligible),
            "total_ask_usdc": float(total_usdc),
            "total_ask_shares": float(sum((s for _, s in eligible), Decimal("0"))),
            "consumed_pct_of_asks": None if consumed_pct is None else float(consumed_pct),
            "best_ask": float(self.asks[0][0]) if self.asks else None,
            "best_bid": float(self.bids[0][0]) if self.bids else None,
        }

    def summary(self) -> dict[str, Any]:
        ask_usdc = sum((p * s for p, s in self.asks), Decimal("0"))
        bid_usdc = sum((p * s for p, s in self.bids), Decimal("0"))
        return {
            "token_id": self.token_id,
            "timestamp_ms": self.timestamp_ms,
            "last_trade_price": None if self.last_trade_price is None else float(self.last_trade_price),
            "best_bid": float(self.bids[0][0]) if self.bids else None,
            "best_ask": float(self.asks[0][0]) if self.asks else None,
            "bid_levels": len(self.bids),
            "ask_levels": len(self.asks),
            "bid_usdc": float(bid_usdc),
            "ask_usdc": float(ask_usdc),
            "spread": (
                float(self.asks[0][0] - self.bids[0][0]) if self.bids and self.asks else None
            ),
        }


@dataclass(slots=True)
class WalletProfile:
    wallet: str
    name: str
    proxy_kind: str
    signer: str | None
    signer_tx_count: int | None
    signer_balance_wei: int | None
    signer_has_code: bool | None
    proxy_created_at: int | None
    first_trade_at: int | None
    first_funding_at: int | None
    observed_age_hours: Decimal | None
    funding_age_hours: Decimal | None
    total_turnover: Decimal
    target_turnover: Decimal
    target_concentration: Decimal | None
    market_count: int
    trade_count: int
    pusd_balance: Decimal | None
    position_value: Decimal | None
    target_position_size: Decimal | None
    target_position_value: Decimal | None
    realized_pnl: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        for key in (
            "observed_age_hours", "funding_age_hours", "total_turnover", "target_turnover",
            "target_concentration", "pusd_balance", "position_value",
            "target_position_size", "target_position_value", "realized_pnl",
        ):
            value = result[key]
            result[key] = None if value is None else float(value)
        result["wallet_url"] = f"https://polygonscan.com/address/{self.wallet}"
        result["signer_url"] = f"https://polygonscan.com/address/{self.signer}" if self.signer else None
        return result


@dataclass(slots=True)
class FundingHop:
    timestamp: int | None
    chain: str
    kind: str
    from_address: str
    to_address: str
    asset: str
    amount: Decimal
    tx_hash: str
    block_number: int | None = None
    note: str = ""
    url: str = ""

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["amount"] = float(self.amount)
        if self.timestamp is not None:
            result["timestamp_utc"] = iso_utc(self.timestamp)
        return result


@dataclass(slots=True)
class FundingTrace:
    wallet: str
    proxy_kind: str
    signer: str | None
    signer_tx_count: int | None
    signer_balance_wei: int | None
    signer_has_code: bool | None
    pusd_balance: Decimal | None
    hops: list[FundingHop] = field(default_factory=list)
    deposit_addresses: list[str] = field(default_factory=list)
    relay_used: bool = False
    mint_count: int = 0
    other_inflow_count: int = 0
    origin_summary: str = ""
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "wallet": self.wallet,
            "proxy_kind": self.proxy_kind,
            "signer": self.signer,
            "signer_tx_count": self.signer_tx_count,
            "signer_balance_wei": self.signer_balance_wei,
            "signer_has_code": self.signer_has_code,
            "pusd_balance": None if self.pusd_balance is None else float(self.pusd_balance),
            "hops": [hop.to_dict() for hop in self.hops],
            "deposit_addresses": self.deposit_addresses,
            "relay_used": self.relay_used,
            "mint_count": self.mint_count,
            "other_inflow_count": self.other_inflow_count,
            "origin_summary": self.origin_summary,
            "caveats": self.caveats,
        }


@dataclass(slots=True)
class TimelineEvent:
    timestamp: int
    kind: str
    title: str
    detail: str = ""
    source: str = ""
    url: str = ""

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["timestamp_utc"] = iso_utc(self.timestamp)
        return result


@dataclass(slots=True)
class EvidenceItem:
    side: str  # "suspicion" or "tempering"
    code: str
    title: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ForensicReport:
    case_id: str
    title: str
    generated_at: str
    market: Market
    alert: Alert | None
    profile: WalletProfile
    funding: FundingTrace | None
    order_flow: dict[str, Any]
    liquidity: dict[str, Any]
    timeline: list[TimelineEvent]
    suspicion: list[EvidenceItem]
    tempering: list[EvidenceItem]
    pnl: dict[str, Any]
    limitations: list[str]
    sources: list[dict[str, str]]
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "title": self.title,
            "generated_at": self.generated_at,
            "market": self.market.to_dict(),
            "alert": None if self.alert is None else self.alert.to_dict(),
            "profile": self.profile.to_dict(),
            "funding": None if self.funding is None else self.funding.to_dict(),
            "order_flow": jsonable(self.order_flow),
            "liquidity": jsonable(self.liquidity),
            "timeline": [event.to_dict() for event in self.timeline],
            "suspicion": [item.to_dict() for item in self.suspicion],
            "tempering": [item.to_dict() for item in self.tempering],
            "pnl": jsonable(self.pnl),
            "limitations": self.limitations,
            "sources": self.sources,
            "meta": jsonable(self.meta),
        }
