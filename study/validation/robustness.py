"""Post-lock sensitivity checks. The original labels, models and code remain fixed."""

import csv
import gzip
import json
import re
from statistics import median

from calibration import ROOT, cost, digest, outcome
from evaluate import augment, avg, bootstrap, summarize


def read(path):
    with gzip.open(ROOT / path, "rt", encoding="utf8") as f:
        return json.load(f)


def audit_theme(x):
    # Confirmed false positives found while reading questions after the first test.
    slug = x["event_slug"]
    if (
        "drop-out-speech" in slug
        or "box-office" in slug
        or "omar-town-hall-attack-staged" in slug
    ):
        return "other"
    return x["theme"]


def family(r):
    s = r["event_slug"].lower()
    for pattern, name in [
        ("russia.*ukraine.*(?:ceasefire|war)|ukraine-war", "ukraine-peace"),
        ("hamas|israel.*ceasefire|hostage", "israel-ceasefire"),
        (
            "(?:israel|iran|us-military).*iran|iran.*israel|fordow|war-on-iran|invade-iran",
            "iran-conflict",
        ),
        ("next-country-us-strikes", "next-country"),
        ("israel-strike-lebanon", "lebanon"),
        ("shutdown|funding-lapse", "us-shutdown"),
        ("yoon|south-korean-president", "yoon"),
        ("biden.*(?:resign|drop-out|complete-his-term)", "biden-exit"),
        ("us-x-venezuela|venezuela.*military", "venezuela"),
        ("meet.*putin|putin.*meet", "putin-meetings"),
        ("tariff", "tariff"),
        ("khamenei", "khamenei"),
        ("tiktok", "tiktok"),
        ("nuclear-weapon", "nuclear-weapon"),
        ("invade-taiwan", "taiwan"),
        ("pardon", "pardon"),
    ]:
        if re.search(pattern, s):
            return name
    return s


def stats(rows):
    s = summarize(rows)
    entries = [r for r in rows if r["entry_px"] is not None]
    priced = [r for r in entries if r["net"] is not None]
    roll = [r["net"] if r["net"] is not None else r["settlement"] for r in entries]
    known = [z for z in roll if z is not None]
    high = [
        z
        if z is not None
        else 1 / (min(1, r["entry_px"] + 0.005) + cost(min(1, r["entry_px"] + 0.005)))
        - 1
        for r, z in zip(entries, roll)
    ]
    s.update(
        fallback_count=len(known) - len(priced),
        undecided=len(entries) - len(known),
        fallback_known=avg(known),
        fallback_wins=sum(x > 0 for x in known),
        fallback_bounds=[avg([v if v is not None else -1 for v in roll]), avg(high)],
        entry_gap=len(rows) - len(entries),
        exit_gap=len(entries) - len(priced),
        price_gap_median=median(r["entry_px"] / r["vwap"] - 1 for r in entries)
        if entries
        else None,
        mean_ci=bootstrap([r["net"] for r in priced]) if len(priced) >= 10 else None,
    )
    if priced:
        # Differences are paired on the same records, preserving correlation.
        gap = [
            (r["prediction"]["full"] - (r["net"] > 0)) ** 2
            - (r["prediction"]["behavior"] - (r["net"] > 0)) ** 2
            for r in priced
        ]
        s["category_delta"] = avg(gap)
        s["category_delta_ci"] = bootstrap(gap) if len(gap) >= 10 else None
        s["cost_grid"] = {
            str(slip): avg([outcome(r, slip=slip) for r in priced])
            for slip in [0, 0.001, 0.0025, 0.005, 0.01]
        }
        s["up"] = sum(r["gross"] > 0 for r in priced)
    return s


def make(rows):
    groups = {}
    focus = [r for r in rows if r["reviewed"] in ("ranking", "government", "personnel")]
    families = {}
    for r in sorted(focus, key=lambda r: r["t"]):
        families.setdefault(family(r), r)
    groups["main"] = rows
    # Optimistic size check only. Max trade and median price can differ.
    for budget in (100, 1000):
        large = []
        for r in rows:
            if r["net"] is None:
                continue
            ask = min(1, r["entry_px"] + 0.005)
            if r["entry_usd"] >= budget and r["exit_qty"] >= budget / (ask + cost(ask)):
                large.append(r)
        groups[f"volume_{budget}"] = large
    groups["focus"] = focus
    groups["focus_first_family"] = list(families.values())
    groups["excluded_sports_fast"] = [
        r for r in rows if r["reviewed"] not in ("sports", "fast")
    ]
    for theme in ("personnel", "government", "ranking"):
        groups[theme] = [r for r in focus if r["reviewed"] == theme]
    for label, status in [("high", True), ("rest", False)]:
        groups[label] = [r for r in rows if r["selected"] == status]
    for m in sorted(set(r["utc"][:7] for r in rows)):
        groups[m] = [r for r in rows if r["utc"].startswith(m)]
    return {k: stats(xs) for k, xs in groups.items()}


