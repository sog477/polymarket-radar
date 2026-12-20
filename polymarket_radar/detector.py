"""Explainable accumulation heuristic. An alert is not an accusation."""

from __future__ import annotations

import hashlib
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from decimal import Decimal

from .models import Alert, Trade
from .states import States


@dataclass(frozen=True, slots=True)
class RadarConfig:
    window_seconds: int = 2 * 60 * 60
    min_notional: Decimal = Decimal("1000")
    max_vwap: Decimal = Decimal("0.20")
    min_trades: int = 1
    min_concentration: Decimal = Decimal("0")
    fresh_wallet_days: int = 7
    min_score: int = 60


def burst_score(distinct_hashes: int) -> int:
    return min(10, 3 * max(0, distinct_hashes - 1))


def score_candidate(notional: Decimal, vwap: Decimal, concentration: Decimal | None,
                    age_hours: Decimal | None, count: int, config: RadarConfig) -> int:
    """Score observed evidence only; unknown age/concentration receive no points."""
    odds_points = int(25 * (Decimal("1") - vwap / config.max_vwap))
    amount_points = min(25, int(25 * notional / Decimal("10000")))
    burst_points = burst_score(count)
    concentration_points = 0 if concentration is None else int(20 * concentration)
    age_points = 0
    if age_hours is not None:
        fresh_hours = Decimal(config.fresh_wallet_days * 24)
        age_points = 20 if age_hours <= fresh_hours else max(
            0, int(20 * (1 - age_hours / (fresh_hours * 4)))
        )
    return max(0, odds_points + amount_points + burst_points + concentration_points + age_points)


def _score(notional: Decimal, vwap: Decimal, concentration: Decimal | None,
           age_hours: Decimal | None, count: int, config: RadarConfig) -> tuple[int, list[str]]:
    # Heuristic ranking points, deliberately not a probability or statistical confidence.
    score = score_candidate(notional, vwap, concentration, age_hours, count, config)
    reasons = [
        f"同方向买入 {count} 个独立交易哈希，金额 {notional:.2f} USDC",
        f"成交均价 {vwap:.4f}，属于低赔率一侧",
    ]
    if concentration is not None:
        reasons.append(f"该钱包已观察成交额中 {concentration * 100:.1f}% 集中在此市场")
    if age_hours is not None:
        reasons.append(f"首笔已观察成交距信号 {age_hours:.1f} 小时")
    return score, reasons


class _BuyWindows:
    """Rolling BUY windows per (wallet, condition, token) key, in one pass.

    Equivalent to scanning the full prefix for every trigger, but O(n log n):
    a single market feed is ~2,000 rows and a full wallet history ~15,000, and
    the per-trigger nested loop took seconds per market once several wallets
    had history. A deque per key holds exactly the fills inside
    ``[trigger.timestamp - seconds, trigger.timestamp]``.
    """

    __slots__ = ("_seconds", "_windows")

    def __init__(self, seconds: int) -> None:
        self._seconds = seconds
        self._windows: dict[tuple[str, str, str], deque[Trade]] = {}

    def add(self, trade: Trade) -> list[Trade]:
        """Register ``trade`` (ordered by timestamp) and return its BUY window.

        Non-BUY rows are not stored: windows contain BUY fills only, so the
        deque never has to evict a SELL. Returns an empty list for non-BUY.
        """
        if trade.side != "BUY":
            return []
        key = (trade.wallet, trade.condition_id, trade.token_id)
        window = self._windows.get(key)
        if window is None:
            window = self._windows[key] = deque()
        cutoff = trade.timestamp - self._seconds
        while window and window[0].timestamp < cutoff:
            window.popleft()
        window.append(trade)
        return list(window)


