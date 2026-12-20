"""Post-hoc diagnostic for the original information prior, holding other terms out."""

import json
import sys
from statistics import mean
from calibration import ROOT
from robustness import datasets

sys.path.insert(0, str(ROOT.parents[1]))
try:
    from polymarket_radar.strategy import category, PROFILES
finally:
    sys.path.pop(0)


def prior(row):
    return PROFILES[
        category(
            {"kind": "accumulation", "slug": row["slug"], "title": row["question"]}
        )
    ][0]


def fit(rows, strength=20):
    if not rows or any(
        r["block"] != "train" or r["t"] + 18100 >= 1751328000 for r in rows
    ):
        raise ValueError("expected historical train labels only")
    rate = mean(r["net"] > 0 for r in rows)
    out = {}
    for points in sorted({v[0] for v in PROFILES.values()}):
        y = [r["net"] > 0 for r in rows if prior(r) == points]
        out[points] = dict(
            n=len(y),
            wins=sum(y),
            smoothed=(sum(y) + strength * rate) / (len(y) + strength),
        )
    return out


def run():
    rows = [r for r in datasets() if r["threshold"] == 60 and r["net"] is not None]
    result = {"training": fit([r for r in rows if r["block"] == "train"])}
    for name in ["blind", "extra", "combined"]:
        test = [
            r
            for r in rows
            if r["block"] == name or (name == "combined" and r["block"] != "train")
        ]
        scores = result["training"]
        result[name] = {
            "brier": mean(
                (scores[prior(r)]["smoothed"] - (r["net"] > 0)) ** 2 for r in test
            )
        }
        for key, predicate in [
            ("60+", lambda p: p >= 60),
            ("below60", lambda p: p < 60),
        ]:
            group = [r for r in test if predicate(prior(r))]
            result[name][key] = dict(
                n=len(group),
                wins=sum(r["net"] > 0 for r in group),
                net=mean(r["net"] for r in group) if group else None,
            )
    (ROOT / "prior.json").write_text(json.dumps(result, indent=2))
    print(result["combined"])


if __name__ == "__main__":
    run()