def datasets():
    model = json.loads((ROOT / "locked.json").read_text())
    if digest() != model["checks"]:
        raise ValueError("frozen input changed")
    for level, prefix in [(60, ""), (80, "strong/")]:
        for label, name in [
            ("train", prefix + "train.json.gz"),
            ("blind", prefix + "blind.json.gz"),
            ("extra", f"extension{level}/blind.json.gz"),
        ]:
            for r in augment(read(name), model):
                r["block"] = label
                r["threshold"] = level
                r["reviewed"] = audit_theme(r)
                r["family"] = family(r)
                if r["unique"]:
                    yield r


def export(rows):
    names = {"train": "训练期", "blind": "首轮盲测", "extra": "追加盲测"}
    themes = {
        "personnel": "人事变动",
        "government": "政府行动",
        "ranking": "榜单",
        "sports": "体育电竞",
        "fast": "短线涨跌",
        "other": "其他",
        "asset": "资产",
        "election": "选举",
    }

    def pct(v):
        return "" if v is None else f"{v:.4%}"

    for file, focus in [("radar-signals.csv", False), ("radar-focus.csv", True)]:
        with (ROOT / file).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(
                "实验门槛 期间 信号UTC 类别 锁定原类别 事件 市场问题 方向 异常分 窗口金额 窗口均价 独立交易哈希数 信息模型预测盈利率 高分组 入场等待秒 入场参考价 退出等待秒 退出参考价 四小时净收益率 零成本收益率 最终兑付 持有到结算收益率 缺退出价转结算收益率 状态 入场秒最大单笔金额 退出秒最大单笔份额 钱包 交易哈希 事件链接".split()
            )
            for r in rows:
                if focus and r["reviewed"] not in (
                    "personnel",
                    "government",
                    "ranking",
                ):
                    continue
                v = r["net"] if r["net"] is not None else r["settlement"]
                w.writerow(
                    [
                        r["threshold"],
                        names[r["block"]],
                        r["utc"],
                        themes[r["reviewed"]],
                        themes[r["theme"]],
                        r["event_title"],
                        r["question"],
                        r["outcome"],
                        r["score"],
                        round(r["notional"], 4),
                        round(r["vwap"], 7),
                        r["hashes"],
                        pct(r["prediction"]["full"]),
                        "是" if r["selected"] else "否",
                        r["entry_ts"] - r["t"] - 60 if r["entry_ts"] else None,
                        r["entry_px"],
                        r["exit_ts"] - r["entry_ts"] - 14400 if r["exit_ts"] else None,
                        r["exit_px"],
                        pct(r["net"]),
                        pct(r["gross"]),
                        r["final"],
                        pct(r["settlement"]),
                        pct(v),
                        "四小时双边可估"
                        if r["net"] is not None
                        else "缺入场价"
                        if r["entry_px"] is None
                        else "转结算"
                        if v is not None
                        else "余仓待定",
                        r["entry_usd"],
                        r["exit_qty"],
                        r["wallet"],
                        r["tx"],
                        "https://polymarket.com/event/" + r["event_slug"],
                    ]
                )


def main():
    rows = list(datasets())
    result = {}
    for cutoff in (60, 80):
        selected = [r for r in rows if r["threshold"] == cutoff]
        if len({r["wallet"] for r in selected}) != len(selected) or len(
            {r["event_id"] for r in selected}
        ) != len(selected):
            raise ValueError("repeated wallet or event")
        result[cutoff] = {}
        for period in ["train", "blind", "extra", "combined"]:
            subset = [
                r
                for r in selected
                if r["block"] == period
                or (period == "combined" and r["block"] != "train")
            ]
            part = result[cutoff][period] = make(subset)
            print(
                cutoff,
                period,
                part["main"]["signals"],
                part["main"]["n"],
                part["main"]["mean"],
            )
    export(rows)
    (ROOT / "robustness.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
