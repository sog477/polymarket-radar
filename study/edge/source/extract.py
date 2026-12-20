"""Run from raw cache. Make signal-time, execution-time and exit L2 slices."""

import datetime as dt, duckdb, json, gzip, sys, time
from pathlib import Path

P = json.load(open("protocol.json"))
con = duckdb.connect(
    config={"threads": 4, "memory_limit": "3GB", "preserve_insertion_order": False}
)


def rows(sql):
    c = con.execute(sql)
    keys = [k[0] for k in c.description]
    return [dict(zip(keys, r)) for r in c.fetchall()]


def one(day):
    start = int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.UTC).timestamp())
    assert Path(day + ".ok").exists()
    print(day, flush=True)
    con.execute(f"""create or replace temp table flow as
 select market_id m,nonusdc_side k,address w,(timestamp//300+1)*300 t,
 timestamp ts, transaction_hash tx,usd_amount cash,token_amount qty,direction='BUY' buy
 from 'users.parquet' where timestamp>={start + 300} and timestamp<{start + 86400 - 2100}
 and role='taker' and price>0 and price<1 and usd_amount>0 and token_amount>0
 and nonusdc_side in ('token1','token2') and market_id is not null""")
    con.execute("""create or replace temp table fired as
 with a as (select m,k,w,t,sum(cash) amt,sum(qty) size_,count(distinct tx) n,
 min(tx) tx,sum(qty) filter(where ts<t-180) first2,sum(qty) filter(where ts>=t-180) last3
 from flow where buy group by all having amt>=1000 and amt/size_<=.40),
 b as (select a.*,event_id eid,condition_id cid,slug,question,event_title,
 if(k='token1',token1,token2) tok,if(k='token1',token2,token1) opp,
 if(k='token1',answer1,answer2) outcome,outcome_prices,closed from a join 'markets.parquet' on m=id
 where event_id is not null and token1<>token2)
 select * from b qualify row_number() over(partition by eid order by t,amt desc,w,m,k)=1
 and count(*) over(partition by eid,t,amt)=1""")
    data = rows("""select s.*,f.peers,f.net,f.selfsell from fired s join (
 select a.m,a.t,a.k,count(distinct f.w) filter(where f.buy and f.cash>=100) peers,
 sum(if(f.buy,1,-1)*f.cash) net, sum(if(f.w=a.w and not f.buy,f.cash,0)) selfsell
 from fired a join flow f using(m,t,k) group by all) f using(m,t,k) order by t,eid""")
    print("events", len(data), flush=True)
    con.execute("drop table flow")
    con.execute("""create or replace temp table targets as
 select eid, cid,tok asset_id,t+delta minute_ts,delta,'F' leg from fired,unnest([-360,-240,-60,0,60,1800,1860]) u(delta)
 union all select eid,cid,opp,t+delta,delta,'R' from fired,unnest([0,60,1800,1860]) u(delta)""")
    snaps = rows(f"""select eid,leg,delta,bids_json,asks_json from '{day}.parquet' b join targets a
 using(asset_id,minute_ts) where b.condition_id=a.cid""")
    idx = {r["eid"]: r for r in data}
    for b in snaps:
        s = idx[b["eid"]]
        key = b["leg"] + str(b["delta"])
        assert key not in s
        s[key] = [json.loads(b[v] or "[]") for v in ["bids_json", "asks_json"]]
    with gzip.open(day + ".json.gz", "wt") as out:
        json.dump(data, out, separators=(",", ":"))
    print("books", len(snaps), flush=True)


if __name__ == "__main__":
    for d in sys.argv[1:] or P["days"]:
        if Path(d + ".json.gz").exists():
            continue
        while not (Path(d + ".ok").exists() and Path(d + ".parquet").exists()):
            time.sleep(5)
        one(d)
