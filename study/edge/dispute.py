"""Exploratory dispute study. A trade reference is neither an offer nor a fill."""

from replay_edge import *


def settle(r):
    c = CONFIRMED.get(r["cid"])
    if c:
        return c[r["token1" if r["leg"] else "token2"]]
    return payout(dict(r, k="token1" if r["leg"] else "token2"), "F")


def net(r):
    px = min(1, r["px"] + 0.005)
    value = settle(r)
    return None if value is None else value / (px + 0.05 * px * (1 - px)) - 1


def run():
    data = read("umaprints")
    output = []
    summary = {}
    for r in data:
        if r["ts"] is None:
            continue
        assert r["ts"] >= r["t"] + 60 and (not r["settle"] or r["ts"] < r["settle"])
        tag = "proposal" if int(r["proposed"]) == r["leg"] * 10**18 else "opposite"
        output.append(
            dict(**r, method=tag, lag=r["ts"] - r["t"], paid=settle(r), roi=net(r))
        )
    write("uma_orders", output)
    for maxlag in [3660, 86400]:
        for tag in ["proposal", "opposite"]:
            pool = [r for r in output if r["method"] == tag and r["lag"] <= maxlag]
            for minimum in [0, 100]:
                group = [r for r in pool if r["usd"] >= minimum]
                v = [r["roi"] for r in group if r["roi"] is not None]
                key = f"{tag}_{maxlag}_{minimum}"
                summary[key] = dict(
                    entries=len(group),
                    resolved=len(v),
                    wins=sum(x > 0 for x in v),
                    roi=mean(v) if v else None,
                    drop_best=mean(sorted(v)[:-1]) if len(v) > 1 else None,
                    lower=(sum(v) + len(v) - len(group)) / len(group)
                    if group
                    else None,
                )
                print(key, summary[key])
    (HERE / "uma_results.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    run()


def capacity():
    rows = defaultdict(list)
    for r in read("capacity"):
        rows[r["m"], r["leg"]].append(r)
    out = []
    for r in read("umaprints"):
        if not r["ts"] or r["ts"] - r["t"] > 3660:
            continue
        side = "proposal" if int(r["proposed"]) == r["leg"] * 10**18 else "opposite"
        for stake in (100, 1000):
            left = stake
            qty = 0
            for trade in rows[r["m"], r["leg"]]:
                px = min(1, trade["px"] + 0.005)
                cost = px + 0.05 * px * (1 - px)
                units = min(left / cost, trade["usd"] / trade["px"])
                qty += units
                left -= units * cost
                if left < 1e-8:
                    break
            value = settle(r)
            out.append(
                dict(
                    method=side,
                    stake=stake,
                    slug=r["slug"],
                    lag=r["ts"] - r["t"],
                    units=qty,
                    spent=stake - left,
                    roi=(value * qty + left - stake) / stake
                    if value is not None
                    else None,
                )
            )
    write("uma_size", out)
    for side in ("opposite", "proposal"):
        for stake in (100, 1000):
            pool = [r for r in out if (r["method"], r["stake"]) == (side, stake)]
            resolved = [r["roi"] for r in pool if r["roi"] is not None]
            print(
                side,
                stake,
                len(resolved),
                mean(resolved),
                mean(sorted(resolved)[:-1]),
                sum(r["spent"] >= stake - 0.001 for r in pool),
            )


if __name__ == "__main__":
    capacity()


def audit():
    sample = next(r for r in read("umaprints") if r["m"] == "2508530" and r["leg"] == 0)
    snapshots = [r for r in read("outlier") if r["asset_id"] == sample["token2"]]
    at = sample["t"] + 60
    old = max(
        (r for r in snapshots if r["minute_ts"] + 60 <= at),
        key=lambda r: r["minute_ts"],
    )
    new = min(
        (r for r in snapshots if r["minute_ts"] + 60 > at), key=lambda r: r["minute_ts"]
    )
    data = []
    for r in [old, new]:
        b = book([json.loads(r[k]) for k in ("bids_json", "asks_json")])
        for size in (100, 1000):
            trade = sweep(b, size, 0.05, buy=True)
            data.append(
                dict(
                    seconds=r["minute_ts"] + 60 - sample["t"],
                    stake=size,
                    price=b["asks"][0][0],
                    shares=b["asks"][0][1],
                    vwap=trade["vwap"],
                    paid=trade["cash"],
                    roi=(trade["units"] - trade["cash"]) / size,
                )
            )
    write("outlier_depth", data)


if __name__ == "__main__":
    audit()
