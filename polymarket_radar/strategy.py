"""Scores observable at signal or entry time. No returns are used as features."""

import re
from collections import defaultdict
from decimal import Decimal as D

from .depth import number, paper, sweep
from .detector import detect_accumulation

# Prior points for how the event is decided, and seconds to a single exit attempt.
PROFILES = {
    "sports": (5, 1800),
    "esports": (5, 1800),
    "fast_price": (5, 1800),
    "dispute": (65, 1800),
    "corporate": (75, 14400),
    "award": (75, 14400),
    "ranking": (75, 14400),
    "government": (70, 21600),
    "macro": (65, 7200),
    "election": (35, 1800),
    "other": (25, 1800),
    "unknown": (0, 1800),
}
EXCLUDED = {"sports", "esports", "fast_price", "unknown"}


def category(s):
    text = re.sub(r"[^a-z0-9]+", " ", (s.get("slug", "") + " " + s.get("title", "")).lower()).strip()
    if re.search(r"\b(cs2|esports|valorant|lol|dota ?2|league of legends|counter strike)\b", text):
        return "esports"
    if re.search(
        r"\b(atp|wta|itf|ufc|nba|nfl|mlb|nhl|ucl|epl|mls|lal|bundesliga|serie a|"
        r"soccer|tennis|basketball|football|hockey|baseball|champions league|ncaa\w*)\b",
        text,
    ):
        return "sports"
    if re.search(r"\b(up or down|updown|[0-9]+ (?:minute|minutes|mins)|[0-9]+m (?:up|down))\b", text):
        return "fast_price"
    if s["kind"] == "disputed_whale":
        return "dispute"
    for name, pattern in (
        ("award", r"nobel|oscar|academy award|grammy"),
        ("corporate", r"rejoin|ceo|acqui\w+|merger|resign\w*|appoint\w*"),
        ("ranking", r"most searched|searched person|google trends|year in search"),
        ("macro", r"fed interest|fomc|cpi|interest rate\w*"),
        ("government", r"military action|arrest\w*|raid|maduro out|invasion|strike on"),
        ("election", r"balance of power|election|senate|electoral"),
    ):
        if re.search(r"\b(" + pattern + r")\b", text):
            return name
    return "other" if text else "unknown"


def history_stats(trades, signal, markets):
    """Market-level gross cash P&L for resolved trade histories; no mark-to-market."""
    groups = defaultdict(dict)
    prior = {
        (t.condition_id, t.key): t
        for t in trades
        if t.wallet == signal["wallet"] and t.timestamp < signal["ts"]
    }
    for t in prior.values():
        if t.condition_id != signal["condition_id"]:
            groups[t.condition_id][t.key] = t
    alerted = {
        a.condition_id
        for a in detect_accumulation(list(prior.values()), first_only=True)
        if a.condition_id in groups
    }
    flagged_n = flagged_wins = 0
    wins = losses = flat = 0
    pnl = D(0)
    for cid, rows in groups.items():
        m = markets.get(cid, {})
        known = max(m.get("timestamp", signal["ts"]), m.get("known_at", 0))
        if known >= signal["ts"]:
            continue
        value = D(0)
        position = defaultdict(D)
        for t in sorted(rows.values(), key=lambda t: t.timestamp):
            if (
                t.token_id not in m.get("prices", {})
                or t.timestamp >= m["timestamp"]
                or t.side not in ("BUY", "SELL")
            ):
                break
            change = t.size if t.side == "BUY" else -t.size
            position[t.token_id] += change
            if position[t.token_id] < 0:
                break
            value -= change * t.price
        else:
            value += sum(q * number(m["prices"][tok]) for tok, q in position.items())
            if cid in alerted:
                flagged_n += 1
                flagged_wins += value > 0
            wins += value > 0
            losses += value < 0
            flat += value == 0
            pnl += value
    n = wins + losses + flat
    return {
        "prior_alerts": len(alerted),
        "alert_assessed": flagged_n,
        "alert_wins": flagged_wins,
        "alert_win_rate": flagged_wins / flagged_n if flagged_n else None,
        "observed": len(groups),
        "assessed": n,
        "excluded": len(groups) - n,
        "wins": wins,
        "losses": losses,
        "flat": flat,
        "win_rate": wins / n if n else None,
        "gross_pnl": pnl if n else None,
    }


