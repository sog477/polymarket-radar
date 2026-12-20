"""Independent second chronological test, retaining the original trained model."""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cohort
import labels
import screen
from calibration import ROOT, digest

START, END = 1764547200, 1769904000


def partitions():
    # Use separate calendar slices to limit RAM. Keys sort after 2025-11.
    dt = datetime(2025, 12, 1, tzinfo=UTC)
    cuts = {
        f"2026-{i + 1:02d}": int(
            min(
                dt + timedelta(days=i * 7), datetime(2026, 2, 1, tzinfo=UTC)
            ).timestamp()
        )
        for i in range(10)
    }
    old = screen.epoch
    screen.epoch = lambda month: cuts[month] if month in cuts else old(month)
    names = list(cuts)
    for j, (a, b) in enumerate(zip(names, names[1:])):
        done = Path("work") / (a + ".done")
        if done.exists():
            continue
        print("slice", cuts[a], cuts[b], flush=True)
        screen.build(a, a, b)
        done.write_text(str(cuts[a]))


def select(level):
    # Process previous event triggers too, so a prior trigger never enters the new block.
    if len(list(Path("work").glob("hits-*.parquet"))) != 32:
        raise ValueError("Missing weekly slices")
    cohort.split = START
    cohort.stop = END
    base = cohort.sql

    def scored(q):
        return base(q.replace("score>=60", f"score>={level}"))

    cohort.sql = scored
    # Reuse the same selection policy on a different number of partitions.
    rows = cohort.query
    from collections import defaultdict

    scored(f"""create temp table triggers as with scores as (
        select *, (25*shares-125*amount)//shares + least(25,amount//400000000)
          +least(10,(hashes-1)*3) + (mkt*20)//turnover
          +case when t-first_t<=604800 then 20 else greatest(0,20*(2419200-(t-first_t))//2419200) end as score
        from 'work/hits-*.parquet')
        select * from scores where score>={level}
        qualify row_number() over(partition by w,m,k order by t)=1""")
    records = rows("""select t.*,event_id,condition_id,slug,question,event_slug,event_title,
         if(k=1,answer1,answer2) outcome,if(k=1,token1,token2) token
         from triggers t left join 'markets.parquet' on try_cast(id as bigint)=m order by t.t,t.w,m,k""")
    groups = defaultdict(list)
    for r in records:
        if not (r["event_id"] and r["token"] and r["outcome"] and r["slug"]):
            continue
        r["theme"] = cohort.classify(
            " ".join(
                str(r[k] or "")
                for k in ("event_title", "question", "event_slug", "slug")
            )
        )
        groups[r["event_id"]].append(r)
    wallets = set()
    out = []
    for group in groups.values():
        r = group[0]
        if any(x["theme"] == "excluded" for x in group):
            continue
        if any(
            (x["m"], x["k"]) != (r["m"], r["k"]) and x["t"] == r["t"] for x in group
        ):
            continue
        if START <= r["t"] < END - cohort.P["embargo_seconds"]:
            r["fold"] = "blind"
            r["unique"] = r["w"] not in wallets
            out.append(r)
        wallets.add(r["w"])
    Path("cohort.json").write_text(json.dumps(out))
    print("extension", level, len(out), sum(r["unique"] for r in out), flush=True)
    labels.split, labels.stop = START, END
    labels.HOME = ROOT / ("extension" + str(level))
    labels.HOME.mkdir(exist_ok=True)
    (labels.HOME / "locked.json").write_bytes((ROOT / "locked.json").read_bytes())
    labels.materialize("blind")


if __name__ == "__main__":
    if digest() != json.loads((ROOT / "locked.json").read_text())["checks"]:
        raise ValueError("lock mismatch")
    if sys.argv[1] == "build":
        partitions()
    elif sys.argv[1] in ("60", "80"):
        select(int(sys.argv[1]))
