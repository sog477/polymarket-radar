"""Run from the project root with python study/run.py. No network calls."""
import gzip
import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from polymarket_radar.detector import detect_accumulation, detect_disputed_whales
from polymarket_radar.follow import crossings, orders, price_series, simulate, summary
from polymarket_radar.models import Trade, iso_utc
from polymarket_radar.states import States

HERE = ROOT / "study"
STOP = 1797669139
SPLIT = 1796083200  # December 1, 2026 UTC
LEVELS = (60,70,80,90)
states = States.load(HERE / "states.jsonl")


def load(k):
    if k in ("nvidia","uma"):
        base = ROOT / "data" / "cases" / k
        h = json.loads((base/"wallet_trades.json").read_text(encoding="utf8"))
        assert h["meta"]["complete"]
        q = json.loads((base/"context_trades.json").read_text(encoding="utf8"))["data"]
        return dict(histories={h["meta"]["wallet"]:h["data"]},quotes=q,condition_id=q[0]["condition_id"])
    with gzip.open(HERE/(k+".json.gz"),"rt",encoding="utf8") as f:
        return json.load(f)


def selection(dataset):
    starts = {}
    for r in dataset.get("feed",[]):
        t = Trade.from_api(r)
        if t.side=="BUY" and 0<t.price<=Decimal("0.20") and t.notional>=10000:
            key = t.wallet,t.condition_id,t.token_id
            starts[key] = min(starts.get(key,t.timestamp),t.timestamp)
    return starts


def analyze(k):
    data = load(k)
    selected = selection(data)
    histories = data["histories"]
    hits, peaks = [], []
    for wallet, raw in sorted(histories.items()):
        if not raw:
            continue
        h = [Trade.from_api(r) for r in raw if int(r["timestamp"]) < STOP]
        assert all(t.wallet==wallet for t in h)
        if k == "broad":
            for (w,cid,tok), start in selected.items():
                if wallet==w:
                    hits.extend(s for s in crossings(h,States(),LEVELS,start)
                                if (s["condition_id"],s["token_id"])==(cid,tok))
            continue
        cid = data["condition_id"]
        detector = detect_disputed_whales if k in ("uma","satoshi") else detect_accumulation
        kind = "disputed_whale" if detector==detect_disputed_whales else "accumulation"
        for a in detector(h,states=states):
            if a.condition_id==cid:
                peaks.append(dict(wallet=wallet,outcome=a.outcome,score=a.score,ts=a.as_of,
                                  first=a.first_alert_at,amount=float(a.notional)))
        hits.extend(s for s in crossings(h,states,LEVELS) if s["condition_id"]==cid and s["kind"]==kind)
    if k=="broad":
        assert {key[0] for key in selected} == set(histories)
    hits.sort(key=lambda s:(s["ts"],s["wallet"]))
    series = defaultdict(list)
    capacity = defaultdict(Counter)
    seen = set()
    for t in map(Trade.from_api,data["quotes"]):
        if (t.condition_id,t.key) in seen:
            continue
        seen.add((t.condition_id,t.key))
        sizes = capacity[t.condition_id,t.token_id]
        sizes[t.timestamp,t.price] = max(sizes[t.timestamp,t.price],t.size)
        series[t.condition_id,t.token_id].append((t.timestamp,t.price))
    tapes = {key:price_series(vals) for key,vals in series.items()}
    def test(order, **params):
        key = order["condition_id"],order["token_id"]
        stop = SPLIT if k=="broad" and order["ts"]<SPLIT else STOP
        if params.pop("size_check",False):
            params["capacity"] = capacity[key]
        result = simulate(order,tapes.get(key,[]),stop,**params)
        if k=="broad":
            result["period"] = "nov" if order["ts"]<SPLIT else "dec"
        return result
    firsts = sorted(orders(hits),key=lambda s:s["ts"])
    tracks = {}
    for label, params in [("base",{}),("size_check",dict(size_check=True)),("frictionless",dict(fee=0,slip=0)),
                          ("delay_300",dict(delay=300)),("hold_300",dict(horizon=300)),
                          ("hold_7200",dict(horizon=7200)),("wide",dict(slip=.01,fee=.05))]:
        tracks[label] = {}
        for level in LEVELS:
            results = [test(s,**params) for s in firsts if s["threshold"]==level]
            tracks[label][level] = dict(stats=summary(results),orders=results)
            if k=="broad":
                for period in ["nov","dec"]:
                    tracks[label][level][period] = summary(r for r in results if r["period"]==period)
    settle = []
    for order in firsts:
        result = simulate(order,tapes.get((order["condition_id"],order["token_id"]),[]),STOP)
        res = data.get("settle",{}).get(order["condition_id"],{})
        price = res.get("prices",{}).get(order["token_id"])
        if "entry_ts" in result and price in ("0","1") and result["entry_ts"]<res["timestamp"]<STOP:
            settle.append(dict(threshold=order["threshold"],condition_id=order["condition_id"],
                               slug=order["slug"],outcome=order["outcome"],entry=result["buy"],
                               payout=int(price),net_return=result["units"]*int(price)/100-1))
    return dict(wallets=len(histories),verified=sum(bool(h) for h in histories.values()),
                quotes=len(seen),market_feed_rows=len(data.get("feed",[])),
                screened_keys=len(selected),hits=hits,peaks=peaks,scenarios=tracks,
                settlement_secondary=settle,all_wallets_80=[test(s) for s in hits if s["threshold"]==80])


if __name__=="__main__":
    report = {}
    for k in ("nvidia","nobel","maduro","uma","satoshi","axiom","broad"):
        data = report[k] = analyze(k)
        print(k,data["verified"],"/",data["wallets"],"peak",max((r["score"] for r in data["peaks"]),default=None))
        for level,run in data["scenarios"]["base"].items():
            s=run["stats"]
            print(level,s["statuses"],s["wins"],s["mean_return"])
    (HERE/"rescored.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf8")