def detect_accumulation(
    trades: list[Trade],
    config: RadarConfig | None = None,
    *,
    history_complete: bool = True,
    states: States | None = None,
    first_only: bool = False,
    since: int = 0,
) -> list[Alert]:
    """Return the strongest rolling window per wallet/outcome, plus first trigger.

    ``observed_age_hours`` is based on the first observed trade, not contract birth.
    Incomplete history suppresses fresh-wallet/concentration claims and points.
    """
    config = config or RadarConfig()
    ordered = sorted(trades, key=lambda t: (t.timestamp, t.transaction_hash, t.key))
    best: dict[tuple[str, str, str], tuple[Alert, Decimal]] = {}
    first_alerts: dict[tuple[str, str, str], int] = {}
    windows = _BuyWindows(config.window_seconds)
    # Running per-wallet aggregates over the prefix ending at the trigger:
    # turnover (all sides, all markets), turnover per market, first seen time.
    wallet_turnover: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    wallet_market: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    wallet_first: dict[str, int] = {}
    for trigger in ordered:
        wallet = trigger.wallet
        wallet_turnover[wallet] += trigger.notional
        wallet_market[(wallet, trigger.condition_id)] += trigger.notional
        wallet_first.setdefault(wallet, trigger.timestamp)
        if trigger.side != "BUY":
            continue
        status, changed = states.at(trigger.condition_id, trigger.timestamp) if states else ("unknown", None)
        if status in ("closed", "resolved"):
            continue
        rows = windows.add(trigger)
        if status == "open":
            rows = [row for row in rows if row.timestamp >= changed]
        if trigger.timestamp < since or trigger.price <= 0 or trigger.price > config.max_vwap:
            continue
        if len(rows) < config.min_trades:
            continue
        notional = sum((t.notional for t in rows), Decimal("0"))
        if notional < config.min_notional:
            continue
        shares = sum((t.size for t in rows), Decimal("0"))
        if shares == 0:
            continue
        vwap = notional / shares
        if vwap > config.max_vwap:
            continue
        key = (wallet, trigger.condition_id, trigger.token_id)
        turnover = wallet_turnover[wallet]
        market_turnover = wallet_market[(wallet, trigger.condition_id)]
        concentration = market_turnover / turnover if history_complete and turnover else None
        first_seen = wallet_first[wallet]
        age_hours = Decimal(trigger.timestamp - first_seen) / Decimal("3600") if history_complete else None
        hash_count = len({r.transaction_hash for r in rows if r.transaction_hash})
        score, reasons = _score(notional, vwap, concentration, age_hours, hash_count, config)
        reasons.append(f"窗口内 {len(rows)} 笔成交，连续买入加分 {burst_score(hash_count)}")
        if score < config.min_score:
            continue
        # Record a trigger only after every final gate has passed. In particular,
        # an optional concentration veto must not create an earlier alert time.
        if concentration is not None and concentration < config.min_concentration:
            continue
        first_alerts.setdefault(key, trigger.timestamp)
        identity = f"{trigger.wallet}|{trigger.condition_id}|{trigger.token_id}"
        caveats = [
            "规则异常信号，不代表内幕交易或地址身份判断",
            "未计算历史订单簿吸收比例，也未使用公告时间作为买入后的标签",
        ]
        if not history_complete:
            caveats.append("钱包历史未拉全：账户年龄和市场集中度未知，未给这两项加分")
        alert = Alert(
            alert_id=hashlib.sha256(identity.encode()).hexdigest()[:20],
            wallet=trigger.wallet,
            wallet_name=trigger.name,
            condition_id=trigger.condition_id,
            token_id=trigger.token_id,
            market=trigger.title,
            slug=trigger.slug,
            outcome=trigger.outcome,
            score=score,
            trade_count=len(rows),
            shares=shares,
            notional=notional,
            vwap=vwap,
            concentration=concentration,
            observed_age_hours=age_hours,
            history_complete=history_complete,
            first_seen_at=first_seen,
            window_start_at=rows[0].timestamp,
            first_alert_at=first_alerts[key],
            as_of=trigger.timestamp,
            transaction_hashes=list(dict.fromkeys(t.transaction_hash for t in rows)),
            reasons=reasons,
            caveats=caveats,
        )
        previous = best.get(key)
        # Prefer the latest window on a tie; keep the earliest qualifying alert time.
        if previous is None or (not first_only and (score, trigger.timestamp) >= (previous[0].score, previous[0].as_of)):
            alert.first_alert_at = first_alerts[key]
            best[key] = (alert, notional)
    return [item[0] for item in sorted(best.values(), key=lambda item: item[0].score, reverse=True)]


