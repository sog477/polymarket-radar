import urllib.request as u, json, gzip, concurrent.futures as cf

days = json.load(open("protocol.json"))["days"]


def read(day):
    return json.load(gzip.open(day + ".json.gz"))


def resolve(cids):
    url = (
        "https://gamma-api.polymarket.com/markets?closed=true&limit=50&condition_ids="
        + "&condition_ids=".join(cids)
    )
    with u.urlopen(url, timeout=35) as f:
        items = json.load(f)
    out = {}
    for r in items:
        c = r["conditionId"]
        if c not in cids:
            raise ValueError("filter ignored")
        if not r["closed"] or r.get("umaResolutionStatus") != "resolved":
            continue
        vals = list(map(float, json.loads(r["outcomePrices"])))
        if sorted(vals) not in ([0.0, 1.0], [0.5, 0.5]):
            continue
        out[c] = dict(zip(json.loads(r["clobTokenIds"]), vals, strict=True))
    return out


if __name__ == "__main__":
    ids = sorted({s["cid"] for d in days + ["uma"] for s in read(d)})
    with cf.ThreadPoolExecutor(4) as pool:
        result = {}
        for part in pool.map(
            resolve, [ids[i : i + 24] for i in range(0, len(ids), 24)]
        ):
            result.update(part)
            open("gamma.json", "w").write(json.dumps(result))
            print(len(result), flush=True)
