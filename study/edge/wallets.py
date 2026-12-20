"""First qualifying trade in each event. Historical, no trading calls."""

from replay_edge import *

CUT = 1786060800  # August 7 UTC
END = 1789344000  # September 14 UTC


def proxy(r, slip=0.005, fee=0.05):
    if r.get("sold") is None:
        return None
    a, b = min(1, r["entry"] + slip), max(0, r["sold"] - slip)
    return (b - fee * b * (1 - b)) / (a + fee * a * (1 - a)) - 1


def split(a):
    old = set()
    history = defaultdict(list)
    for r in a:
        if r["ts"] < CUT:
            old.add(r["eid"])
            if r.get("exit_ts") and r["exit_ts"] < CUT and r["ts"] + 4500 < CUT:
                history[r["w"]].append(proxy(r))
    test = [r for r in a if CUT <= r["ts"] < END - 4500 and r["eid"] not in old]
    return history, test


def labels(h):
    n = len(h)
    if n < 10:
        return []
    wins = sum(x > 0 for x in h)
    capped = mean(min(1, x) for x in h)
    return [
        k
        for k, v in [
            ("active", True),
            ("positive", capped > 0),
            ("repeat", wins >= 0.6 * n and capped > 0),
            ("robust", sum(h) - max(h) > 0 and capped > 0),
            ("loser", capped < -0.10 and wins <= 0.3 * n),
        ]
        if v
    ]


def redeemed(r, meta, confirmed, stress=False):
    item = meta[str(r["m"])]
    t = item[r["k"]]
    if item["cid"] in confirmed:
        v = confirmed[item["cid"]][t]
    else:
        v = payout(dict(item, k=r["k"], tok=t, opp=None), "F")
    if v is None:
        return None
    a = min(1, r["entry"] + (0.01 if stress else 0.005))
    return v / (a + (0.07 if stress else 0.05) * a * (1 - a)) - 1


def full(r, meta, confirmed, stress=False):
    if r.get("sold") is None:
        return redeemed(r, meta, confirmed, stress)
    return proxy(r, 0.01, 0.07) if stress else proxy(r)


def main():
    meta = {r["m"]: r for r in read("wallet_meta")}
    confirmed = CONFIRMED | json.loads((HERE / "wallet_gamma.json").read_text())
    keys, raw = read("wallets")
    a = [dict(zip(keys, x)) for x in raw]
    del raw
    hist, test = split(a)
    flags = {w: labels(h) for w, h in hist.items()}
    print(len(a), len(hist), len(test), Counter(x for v in flags.values() for x in v))
    summary = {}
    details = []
    for kind in ["all", "active", "positive", "repeat", "robust", "loser"]:
        first = {}
        for r in test:
            if kind == "all" or kind in flags.get(r["w"], []):
                first.setdefault(r["eid"], r)
        pos = [r for r in first.values() if r.get("entry")]
        done = [r for r in pos if r.get("sold")]
        vals = [proxy(r) for r in done]
        summary[kind] = dict(
            events=len(first),
            wallets=len({r["w"] for r in first.values()}),
            entries=len(pos),
            closed=len(done),
            wins=sum(v > 0 for v in vals),
            roi=mean(vals) if vals else None,
            drop_best=mean(sorted(vals)[:-1]) if len(vals) > 1 else None,
            stress=mean(proxy(r, 0.01, 0.07) for r in done) if vals else None,
            floor=(sum(vals) - len(pos) + len(done)) / len(pos) if pos else None,
        )
        all_roi = [full(r, meta, confirmed) for r in pos]
        complete = [v for v in all_roi if v is not None]
        stress_all = [full(r, meta, confirmed, True) for r in pos]
        hold = [redeemed(r, meta, confirmed) for r in pos]
        if pos:
            summary[kind].update(
                completed_with_fallback=len(complete),
                hybrid=mean(complete) if complete else None,
                hybrid_min=mean(v if v is not None else -1 for v in all_roi),
                hybrid_max=mean(
                    v if v is not None else 1 / min(1, r["entry"] + 0.005) - 1
                    for v, r in zip(all_roi, pos)
                ),
                hybrid_stress_min=mean(v if v is not None else -1 for v in stress_all),
                hybrid_drop_best=mean(sorted(complete)[:-1])
                if len(complete) > 1
                else None,
                hold_min=mean(v if v is not None else -1 for v in hold),
            )
        print(kind, summary[kind])
        if kind in ("positive", "repeat", "robust"):
            for r in first.values():
                h = hist[r["w"]]
                details.append(
                    dict(
                        method=kind,
                        previous=len(h),
                        previous_wins=sum(x > 0 for x in h),
                        roi=proxy(r),
                        hybrid=full(r, meta, confirmed) if r["entry"] else None,
                        **r,
                    )
                )
    if details:
        write("wallet_trades", details)
    (HERE / "wallet_results.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
