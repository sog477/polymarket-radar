import sys, json, concurrent.futures as cf, datetime as dt

sys.path.insert(0, "../../..")
from polymarket_radar.oracle_evidence import POLYGON, _post


def pull(oo):
    rows = []
    for a, b in [
        (1769904000, 1777593600),
        (1777593600, 1783641600),
        (1783641600, 1789344000),
    ]:
        cursor = ""
        while True:
            q = (
                """{ optimisticPriceRequests(first:1000, orderBy:id,orderDirection:asc,where:{id_gt:"%s",disputeTimestamp_gte:%d,disputeTimestamp_lt:%d}){id ancillaryData disputeTimestamp disputeHash settlementTimestamp proposedPrice settlementPrice requester proposalTimestamp }}"""
                % (cursor, a, b)
            )
            d = _post(POLYGON[oo], q, {}, 70)
            if "errors" in d:
                print(d)
                return
            part = d["data"]["optimisticPriceRequests"]
            rows += part
            if len(part) < 1000:
                break
            cursor = part[-1]["id"]
        print(oo, a, len(rows), flush=True)
    json.dump(rows, open(oo + ".json", "w"))


with cf.ThreadPoolExecutor(2) as p:
    list(p.map(pull, POLYGON))
