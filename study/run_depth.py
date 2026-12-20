"""Offline. Run study/run.py first to refresh the new threshold crossings."""

import json

from run import HERE, SPLIT, STOP, Trade, load

from polymarket_radar.depth import totals
from polymarket_radar.depth_cli import index_books, read_json, run_group
from polymarket_radar.models import jsonable

books = index_books(read_json(HERE / "depth-events.json.gz"))
markets = read_json(HERE / "depth-markets.json")
public = read_json(HERE / "evidence.json")["announcements"]
old = read_json(HERE / "results.json")
new = read_json(HERE / "rescored.json")
cases = ["nvidia", "uma", "satoshi"]
histories = {}
for k in ["broad", *cases]:
    histories[k] = {
        w: [Trade.from_api(t) for t in raw] for w, raw in load(k)["histories"].items() if raw
    }


def signals(k, level, legacy=False):
    for raw in (old if legacy else new)[k]["hits"]:
        if raw["threshold"] != level:
            continue
        s = raw.copy()
        if legacy:
            # Recover the original accumulation window, keeping the frozen signal timestamp.
            rows = sorted(
                (
                    t
                    for t in histories[k][s["wallet"]]
                    if t.condition_id == s["condition_id"]
                    and t.token_id == s["token_id"]
                    and t.side == "BUY"
                    and s["ts"] - 7200 <= t.timestamp <= s["ts"]
                ),
                key=lambda t: (t.timestamp, t.transaction_hash, t.key),
            )
            window = rows[
                : 1
                + next(
                    i
                    for i, t in enumerate(rows)
                    if t.transaction_hash == s["tx"] and t.timestamp == s["ts"]
                )
            ]
            s["vwap"] = float(sum(t.notional for t in window) / sum(t.size for t in window))
        yield s


def experiment(k, level, budget, legacy=False, **params):
    hits = list(signals(k, level, legacy))
    if k == "broad":
        parts = {}
        orders = []
        for label, start, stop in [("nov", 0, SPLIT), ("dec", SPLIT, STOP)]:
            group = run_group(
                [s for s in hits if start <= s["ts"] < stop],
                histories[k],
                markets,
                public,
                books,
                stop,
                budget=budget,
                **params,
            )
            parts[label] = group["stats"]
            orders.extend(group["orders"])
        return {"stats": totals(orders), "periods": parts, "orders": orders}
    return run_group(hits, histories[k], markets, public, books, STOP, budget=budget, **params)


def study(budget):
    result = {}
    for name, level, legacy, base in [
        ("old80", 80, True, True),
        ("new80", 80, False, True),
        ("filtered80", 80, False, False),
        ("new60", 60, False, True),
        ("filtered60", 60, False, False),
    ]:
        result[name] = experiment(
            "broad", level, budget, legacy, baseline=base, fixed_hold=1800 if base else None
        )
    for k in cases:
        result[k] = {
            label: experiment(k, 60, budget, baseline=label != "filtered", fixed_hold=hold)
            for label, hold in [("fixed", 1800), ("profile", None), ("filtered", None)]
        }
        if k != "nvidia":
            result[k]["one_hour"] = experiment(k, 60, budget, baseline=True, fixed_hold=3600)
    return result


if __name__ == "__main__":
    output = {str(n): study(n) for n in (100, 1000)}
    from export_depth import export

    export(jsonable(output))
    for n, records in output.items():
        for label, record in records.items():
            stats = record["stats"] if "stats" in record else record["filtered"]["stats"]
            print(n, label, stats["statuses"], stats["roi"])
    (HERE / "depth-results.json").write_text(
        json.dumps(jsonable(output), indent=2, ensure_ascii=False), encoding="utf8"
    )
