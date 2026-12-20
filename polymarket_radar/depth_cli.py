"""Replay complete wallet histories against archived snapshots. No trading API."""

import gzip
import json
import time
from collections import defaultdict
from pathlib import Path

from .client import DataSourceError, PolymarketClient
from .depth import number, rebuild, totals
from .follow import crossings, orders
from .models import Trade, jsonable
from .states import States
from .strategy import evaluate


def read_json(path):
    with (gzip.open if str(path).endswith(".gz") else open)(path, "rt", encoding="utf8") as f:
        return json.load(f)


def index_books(rows, max_age=60):
    books = {}
    for r in rows:
        key = (r["condition_id"], r["token_id"], r["at"])
        if key in books:
            raise ValueError("duplicate market/token/cutoff")
        books[key] = rebuild(r["events"], r["at"], max_age)
    return books


def run_group(hits, histories, markets, announcements, books, stop, *, delay=60, **kwargs):
    results = []
    hits = [s for s in hits if s["ts"] < stop]
    for s in sorted(orders(hits), key=lambda t: t["ts"]):
        # Include only opposing signals already known before order submission.
        s["conflict"] = any(
            r["condition_id"] == s["condition_id"]
            and r.get("threshold") == s.get("threshold")
            and r["token_id"] != s["token_id"]
            and r["ts"] <= s["ts"] + delay
            for r in hits
        )
        results.append(
            evaluate(
                s,
                books,
                markets,
                histories.get(s["wallet"]),
                announcements,
                delay=delay,
                stop=stop,
                **kwargs,
            )
        )
    return {"stats": totals(results), "orders": results}


def replay(args):
    data = read_json(args.input)
    markets = read_json(args.markets)
    events = data.get("states", [])
    states = States(events)
    notices = [e for e in events if e["kind"] in {"notice", "announcement", "clarification"}]
    if (
        args.delay < 1
        or args.max_age < 0
        or args.stop <= args.start
        or (args.hold is not None and args.hold < 1)
    ):
        raise ValueError("invalid time parameters")
    if (
        not all(0 <= v <= 100 for v in (args.min_info, args.min_trade, args.threshold))
        or number(args.max_chase) < 0
    ):
        raise ValueError("invalid score or price limit")
    histories, hits = {}, []
    for w, raw in data["histories"].items():
        if not raw:
            continue
        rows = [Trade.from_api(r) for r in raw if int(r["timestamp"]) < args.stop]
        if any(t.wallet != w for t in rows):
            raise ValueError("wallet mismatch")
        histories[w] = list({(t.condition_id, t.key): t for t in rows}.values())
        hits.extend(crossings(histories[w], states, [args.threshold], args.start))
    if args.books.name.endswith(".jsonl"):
        with args.books.open(encoding="utf8") as f:
            by_asset = defaultdict(list)
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    by_asset[r["condition_id"], r["token_id"]].append(r["event"])
        from .strategy import PROFILES, category

        books = {}
        for s in hits:
            key = s["condition_id"], s["token_id"]
            entry = s["ts"] + args.delay
            for at in (entry, entry + (args.hold or PROFILES[category(s)][1])):
                books[(*key, at)] = rebuild(by_asset[key], at, args.max_age)
    else:
        books = index_books(read_json(args.books), args.max_age)
    report = {"complete_wallets": len(histories), "wallets": len(data["histories"]), "runs": {}}
    for amount in args.budget:
        if number(amount) <= 0:
            raise ValueError("invalid budget")
        report["runs"][str(amount)] = run_group(
            hits,
            histories,
            markets,
            notices,
            books,
            args.stop,
            delay=args.delay,
            budget=amount,
            fixed_hold=args.hold,
            baseline=args.baseline,
            min_info=args.min_info,
            min_trade=args.min_trade,
            max_chase=args.max_chase,
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(jsonable(report), ensure_ascii=False, indent=2), encoding="utf8")
    print(args.out)
    return 0


def capture(args):
    if args.count < 1:
        raise ValueError("count must be positive")
    client = PolymarketClient()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", encoding="utf8") as f:
        for i in range(args.count):
            if i:
                time.sleep(args.interval)
            book = client.book(args.token)
            received = time.time_ns() // 1000000
            if book.token_id != args.token or book.timestamp_ms <= 0:
                raise DataSourceError("missing or inconsistent snapshot metadata")
            row = {
                "condition_id": args.condition.lower(),
                "token_id": args.token,
                "event": [
                    book.timestamp_ms,
                    received,
                    i,
                    received,
                    "book",
                    False,
                    book.bids,
                    book.asks,
                ],
            }
            print(json.dumps(row, default=str), file=f, flush=True)
    return 0


def register(sub):
    p = sub.add_parser("depth-test", help="完整钱包历史 + 历史盘口，三项评分与逐档回放")
    for name in ("input", "books", "markets", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--stop", type=int, required=True)
    p.add_argument("--threshold", type=int, default=80)
    p.add_argument("--delay", type=int, default=60)
    p.add_argument("--hold", type=int)
    p.add_argument("--max-age", type=int, default=60)
    p.add_argument("--min-info", type=int, default=60)
    p.add_argument("--min-trade", type=int, default=60)
    p.add_argument("--max-chase", default="0.25")
    p.add_argument("--budget", nargs="+", type=int, default=[100, 1000])
    p.add_argument("--baseline", action="store_true", help="保留原始信号，跳过策略过滤")
    p.set_defaults(func=replay)
    p = sub.add_parser("record-book", help="追加当前公开盘口以供后续回放")
    p.add_argument("--condition", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--interval", type=int, default=10)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=capture)