def find_candidates(trades: list[Trade], config: RadarConfig | None = None) -> list[Alert]:
    """Screen a partial feed using only its observed rolling BUY windows.

    These are enrichment candidates, not final alerts. In particular, never turn
    ``history_complete`` on here: a market/global sample says nothing reliable
    about wallet age or concentration. Final scoring happens after wallet replay.
    """
    screening = replace(
        config or RadarConfig(),
        min_concentration=Decimal("0"),
        min_score=0,
    )
    return detect_accumulation(trades, screening, history_complete=False)


# ---------------------------------------------------------------------------
# Second detector family: fresh, heavy, one-sided buys in a disputed market.
# This is the UMA-case pattern: a brand-new wallet buying a large position in a
# market whose UMA resolution is being disputed, close to the clarification.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DisputedConfig:
    window_seconds: int = 2 * 60 * 60
    min_notional: Decimal = Decimal("5000")
    min_price: Decimal = Decimal("0.30")
    max_price: Decimal = Decimal("0.97")
    fresh_wallet_hours: int = 24
    min_score: int = 60


DISPUTED_MAX_OBSERVABLE = 52  # amount 20 + price 8 + burst 8 + disputed 16


def score_disputed(notional: Decimal, vwap: Decimal, concentration: Decimal | None,
                   age_hours: Decimal | None, count: int, disputed: bool,
                   config: DisputedConfig) -> int:
    """Heavy + fresh + concentrated + disputed-context points; max 100.

    Unknown age/concentration receive no points (observable ceiling 52 < 60),
    so partial feeds can never produce a final alert on their own.
    """
    amount_points = min(20, int(20 * notional / Decimal("50000")))
    price_points = 8 if config.min_price <= vwap <= config.max_price else 0
    burst_points = min(8, 2 + 2 * count) if count >= 1 else 0
    context_points = 16 if disputed else 0
    concentration_points = 0 if concentration is None else int(20 * concentration)
    age_points = 0
    if age_hours is not None:
        fresh = Decimal(config.fresh_wallet_hours)
        age_points = 28 if age_hours <= fresh else max(0, int(28 * (1 - age_hours / (fresh * 7))))
    return max(0, amount_points + price_points + burst_points + context_points
               + concentration_points + age_points)


