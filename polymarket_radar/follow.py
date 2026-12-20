"""Research only. Replay first threshold crossings, never submit orders."""
from collections import Counter, defaultdict
from bisect import bisect_left
from decimal import Decimal as D
from itertools import groupby
from statistics import median

from .detector import RadarConfig, DisputedConfig, detect_accumulation, detect_disputed_whales


def crossings(trades, states, thresholds=(60, 70, 80, 90), since=0):
    """Call only with verified histories. A new threshold needs a new first hit."""
    for threshold in thresholds:
        if not 0 <= threshold <= 100:
            raise ValueError("invalid score")
        for detect, cfg in ((detect_accumulation, RadarConfig), (detect_disputed_whales, DisputedConfig)):
            for a in detect(trades, cfg(min_score=threshold), states=states,
                            first_only=True, since=since):
                yield dict(kind=a.kind, ts=a.as_of, wallet=a.wallet, condition_id=a.condition_id,
                           token_id=a.token_id, score=a.score, outcome=a.outcome,
                           threshold=threshold, slug=a.slug, title=a.market, vwap=float(a.vwap), tx=a.transaction_hashes[-1])


def orders(signals):
    """One opportunity per market per threshold. Opposite first-second hits cancel."""
    def key(s):
        return s.get("threshold"), s["condition_id"]
    for _, group in groupby(sorted(signals, key=lambda r: (key(r), r["ts"], r["wallet"])), key):
        hits = list(group)
        first = hits[0]
        conflict = any(h["token_id"] != first["token_id"] and h["ts"] == first["ts"] for h in hits)
        yield dict(first, conflict=conflict)


def price_series(ticks):
    """Build an index of prints (timestamp, price). Use the median within one second."""
    by_time = defaultdict(list)
    for ts, price in ticks:
        p = D(str(price))
        if p.is_finite() and 0 <= p <= 1:
            by_time[int(ts)].append(p)
    return [(t, median(by_time[t])) for t in sorted(by_time)]


def simulate(signal, series, stop, *, delay=60, horizon=1800, tolerance=300,
             stake=100, slip="0.005", fee="0.02", resolution=0, capacity=None):
    """Absolute per-share slippage; fee stress = rate * p * (1-p) per side.
    Bucket timestamps stand for interval starts; require a fully observed bucket.
    """
    slip, fee, stake = map(lambda v: D(str(v)), (slip, fee, stake))
    if (not all(v.is_finite() for v in (slip, fee, stake)) or not 0 <= slip < 1
            or not 0 <= fee < 1 or stake <= 0 or min(delay, horizon) < 1
            or min(tolerance, resolution) < 0):
        raise ValueError("invalid paper-trade parameters")
    result = dict(signal, status="purged")
    if signal.get("conflict"):
        return dict(result, status="conflict")

    def tick(t, quantity=None):
        i = bisect_left(series, (t,))
        while i < len(series):
            ts, p = series[i]
            if ts > t + tolerance or ts + resolution >= stop:
                break
            if capacity is None:
                return ts + resolution, p
            # Sensitivity check: one observed print of adequate size at the given price.
            # Never add maker and taker quantities together.
            qty = quantity if quantity is not None else stake / max(p + slip, D("1e-20"))
            if capacity.get((ts,p),0) >= qty:
                return ts + resolution, p
            i += 1
        return None

    at = signal["ts"] + delay
    if at + horizon + 2 * resolution >= stop:
        return result
    entry = tick(at)
    if not entry:
        return dict(result, status="no_entry")
    ts, raw = entry
    buy = raw + slip
    if not 0 < raw <= buy < 1:
        return dict(result, status="unbuyable")
    units = stake / (buy + fee * buy * (1 - buy))
    result.update(entry_ts=ts, entry=float(raw), buy=float(buy), units=float(units))
    if ts + horizon + resolution >= stop:
        return result
    mark = tick(ts + horizon, units)
    if not mark:
        return dict(result, status="no_exit")
    stamp, out = mark
    sell = max(D(0), out - slip)
    pnl = units * (sell - fee * sell * (1 - sell)) - stake
    return dict(result, status="priced", exit_ts=stamp, exit=float(out), sell=float(sell),
                pnl=float(pnl), net_return=float(pnl/stake), stake=float(stake))


def summary(results):
    results = list(results)
    priced = sorted((r for r in results if r["status"] == "priced"), key=lambda r:r["exit_ts"])
    returns = [r["net_return"] for r in priced]
    n = len(returns)
    cumulative = peak = drawdown = 0
    for r in priced:
        cumulative += r["pnl"]
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
    # Lower sensitivity bound on entries with a missing exit. Cross-fold rows stay purged.
    missing = sum(r["status"] == "no_exit" for r in results)
    return dict(signals=len(results), statuses=dict(Counter(r["status"] for r in results)),
                priced=n, markets=len({r["condition_id"] for r in priced}),
                wins=sum(x > 0 for x in returns), win_rate=sum(x > 0 for x in returns)/n if n else None,
                mean_return=sum(returns)/n if n else None, median_return=median(returns) if n else None,
                excluding_best=(sum(returns)-max(returns))/(n-1) if n>1 else None,
                missing_exit_as_loss=(sum(returns)-missing)/(n+missing) if n+missing else None,
                pnl=cumulative if n else None, realized_drawdown=drawdown if n else None)


def from_archive(db, report, args):
    """Score only final alerts. Keep the unverified screen out of the portfolio."""
    protocol = report["protocol"]
    groups = {"radar": [], "large_buy": []}
    for row in report["signals"]:
        if row["kind"] in ("accumulation", "disputed_whale"):
            groups["radar"].append(row)
        elif row["kind"] == "large_buy":
            groups["large_buy"].append(row)
    output = {}
    for label, records in groups.items():
        trades = []
        for order in orders(records):
            stop = protocol["split" if order["segment"] == "train" else "end"]
            series = price_series(db.execute(
                "SELECT ts,price FROM fills WHERE cid=? AND token=? AND ts>? AND ts<?",
                (order["condition_id"], order["token_id"], order["ts"], stop)))
            # Original replay labels are independent of paper entry and exit.
            features = {k:order[k] for k in ("segment","ts","kind","score","condition_id",
                                             "token_id","wallet","conflict")}
            trades.append(simulate(features, series, stop, delay=args.delay,
                                   horizon=args.horizon, tolerance=args.tolerance,
                                   fee=args.fee, slip=args.slip, stake=args.stake))
        output[label] = {"trades": trades, **{
            fold:summary(r for r in trades if r["segment"] == fold) for fold in ("train","test")}}
    return dict(delay=args.delay, stake=args.stake, slip=args.slip, fee=args.fee,
                method="one first signal per market; later print proxy, no execution guarantee",
                **output)
