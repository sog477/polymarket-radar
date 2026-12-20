from extract import *

con.execute("""create table f as select lower(funder_address) src,lower(proxy_wallet) w,amount_usdc deposit,
 epoch(first_funding_time)::bigint ft from 'risk.csv' where entity_type is null and name_tag is null and proxy_count between 2 and 10 and unique_counterparties<=100
 and funder_address<>proxy_wallet and amount_usdc>=100 and funder_address<>'0x0000000000000000000000000000000000000000'""")
con.execute("""create table t as select address w, timestamp::bigint ts,market_id m,event_id eid,nonusdc_side k,
 usd_amount v,token_amount qty,direction,transaction_hash tx,min(timestamp::bigint) over(partition by address) first_t
 from 'users.parquet' semi join f on address=w where timestamp<1725926400""")
out = rows("""with buys as (select t.*,src,ft,deposit from t join f using(w)
 where t.first_t>=ft and first_t-ft<=604800 and ts-ft<=604800 and v>=100 and direction='BUY' and eid is not null),
 pairs as (select a.src,a.w w1,b.w w2,a.ft ft1,b.ft ft2,a.deposit dep1,b.deposit dep2,
 a.first_t first1,b.first_t first2,a.ts ts1,b.ts ts2,a.tx tx1,b.tx tx2,a.v v1,b.v v2,a.m,a.k,a.eid
 from buys a join buys b using(src,m,k,eid)
 where a.w<b.w and a.tx<>b.tx and abs(a.ts-b.ts)<=3600 and abs(a.ft-b.ft)<=86400
 qualify row_number() over(partition by a.src,a.eid order by greatest(a.ts,b.ts),a.tx,b.tx,a.w,b.w,a.m,a.k)=1)
 select pairs.*,slug,if(k='token1',answer1,answer2) outcome,closed,outcome_prices from pairs join 'markets.parquet' on m=id order by ts1,src""")
print(rows("select count(*) wallets,count(distinct src) sources from f"))
print(len(out), len(set(r["src"] for r in out)), len(set(r["eid"] for r in out)))
with gzip.open("fund.json.gz", "wt") as f:
    json.dump(out, f)
