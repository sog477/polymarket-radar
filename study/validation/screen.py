"""Large archive stage. Run in the directory containing users.parquet and markets.parquet."""
from datetime import UTC, datetime
from pathlib import Path
import time
import duckdb

db=duckdb.connect(config={"memory_limit":"4GB","threads":5,"preserve_insertion_order":False})
def sql(q):
    return db.execute(q)
def epoch(month):
    return int(datetime.fromisoformat(month+'-01').replace(tzinfo=UTC).timestamp())

months=[f"{y}-{m:02}" for y in range(2022,2026) for m in range(1,13) if '2022-11'<=f"{y}-{m:02}"<='2025-12']
def build(month,left,right):
    a,b=epoch(left),epoch(right)
    # Group simultaneous fills before scoring. Amounts are integer micro-units.
    sql(f"""create temp table u as select
     timestamp::bigint t, hash(address) w, market_id::uinteger m,
     if(nonusdc_side='token1',1,2)::utinyint k, direction='BUY' isbuy,
     round(usd_amount*1e6)::bigint cash,round(token_amount*1e6)::bigint qty,
     price<=0.2 and price>0 low, hash(transaction_hash) tx
     from 'users.parquet' where timestamp>={a-7200} and timestamp<{b}
     and usd_amount>0 and token_amount>0 and nonusdc_side in ('token1','token2')
     and market_id is not null """)
    print(month,sql(f"select count(*) from u where t>={a}").fetchone(),flush=True)
    sql(f"""copy (select w,m,min(t) first_t,sum(cash)::bigint total from u where t>={a}
      group by w,m) to 'work/{month}.parquet' (format parquet,compression zstd)""")
    if a>=epoch('2024-01'):
        # Below 1,000 for the entire interval including overlap cannot trigger.
        sql("""create temp table possible as select w,m,k from u where isbuy group by all
               having sum(cash)>=1000000000 and bool_or(low)""")
        sql(f"""create temp table candidates as
         with ticks as (select w,m,k,t,sum(cash)::bigint cost,sum(qty)::bigint units,
           count(distinct tx) n,bool_or(low) ok
           from u semi join possible using(w,m,k) where isbuy group by w,m,k,t),
         windows as (select w,m,k,t,ok,sum(cost) over win as amount,
           sum(units) over win as shares,sum(n) over win as hashes
           from ticks window win as (partition by w,m,k order by t range between 7200 preceding and current row))
         select w,m,k,t,amount::bigint amount,shares::bigint shares,hashes::bigint hashes
           from windows where ok and t>={a} and amount>=1000000000 and amount*5<=shares""")
        sql("drop table possible")
        # Historical totals come from prior months, never current-month final volume.
        prev=[str(p) for p in sorted(Path('work').glob('????-??.parquet')) if p.stem<month]
        sql(f"""create temp table past as select w,m,min(first_t) ft,sum(total)::bigint ttl
              from read_parquet({prev!r}) semi join (select distinct w from candidates) using(w) group by w,m""")
        sql(f"""create temp table prefix as select w,t,m,
              min(t) over (partition by w) ft,
              sum(flow) over(partition by w order by t range between unbounded preceding and current row)::bigint wallet_total,
              sum(flow) over(partition by w,m order by t rows between unbounded preceding and current row)::bigint mkt_total
              from (select w,t,m,sum(cash)::bigint flow from u semi join
              (select distinct w from candidates) using(w) where t>={a} group by w,t,m)""")
        sql(f"""copy (select c.*,least(p.ft,h.ft) first_t,
              wallet_total+coalesce(h.ttl,0) turnover,mkt_total+coalesce(g.ttl,0) mkt
              from candidates c join prefix p using(w,m,t)
              left join (select w,min(ft) ft,sum(ttl)::bigint ttl from past group by w) h using(w)
              left join past g using(w,m)) to 'work/hits-{month}.parquet' (format parquet)""")
        for name in ['candidates','past','prefix']:
            sql('drop table '+name)
    sql("drop table u")

if __name__=='__main__':
    Path('work').mkdir(exist_ok=True)
    for start,end in zip(months,months[1:]):
        done=Path(f'work/{start}.ok')
        if done.exists():continue
        s=time.monotonic()
        build(start,start,end)
        done.write_text(start)
        print('elapsed',round(time.monotonic()-s,2),flush=True)
