"""Post-hoc displayed-price diagnostic only, no return credited as executable."""

import csv

r = list(csv.DictReader(open("ledger.csv", encoding="utf-8-sig")))
for d in ["60", "120"]:
    a = [
        x
        for x in r
        if x["strategy"] == "A"
        and x["stake"] == "100"
        and x["delay"] == d
        and x["best1"]
        and x["best2"]
    ]

    def cost(v):
        p = min(1, float(v) + (0.001 if d == "60" else 0.005))
        return p + (0.05 if d == "60" else 0.07) * p * (1 - p)

    sol = [(cost(x["best1"]) + cost(x["best2"]), x["eid"]) for x in a]
    print(
        d,
        len(a),
        sum(p < 1 for p, k in sol),
        min(sol),
        sum(x["same_group"] == "True" for x in a),
    )
print("combined", len(set(x["eid"] for x in r)))
