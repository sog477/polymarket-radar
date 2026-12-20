"""Replay the global feed. Keep future price queries separate from detection."""

import gzip
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from urllib.parse import urlencode

from .client import DataSourceError, PolymarketClient
from .detector import (
    DisputedConfig,
    RadarConfig,
    detect_accumulation,
    detect_disputed_whales,
    find_candidates,
    find_disputed_candidates,
)
from .models import Trade, iso_utc
from .states import States


def open_archive(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS fills (
            k TEXT PRIMARY KEY, wallet TEXT, cid TEXT, token TEXT,
            ts INTEGER, price TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS by_wallet ON fills(wallet, ts);
        CREATE INDEX IF NOT EXISTS by_token ON fills(cid, token, ts, k);
        CREATE TABLE IF NOT EXISTS progress (
            id INTEGER PRIMARY KEY, cursor TEXT, pages INTEGER, exhausted INTEGER);
        CREATE TABLE IF NOT EXISTS complete_wallets (
            wallet TEXT PRIMARY KEY, through_ts INTEGER);
        CREATE TABLE IF NOT EXISTS prehistory (
            wallet TEXT PRIMARY KEY, before_ts INTEGER, payload TEXT);
    """)
    return db


def insert(db, rows):
    for row in rows:
        t = Trade.from_api(row)
        if (
            not t.wallet
            or not t.condition_id
            or not t.token_id
            or not t.transaction_hash
            or t.side not in {"BUY", "SELL"}
            or t.timestamp < 1
            or not t.price.is_finite()
            or not t.size.is_finite()
            or not 0 <= t.price <= 1
            or t.size <= 0
        ):
            raise ValueError(f"成交字段异常 {t.transaction_hash}")
        db.execute(
            "INSERT OR IGNORE INTO fills VALUES(?,?,?,?,?,?,?)",
            (
                t.condition_id + "|" + t.key,
                t.wallet,
                t.condition_id,
                t.token_id,
                t.timestamp,
                str(t.price),
                json.dumps(t.to_row(), ensure_ascii=False),
            ),
        )


def import_file(db, path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f, db:
        if str(path).removesuffix(".gz").endswith(".json"):
            data = json.load(f)
            rows = data["data"] if isinstance(data, dict) else data
            insert(db, rows)
            meta = data.get("meta", {}) if isinstance(data, dict) else {}
            if meta.get("complete") is True and meta.get("wallet") and meta.get("fetched_at"):
                who = meta["wallet"].lower()
                if all(r["proxy_wallet"].lower() == who for r in rows) and len(rows) == meta.get("rows"):
                    until = int(datetime.fromisoformat(meta["fetched_at"]).timestamp())
                    db.execute("INSERT OR REPLACE INTO complete_wallets VALUES (?,?)", (who, until))
        else:
            insert(db, (json.loads(line) for line in f if line.strip()))


def download(db, client, pages, since=None):
    """Resume an immutable newest-to-oldest scan. Commit cursor and rows together."""
    state = db.execute("SELECT cursor,pages,exhausted FROM progress WHERE id=1").fetchone()
    cursor, count, exhausted = state or (None, 0, False)
    params = {"taker_only": "false", "filter_type": "CASH", "filter_amount": "0.01", "limit": 1000}
    while not exhausted and pages:
        if cursor:
            params["cursor"] = cursor
        body = client._get(client.data_api + "/trades?" + urlencode(params))
        rows, page = body["data"], body["pagination"]
        new = page.get("next_cursor")
        exhausted = not page["has_more"]
        if not isinstance(page.get("has_more"), bool) or (
            not exhausted and (not rows or not new or new == cursor)
        ):
            raise DataSourceError("分页游标中断，保留上一页检查点")
        count += 1
        with db:
            insert(db, rows)
            db.execute("INSERT OR REPLACE INTO progress VALUES (1,?,?,?)", (new, count, exhausted))
        cursor = new
        pages -= 1
        if since and rows and min(int(r["timestamp"]) for r in rows) < since:
            break
        time.sleep(client.pause)


def prior_history(db, client, wallet, earliest, pages):
    cached = db.execute(
        "SELECT payload FROM prehistory WHERE wallet=? AND before_ts>=?", (wallet, earliest)
    ).fetchone()
    if cached:
        return [Trade.from_api(r) for r in json.loads(cached[0]) if int(r["timestamp"]) < earliest]
    if not client:
        return None
    batch = client.trades(wallet=wallet, max_pages=pages)
    if not batch.complete or not batch.trades:
        return None
    prior = [t for t in batch.trades if t.wallet == wallet and t.timestamp < earliest]
    with db:
        db.execute(
            "INSERT OR REPLACE INTO prehistory VALUES (?,?,?)",
            (wallet, earliest, json.dumps([t.to_row() for t in prior])),
        )
    return prior


def import_prefix(db, path):
    """Supply complete per-wallet history preceding the first archived second."""
    low = db.execute("SELECT MIN(ts) FROM fills").fetchone()[0]
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf8") as f, db:
        for line in f:
            item = json.loads(line)
            wallet = item["wallet"].lower()
            if item["complete"] is not True or item["before_ts"] != low:
                raise ValueError("历史前缀不完整或与档案起点不匹配")
            rows = {}
            for row in item["data"]:
                trade = Trade.from_api(row)
                if trade.wallet != wallet or trade.timestamp >= low:
                    raise ValueError("历史前缀存在其他钱包或越界成交")
                rows[trade.key] = trade.to_row()
            db.execute(
                "INSERT OR REPLACE INTO prehistory VALUES (?,?,?)",
                (wallet, low, json.dumps(list(rows.values()))),
            )


def first_large(trades, states, start):
    seen = set()
    for t in trades:
        key = (t.condition_id, t.token_id)
        if (
            t.timestamp >= start
            and t.side == "BUY"
            and t.notional >= 1000
            and key not in seen
            and states.at(t.condition_id, t.timestamp)[0] not in {"resolved", "closed"}
        ):
            seen.add(key)
            yield t


def measure(db, cid, token, ts, horizon, tolerance, stop):
    """Use a later reference print and a separate later mark. Never cross a fold."""

    def tick(at):
        return db.execute(
            """SELECT ts,price FROM fills
            WHERE cid=? AND token=? AND ts BETWEEN ? AND ? AND ts<?
            AND CAST(price AS REAL)>0 ORDER BY ts,k LIMIT 1""",
            (cid, token, at, at + tolerance, stop),
        ).fetchone()

    if ts + 1 + horizon >= stop:
        return {"status": "purged"}
    entry = tick(ts + 1)
    if not entry:
        return {"status": "no_entry"}
    end = entry[0] + horizon
    if end >= stop:
        return {"status": "purged"}
    mark = tick(end)
    if not mark:
        return {"status": "no_mark"}
    diff = Decimal(mark[1]) - Decimal(entry[1])
    return {
        "status": "measured",
        "entry_ts": entry[0],
        "entry": entry[1],
        "mark_ts": mark[0],
        "mark": mark[1],
        "change_pp": float(diff * 100),
    }


def summarize(rows):
    d = [r["change_pp"] for r in rows if r["status"] == "measured"]
    return {
        "signals": len(rows),
        "measured": len(d),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "markets": len({r["condition_id"] for r in rows}),
        "wallets": len({r["wallet"] for r in rows}),
        "up_rate": sum(x > 0 for x in d) / len(d) if d else None,
        "mean_change_pp": sum(d) / len(d) if d else None,
    }


def compare(test):
    """Descriptive, unmatched baseline. Leave empty groups undefined."""
    base = test["large_buy"]["mean_change_pp"]
    result = {}
    for kind in ("accumulation", "disputed_whale"):
        value = test[kind]["mean_change_pp"]
        result[kind] = {
            "measured": test[kind]["measured"],
            "baseline_measured": test["large_buy"]["measured"],
            "difference_vs_large_buy_pp": None if base is None or value is None else value - base,
        }
    return result


def replay(
    db,
    states,
    split,
    *,
    start=None,
    end=None,
    horizon=3600,
    tolerance=300,
    complete=False,
    client=None,
    history_pages=12,
    min_score=60,
):
    low, high, n, markets, wallets = db.execute(
        "SELECT MIN(ts),MAX(ts),COUNT(*),COUNT(DISTINCT cid),COUNT(DISTINCT wallet) FROM fills"
    ).fetchone()
    if not n:
        raise ValueError("档案为空，请先导入或抓取成交")
    start = low if start is None else start
    end = high + 1 if end is None else end
    if not low <= start < split < end <= high + 1 or horizon < 1 or tolerance < 0:
        raise ValueError(f"需满足 {low} ≤ start < split < end ≤ {high + 1}，horizon>0、tolerance≥0")
    if not 0 <= min_score <= 100:
        raise ValueError("分数须在 0 到 100 之间")
    scores = RadarConfig(min_score=min_score), DisputedConfig(min_score=min_score)
    audit = []
    coverage = Counter()
    missing = []

    def record(kind, row, ts, score=None):
        if not start <= ts < end:
            return
        segment = "train" if ts < split else "test"
        label = measure(
            db, row.condition_id, row.token_id, ts, horizon, tolerance, split if ts < split else end
        )
        audit.append(
            dict(
                segment=segment,
                kind=kind,
                wallet=row.wallet,
                condition_id=row.condition_id,
                token_id=row.token_id,
                ts=ts,
                score=score,
                **label,
            )
        )

    cursor = db.execute("SELECT wallet,payload FROM fills WHERE ts<? ORDER BY wallet,ts,k", (end,))
    for wallet, group in groupby(cursor, key=lambda r: r[0]):
        trades = [Trade.from_api(json.loads(r[1])) for r in group]
        for row in first_large(trades, states, start):
            record("large_buy", row, row.timestamp)
        candidates = find_candidates(trades) + find_disputed_candidates(trades, states=states)
        if not candidates:
            continue
        # Diagnostic baseline, independent of wallet-history availability.
        for detect, cfg in (
            (detect_accumulation, RadarConfig(min_score=0)),
            (detect_disputed_whales, DisputedConfig(min_score=0)),
        ):
            for item in detect(
                trades, cfg, history_complete=False, states=states, first_only=True, since=start
            ):
                record("screen_" + item.kind, item, item.as_of)
        coverage["candidates"] += 1
        try:
            verified = db.execute(
                "SELECT 1 FROM complete_wallets WHERE wallet=? AND through_ts>=?", (wallet, end - 1)
            ).fetchone()
            prior = [] if complete or verified else prior_history(db, client, wallet, low, history_pages)
        except DataSourceError:
            coverage["request_errors"] += 1
            prior = None
        if prior is None:
            coverage["missing_history"] += 1
            missing.append(wallet)
            continue
        coverage["evaluated"] += 1
        # Earlier fills only warm the windows and age/concentration aggregates.
        for detect, config in zip((detect_accumulation, detect_disputed_whales), scores):
            signals = detect(prior + trades, config, states=states, first_only=True, since=start)
            for signal in signals:
                record(signal.kind, signal, signal.as_of, signal.score)
    audit.sort(key=lambda x: (x["ts"], x["wallet"], x["kind"]))
    summary = {
        fold: {
            kind: summarize([r for r in audit if r["segment"] == fold and r["kind"] == kind])
            for kind in (
                "accumulation",
                "disputed_whale",
                "large_buy",
                "screen_accumulation",
                "screen_disputed_whale",
            )
        }
        for fold in ("train", "test")
    }
    progress = db.execute("SELECT pages,exhausted FROM progress").fetchone()
    return {
        "coverage": {
            "rows": n,
            "markets": markets,
            "wallets": wallets,
            "first": iso_utc(low),
            "last": iso_utc(high),
            "state_markets": len(states.times),
            "missing_history_wallets": missing,
            "candidate_wallets": dict(coverage),
            "asserted_complete": complete,
            "pages": progress[0] if progress else None,
            "cursor_exhausted": bool(progress and progress[1]),
        },
        "protocol": {
            "start": start,
            "split": split,
            "end": end,
            "horizon": horizon,
            "tolerance": tolerance,
            "min_score": min_score,
            "unit": "price percentage points",
            "rule": "first trigger per wallet/market/token/family",
            "limitations": [
                "成交价变动，不代表净收益或内幕命中率",
                "无争议时序的市场跳过 UMA 检测",
                "覆盖仅限输入档案，起点前滚动窗口可能截断，分页结束不保证全历史",
            ],
        },
        "summary": summary,
        "test_comparison": compare(summary["test"]),
        "signals": audit,
    }


def command(args):
    if min(args.fetch_pages, args.tolerance) < 0 or args.history_pages < 1:
        raise ValueError("分页或容差无效")
    args.archive.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_archive(args.archive)) as db:
        for path in args.input:
            import_file(db, path)
        if args.fetch_pages:
            download(db, PolymarketClient(), args.fetch_pages, args.start)
        if args.prefix:
            import_prefix(db, args.prefix)
        if args.split is None:
            print(json.dumps(db.execute("SELECT MIN(ts),MAX(ts),COUNT(*) FROM fills").fetchone()))
            return 0
        result = replay(
            db,
            States.load(args.events),
            args.split,
            start=args.start,
            end=args.end,
            horizon=args.horizon,
            tolerance=args.tolerance,
            min_score=args.min_score,
            complete=args.complete_history,
            history_pages=args.history_pages,
            client=PolymarketClient() if args.enrich else None,
        )
        if getattr(args, "paper", False):
            from .follow import from_archive
            result["paper"] = from_archive(db, result, args)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        result.pop("signals")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def register(sub):
    p = sub.add_parser("backtest", help="全市场归档和按时间分割的历史回测")
    p.add_argument("--archive", type=Path, default=Path("data/replay.db"))
    p.add_argument("--prefix", type=Path, help="离线完整钱包前缀 JSONL 或 JSONL.GZ")
    p.add_argument("--input", action="append", type=Path, default=[])
    p.add_argument("--events", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--fetch-pages", type=int, default=0)
    p.add_argument("--history-pages", type=int, default=12)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--complete-history", action="store_true", help="确认输入包含全量钱包历史")
    mode.add_argument("--enrich", action="store_true", help="自动补齐候选钱包历史")
    for arg in ("start", "split", "end"):
        p.add_argument("--" + arg, type=int, help="UTC Unix 秒")
    p.add_argument("--horizon", type=int, default=3600)
    p.add_argument("--tolerance", type=int, default=300)
    p.add_argument("--min-score", type=int, default=60)
    p.add_argument("--paper", action="store_true", help="按市场首次触发模拟等额跟随")
    p.add_argument("--delay", type=int, default=60)
    p.add_argument("--stake", type=float, default=100)
    p.add_argument("--slip", type=float, default=0.005)
    p.add_argument("--fee", type=float, default=0.02)
    p.set_defaults(func=command)
