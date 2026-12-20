from pathlib import Path
import csv, gzip, json

root = Path(__file__).resolve().parents[2]
if not (root / "edge" / "events.csv").exists():
    root = Path("../polymarket-radar/study")
e = root / "edge"
seen = set()


def add(iterable):
    for r in iterable:
        eid = r.get("eid", r.get("event_id"))
        if eid:
            seen.add(str(eid))


add(csv.DictReader(open(e / "events.csv", encoding="utf-8-sig")))
for fn in ["disputes", "fund", "repeat_depth"]:
    add(json.load(gzip.open(e / (fn + ".json.gz"))))
keys, data = json.load(gzip.open(e / "wallets.json.gz"))
seen.update(str(x[keys.index("eid")]) for x in data)
for f in (root / "validation").rglob("*.json.gz"):
    add(json.load(gzip.open(f)))
seen.update(["1045598", "31406", "1374448", "225752", "16180", "153719"])
# Keep the archived gzip header when the event set is unchanged.
out = Path("excluded.json.gz")
if out.exists():
    with gzip.open(out, "rt", encoding="utf8") as f:
        if json.load(f) != sorted(seen):
            raise SystemExit("Exclusion set changed. Rebuild in an empty directory.")
else:
    with gzip.open(out, "wt", encoding="utf8") as f:
        json.dump(sorted(seen), f)
print(len(seen))
