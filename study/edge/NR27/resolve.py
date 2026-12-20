import json, gzip, urllib.request as u, time
from pathlib import Path
import duckdb


def lookup(part):
    url = (
        "https://gamma-api.polymarket.com/markets?closed=true&limit=50&condition_ids="
        + "&condition_ids=".join(part)
    )
    with u.urlopen(url, timeout=45) as f:
        result = json.load(f)
    assert all(r["conditionId"] in part for r in result)
    return {
        r["conditionId"]: {
            k: r.get(k)
            for k in (
                "clobTokenIds",
                "outcomePrices",
                "umaResolutionStatus",
                "negRiskMarketID",
                "closed",
                "slug",
                "negRisk",
                "closedTime",
                "feeSchedule",
            )
        }
        for r in result
    }


for day in json.load(open("objects.json")):
    out = Path(day + ".labels.json")
    if out.exists():
        continue
    while not Path(day + ".json.gz").exists():
        time.sleep(4)
    time.sleep(0.25)
    x = json.load(gzip.open(day + ".json.gz"))
    ids = sorted({s[k] for s in x["A"] + x["B"] for k in ("c1", "c2")})
    result = {}
    for i in range(0, len(ids), 24):
        for j in range(3):
            try:
                result.update(lookup(ids[i : i + 24]))
                break
            except OSError as ex:
                print(ex, flush=True)
                time.sleep(2**j)
    D = duckdb.connect(config={"threads": 3, "memory_limit": "2GB"})
    D.execute("create temp table need as select unnest(?::varchar[]) cid", [ids])
    rows = D.execute(
        "select condition_id,slug,token1,token2,closed,outcome_prices,question from '../cache/markets.parquet' semi join need on condition_id=cid"
    ).fetchall()
    out.write_text(
        json.dumps(
            {
                c: dict(
                    slug=s,
                    y=y,
                    n=n,
                    closed=cl,
                    prices=p,
                    question=q,
                    gamma=result.get(c),
                )
                for c, s, y, n, cl, p, q in rows
            },
            ensure_ascii=False,
        )
    )
    print(day, len(ids), len(result), flush=True)
