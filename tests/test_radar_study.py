import json
import unittest
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from polymarket_radar.cli import main
from polymarket_radar.follow import crossings, orders, price_series, simulate, summary
from polymarket_radar.models import Trade
from polymarket_radar.patterns import analyze
from polymarket_radar.states import States


def fill(ts, wallet="w", cid="m", outcome="No", size=4000, price=".5", side="BUY", tx=None):
    return Trade(wallet, side, cid + outcome, cid, D(size), D(price), ts,
                 tx or f"{wallet}{cid}{ts}", outcome=outcome)


def analyze_at(rows, evidence=None, end=10000):
    return analyze(rows, evidence or {}, as_of=end, around=60, seconds=100)


class Patterns(unittest.TestCase):
    def test_group_boundaries_and_duplicate(self):
        t = fill(100)
        self.assertFalse(analyze_at([t,t,fill(201,"b")])["coordinated"])
        group = analyze_at([t,t,fill(200,"b")])["coordinated"][0]
        self.assertEqual(group["amounts"]["w"],2000)
        self.assertFalse(group["shared"])

    def test_same_tx_and_distinct_outcomes(self):
        self.assertFalse(analyze_at([fill(1,tx="x"),fill(1,"b",tx="x")])["coordinated"])
        self.assertFalse(analyze_at([fill(1),fill(1,"b",outcome="Yes")])["coordinated"])

    def test_funding_cutoff(self):
        rows = [fill(5),fill(9,"b")]
        edges = [dict(wallet=w,source="FROM",amount=1,chain="Polygon",timestamp=1,tx=w)
                 for w in ("b","w")]
        def check():
            return analyze_at(rows,{"funding":edges})["coordinated"][0]["shared"]
        self.assertTrue(check())
        edges[0]["known_at"]=10
        self.assertFalse(check())
        edges[0]["public"]=True
        edges[0]["known_at"]=1
        self.assertFalse(check())

    def test_exclusion_requires_exclusive_event(self):
        rows = [fill(1),fill(3,cid="n")]
        e={"markets":{c:dict(event_id="x",exclusive=True) for c in ("m","n")}}
        self.assertTrue(analyze_at(rows,e)["exclusions"])
        e["markets"]["n"]["exclusive"]=False
        self.assertFalse(analyze_at(rows,e)["exclusions"])
        e["markets"]["n"].update(exclusive=True,event_id="y")
        self.assertFalse(analyze_at(rows,e)["exclusions"])

    def test_no_sale_and_expiry(self):
        e={"markets":{c:dict(event_id="x",exclusive=True) for c in ("m","n")}}
        self.assertFalse(analyze_at([fill(1),fill(2,side="SELL"),fill(3,cid="n")],e)["exclusions"])
        self.assertFalse(analyze_at([fill(1),fill(87000,cid="n")],e,90000)["exclusions"])

    def test_vote_known_later_no_backfill(self):
        event=dict(timestamp=100,known_at=200,role="vote",actor="W",
                   condition_id="m",reference="id",outcome="No")
        rows=[fill(10),fill(100,side="SELL"),fill(150)]
        e={"actions":[event]}
        self.assertFalse(analyze_at(rows,e,199)["interests"]["matches"])
        match=analyze_at(rows,e,200)["interests"]["matches"][0]
        self.assertEqual(match["net_aligned"],4000)
        self.assertEqual(match["trades"],1)
        self.assertEqual(match["status"],"aligned")

    def test_proxy_requires_evidence(self):
        a=dict(role="proposal",timestamp=50,actor="v",condition_id="m",
               reference="tx",outcome="Yes")
        link=dict(actor="v",wallet="w",timestamp=20,known_at=80,reference="chain")
        e={"actions":[a],"links":[link]}
        self.assertFalse(analyze_at([fill(1)],e,79)["interests"]["matches"])
        self.assertEqual(analyze_at([fill(1)],e,80)["interests"]["matches"][0]["status"],"opposed")
        self.assertEqual(analyze_at([fill(1,side="SELL")],e)["interests"]["matches"][0]["status"],
                         "incomplete_inventory")

    def test_flat_and_nonbinary(self):
        a=dict(role="vote",actor="w",condition_id="m",timestamp=50,reference="id",outcome="Yes")
        rows=[fill(1),fill(2,outcome="Yes")]
        self.assertEqual(analyze_at(rows,{"actions":[a]})["interests"]["matches"][0]["status"],"flat")
        a["outcome"]="early"
        self.assertEqual(analyze_at(rows,{"actions":[a]})["interests"]["coverage"]["vote_unsupported"],1)

    def test_announcement_delayed(self):
        rows=[fill(30),fill(101),fill(120),fill(180)]
        e={"announcements":[dict(condition_id="m",timestamp=90,known_at=120)]}
        self.assertFalse(analyze_at(rows,e,119)["announcement_flows"])
        r=analyze_at(rows,e,120)["announcement_flows"][0]
        self.assertEqual((r["previous"],r["pre"],r["post"]),(2000,2000,None))
        self.assertFalse(r["pre_jump"])
        self.assertEqual(analyze_at(rows,e)["announcement_flows"][0]["post"],2000)


