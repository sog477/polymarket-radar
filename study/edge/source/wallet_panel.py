"""Compact chronological panel for fixed historical wallet tests."""

from extract import *

files = sorted(Path(".").glob("w*.json.gz"))
assert len(files) == 10
seen = set()
a = []
for path in files:
    for r in json.load(gzip.open(path)):
        key = (r["eid"], r["w"])
        if key not in seen:
            a.append(r)
            seen.add(key)
print(len(a), flush=True)
keys = list(dict.fromkeys(k for r in a for k in r))
with gzip.open("wallets.json.gz", "wt") as f:
    json.dump([keys, [[x.get(k) for k in keys] for x in a]], f, separators=(",", ":"))
