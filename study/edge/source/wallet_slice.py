"""Large-taker first purchases per wallet and event, labels kept separate from signal."""

from extract import *

a, b = 1783641600, 1789344000


def part(lo, hi):
    # Emit the first qualifying buy of a wallet in an event this week.
    con.execute(f"""create or replace temp table trade as select timestamp::bigint ts,
 market_id::bigint m, event_id::bigint eid,nonusdc_side k, address w,
 direction='BUY' buy,usd_amount usd, price px,transaction_hash tx
 from 'users.parquet' where timestamp>={lo} and timestamp<{hi + 4500}
 and role='taker' and direction in ('BUY','SELL') and try_cast(market_id as bigint) is not null and try_cast(event_id as bigint) is not null
 and nonusdc_side in ('token1','token2') and price>0 and price<1 and usd_amount>0""")
    con.execute(f"""create or replace temp table bet as select * from trade
 where ts<{hi} and buy and usd>=500 and px between .05 and .7
 qualify row_number() over(partition by w,eid order by ts,tx,m,k,px)=1""")
    # Matched-size transaction references only. Use buys to enter, sells to exit.
    con.execute("""create or replace temp table ticks as select m,k,ts,buy,median(px) px,min(w) w1,max(w) w2
 from trade semi join bet using(m,k) where usd>=100 group by all""")
    con.execute("""create or replace temp table pos as select b.*,q.ts entry_ts,q.px entry
 from bet b asof left join (select * from ticks where buy) q
 on b.m=q.m and b.k=q.k and b.ts+60<=q.ts
 where q.ts<=b.ts+360 and q.w1=q.w2 and q.w1<>b.w""")
    out = rows("""select p.*,q.ts exit_ts,q.px sold from pos p asof left join (select * from ticks where not buy) q
 on p.m=q.m and p.k=q.k and p.entry_ts+3600<=q.ts
 where q.ts<=p.entry_ts+3900 and q.w1=q.w2 and q.w1<>p.w""")
    # Keep missing labels to audit selection and prevent a later trade replacing a failure.
    labels = {(r["w"], r["eid"]): r for r in out}
    entries = {(r["w"], r["eid"]): r for r in rows("from pos")}
    data = rows("from bet order by ts,tx,m,k,w")
    print(lo, len(data), len(entries), len(labels), flush=True)
    with gzip.open(f"w{lo}.json.gz", "wt") as f:
        json.dump(
            [
                labels.get((r["w"], r["eid"]), entries.get((r["w"], r["eid"]), r))
                for r in data
            ],
            f,
            separators=(",", ":"),
        )
    for tab in ("trade", "bet", "ticks", "pos"):
        con.execute("drop table " + tab)


if __name__ == "__main__":
    for lo in range(a, b, 604800):
        if Path(f"w{lo}.json.gz").exists():
            continue
        hi = min(lo + 604800, b)
        limit = con.execute(f"""select max(coalesce(dictionary_page_offset,data_page_offset)+total_compressed_size)
  from parquet_metadata('users.parquet') where row_group_id in (select row_group_id from parquet_metadata('users.parquet')
  where path_in_schema='timestamp' and stats_min_value::bigint<{hi + 4500})""").fetchone()[
            0
        ]
        while not all(
            Path("uma" + str(i) + ".done").exists()
            for i in range(47991497928, limit, 90000000)
        ):
            time.sleep(5)
        part(lo, hi)
