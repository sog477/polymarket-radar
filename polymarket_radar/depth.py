"""Point-in-time L2 reconstruction and independent, cash-limited paper orders."""

from collections import Counter
from decimal import Decimal as D

ZERO = D(0)
EPS = D("1e-15")


def number(x):
    value = D(str(x))
    if not value.is_finite():
        raise ValueError("non-finite input")
    return value


def levels(rows):
    book = {}
    for price, size in rows:
        p, q = number(price), number(size)
        if not 0 < p < 1 or q <= 0 or p in book:
            raise ValueError("bad price level")
        book[p] = q
    return book


def rebuild(events, at, max_age=60):
    """Venue time, sequence, ordinal, receive ms, kind, mirror, then payload.

    A change sets the new absolute size. Only a full snapshot starts a book.
    Both clocks must be strictly before the requested second.
    """
    cutoff = at * 1000
    visible = sorted((e for e in events if max(e[0], e[3]) < cutoff), key=lambda e: e[:3])
    start = next((j for j in range(len(visible) - 1, -1, -1) if visible[j][4] == "book"), None)
    if start is None:
        return None
    last = visible[-1]
    age = (cutoff - last[0]) / 1000
    if age > max_age:
        return None
    snap = visible[start]
    bids, asks = levels(snap[6]), levels(snap[7])
    for e in visible[start + 1 :]:
        if e[4] == "best_bid_ask":
            continue
        if e[4] != "price_change" or e[8] not in ("BUY", "SELL"):
            raise ValueError("unrecognized depth event")
        book = bids if e[8] == "BUY" else asks
        p, q = number(e[9]), number(e[10])
        if not 0 < p < 1 or q < 0:
            raise ValueError("bad update")
        if q:
            book[p] = q
        else:
            book.pop(p, None)
    bid, ask = max(bids, default=ZERO), min(asks, default=D(1))
    if bid >= ask:
        raise ValueError("crossed book")
    if last[4] != "book" and (
        (last[6] is not None and number(last[6]) != bid)
        or (last[7] is not None and number(last[7]) != ask)
    ):
        raise ValueError(f"top mismatch at {at}: {bid}/{ask} vs {last[6:8]}")
    return {
        "bids": sorted(bids.items(), reverse=True),
        "asks": sorted(asks.items()),
        "at": at,
        "age": age,
        "snapshot_ms": snap[0],
        "events": len(visible) - start,
        "best_bid": bid if bids else None,
        "best_ask": ask if asks else None,
        "bid_top": bids.get(bid, ZERO),
        "ask_top": asks.get(ask, ZERO),
        "bid_levels": len(bids),
        "ask_levels": len(asks),
        "bid_size": sum(bids.values(), ZERO),
        "ask_size": sum(asks.values(), ZERO),
    }


def sweep(book, quantity, fee, *, buy):
    """Take asks up to a cash budget including fees, or bids up to a share count."""
    left, rate = number(quantity), number(fee)
    if left <= 0 or not 0 <= rate < 1:
        raise ValueError("invalid amount or rate")
    depth = book["asks" if buy else "bids"]
    qty = gross = fees = ZERO
    fills = []
    for p, available in depth:
        cost = p * (1 - p) * rate
        q = min(available, left / (p + cost) if buy else left)
        gross += p * q
        qty += q
        fees += q * cost
        left -= q * (p + cost) if buy else q
        fills.append([p, q])
        if left <= EPS:
            left = ZERO
            break
    vwap = gross / qty if qty else None
    slip = abs(vwap - depth[0][0]) if qty else None
    return dict(
        units=qty,
        gross=gross,
        fees=fees,
        cash=gross + fees if buy else gross - fees,
        vwap=vwap,
        slippage=slip,
        unfilled=left,
        fills=fills,
        **{k: v for k, v in book.items() if k not in ("asks", "bids")},
    )


def paper(signal, books, settlement, *, stake, fee, stop, delay=60, hold=1800):
    """One IOC attempt per leg. Settle confirmed leftovers, bound unknown exits."""
    if delay < 1 or hold < 1:
        raise ValueError("delay and hold must be positive")
    cid, tok = signal["condition_id"], signal["token_id"]
    at = signal["ts"] + delay
    end = at + hold
    stake = number(stake)
    row = {"stake": stake, "fee": number(fee), "entry_ts": at, "exit_ts": end, "hold": hold}
    if signal.get("conflict"):
        return dict(row, status="conflict")
    if at >= stop:
        return dict(row, status="outside_period")
    settled = settlement.get("timestamp", stop)
    if settled <= at:
        return dict(row, status="already_closed")
    entry = books.get((cid, tok, at))
    if entry is None:
        return dict(row, status="missing_entry")
    buy = row["buy"] = sweep(entry, stake, fee, buy=True)
    if not buy["units"]:
        return dict(row, status="empty_asks")
    remaining, proceeds = buy["units"], ZERO
    if end >= stop and settled >= stop:
        status = "censored"
    elif settled <= end and settled < stop:
        status = "closed_before_exit"
    elif (book := books.get((cid, tok, end))) is None:
        status = "missing_exit"
    else:
        sell = row["sell"] = sweep(book, remaining, fee, buy=False)
        proceeds, remaining = sell["cash"], sell["unfilled"]
        status = "sold" if not remaining else ("partial_exit" if sell["units"] else "empty_bids")
    row.update(exit_reason=status, residual=remaining, spent=buy["cash"])
    payout = settlement.get("prices", {}).get(tok)
    if remaining and max(settled, settlement.get("known_at", 0)) < stop and payout is not None:
        payout = number(payout)
        if not 0 <= payout <= 1:
            raise ValueError("invalid payout")
        row.update(payout=payout, settled_at=settled, redemption=payout * remaining)
        # Missing depth is not evidence of empty bids. Keep fallback explicitly separate.
        status = "assumed_hold" if status == "missing_exit" else "settled"
        proceeds += remaining * payout
    elif remaining:
        return dict(
            row,
            status="open",
            pnl_low=proceeds - buy["cash"],
            pnl_high=proceeds + remaining - buy["cash"],
        )
    pnl = proceeds - buy["cash"]
    return dict(
        row,
        status=status,
        pnl=pnl,
        net_return=pnl / stake,
        deployed_return=pnl / buy["cash"],
        pnl_low=pnl,
        pnl_high=pnl,
    )


def totals(rows):
    rows = list(rows)
    entered = [r for r in rows if "spent" in r]
    done = [r for r in entered if "pnl" in r]
    budget = sum((r["stake"] for r in entered), ZERO)
    complete = bool(entered) and len(done) == len(entered)
    wins = sum(r["pnl"] > 0 for r in done)
    pnl = sum((r["pnl"] for r in done), ZERO)
    return {
        "signals": len(rows),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "entered": len(entered),
        "finished": len(done),
        "open": len(entered) - len(done),
        "wins": wins,
        "win_rate": wins / len(done) if complete else None,
        "pnl": pnl if complete else None,
        "roi": pnl / budget if complete else None,
        "roi_bounds": [sum(r[k] for r in entered) / budget for k in ("pnl_low", "pnl_high")]
        if budget
        else None,
    }
