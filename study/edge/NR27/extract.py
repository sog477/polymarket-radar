from pathlib import Path
import datetime as dt, duckdb, json, gzip, sys, time, hashlib
from acquire import digest

D = duckdb.connect(
    config={"threads": 4, "memory_limit": "3GB", "preserve_insertion_order": False}
)


def q(x):
    c = D.execute(x)
    return [dict(zip([h[0] for h in c.description], r)) for r in c.fetchall()]


def build(d, source):
    f = Path("data", d + ".parquet")
    while not f.exists():
        time.sleep(4)
    assert digest(f) == source["lfs"]["oid"]
    t = int(dt.datetime.fromisoformat(d).replace(tzinfo=dt.UTC).timestamp())
    D.execute(f"""create or replace temp table quotes as select m.eid,m.cid,m.mid,b.asset_id token,b.minute_ts+60 t,
 b.best_bid bid,b.best_ask ask,(b.best_bid+b.best_ask)/2 px,b.asset_id=m.y isyes
 from '{f}' b join markets m on b.condition_id=m.cid and b.asset_id in(m.y,m.n)
 where m.born<=b.minute_ts and b.minute_ts between {t} and {t + 86399} and b.best_ask>0 and b.best_ask<1
 and (best_bid is null or (best_bid>0 and best_bid<best_ask))""")
    print(d, q("select count(*) n,count(distinct eid) e from quotes"), flush=True)
    D.execute(f"""create or replace temp table pairs as with ranked as
 (select *,row_number() over(partition by eid,t,isyes order by if(isyes,-px,ask),cid) rn
 from quotes where t<={t + 86280} and (not isyes or (bid is not null and ask-bid<=.04000000001)))
 select a.eid,a.t,a.isyes,a.cid c1,b.cid c2,a.token tok1,b.token tok2,a.ask p1,b.ask p2,a.px x1,b.px x2
 from ranked a join ranked b using(eid,t,isyes) where a.rn=1 and b.rn=2 and a.cid<>b.cid""")
    D.execute("""create or replace temp table a as select *,p1+.001+.05*(p1+.001)*(.999-p1)+p2+.001+.05*(p2+.001)*(.999-p2) joint
 from pairs where not isyes""")
    D.execute("""create or replace temp table y as select p.*,s.px old1,u.px old2 from pairs p
 join quotes s on p.c1=s.cid and s.t=p.t-600 and s.isyes and s.ask-s.bid<=.04000000001
 join quotes u on p.c2=u.cid and u.t=p.t-600 and u.isyes and u.ask-u.bid<=.04000000001
 where p.isyes and s.px>=.5 and s.px>u.px and x2 between .05 and .35 and x2-u.px>=.03-1e-10 and s.px-x1>=.03-1e-10""")
    info = q("""select (select count(*) from quotes) quotes_n,(select count(distinct eid) from quotes) events,
 count(*) paired_minutes,count(distinct eid) no_events,min(p1+p2) min_pair,sum((p1+p2<1-1e-9)::int) gross,
 sum((joint<1-1e-9)::int) net,(select count(*) from y) movement_n from a""")[0]
    A = q(
        "select * from a where joint<1-1e-9 qualify row_number() over(partition by eid order by t)=1 order by t,eid"
    )
    B = q(
        "select * from y qualify row_number() over(partition by eid order by t)=1 order by t,eid"
    )
    print(d, info, len(A), len(B), flush=True)
    targets = []
    for i, r in enumerate(A + B):
        for leg in [1, 2] if not r["isyes"] else [2]:
            for delay in (60, 120):
                targets.append(
                    (
                        i,
                        leg,
                        delay,
                        r["tok" + str(leg)],
                        r["c" + str(leg)],
                        r["t"] + delay - 60,
                    )
                )
    if targets:
        D.execute(
            "create or replace temp table targets(i int,leg int,delay int,asset_id varchar,condition_id varchar,minute_ts bigint)"
        )
        D.executemany("insert into targets values(?,?,?,?,?,?)", targets)
        for row in q(
            f"""select i,leg,delay,best_bid,best_ask,bids_json,asks_json from '{f}' join targets using(asset_id,minute_ts,condition_id)"""
        ):
            r = (A + B)[row.pop("i")]
            k = str(row.pop("leg")) + "_" + str(row.pop("delay"))
            assert k not in r
            r[k] = row
    with gzip.open(d + ".json.gz", "wt") as out:
        json.dump(dict(day=d, info=info, A=A, B=B), out)


if __name__ == "__main__":
    assert digest("protocol.json") == Path("locked.sha256").read_text().split()[0]
    D.execute(
        "create table prev as select unnest(?::varchar[]) eid",
        [json.load(gzip.open("excluded.json.gz"))],
    )
    D.execute("""create temp table markets as select id mid,condition_id cid,event_id eid,epoch(created_at) born,token1 y,token2 n
 from '../cache/markets.parquet' anti join prev on event_id=prev.eid
 where neg_risk=1 and event_id<>'' and condition_id<>'' and answer1='Yes' and answer2='No' and token1<>token2
 and created_at<'2026-06-28T00:00:00Z' qualify count(*) over(partition by condition_id)=1""")
    print(q("select count(*) n from markets"), flush=True)
    for d, src in json.load(open("objects.json")).items():
        if not Path(d + ".json.gz").exists():
            build(d, src)
