"""Case-control descriptions only. Never use ex post winners to generate orders."""

from replay_edge import *
from datetime import datetime, UTC

sys.path.insert(0, str(HERE.parent))
from run import load


def timestamp(t):
    return int(datetime.fromisoformat(t).replace(tzinfo=UTC).timestamp())


def events():
    # Axiom uses a buffer before the press article, not a claim about the exact first disclosure.
    marks = {
        "nobel": timestamp("2025-10-10T09:00"),
        "maduro": timestamp("2026-01-03T09:21"),
        "axiom": timestamp("2026-02-26T14:16"),
        "nvidia": 1795402440,
        "uma": 1796590200,
        "satoshi": 1796515860,
    }
    records = []
    flows = []
    for case, t in marks.items():
        side = "No" if case in ("uma", "satoshi") else "Yes"
        q = load(case)["quotes"]
        seen = set()
        data = []
        for r in q:
            key = tuple(
                r[k]
                for k in (
                    "transaction_hash",
                    "proxy_wallet",
                    "token_id",
                    "side",
                    "timestamp",
                    "size",
                    "price",
                )
            )
            if key in seen:
                continue
            seen.add(key)
            data.append(r)
        for label, a, b in [("before", t - 3600, t), ("after", t, t + 3600)]:
            buys = [
                r
                for r in data
                if a <= r["timestamp"] < b
                and r["side"] == "BUY"
                and r["outcome"] == side
            ]
            cash = sum(float(r["size"]) * float(r["price"]) for r in buys)
            units = sum(float(r["size"]) for r in buys)
            flows.append(
                dict(
                    case=case,
                    mark_utc=t,
                    side=side,
                    period=label,
                    buyers=len({r["proxy_wallet"] for r in buys}),
                    observed_buys=len(buys),
                    usd=cash,
                    vwap=cash / units if units else None,
                )
            )
        if side == "No":
            continue
        wallets = defaultdict(list)
        for r in data:
            if t - 86400 <= r["timestamp"] < t - 3600:
                wallets[r["proxy_wallet"]].append(r)
        for w, rs in wallets.items():
            yes = [r for r in rs if r["outcome"] == "Yes" and r["side"] == "BUY"]
            amt = sum(float(r["size"]) * float(r["price"]) for r in yes)

            def net(o):
                return sum(
                    float(r["size"]) * (1 if r["side"] == "BUY" else -1)
                    for r in rs
                    if r["outcome"] == o
                )

            if amt < 100 or net("Yes") <= max(0, net("No")):
                continue
            first = min(yes, key=lambda r: r["timestamp"])
            records.append(
                dict(
                    wallet=w,
                    case=case,
                    usd=amt,
                    vwap=amt / sum(float(r["size"]) for r in yes),
                    first=first["timestamp"],
                    lead=t - first["timestamp"],
                    tx=first["transaction_hash"],
                    yes_net=net("Yes"),
                    no_net=net("No"),
                )
            )
    write("announcements", flows)
    counts = Counter(r["wallet"] for r in records)
    for r in records:
        r["events"] = counts[r["wallet"]]
    for r in records:
        r["retained_usd"] = (r["yes_net"] - max(0, r["no_net"])) * r["vwap"]
    for cap in (1, 0.4):
        keep = Counter(
            x["wallet"]
            for x in records
            if x["retained_usd"] >= 100 and x["vwap"] <= cap
        )
        print("retained", cap, Counter(keep.values()))
    write(
        "early", sorted(records, key=lambda r: (-r["events"], r["wallet"], r["first"]))
    )
    print("early", Counter(counts.values()))
    for limit in (100, 500, 1000):
        hits = Counter(
            r["wallet"] for r in records if r["usd"] >= limit and r["vwap"] <= 0.4
        )
        print(limit, "below .40", Counter(hits.values()))
    fund = read("fund")
    for x in fund:
        x["paid"] = payout(x, "F")
    write("funding", fund)
    print("funding", len(set(r["src"] for r in fund)), Counter(r["paid"] for r in fund))


if __name__ == "__main__":
    events()