def evidence(s, history, markets, announcements, delay=60):
    name = category(s)
    base, hold = PROFILES[name]
    stats = history_stats(history, s, markets) if history is not None else None
    # Small histories are reported but carry no weight.
    bonus = 0
    if stats and stats["alert_assessed"] >= 10:
        n = stats["alert_assessed"]
        bonus = round(20 * ((stats["alert_wins"] + 5) / (n + 10) - 0.5))
    public = [
        e
        for e in announcements
        if e["condition_id"] == s["condition_id"]
        and max(e["timestamp"], e.get("known_at", 0)) <= s["ts"] + delay
    ]
    penalty = max((15 if e["kind"] == "notice" else 40 for e in public), default=0)
    return {
        "category": name,
        "hold": hold,
        "anomaly": s["score"],
        "wallet_history": stats,
        "information": max(0, min(100, base + bonus - penalty)),
        "prior": base,
        "history_points": bonus,
        "public_penalty": penalty,
        "public_events": [e["kind"] for e in public],
    }


def liquidity(book, budget, fee, vwap):
    if not book or fee is None:
        return {"tradability": None}
    trial = sweep(book, budget, fee, buy=True)
    if not trial["units"]:
        return {"tradability": 0, "capacity": 0}
    qty = trial["units"]
    vwap = number(vwap)
    if not 0 < vwap < 1:
        raise ValueError("signal VWAP out of range")
    chase = trial["vwap"] / vwap - 1
    liquidation = sweep(book, qty, fee, buy=False)
    loss = 1 - liquidation["cash"] / trial["cash"]
    fraction = trial["cash"] / number(budget)
    score = int(100 * min(D(1), fraction) * max(0, 1 - 2 * loss - max(0, chase)))
    return {
        "tradability": score,
        "chase": chase,
        "roundtrip_loss": loss,
        "capacity": fraction,
        "buy_vwap": trial["vwap"],
        "buy_slip": trial["slippage"],
        "ask": book["best_ask"],
        "bid": book["best_bid"],
        "immediate_bid_coverage": liquidation["units"] / qty,
    }


def evaluate(
    s,
    books,
    markets,
    history,
    announcements,
    *,
    budget,
    stop,
    delay=60,
    fixed_hold=None,
    min_info=60,
    min_trade=60,
    max_chase="0.25",
    baseline=False,
):
    """Apply gates before querying any exit or future settlement."""
    cid, tok = s["condition_id"], s["token_id"]
    meta = markets.get(cid, {})
    fee = meta.get("fee")
    scores = evidence(s, history, markets, announcements, delay)
    hold = scores["hold"] if fixed_hold is None else fixed_hold
    at = s["ts"] + delay
    book = books.get((cid, tok, at)) if at < stop else None
    scores.update(liquidity(book, budget, fee, s["vwap"]))
    blocked = []
    if s.get("conflict"):
        blocked.append("opposite")
    if scores["category"] in EXCLUDED:
        blocked.append("category")
    if scores["information"] < min_info:
        blocked.append("information")
    if fee is None:
        blocked.append("unknown_fee")
    if book is None:
        blocked.append("missing_entry")
    if scores["tradability"] is not None and scores["tradability"] < min_trade:
        blocked.append("liquidity")
    if scores.get("chase", 0) > number(max_chase):
        blocked.append("chase")
    if blocked and not baseline:
        result = {"status": "skipped", "stake": budget}
    elif fee is None:
        result = {"status": "unknown_fee", "stake": budget}
    else:
        result = paper(s, books, meta, stake=budget, fee=fee, stop=stop, delay=delay, hold=hold)
    return dict(signal=s, scores=scores, blocked=blocked, **result)
