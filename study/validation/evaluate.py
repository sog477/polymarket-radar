"""Evaluate locked predictions. No fitting or threshold search on test data."""
import math,random,json,csv
from statistics import mean,median
from datetime import datetime,UTC
from calibration import ROOT,P,MODELS,load,predict,digest,outcome,cost,train_models

def avg(values):
    return mean(values) if values else None
def interval(y):
    n=len(y)
    if not n:return None
    z=1.96
    p=mean(y)
    d=1+z*z/n
    return [(p+z*z/(2*n)+sign*z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/d for sign in (-1,1)]
def bootstrap(values):
    if len(values)<2:return None
    rng=random.Random(20261219)
    means=sorted(mean(rng.choices(values,k=len(values))) for _ in range(2000))
    return [means[49],means[1949]]

def augment(rows,model):
    for r in rows:
        r['utc']=datetime.fromtimestamp(r['t'],UTC).isoformat()
        r["net"]=outcome(r)
        r["vwap"]=r['amount']/r['shares']
        r['notional']=r['amount']/1e6
        r['gross']=outcome(r,slip=0,fee=False)
        r['prediction']={m:predict(r,model['models'][m]) for m in MODELS}
        r['selected']=r['prediction']['full']>=model['cutoff']
        r['settlement']=None
        if r['entry_px'] is not None:
            p=min(1,r['entry_px']+P['slip_each'])
            if r['final'] is not None:
                r['settlement']=r['final']/(p+cost(p))-1
        r['focus']=r['theme'] in P['focus']
    return rows

def summarize(records):
    entered=[x for x in records if x['entry_px'] is not None]
    labeled=[x for x in entered if x['net'] is not None]
    net=[x['net'] for x in labeled]
    y=[v>0 for v in net]
    settlement=[x['settlement'] for x in entered if x['settlement'] is not None]
    risk=[x['net'] if x['net'] is not None else -1 for x in entered]
    return dict(signals=len(records),entries=len(entered),n=len(net),wins=sum(y),hit=avg(y),ci=interval(y),
                mean=avg(net),median=median(net) if net else None,ex_best=avg(sorted(net)[:-1]),
                zero_cost=avg([x['gross'] for x in labeled]),exit_loss_stress=avg(risk),
                settlement_n=len(settlement),settlement_wins=sum(v>0 for v in settlement),
                settlement_mean=avg(settlement),settlement_ex_best=avg(sorted(settlement)[:-1]),
                predicted=avg([x['prediction']['full'] for x in labeled]),
                brier={m:avg([(x['prediction'][m]-int(x['net']>0))**2 for x in labeled]) for m in MODELS})

def report(rows):
    out={}
    for fold in ('train','blind'):
        all_rows=[r for r in rows if r['fold']==fold]
        s=[r for r in all_rows if r['unique']]
        sets={'all':all_rows,'strict':s,'focus':[r for r in s if r['focus']],
              'high':[r for r in s if r['selected']],'rest':[r for r in s if not r['selected']],
              '80+':[r for r in s if r['score']>=80],
              'other_non_sport':[r for r in s if not r['focus'] and r['theme'] not in ('sports','fast')]}
        for cat in set(r['theme'] for r in rows):
            sets[cat]=[r for r in s if r['theme']==cat]
        for month in sorted(set(r['utc'][:7] for r in s)):
            sets[month]=[r for r in s if r['utc'][:7]==month]
        out[fold]={k:summarize(sets[k]) for k in sorted(sets)}
        if fold=='blind':
            data=[r for r in s if r['net'] is not None]
            diff=[(r['prediction']['full']-(r['net']>0))**2-(r['prediction']['behavior']-(r['net']>0))**2 for r in data]
            out['paired_brier_full_minus_behavior']=dict(delta=avg(diff),boot95=bootstrap(diff))
            out['mean_boot95']=bootstrap([r['net'] for r in data])
    return out

def main():
    model=json.loads((ROOT/'locked.json').read_text())
    if model['checks']!=digest():raise ValueError("protocol, code or training data changed")
    again=train_models()
    for mode in MODELS:
        assert max(abs(a-b) for a,b in zip(model['models'][mode]['beta'],again['models'][mode]['beta']))<1e-8
    rows=augment(load('train')+load('blind'),model)
    strict=[r for r in rows if r['unique']]
    assert len(strict)==len({r['wallet'] for r in strict})==len({r['event_id'] for r in strict})
    result=report(rows)
    (ROOT/'validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    with (ROOT/'signals.csv').open('w',encoding='utf-8-sig',newline='') as f:
        cols="fold unique theme utc event_id event_slug slug question outcome wallet tx score notional vwap hashes entry_ts entry_px exit_ts exit_px net gross final settlement selected".split()
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(cols+list(MODELS))
        for r in rows:
            writer.writerow([r[c] for c in cols]+[r['prediction'][c] for c in MODELS])
    print('blind',result['blind']['strict'])
if __name__=='__main__':main()
