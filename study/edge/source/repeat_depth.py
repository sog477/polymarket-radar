from extract import *
from gamma import resolve
import csv

signals = list(csv.DictReader(open("wallet_trades.csv", encoding="utf-8-sig")))
pool = []
for x in signals:
    if x["method"] != "repeat":
        continue
    t = int(x["ts"])
    d = dt.datetime.fromtimestamp(t, dt.UTC).date().isoformat()
    if d not in ("2026-08-08", "2026-08-09") or t % 86400 >= 82680:
        continue
    pool.append([x["m"], x["k"], t, d, x["w"], x["tx"]])
con.execute(
    "create table g(m varchar,k varchar,t bigint,d varchar,w varchar,tx varchar)"
)
con.executemany("insert into g values (?,?,?,?,?,?)", pool)
data = rows("""select m,k,t,d,w,tx,slug,condition_id cid,if(k='token1',token1,token2) tok,
 if(k='token1',token2,token1) opp,closed,outcome_prices,event_id eid
 from g join 'markets.parquet' on id=m order by t,tx""")
idx = {r["eid"]: r for r in data}
print(len(idx), flush=True)
confirmed = {}
for i in range(0, len(data), 24):
    confirmed.update(resolve([r["cid"] for r in data[i : i + 24]]))
for day in ("2026-08-08", "2026-08-09"):
    while not Path(day + ".parquet").exists():
        time.sleep(3)
    print(day, flush=True)
    con.execute(
        "create or replace temp table slots(eid varchar,asset_id varchar,cid varchar,minute_ts bigint,tag varchar)"
    )
    con.executemany(
        "insert into slots values(?,?,?,?,?)",
        [
            (
                s["eid"],
                s["tok"],
                s["cid"],
                (s["t"] + 59) // 60 * 60 + lag,
                "F" + str(lag),
            )
            for s in data
            if s["d"] == day
            for lag in [0, 60, 3600, 3660]
        ],
    )
    for r in rows(
        f"""select eid,tag,bids_json,asks_json from '{day}.parquet' b join slots using(asset_id,minute_ts) where b.condition_id=slots.cid"""
    ):
        s = idx[r["eid"]]
        s[r["tag"]] = [json.loads(r[k] or "[]") for k in ("bids_json", "asks_json")]
for s in data:
    s["verified"] = confirmed.get(s["cid"], {}).get(s["tok"])
with gzip.open("repeat_depth.json.gz", "wt") as f:
    json.dump(data, f, separators=(",", ":"))
