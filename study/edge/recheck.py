"""Execution check on an overlapping part of the wallet test. Not an independent test."""

from replay_edge import *


def main():
    rows = []
    out = {}
    sample = read("repeat_depth")
    assert len({s["eid"] for s in sample}) == len(sample)
    for stake in (100, 1000):
        for delay, fee in [(60, 0.05), (120, 0.07)]:
            group = []
            for s in sample:
                row = order(s, "F", stake, delay, fee, hold=3600)
                group.append(
                    dict(
                        day=s["d"],
                        signal=s["t"],
                        entry=((s["t"] + 59) // 60) * 60 + delay,
                        wallet=s["w"],
                        tx=s["tx"],
                        slug=s["slug"],
                        stake=stake,
                        delay=delay,
                        **row,
                    )
                )
            rows.extend(group)
            out[f"{stake}_{delay}"] = stats(group, ["2026-08-08", "2026-08-09"])
    write("repeat_l2", rows)
    (HERE / "repeat_l2.json").write_text(json.dumps(out, indent=2))
    print(out)


if __name__ == "__main__":
    main()


def matched():
    with (HERE / "wallet_trades.csv").open(encoding="utf-8-sig") as f:
        proxy = {
            r["eid"]: float(r["hybrid"])
            for r in csv.DictReader(f)
            if r["method"] == "repeat" and r["hybrid"]
        }
    sample = read("repeat_depth")
    both = []
    for s in sample:
        r = order(s, "F", 100, 60, 0.05, hold=3600)
        if r.get("roi") is not None and s["eid"] in proxy:
            both.append(
                dict(eid=s["eid"], slug=s["slug"], proxy=proxy[s["eid"]], l2=r["roi"])
            )
    write("paired", both)
    print(len(both), mean(r["proxy"] for r in both), mean(r["l2"] for r in both))


if __name__ == "__main__":
    matched()
