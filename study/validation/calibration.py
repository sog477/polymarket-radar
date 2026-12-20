"""Train-only ridge logistic calibration of the four-hour print proxy."""
from pathlib import Path
from datetime import datetime, UTC
import json, gzip, math, hashlib
from statistics import mean, pstdev

ROOT=Path(__file__).resolve().parent
P=json.loads((ROOT/'protocol.json').read_text())
THEMES=('government','personnel','ranking','sports','fast','election','asset','other')
MODELS=('constant','price','behavior','full')
def load(fold):
    with gzip.open(ROOT/(fold+'.json.gz'),'rt',encoding='utf8') as f:
        return json.load(f)

def cost(p):
    return P['rate']*p*(1-p)
def outcome(row,*,slip=None,fee=True):
    slip=P['slip_each'] if slip is None else slip
    if row['entry_px'] is None or row['exit_px'] is None: return None
    ask=min(1.,row['entry_px']+slip)
    bid=max(0.,row['exit_px']-slip)
    return (bid-(cost(bid) if fee else 0))/(ask+(cost(ask) if fee else 0))-1
def variables(r,mode):
    if mode=='constant':return []
    price=r['amount']/r['shares']
    out=[math.log(price/(1-price))]
    if mode=='price':return out
    out.extend([r['score'],math.log(r['amount']/1e6),math.log1p(r['hashes']),
            math.log1p((r['t']-r['first_t'])/3600),r['mkt']/r['turnover']])
    if mode=='full':out.extend(int(r['theme']==name) for name in THEMES)
    return out

def sigmoid(x):
    return 1/(1+math.exp(-min(35.,max(-35.,x))))
def solve(a,b):
    # Pivoted elimination on a small positive definite system.
    n=len(b)
    z=[row+[v] for row,v in zip(a,b)]
    for j in range(n):
        i=max(range(j,n),key=lambda k:abs(z[k][j]))
        z[i],z[j]=z[j],z[i]
        d=z[j][j]
        z[j]=[v/d for v in z[j]]
        for i in range(n):
            if i!=j:
                z[i]=[v-z[i][j]*u for v,u in zip(z[i],z[j])]
    return [row[-1] for row in z]
def transform(r,model):
    values=variables(r,model['mode'])
    return [1.]+[(v-u)/s for v,u,s in zip(values,model['center'],model['scale'])]
def predict(r,model):
    return sigmoid(sum(v*w for v,w in zip(transform(r,model),model['beta'])))

def fit(train,mode):
    if any(r['fold']!='train' or r['t']+P['embargo_seconds']>=1751328000 for r in train):
        raise ValueError('training cutoff violation')
    cols=list(zip(*(variables(r,mode) for r in train)))
    # Keep binary category indicators unscaled, shrinking rare themes more.
    model=dict(mode=mode,center=[mean(c) if i<6 else 0 for i,c in enumerate(cols)],
         scale=[(pstdev(c) or 1.) if i<6 else 1. for i,c in enumerate(cols)])
    x=[transform(r,model) for r in train]
    y=[int(outcome(r)>0) for r in train]
    n=len(x[0])
    beta=[0.]*n
    for _ in range(50):
        p=[sigmoid(sum(w*v for w,v in zip(beta,row))) for row in x]
        grad=[sum((a-b)*v[j] for a,b,v in zip(y,p,x))-(5*beta[j] if j else 0) for j in range(n)]
        h=[[sum(t*(1-t)*row[i]*row[j] for t,row in zip(p,x))+(5 if i==j and i else 0)
              for j in range(n)] for i in range(n)]
        step=solve(h,grad)
        beta=[a+b for a,b in zip(beta,step)]
        if max(map(abs,step))<1e-9:break
    else:raise ValueError('failed to converge')
    model['beta']=beta
    return model

def digest():
    names=['protocol.json','themes.py','screen.py','labels.py','cohort.py','calibration.py','evaluate.py','train.json.gz']
    return {n:hashlib.sha256((ROOT/n).read_bytes()).hexdigest() for n in names}
def train_models():
    train=[r for r in load('train') if r['unique'] and outcome(r) is not None]
    models={m:fit(train,m) for m in MODELS}
    ordered=sorted(predict(r,models['full']) for r in train)
    return dict(n=len(train),models=models,cutoff=ordered[math.ceil(.75*len(ordered))-1])
if __name__=='__main__':
    model=train_models()
    model.update(frozen_at=datetime.now(UTC).isoformat(),checks=digest())
    with (ROOT/'locked.json').open('x') as f:json.dump(model,f,indent=2)
    print('training labels',model['n'],'cutoff',model['cutoff'])
