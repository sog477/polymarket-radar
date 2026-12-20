"""Build a chronology before opening any holdout returns."""
import json
from collections import Counter,defaultdict
from pathlib import Path
from screen import sql,epoch
from themes import classify

HOME=Path(__file__).resolve().parent
P=json.loads((HOME/'protocol.json').read_text())
split,stop=epoch('2025-07'),epoch('2025-12')
def query(q):
    cur=sql(q)
    keys=[r[0] for r in cur.description]
    return [dict(zip(keys,r)) for r in cur.fetchall()]

def build():
    if len(list(Path("work").glob("hits-*.parquet")))!=23:
        raise ValueError("need 23 months")
    sql("""create temp table triggers as with scores as (
        select *, (25*shares-125*amount)//shares + least(25,amount//400000000)
          +least(10,(hashes-1)*3) + (mkt*20)//turnover
          +case when t-first_t<=604800 then 20 else greatest(0,20*(2419200-(t-first_t))//2419200) end as score
        from 'work/hits-*.parquet')
        select * from scores where score>=60
        qualify row_number() over(partition by w,m,k order by t)=1""")
    rows=query("""select t.*,event_id,condition_id,slug,question,event_slug,event_title,
         if(k=1,answer1,answer2) outcome,if(k=1,token1,token2) token
         from triggers t left join 'markets.parquet' on try_cast(id as bigint)=m order by t.t,t.w,m,k""")
    groups=defaultdict(list)
    audit=Counter()
    for r in rows:
        audit['wallet_market_direction']+=1
        if not (r['event_id'] and r['token'] and r['outcome'] and r['slug']):
            audit['missing_id']+=1
            continue
        r['theme']=classify(' '.join(str(r[k] or '') for k in ('event_title','question','event_slug','slug')))
        groups[r['event_id']].append(r)
    audit['events']=len(groups)
    out=[]
    wallets=set()
    for group in groups.values():
        r=group[0]
        if any(x['theme']=='excluded' for x in group):
            audit['known_case']+=1
            continue
        if any((x['m'],x['k'])!=(r['m'],r['k']) and x['t']==r['t'] for x in group):
            audit['ambiguous']+=1
            continue
        r['fold']='train' if r['t']<split else 'blind'
        if r['t']+P['embargo_seconds']>=(split if r['t']<split else stop):
            audit['boundary']+=1
            continue
        r['unique']=r['w'] not in wallets
        wallets.add(r['w'])
        out.append(r)
    audit.update({'kept':len(out),'strict':len(wallets)})
    print(audit,Counter((r['fold'],r['theme']) for r in out if r['unique']),flush=True)
    Path("cohort.json").write_text(json.dumps(out))
    Path("audit.json").write_text(json.dumps(audit,indent=2))

if __name__=='__main__':build()
