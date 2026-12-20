from extract import *
import re, collections

d = []
for typ in ("standard", "managed"):
    for r in json.load(open(typ + ".json")):
        text = bytes.fromhex(r["ancillaryData"][2:]).decode(errors="replace")
        ids = set(re.findall(r'market_id[" ]*:\s*"?(\d+)', text))
        if len(ids) != 1:
            continue
        d.append(
            (
                ids.pop(),
                int(r["disputeTimestamp"]),
                r["disputeHash"],
                typ,
                r["id"],
                r["proposedPrice"],
                int(r["settlementTimestamp"] or 0),
            )
        )
print(len(d))
con.execute(
    "create table changes (m varchar,t bigint,tx varchar,oracle varchar,req varchar,proposed varchar,settle bigint)"
)
con.executemany("insert into changes values(?,?,?,?,?,?,?)", d)
con.execute("""create table um as select c.*,event_id eid,condition_id cid,slug,question,answer1,answer2,outcome_prices,closed
 from changes c join 'markets.parquet' on id=m where event_id is not null""")
print(
    rows(
        "select answer1,answer2,count(*) n from um group by all order by n desc limit 5"
    )
)
con.execute("""create table hits as select * from um where t>=1783641600 and t<1789344000 and answer1='Yes' and answer2='No' and proposed in ('0','1000000000000000000')
 qualify row_number() over(partition by eid order by t,m,tx)=1""")
print(rows("select count(*) n from hits"))
con.execute(
    """create table sample as select slug,epoch(ts)::bigint qt,bid,ask from 'q/2026*.parquet' semi join hits using(slug)"""
)
out = rows("""select h.*,s.qt,s.bid,s.ask from hits h left join sample s on h.slug=s.slug
 and s.qt between h.t+60 and h.t+3660 and (h.settle=0 or s.qt<h.settle) and 0<s.bid and s.bid<s.ask and s.ask<1
 qualify row_number() over(partition by h.eid order by s.qt,s.ask desc)=1 order by t,eid""")
print(len(out), sum(x["qt"] != None for x in out))
with gzip.open("uma.json.gz", "wt") as f:
    json.dump(out, f)
with gzip.open("disputes.json.gz", "wt") as f:
    json.dump(rows("select * from um order by t,tx"), f)
