from extract import *
from gamma import resolve
import concurrent.futures as cf, ast
from collections import Counter

keys, raw = json.load(gzip.open("wallets.json.gz"))
con.execute(
    "create temp table ids as select unnest(?::varchar[]) m",
    [
        [
            str(k)
            for k in sorted(
                set(
                    x[keys.index("m")]
                    for x in raw
                    if x[keys.index("entry")] is not None
                )
            )
        ]
    ],
)
markets = rows("""select id m,slug,condition_id cid,token1,token2,closed,outcome_prices
 from 'markets.parquet' semi join ids on m=id order by id""")
print(
    len(markets),
    Counter((r["closed"], r["outcome_prices"]) for r in markets).most_common(5),
    flush=True,
)
with gzip.open("wallet_meta.json.gz", "wt") as f:
    json.dump(markets, f, separators=(",", ":"))
gamma = json.load(open("gamma.json"))
need = [
    r["cid"]
    for r in markets
    if r["cid"] not in gamma
    and sorted(map(float, ast.literal_eval(r["outcome_prices"] or "[]")))
    not in ([0, 1], [0.5, 0.5])
]
print("need", len(need), flush=True)


def fetch(ids):
    for i in range(3):
        try:
            return resolve(ids)
        except Exception as e:
            print(e, flush=True)
            time.sleep(3)
    return {}


with cf.ThreadPoolExecutor(4) as pool:
    out = {}
    for part in pool.map(fetch, [need[i : i + 30] for i in range(0, len(need), 30)]):
        out.update(part)
        open("wallet_gamma.json", "w").write(json.dumps(out))
    print(len(out))
