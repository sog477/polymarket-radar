"""Fixed event panel. Run from any directory with Python 3.11+. No trading or network."""

import ast, csv, gzip, itertools, json, sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent / "validation")]
from themes import classify
from polymarket_radar.depth import levels, sweep

P = json.loads((HERE / "protocol.json").read_text())


def read(name):
    with gzip.open(HERE / (name + ".json.gz"), "rt") as f:
        return json.load(f)


def write(name, rows):
    if not rows:
        raise ValueError(name)
    with (HERE / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.DictWriter(
            f, fieldnames=list(dict.fromkeys(k for r in rows for k in r))
        )
        out.writeheader()
        out.writerows(rows)


def book(raw):
    if raw is None:
        return None
    try:
        b, a = [levels(side) for side in raw]
    except ValueError:
        return None
    if b and a and max(b) >= min(a):
        return None
    return dict(bids=sorted(b.items(), reverse=True), asks=sorted(a.items()))


CONFIRMED = json.loads((HERE / "gamma.json").read_text())


def payout(s, leg):
    if s.get("verified") is not None and leg == "F":
        return s["verified"]
    confirmed = CONFIRMED.get(s.get("cid"))
    if confirmed:
        return confirmed[s["tok" if leg == "F" else "opp"]]
    if not s["closed"]:
        return None
    p = list(map(float, ast.literal_eval(s["outcome_prices"] or "[]")))
    if sorted(p) not in ([0, 1], [0.5, 0.5]):
        return None
    return p[int((s["k"] == "token2") ^ (leg == "R"))]


def order(s, leg, stake, delay, fee, hold=None):
    a = book(s.get(leg + str(delay - 60)))
    if a is None:
        return dict(status="missing_entry")
    if not a["asks"]:
        return dict(status="empty_asks")
    b = sweep(a, stake, fee, buy=True)
    exitbook = book(s.get(leg + str(delay - 60 + (hold or P["hold"]))))
    sold = sweep(exitbook or {"bids": []}, b["units"], fee, buy=False)
    left = sold["unfilled"]
    status = "sold"
    if left:
        status = (
            "missing_exit"
            if exitbook is None
            else ("partial_exit" if sold["units"] else "empty_bids")
        )
    cash = sold["cash"] - b["cash"]
    val = payout(s, leg) if left else 0
    low = float(cash) / stake
    high = float(cash + left) / stake
    roi = None if val is None else low + val * float(left) / stake
    return dict(
        status=status,
        spent=float(b["cash"]),
        paid=float(b["vwap"]),
        received=sold["vwap"],
        partial_entry=bool(b["unfilled"]),
        fees=float(b["fees"] + sold["fees"]),
        residual=float(left),
        fallback=val if left else None,
        roi=roi,
        lower=low if roi is None else roi,
        upper=high if roi is None else roi,
    )


def features(s):
    before, mid, now = [book(s.get("F" + str(t))) for t in (-360, -240, -60)]
    stats = {
        "swept": False,
        "refill": False,
        "whole": False,
        "support": False,
        "flat": False,
    }
    if now and now["asks"] and now["bids"]:
        bid, ask = float(now["bids"][0][0]), float(now["asks"][0][0])
        bv = sum(float(p * q) for p, q in now["bids"] if float(p) >= bid - 0.02)
        av = sum(float(p * q) for p, q in now["asks"] if float(p) <= ask + 0.02)
        stats.update(
            support=bid >= 0.05 and ask - bid <= 0.02 and bv >= 2 * av and bv >= 500,
            flat=ask <= s["amt"] / s["size_"] * 1.10 and ask - bid <= 0.02,
        )
    if not all(x and x["asks"] for x in (before, mid, now)):
        return stats
    top = float(before["asks"][0][0])
    ceiling = top + 0.02

    def near(x):
        return sum(float(q) for p, q in x["asks"] if float(p) <= ceiling)

    x, y, z = map(near, (before, mid, now))
    stats.update(start=x, interim=y, end=z)
    persists = (
        (s["first2"] or 0) >= 0.5 * x
        and (s["last3"] or 0) >= 0.5 * x
        and s["net"] > 0
        and s["selfsell"] == 0
    )
    # Two disjoint flow windows. Cancellations or other buyers can cause the same pattern.
    stats.update(
        swept=persists and y <= 0.5 * x and z <= 0.25 * x,
        refill=persists and y <= 0.5 * x and z >= 0.8 * x,
        whole=persists
        and s["size_"] >= sum(float(q) for p, q in before["asks"])
        and float(now["asks"][0][0]) > float(before["asks"][-1][0]),
    )
    return stats


def variants(s, f, hist):
    low = s["amt"] / s["size_"] <= 0.2
    theme = classify(
        " ".join(str(s.get(k) or "") for k in ["slug", "question", "event_title"])
    )
    tests = {
        "follow": True,
        "fade": True,
        "follow_low20": low,
        "fade_low20": low,
        "sweep_follow": f["swept"],
        "sweep_fade": f["swept"],
        "refill_fade": f["refill"],
        "consensus": s["peers"] >= 5 and s["net"] >= 2 * s["amt"],
        "major": theme in ("government", "personnel", "ranking"),
        "prior_hits": len(hist) >= 2
        and sum(v > 0 for v in hist) >= 2
        and sum(hist) > 0,
        "bid_support": f["support"],
        "no_chase": f["flat"],
    }
    assert list(tests) == P["methods"]
    return {
        name: "R" if "fade" in name else "F" for name, test in tests.items() if test
    }


def panel():
    seen = set()
    history = defaultdict(list)
    for i, d in enumerate(P["days"]):
        pending = []
        for s in read(d):
            if s["eid"] in seen:
                continue
            seen.add(s["eid"])
            f = features(s)
            hist = history[s["w"]]
            methods = variants(s, f, hist)
            yield d, i, s, f, methods
            r = order(s, "F", 100, 60, P["fee"])
            if r["status"] == "sold":
                pending.append((s["w"], r["roi"]))
        for w, v in pending:
            history[w].append(v)


def stats(rows, days):
    fills = [r for r in rows if "spent" in r]
    done = [r for r in fills if r["roi"] is not None]
    vs = [r["roi"] for r in done]
    lower = [r["lower"] for r in fills]
    result = dict(
        signals=len(rows),
        entered=len(fills),
        closed=len(vs),
        wins=sum(v > 0 for v in vs),
        mean=mean(vs) if vs else None,
        lower=mean(lower) if lower else None,
        upper=mean(r["upper"] for r in fills) if fills else None,
        drop_best=(sum(lower) - max(lower)) / (len(lower) - 1)
        if len(lower) > 1
        else None,
        paths=dict(Counter(r["status"] for r in rows)),
    )
    daily = [[r["lower"] for r in fills if r["day"] == d] for d in days]
    result["by_day"] = {
        d: [len(v), mean(v) if v else None] for d, v in zip(days, daily)
    }
    equity = peak = dd = 0
    for v in lower:
        equity += v
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    result["drawdown_stakes"] = dd
    # Exact resampling of observed day blocks; few clusters, diagnostic only.
    if all(daily):
        blocks = [(sum(v), len(v)) for v in daily]
        dist = sorted(
            sum(a for a, b in group) / sum(b for a, b in group)
            for group in itertools.product(blocks, repeat=len(days))
        )
        result["cluster_floor"] = dist[int(len(dist) * 0.05 / len(P["methods"]))]
    return result


def pass_gate(r):
    return (
        r["entered"] >= 100
        and r["closed"] == r["entered"]
        and r["lower"] > 0.4
        and r["drop_best"] > 0.4
        and r.get("cluster_floor", -1) > 0.4
        and all(n >= 5 and v > 0 for n, v in r["by_day"].values())
    )


def run():
    orders = []
    signals = []
    for d, i, s, f, methods in panel():
        fold = "dev" if i < P["development_days"] else "test"
        common = dict(
            day=d,
            fold=fold,
            **{
                k: s[k]
                for k in ("eid", "slug", "t", "outcome", "amt", "size_", "w", "tx")
            },
        )
        signals.append(dict(**common, **f, methods="|".join(methods)))
        for leg in ("F", "R"):
            for stake in P["stake"]:
                for delay, rate in zip(P["delay_seconds"], [P["fee"], P["stress_fee"]]):
                    row = order(s, leg, stake, delay, rate)
                    orders.append(
                        dict(
                            **common,
                            methods="|".join(k for k, v in methods.items() if v == leg),
                            leg=leg,
                            stake=stake,
                            delay=delay,
                            rate=rate,
                            **row,
                        )
                    )
    write("events", signals)
    write("orders", orders)
    results = {}
    for method in P["methods"]:
        pool = [r for r in orders if method in r["methods"].split("|")]
        parts = {}
        for fold, days in [("dev", P["days"][:2]), ("test", P["days"][2:])]:
            for stake in P["stake"]:
                for delay in P["delay_seconds"]:
                    rows = [
                        r
                        for r in pool
                        if (r["fold"], r["stake"], r["delay"]) == (fold, stake, delay)
                    ]
                    parts[f"{fold}_{stake}_{delay}"] = stats(rows, days)
        parts["pass_screen"] = all(
            pass_gate(parts[f"test_{n}_{t}"])
            for n in P["stake"]
            for t in P["delay_seconds"]
        )
        results[method] = parts
        print(
            method,
            *(
                parts["test_100_60"][k]
                for k in ("signals", "entered", "closed", "wins", "mean", "lower")
            ),
            parts["pass_screen"],
        )
    (HERE / "results.json").write_text(json.dumps(results, indent=2, allow_nan=False))


if __name__ == "__main__":
    run()
