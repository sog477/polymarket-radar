"""Read-only experimental estimate for a first crossing, never a trade instruction."""

import argparse
import json
from pathlib import Path

from calibration import ROOT, digest, predict
from themes import classify


def project(alert, model):
    if (
        alert.get("kind") != "accumulation"
        or not alert.get("history_complete")
        or alert["score"] < 60
    ):
        raise ValueError("Only complete low-price alerts at or above 60")
    if alert["as_of"] != alert["first_alert_at"]:
        raise ValueError("Use the first crossing, not the peak")
    text = " ".join(
        alert.get(key) or "" for key in ("event_title", "market", "event_slug", "slug")
    )
    theme = classify(text)
    if theme == "excluded":
        raise ValueError("Known case excluded from study")
    r = dict(
        theme=theme,
        t=alert["as_of"],
        first_t=alert["first_seen_at"],
        amount=alert["notional"] * 1e6,
        shares=alert["shares"] * 1e6,
        score=alert["score"],
        hashes=len(set(filter(None, alert["transaction_hashes"]))),
        mkt=alert["concentration"],
        turnover=1,
    )
    if (
        r["mkt"] is None
        or not 0 <= r["mkt"] <= 1
        or r["first_t"] > r["t"]
        or r["shares"] <= 0
        or not 0 < r["amount"] / r["shares"] <= 0.20000001
    ):
        raise ValueError("Inconsistent alert features")
    scores = {k: predict(r, v) for k, v in model["models"].items()}
    return {
        "theme": theme,
        "proxy_probabilities": scores,
        "upper_group": scores["full"] >= model["cutoff"],
        "warning": "研究估计仅针对有双边参考价的四小时模拟净收益为正，未证明分类可提高预测能力。",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("alert", type=Path)
    args = p.parse_args()
    model = json.loads((ROOT / "locked.json").read_text())
    if model["checks"] != digest():
        raise ValueError("changed calibration files")
    print(
        json.dumps(
            project(json.loads(args.alert.read_text(encoding="utf8")), model),
            ensure_ascii=False,
            indent=2,
        )
    )
