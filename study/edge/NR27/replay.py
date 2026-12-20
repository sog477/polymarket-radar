"""Run inside this directory. Python 3.11+, no network."""

from pathlib import Path
import ast, csv, json, gzip, math, statistics as st, itertools as it, hashlib

DAYS = json.load(open("protocol.json"))["sample"].split(",")


def label(m, token):
    g = m["gamma"]
    if g and g["closed"] and g["umaResolutionStatus"] == "resolved":
        prices = list(map(float, json.loads(g["outcomePrices"])))
        if sorted(prices) in ([0, 1], [0.5, 0.5]):
            return dict(zip(json.loads(g["clobTokenIds"]), prices, strict=True))[token]
    pair = list(map(float, ast.literal_eval(m["prices"] or "[]")))
    if m["closed"] and sorted(pair) in ([0, 1], [0.5, 0.5]):
        return {m["y"]: pair[0], m["n"]: pair[1]}[token]
    return None


def asks(b):
    if b is None:
        return None
    tops = []
    for name in ("bids", "asks"):
        levels = json.loads(b[name + "_json"] or "[]")
        if any(
            not (0 < p < 1 and math.isfinite(q) and q > 0) for p, q in levels
        ) or len(set(p for p, q in levels)) != len(levels):
            return None
        levels.sort(reverse=name == "bids")
        top = levels[0][0] if levels else None
        if top != b["best_" + name[:-1]]:
            return None
        tops.append(top)
    if all(tops) and tops[0] >= tops[1]:
        return None
    return levels


def price(p, rate, offset):
    v = min(1.0, p + offset)
    return v + rate * v * (1 - v)


def fill(book, cash, units, rate, offset):
    q = cost = fees = 0.0
    fills = []
    for p, n in book or []:
        each = price(p, rate, offset)
        add = min(n, (cash - cost) / each, units - q)
        if add <= 1e-9:
            break
        q += add
        cost += each * add
        fees += (each - min(1, p + offset)) * add
        fills.append([p, add])
    return q, cost, fees, fills


def play(day, s, meta, stake, delay):
    rate, offset = (0.05, 0.001) if delay == 60 else (0.07, 0.005)
    legs = [2] if s["isyes"] else [1, 2]
    costs = {i: price(s["p" + str(i)], rate, offset) for i in legs}
    total = sum(costs.values())
    gids = [
        (meta[s["c" + str(i)]]["gamma"] or {}).get("negRiskMarketID") for i in (1, 2)
    ]
    r = dict(
        strategy="B" if s["isyes"] else "A",
        date=day,
        eid=s["eid"],
        signal=s["t"],
        at=s["t"] + delay,
        stake=stake,
        delay=delay,
        same_group=bool(gids[0]) and gids[0] == gids[1],
        ask_sum=total,
    )
    spent = low = high = missing = 0
    quant = []
    for i in legs:
        m = meta[s["c" + str(i)]]
        a = asks(s.get(f"{i}_{delay}"))
        allocation = stake * costs[i] / total
        if a is None:
            missing += allocation
        q, c, fees, fills = fill(
            a, allocation, stake / total if len(legs) == 2 else math.inf, rate, offset
        )
        v = label(m, s["tok" + str(i)])
        quant.append(q)
        spent += c
        low += q * (v or 0) - c
        high += q * (v if v is not None else 1) - c
        for key, val in dict(
            slug=m["slug"],
            signal_ask=s["p" + str(i)],
            best=a[0][0] if a else None,
            units=q,
            spent=c,
            fees=fees,
            fills=json.dumps(fills),
            payout=v,
            state="missing" if a is None else "empty" if not a else "filled",
        ).items():
            r[key + str(i)] = val
    assert spent <= stake + 1e-6
    return dict(
        **r,
        spent=spent,
        missing=missing,
        unhedged=max(quant) - min(quant),
        low=low / stake,
        high=high / stake,
        worst=(low - missing) / stake,
        paired_floor=(min(quant) - spent) / stake
        if len(legs) == 2 and r["same_group"] and not missing
        else None,
    )


def stats(allrows):
    obs = [x for x in allrows if x["spent"] > 0]
    if not obs:
        return dict(signals=len(allrows), entered=0, pass_gate=False)
    returns = [x["low"] for x in obs]
    worst = [x["worst"] for x in obs]
    eq = peak = dd = 0
    for x in returns:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    buckets = [[x["worst"] for x in obs if x["date"] == d] for d in DAYS]
    block_lb = None
    if all(buckets):
        blocks = [(sum(a), len(a)) for a in buckets]
        dist = sorted(
            sum(x for x, n in z) / sum(n for x, n in z)
            for z in it.product(blocks, repeat=5)
        )
        block_lb = dist[int(len(dist) * 0.05 / 100)]
    a = len(obs)
    return dict(
        signals=len(allrows),
        entered=a,
        fully_observed=sum(x["missing"] == 0 for x in obs),
        known=sum(x["low"] == x["high"] for x in obs),
        mean_low=st.mean(returns),
        mean_high=st.mean(x["high"] for x in obs),
        all_signal_floor=st.mean(x["worst"] for x in allrows),
        drop_best=st.mean(sorted(worst)[:-1]) if a > 1 else None,
        drawdown_usd=dd * obs[0]["stake"],
        paired_positive=sum((x["paired_floor"] or 0) > 0 for x in obs),
        missing_legs=sum(x["missing"] > 0 for x in allrows),
        asymmetric=sum(x["unhedged"] > 1e-8 for x in obs),
        by_day={d: [len(v), st.mean(v) if v else None] for d, v in zip(DAYS, buckets)},
        block_lb=block_lb,
        pass_gate=a >= 100
        and all(sum(v) > 0 for v in buckets)
        and st.mean(sorted(worst)[:-1]) > 0.4
        and block_lb > 0.4
        and st.mean(x["worst"] for x in allrows) > 0.4,
    )


def main():
    assert (
        hashlib.sha256(Path("protocol.json").read_bytes()).hexdigest()
        == Path("locked.sha256").read_text().split()[0]
    )
    out = []
    seen = set()
    daily = {}
    for d in DAYS:
        data = json.load(gzip.open(d + ".json.gz"))
        meta = json.load(open(d + ".labels.json"))
        daily[d] = data["info"]
        for k in "AB":
            for s in data[k]:
                if (k, s["eid"]) in seen:
                    continue
                seen.add((k, s["eid"]))
                for size, delay in it.product((100, 1000), (60, 120)):
                    out.append(play(d, s, meta, size, delay))
    with open("ledger.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=list(dict.fromkeys(key for x in out for key in x))
        )
        writer.writeheader()
        writer.writerows(out)
    results = {}
    for k, size, delay in it.product("AB", (100, 1000), (60, 120)):
        z = stats(
            [
                r
                for r in out
                if (r["strategy"], r["stake"], r["delay"]) == (k, size, delay)
            ]
        )
        results[f"{k}_{size}_{delay}"] = z
        print(k, size, delay, z)
    Path("results.json").write_text(
        json.dumps(dict(coverage=daily, performance=results), indent=2, allow_nan=False)
    )


if __name__ == "__main__":
    main()
