"""Optional raw PendulumFlow v3.1 -> as-of event slices. Run with local cache and DuckDB."""

import datetime as dt
import gzip
import hashlib
import json
import sys
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
CACHE = Path(sys.argv[1])
db = duckdb.connect(config={"threads": 2, "memory_limit": "900MB"})
files = {}


def events(file, market, target, tokens):
    hour = file.name[:13]
    meta = json.loads((CACHE / (hour + ".manifest.json")).read_text())
    provenance = file.with_suffix(".provenance.parquet")
    for item in (file, provenance):
        if item.name in files:
            continue
        record = next(f for f in meta["files"] if f["file"] == item.name)
        with item.open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != record["sha256"]:
                raise ValueError(item)
        files[item.name] = {
            "sha256": record["sha256"],
            "generation": meta["generation"],
            "url": f"https://dl.pendulumflow.com/v3.1/{hour[:10]}/{hour[11:]}/{item.name}",
        }
    records = db.execute(
        """
        WITH e AS MATERIALIZED (SELECT * FROM read_parquet(?) WHERE market=unhex(?)
         AND event_type IN ('book','price_change','best_bid_ask'))
        SELECT epoch_ms(timestamp), recv_lag_ms, sequence, row_ordinal, event_type,
         hex(asset_id),mirror_dropped,twin_recv_delta_ns,twin_seq_delta,
         bids,asks,side,price,size,best_bid,best_ask
        FROM e JOIN read_parquet(?) USING (row_ordinal)
    """,
        [str(file), market[2:], str(provenance)],
    ).fetchall()
    for (
        t,
        lag,
        seq,
        idx,
        kind,
        asset,
        paired,
        delta,
        shift,
        bids,
        asks,
        side,
        price,
        size,
        bid,
        ask,
    ) in records:
        token = str(int(asset, 16))
        if token not in tokens or target not in tokens or len(set(tokens)) != 2:
            raise ValueError("token pair mismatch")
        mirror = token != target
        if mirror and not paired:
            continue
        if lag is None:
            raise ValueError("archive without receive timestamps")
        received = t + lag
        if mirror:
            received += delta // 1000000
            seq += shift

        def levels(rows, mirror=mirror):
            return [[str(1 - r["price"] if mirror else r["price"]), str(r["size"])] for r in rows or []]

        if kind == "book":
            if bids is None or asks is None:
                raise ValueError("incomplete snapshot")
            args = [levels(asks), levels(bids)] if mirror else [levels(bids), levels(asks)]
        else:
            if mirror:
                bid, ask = (
                    (1 - ask if ask is not None else None),
                    (1 - bid if bid is not None else None),
                )
                if kind == "price_change":
                    side, price = {"BUY": "SELL", "SELL": "BUY"}[side], 1 - price
            args = [str(bid) if bid is not None else None, str(ask) if ask is not None else None]
            if kind == "price_change":
                args += [side, str(price), str(size)]
        yield [t, seq, idx, received, kind, mirror, *args]


def extract(plan):
    output = []
    for item in plan:
        market, token = item["condition_id"], item["token_id"]
        series = []
        for name in item["files"]:
            series.extend(events(CACHE / name, market, token, item["tokens"]))
        series.sort(key=lambda x: x[:3])
        for at in item["times"]:
            # As of the decision: both venue time and arrival must precede it.
            visible = [e for e in series if max(e[0], e[3]) < at * 1000]
            i = next((j for j in range(len(visible) - 1, -1, -1) if visible[j][4] == "book"), None)
            if i is None:
                print("missing snapshot", market, at)
                continue
            cut = visible[i:]
            print(
                item["slug"][:14],
                dt.datetime.fromtimestamp(at, dt.UTC),
                len(cut),
                (at * 1000 - cut[0][0]) / 1000,
                (at * 1000 - cut[-1][0]) / 1000,
                cut[-1][6:8] if len(cut) > 1 else "-",
            )
            output.append({"condition_id": market, "token_id": token, "at": at, "events": cut})
    return output


if __name__ == "__main__":
    plan = json.loads((HERE / "depth-plan.json").read_text())
    output = extract(plan)
    (HERE / "depth-sources.json").write_text(json.dumps(files, indent=2))
    (HERE / "depth-events.json.gz").write_bytes(
        gzip.compress(json.dumps(output, separators=(",", ":")).encode(), mtime=0)
    )
