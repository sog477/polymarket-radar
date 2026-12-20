"""Rebuild observable proxy labels, with explicit gaps. Run train before blind."""
import ast, json, sys, gzip
from screen import sql,epoch
from cohort import HOME,P,split,stop,query
from pathlib import Path

def materialize(fold):
    if fold=='blind' and not (HOME/'locked.json').exists():
        raise ValueError("fit and lock train first")
    lo,hi=(epoch('2024-01'),split) if fold=='train' else (split,stop)
    data=[r for r in json.loads(Path("cohort.json").read_text()) if r["fold"]==fold]
    sql("create temp table targets (m uinteger,k utinyint,w ubigint,t bigint)")
    sql("select 1").executemany("insert into targets values(?,?,?,?)",[(r['m'],r['k'],r['w'],r['t']) for r in data])
    sql(f"""create temp table obs as
          select u.market_id::uinteger m, u.timestamp::bigint ts, u.address, u.price px,
             u.usd_amount usd, u.token_amount qty, u.transaction_hash tx, u.log_index idx,
             u.role as who, t.t, hash(u.address)=t.w as own
          from 'users.parquet' u join targets t on u.market_id::uinteger=t.m
              and if(u.nonusdc_side='token1',1,2)=t.k
          where u.timestamp>={lo} and u.timestamp<{hi}
              and u.timestamp between t.t and t.t+{P['embargo_seconds']}
              and u.usd_amount>0 and u.token_amount>0 and u.price>0 and u.price<=1
              and u.nonusdc_side in ('token1','token2')""")
    tx={x["m"]:x for x in query("""select m,min(address) wallet, min(tx) tx,count(distinct address) n
        from obs where own and ts=t group by m""")}
    sql("""create temp table prints as select m, ts, median(px) p, count(*) n,
           max(usd) max_usd,max(qty) max_qty
           from obs where not own and who='taker' group by m,ts""")
    for side,start in [('entry',f"t+{P['entry_delay']}"),('exit',f"entry_ts+{P['holding']}")]:
        src="targets" if side=="entry" else "entry"
        sql(f"""create temp table {side} as select s.*,o.ts {side}_ts,o.p {side}_px,o.n {side}_n,
                o.max_usd {side}_usd,o.max_qty {side}_qty
             from {src} s left join prints o on s.m=o.m and o.ts between {start} and {start}+{P['tolerance']}
             qualify row_number() over(partition by s.m order by o.ts)=1""")
    ticks={r["m"]:r for r in query("select * from exit")}
    results={r["m"]:r for r in query("""select id::uinteger m, closed, outcome_prices from 'markets.parquet'
              semi join targets on try_cast(id as uinteger)=m""")}
    for r in data:
        m=r['m']
        if tx[m]['n']!=1:raise ValueError('missing or ambiguous address')
        r.update(wallet=tx[m]['wallet'],tx=tx[m]['tx'])
        r.update(ticks[m])
        r.pop("w")
        row=results[m]
        p=ast.literal_eval(row['outcome_prices'] or '[]')
        r['final']=int(float(p[r['k']-1])) if row['closed'] and sorted(map(float,p))==[0.,1.] else None
    with gzip.open(HOME/(fold+'.json.gz'),'wt',encoding='utf8') as f:json.dump(data,f,ensure_ascii=False)
    print(fold,len(data),'events')
if __name__=='__main__':
    if sys.argv[1] not in ('train','blind'):raise ValueError('fold')
    materialize(sys.argv[1])