class Paper(unittest.TestCase):
    def setUp(self):
        self.signal=dict(wallet="a",condition_id="m",token_id="t",ts=100,threshold=80)
        self.tape=price_series([(100,.01),(159,.05),(160,.30),(160,.50),(1960,.50)])

    def test_no_peek_same_second_and_fee(self):
        result=simulate(self.signal,self.tape,3000,fee=0,slip=0)
        self.assertEqual(result["entry"],.4)
        self.assertAlmostEqual(result["pnl"],25)
        self.assertLess(simulate(self.signal,self.tape,3000)["pnl"],25)

    def test_bounds_and_capacity(self):
        self.assertEqual(simulate(self.signal,self.tape,1960)["status"],"purged")
        self.assertEqual(simulate(self.signal,self.tape,3000,capacity={})["status"],"no_entry")
        self.assertEqual(simulate(self.signal,self.tape,3000,
                                   capacity={(160,D(".4")):300})["status"],"no_exit")

    def test_missing_not_zero(self):
        a=simulate(self.signal,self.tape[:-1],3000)
        b=simulate(self.signal,[],3000)
        self.assertEqual(a["status"],"no_exit")
        self.assertEqual(b["status"],"no_entry")
        self.assertIsNone(summary([a,b])["mean_return"])
        self.assertEqual(summary([a,b])["missing_exit_as_loss"],-1)

    def test_cost_limits(self):
        for kwargs in (dict(delay=0),dict(fee=-1),dict(slip=1),dict(stake=0)):
            with self.assertRaises(ValueError):
                simulate(self.signal,self.tape,3000,**kwargs)
        self.assertEqual(simulate(self.signal,price_series([(160,1)]),3000)["status"],"unbuyable")

    def test_conflict_and_market_dedup(self):
        s=self.signal
        later=dict(s,ts=102,token_id="other")
        self.assertEqual(len(list(orders([s,later]))),1)
        order=list(orders([s,dict(later,ts=100)]))[0]
        self.assertEqual(simulate(order,self.tape,3000)["status"],"conflict")

    def test_threshold_recross(self):
        rows=[fill(1,size=32000,price=".1"),fill(4,size=90000,price=".1")]
        self.assertEqual([(s["threshold"],s["ts"]) for s in crossings(rows,States(),[60,80])],
                         [(60,1),(80,4)])

    def test_uma_dispute_gate(self):
        rows=[fill(10,size=100000),fill(20,size=6000),fill(30,size=6000)]
        self.assertEqual(list(crossings(rows,States())),[])
        state=States([dict(condition_id="m",kind="disputed",timestamp=11,known_at=20)])
        self.assertEqual(next(crossings(rows,state))["ts"],30)

    def test_cli(self):
        import contextlib, io
        with TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            base=Path(d)
            path=base/"rows.json"
            path.write_text(json.dumps([t.to_row() for t in
                                        [fill(1,size=100000,price=".1"),fill(61),fill(1861),fill(3000)]]))
            e=base/"e.json"
            e.write_text("{}")
            out=base/"out.json"
            self.assertEqual(main(["patterns","--input",str(path),"--evidence",str(e),
                                   "--as-of","62","--out",str(out)]),0)
            self.assertEqual(json.loads(out.read_text())["fills"],2)
            self.assertEqual(main(["backtest","--input",str(path),"--archive",str(base/"a.db"),
                                   "--complete-history","--paper","--horizon","1800","--split","2500",
                                   "--out",str(out)]),0)
            self.assertEqual(json.loads(out.read_text())["paper"]["radar"]["train"]["priced"],1)


class Oracle(unittest.TestCase):
    def test_proposal_hash_mismatch(self):
        from polymarket_radar.oracle_evidence import collect
        m=dict(condition_id="cid",role="proposal",oracle="standard",request_id="r",reference="a")
        with self.assertRaises(ValueError):
            collect([m],lambda *_:{"optimisticPriceRequest":{"proposalHash":"b"}})

    def test_round_not_revealed(self):
        from polymarket_radar.oracle_evidence import collect
        m=dict(condition_id="cid",role="vote",request_id="r")
        with self.assertRaises(ValueError):
            collect([m],lambda *_:{"priceRequest":{"resolutionTimestamp":None}})

    def test_round_evidence(self):
        from polymarket_radar.oracle_evidence import collect
        def read(url, query, variables):
            if "priceRequest" in query:
                return {"priceRequest":dict(time=40,resolutionTimestamp="200",latestRound={"id":"r"})}
            return {"revealedVotes":[dict(id="v",price="0",numTokens="200",voter={"id":"address"})]}
        m=dict(condition_id="cid",role="vote",request_id="r")
        v=collect([m],read)[0]
        self.assertEqual((v["timestamp"],v["known_at"],v["outcome"]),(40,200,"No"))

    def test_group_sales(self):
        group=analyze_at([fill(1),fill(2,side="SELL"),fill(3,"b")])["coordinated"]
        self.assertEqual(group,[])
