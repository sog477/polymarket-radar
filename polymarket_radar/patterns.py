"""Five retrospective evidence screens over public fills and dated evidence.
Results are deliberately separate from the two alert scores used for trading tests.
"""
import json
from collections import Counter, defaultdict, deque
from decimal import Decimal as D
from pathlib import Path

from .models import Trade, jsonable
from .onchain import LABELS
from .replay import import_file, open_archive


def available(r):
    return max(int(r["timestamp"]), int(r.get("known_at", r["timestamp"])))


def sources(evidence, cutoff):
    ignored = set(LABELS) | {"0x" + "0"*40} | {s.lower() for s in evidence.get("exclude", [])}
    edges = defaultdict(dict)
    for r in evidence.get("funding", []):
        if available(r) > cutoff or r.get("public") or not r.get("tx"):
            continue
        chain, src, wallet = r["chain"], r["source"], r["wallet"].lower()
        if chain == "Polygon":
            src = src.lower()
        if not src or src.lower() in ignored or src.lower() == wallet or D(str(r["amount"])) <= 0:
            continue
        edges[(chain,src)].setdefault(wallet, []).append(r)
    return {k:v for k,v in edges.items() if 2 <= len(v) <= 20}


def coordinated(group, edges, seconds, minimum):
    queue, totals = deque(), Counter()
    out = []
    for r in group:
        while queue and queue[0].timestamp < r.timestamp - seconds:
            t = queue.popleft()
            totals[t.wallet] -= t.notional if t.side=="BUY" else -t.notional
            if totals[t.wallet] == 0:
                del totals[t.wallet]
        queue.append(r)
        if r.side != "BUY":
            totals[r.wallet] -= r.notional
            continue
        totals[r.wallet] += r.notional
        if totals[r.wallet] < minimum:
            continue
        members = sorted(w for w,n in totals.items() if n >= minimum)
        if len(members) < 2:
            continue
        txs = {t.transaction_hash for t in queue if t.wallet in members and t.side=="BUY"}
        if len(txs) < 2:
            continue
        shared = []
        for (chain,src), inputs in edges.items():
            proof = {w:[e["tx"] for e in inputs.get(w,[]) if available(e) <= r.timestamp]
                     for w in members}
            proof = {w:tx for w,tx in proof.items() if tx}
            if len(proof) >= 2:
                shared.append(dict(chain=chain, source=src, transfers=proof))
        candidate = dict(condition_id=r.condition_id, token=r.token_id, outcome=r.outcome,
                         timestamp=r.timestamp, members=members, amounts={w:totals[w] for w in members},
                         shared=shared, transactions=sorted(txs))
        if not out or out[-1]["timestamp"] < r.timestamp - seconds:
            out.append(candidate)
        elif (bool(shared),len(members)) > (bool(out[-1]["shared"]),len(out[-1]["members"])):
            out[-1] = candidate
    return out


def exclusion(groups, window, minimum):
    results = []
    for (event, wallet), group in groups.items():
        q, net, spent = deque(), Counter(), Counter()
        best = None
        for t in group:
            while q and q[0].timestamp < t.timestamp - window:
                old = q.popleft()
                sign = 1 if old.side == "BUY" else -1
                net[old.condition_id] -= sign*old.size
                spent[old.condition_id] -= sign*old.notional
            if t.outcome.lower() != "no":
                continue
            q.append(t)
            sign = 1 if t.side == "BUY" else -1
            net[t.condition_id] += sign*t.size
            spent[t.condition_id] += sign*t.notional
            if t.side != "BUY" or spent[t.condition_id] < minimum:
                continue
            active = {c:n for c,n in spent.items() if net[c]>0 and n>=minimum}
            if len(active) >= 2 and (not best or sum(active.values()) > best["total"]):
                best = dict(event=event, wallet=wallet, timestamp=t.timestamp,
                            total=sum(active.values()), no_cash_outflow=active,
                            txs=sorted({x.transaction_hash for x in q if x.condition_id in active}))
        if best:
            results.append(best)
    return results