def detect_disputed_whales(
    trades: list[Trade],
    config: DisputedConfig | None = None,
    *,
    history_complete: bool = True,
    states: States | None = None,
    first_only: bool = False,
    since: int = 0,
    disputed: bool = True,
    anchor_at: int | None = None,
) -> list[Alert]:
    """Detect fresh wallets making large one-sided BUY accumulations.

    Require a dated dispute even when the market is currently disputed.
    disputed=False is a score ablation for research, never a state override.
    ``anchor_at`` (a public notice / clarification time) is only used to record
    how long before/after the anchor the window ended; it never enters scoring.
    """
    if states is None:
        return []
    config = config or DisputedConfig()
    ordered = sorted(trades, key=lambda t: (t.timestamp, t.transaction_hash, t.key))
    best: dict[tuple[str, str, str], tuple[Alert, int]] = {}
    first_alerts: dict[tuple[str, str, str], int] = {}
    windows = _BuyWindows(config.window_seconds)
    wallet_turnover: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    wallet_market: dict[tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    wallet_first: dict[str, int] = {}
    for trigger in ordered:
        wallet = trigger.wallet
        wallet_turnover[wallet] += trigger.notional
        wallet_market[(wallet, trigger.condition_id)] += trigger.notional
        wallet_first.setdefault(wallet, trigger.timestamp)
        if trigger.side != "BUY":
            continue
        start = states.dispute(trigger.condition_id, trigger.timestamp)
        if start is None:
            continue
        rows = [r for r in windows.add(trigger) if r.timestamp >= start]
        if trigger.timestamp < since or trigger.price <= 0:
            continue
        if not rows:
            continue
        notional = sum((t.notional for t in rows), Decimal("0"))
        shares = sum((t.size for t in rows), Decimal("0"))
        if shares == 0 or notional < config.min_notional:
            continue
        vwap = notional / shares
        if not config.min_price <= vwap <= config.max_price:
            continue
        key = (wallet, trigger.condition_id, trigger.token_id)
        turnover = wallet_turnover[wallet]
        market_turnover = wallet_market[(wallet, trigger.condition_id)]
        concentration = market_turnover / turnover if history_complete and turnover else None
        first_seen = wallet_first[wallet]
        age_hours = Decimal(trigger.timestamp - first_seen) / Decimal("3600") if history_complete else None
        score = score_disputed(notional, vwap, concentration, age_hours, len(rows), disputed, config)
        if score < config.min_score:
            continue
        if concentration is not None and concentration < Decimal("0.5"):
            continue  # A "one-sided bet" must actually be concentrated in this market.
        first_alerts.setdefault(key, trigger.timestamp)
        identity = f"disputed|{trigger.wallet}|{trigger.condition_id}|{trigger.token_id}"
        reasons = [
            f"同方向买入 {len(rows)} 笔，金额 {notional:.2f} USDC",
            f"成交均价 {vwap:.4f}（重注区间 {config.min_price}–{config.max_price}）",
        ]
        if disputed:
            reasons.append(f"成交窗口处于已观察到的 UMA 争议时段，起始时间戳 {start}")
        if concentration is not None:
            reasons.append(f"该钱包已观察成交额中 {concentration * 100:.1f}% 集中在此市场")
        if age_hours is not None:
            reasons.append(f"首笔已观察成交距信号 {age_hours:.1f} 小时")
        if anchor_at is not None:
            delta = trigger.timestamp - anchor_at
            relation = f"早于锚点 {-delta} 秒" if delta < 0 else f"晚于锚点 {delta} 秒"
            reasons.append(f"窗口结束时间相对公开锚点：{relation}（仅记录，不参与打分）")
        caveats = [
            "规则异常信号，不代表内幕交易或地址身份判断",
            "争议市场的重注可能只是对裁决规则的公开信息判断",
            "价格/订单簿吸收与资金来源须另行核验",
        ]
        if not history_complete:
            caveats.append("钱包历史未拉全：账户年龄和市场集中度未知，未给这两项加分")
        alert = Alert(
            alert_id=hashlib.sha256(identity.encode()).hexdigest()[:20],
            wallet=trigger.wallet,
            wallet_name=trigger.name,
            condition_id=trigger.condition_id,
            token_id=trigger.token_id,
            market=trigger.title,
            slug=trigger.slug,
            outcome=trigger.outcome,
            score=score,
            trade_count=len(rows),
            shares=shares,
            notional=notional,
            vwap=vwap,
            concentration=concentration,
            observed_age_hours=age_hours,
            history_complete=history_complete,
            first_seen_at=first_seen,
            window_start_at=rows[0].timestamp,
            first_alert_at=first_alerts[key],
            as_of=trigger.timestamp,
            transaction_hashes=list(dict.fromkeys(t.transaction_hash for t in rows)),
            reasons=reasons,
            caveats=caveats,
            kind="disputed_whale",
        )
        previous = best.get(key)
        if previous is None or (not first_only and (score, trigger.timestamp) >= (previous[0].score, previous[0].as_of)):
            alert.first_alert_at = first_alerts[key]
            best[key] = (alert, score)
    return [item[0] for item in sorted(best.values(), key=lambda item: item[0].score, reverse=True)]


def find_disputed_candidates(trades: list[Trade], config: DisputedConfig | None = None, *, states: States | None = None) -> list[Alert]:
    """Partial-feed screening for the disputed-market detector (no final gates)."""
    screening = replace(config or DisputedConfig(), min_score=0)
    return detect_disputed_whales(trades, screening, history_complete=False, states=states)
