"""Exploration after the wallet experiment. No advance claim of independence."""

from replay_edge import *
from wallets import split, labels, full, CUT


def confirm(rows, leaders, window=180):
    last = {}
    seen = set()
    for r in rows:
        if r["w"] not in leaders or r["eid"] in seen:
            continue
        key = (r["m"], r["k"])
        prev = last.get(key)
        last[key] = r
        if not prev or r["w"] == prev["w"] or not 0 < r["ts"] - prev["ts"] <= window:
            continue
        if r["tx"] == prev["tx"]:
            continue
        seen.add(r["eid"])
        yield r, prev


def run():
    meta = {r["m"]: r for r in read("wallet_meta")}
    confirmed = CONFIRMED | json.loads((HERE / "wallet_gamma.json").read_text())
    keys, raw = read("wallets")
    a = [dict(zip(keys, x)) for x in raw]
    del raw
    hist, test = split(a)
    strong = {w for w, h in hist.items() if "repeat" in labels(h)}
    all_wallets = set(r["w"] for r in test)
    details = []
    summary = {}
    for tag, subset in [("any_pair", all_wallets), ("strong_pair", strong)]:
        signals = list(confirm(test, subset))
        for filter_name, items in [
            ("all", signals),
            ("no_jump", [(s, p) for s, p in signals if s["px"] <= p["px"] + 0.01]),
        ]:
            key = tag + "_" + filter_name
            pos = [(s, p) for s, p in items if s["entry"]]
            vals = []
            for r, p in pos:
                ret = full(r, meta, confirmed)
                vals.append(ret if ret is not None else -1)
                details.append(
                    dict(
                        method=key,
                        first=p["w"],
                        trigger=r["w"],
                        first_tx=p["tx"],
                        trigger_tx=r["tx"],
                        slug=meta[str(r["m"])]["slug"],
                        ts=r["ts"],
                        gap=r["ts"] - p["ts"],
                        entry=r["entry"],
                        sold=r["sold"],
                        roi=ret,
                    )
                )
            summary[key] = dict(
                signals=len(items),
                entered=len(vals),
                lower=mean(vals) if vals else None,
                drop_best=mean(sorted(vals)[:-1]) if len(vals) > 1 else None,
            )
    with (HERE / "wallet_trades.csv").open(encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r["method"] == "repeat" and r["hybrid"]]
    daily = defaultdict(list)
    weekly = defaultdict(list)
    income = Counter()
    level = high = drawdown = 0
    for r in rows:
        x = float(r["hybrid"])
        day = (int(r["ts"]) - CUT) // 86400
        daily[day].append(x)
        weekly[day // 7].append(x)
        income[r["w"]] += x
        level += x
        high = max(level, high)
        drawdown = max(drawdown, high - level)
    best = income.most_common(1)[0][0]
    summary["repeat_audit"] = dict(
        wins=sum(float(r["hybrid"]) > 0 for r in rows),
        trading_days=len(daily),
        positive_days=sum(sum(v) > 0 for v in daily.values()),
        weeks=[(len(x), mean(x)) for x in weekly.values()],
        drawdown_stakes=drawdown,
        wallets=len(income),
        drop_best_wallet=mean(float(r["hybrid"]) for r in rows if r["w"] != best),
    )
    print(summary)
    write("confirmation", details)
    (HERE / "confirmation.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    run()