def interests(evidence, indexed, cutoff):
    """Strictly earlier fills only. Missing transfer/split history limits interpretation."""
    counts = Counter()
    matches = []
    for a in evidence.get("actions", []):
        role = a["role"]
        if role not in {"vote","proposal"}:
            raise ValueError("role must be vote or proposal")
        if available(a)>cutoff:
            continue
        actor, cid = a["actor"].lower(), a["condition_id"].lower()
        outcome = a["outcome"].lower()
        if outcome not in {"yes","no"} or not a.get("reference"):
            counts[role+"_unsupported"] += 1
            continue
        counts[role+"_checked"] += 1
        wallets = {actor:"direct"}
        for link in evidence.get("links", []):
            if (link["actor"].lower()==actor and link.get("reference") and available(link)<=cutoff
                    and int(link["timestamp"])<=int(a["timestamp"])):
                wallets[link["wallet"].lower()] = link["reference"]
        for w, proof in wallets.items():
            earlier = [t for t in indexed.get((cid,w),()) if t.timestamp < int(a["timestamp"])
                       and t.outcome.lower() in {"yes","no"}]
            if not earlier:
                continue
            balance = Counter()
            for t in earlier:
                balance[t.outcome.lower()] += t.size if t.side=="BUY" else -t.size
            exposure = balance[outcome]-balance["no" if outcome=="yes" else "yes"]
            status = ("incomplete_inventory" if min(balance.values()) < 0 else
                      "aligned" if exposure>0 else "opposed" if exposure<0 else "flat")
            counts[role+"_"+status] += 1
            matches.append(dict(action=a,wallet=w,link=proof,status=status,
                                observed_shares=dict(balance),net_aligned=exposure,
                                trades=len(earlier),last_trade=earlier[-1].transaction_hash))
    return dict(coverage=dict(counts),matches=matches)


def flows(events, markets, cutoff, seconds, minimum):
    results = []
    for event in events:
        if available(event)>cutoff:
            continue
        cid, anchor = event["condition_id"].lower(), available(event)
        totals = defaultdict(lambda:[D(0)]*3)
        for t in markets.get(cid,[]):
            slot = (t.timestamp-anchor)//seconds + 2
            if 0<=slot<=2:
                totals[(t.wallet,t.token_id,t.outcome)][slot] += t.notional if t.side=="BUY" else -t.notional
        for (w,tok,out), (base,before,after) in totals.items():
            complete = cutoff>=anchor+seconds-1
            if max(before,after) < minimum:
                continue
            results.append(dict(event=event,anchor=anchor,wallet=w,token=tok,outcome=out,
                                previous=base,pre=before,post=after if complete else None,
                                pre_jump=before-max(base,0)>=minimum,
                                post_jump=after-max(before,0)>=minimum if complete else None))
    return results


def analyze(trades, evidence, *, as_of, seconds=300, window=86400, minimum=1000, around=3600):
    minimum = D(str(minimum))
    if not minimum.is_finite() or min(seconds,window,around,minimum)<=0:
        raise ValueError("positive window and amount required")
    unique = {(t.condition_id,t.key):t for t in trades if t.timestamp<=as_of}
    tokens, events, wallets, markets = (defaultdict(list) for _ in range(4))
    for t in sorted(unique.values(),key=lambda t:(t.timestamp,t.key)):
        cid = t.condition_id
        tokens[cid,t.token_id].append(t)
        wallets[cid,t.wallet].append(t)
        markets[cid].append(t)
        meta = evidence.get("markets",{}).get(cid,{})
        if meta.get("exclusive") is True and meta.get("event_id"):
            events[meta["event_id"],t.wallet].append(t)
    edges = sources(evidence,as_of)
    return jsonable(dict(as_of=as_of, fills=len(unique),
        coordinated=[x for ts in tokens.values() for x in coordinated(ts,edges,seconds,minimum)],
        exclusions=exclusion(events,window,minimum),
        interests=interests(evidence,wallets,as_of),
        announcement_flows=flows(evidence.get("announcements",[]),markets,as_of,around,minimum),
        caveat="仅限已观测成交。净买入未含铸造、赎回及转账。未匹配不排除关联，时间接近不证明共同控制。"))


def command(args):
    db = open_archive(":memory:")
    try:
        for path in args.input:
            import_file(db,path)
        evidence = json.loads(args.evidence.read_text(encoding="utf8"))
        trades = (Trade.from_api(json.loads(r[0])) for r in db.execute("SELECT payload FROM fills"))
        data = analyze(trades,evidence,as_of=args.as_of,seconds=args.seconds,
                       window=args.window,minimum=args.minimum,around=args.around)
    finally:
        db.close()
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
    print(json.dumps(dict(fills=data["fills"],groups=len(data["coordinated"]),
                     exclusions=len(data["exclusions"]),actions=data["interests"]["coverage"],
                     flows=len(data["announcement_flows"]))))
    return 0


def register(sub):
    p=sub.add_parser("patterns",help="离线分析多钱包、跨候选、投票、提案与公告前后资金流")
    p.add_argument("--input",action="append",required=True,type=Path)
    p.add_argument("--evidence",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    for k,v in (("seconds",300),("window",86400),("around",3600),("minimum",1000)):
        p.add_argument("--"+k,type=int,default=v)
    p.add_argument("--as-of",type=int,required=True)
    p.set_defaults(func=command)
