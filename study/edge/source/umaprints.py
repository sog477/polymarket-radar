from extract import *

while len(list(Path(".").glob("uma*.done"))) < 100:
    time.sleep(5)
con.execute(
    """create table changes as select u.*,token1,token2 from 'uma.json.gz' u join 'markets.parquet' b on u.m=b.id and u.cid=b.condition_id"""
)
con.execute("""create table ticks as
select b.m,b.t,u.timestamp::bigint ts,if(u.nonusdc_side='token1',1,0) leg,u.usd_amount usd,
 u.price px,u.transaction_hash hash from 'users.parquet' u join changes b on u.market_id=b.m and u.condition_id=b.cid
 where u.timestamp>=1783641600 and u.timestamp<1789351200 and u.timestamp>=b.t+60
 and u.timestamp<b.t+86400 and (b.settle=0 or u.timestamp<b.settle) and u.role='taker' and u.direction='BUY'
 and u.nonusdc_side in ('token1','token2') and u.price>0 and u.price<1""")
out = rows("""select b.*,q.ts,q.leg,q.px,q.usd,q.hash from changes b left join
 (select * from ticks qualify row_number() over(partition by m,leg order by ts,px desc,hash)=1) q using(m)
 order by b.t,b.eid,q.leg""")
with gzip.open("umaprints.json.gz", "wt") as f:
    json.dump(out, f)
print(
    len(out),
    len(set(x["m"] for x in out if x["ts"])),
    sum(x["ts"] is not None and x["ts"] <= x["t"] + 3660 for x in out),
)
