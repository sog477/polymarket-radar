"""Descriptive topic coverage before imposing a score. No follower P&L."""

import ast
import csv
import gzip
import json
from collections import Counter
from datetime import datetime, UTC
from statistics import mean

from calibration import ROOT

from themes import classify


def collect():
    from cohort import query

    rows = query("""with raw as (select *,
        (25*shares-125*amount)//shares + least(25,amount//400000000)
        +least(10,(hashes-1)*3) + (mkt*20)//turnover
        +case when t-first_t<=604800 then 20 else greatest(0,20*(2419200-(t-first_t))//2419200) end as score
        from 'work/hits-*.parquet'
        qualify row_number() over(partition by m,k order by t,w)=1)
        select t,w,m,k,score,amount,shares,event_id,event_title,event_slug,slug,question,
        if(k=1,answer1,answer2) outcome,closed,outcome_prices
        from raw join 'markets.parquet' on m=try_cast(id as bigint) order by t,w,m,k""")
    groups = {}
    for r in rows:
        if not all(
            r[k] for k in ("event_id", "event_slug", "question", "outcome", "slug")
        ):
            continue
        r["theme"] = classify(
            " ".join(
                str(r[k] or "")
                for k in ("event_title", "question", "event_slug", "slug")
            )
        )
        groups.setdefault(r["event_id"], []).append(r)
    wallets = set()
    saved = []
    for group in groups.values():
        r = group[0]
        if (
            any(x["theme"] == "excluded" for x in group)
            or len(group) > 1
            and group[1]["t"] == r["t"]
        ):
            continue
        # Descriptive only. Exclude a listing, a viewership record and equity contracts.
        if r["theme"] != "ranking" or r["w"] in wallets:
            continue
        if r["event_slug"].startswith(
            (
                "nflx-",
                "what-will-nflx-",
                "tiktok-removed-",
                "will-tiktok-",
                "netflix-stock-",
                "will-tiktok-be-on-the-app-store",
                "trump-inauguration-most-watched",
            )
        ):
            continue
        wallets.add(r.pop("w"))
        prices = ast.literal_eval(r.pop("outcome_prices") or "[]")
        r["final"] = (
            int(float(prices[r["k"] - 1]))
            if r.pop("closed") and sorted(map(float, prices)) == [0.0, 1.0]
            else None
        )
        saved.append(r)
    with gzip.open(ROOT / "topics.json.gz", "wt", encoding="utf8") as f:
        json.dump(saved, f, ensure_ascii=False)


def describe():
    with gzip.open(ROOT / "topics.json.gz", "rt", encoding="utf8") as f:
        rows = json.load(f)
    with (ROOT / "topics.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow("UTC 分类 事件 问题 方向 均价 金额 异常分 最终兑付 链接".split())
        for r in rows:
            w.writerow(
                [
                    datetime.fromtimestamp(r["t"], UTC).isoformat(),
                    r["theme"],
                    r["event_title"],
                    r["question"],
                    r["outcome"],
                    r["amount"] / r["shares"],
                    r["amount"] / 1e6,
                    r["score"],
                    r["final"],
                    "https://polymarket.com/event/" + r["event_slug"],
                ]
            )
    for group in ["ranking"]:
        data = [r for r in rows if r["theme"] == group]
        known = [r for r in data if r["final"] is not None]
        print(
            group,
            len(data),
            len(known),
            sum(r["final"] for r in known),
            round(mean(r["amount"] / r["shares"] for r in known), 5),
            Counter(r["score"] >= 60 for r in data),
        )


if __name__ == "__main__":
    import sys

    if "--from-archive" in sys.argv:
        collect()
    describe()
