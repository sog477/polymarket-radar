"""Point-in-time market transitions. All timestamps are UTC seconds."""

import json
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .models import TimelineEvent


class States:
    """Project events into the information available at each fill.

    A late observation cannot rewrite the past or supersede a newer event.
    Each dispute has its own BUY window, including after a close/reopen.
    """

    def __init__(self, rows=()):
        self.events = defaultdict(list)
        self.times = defaultdict(list)
        self.values = defaultdict(list)
        changes = defaultdict(list)
        for row in rows:
            cid = row["condition_id"].lower()
            kind = row["kind"]
            ts = int(row["timestamp"])
            known = int(row.get("known_at", ts))
            if (
                not cid
                or ts < 0
                or known < ts
                or kind
                not in {
                    "unknown",
                    "disputed",
                    "resolved",
                    "closed",
                    "open",
                    "notice",
                    "clarification",
                    "announcement",
                }
            ):
                raise ValueError(f"无效的市场事件 {row}")
            self.events[cid].append(
                TimelineEvent(
                    ts,
                    kind,
                    row.get("title") or kind,
                    f"可用时间 {known}",
                    row.get("source", ""),
                    row.get("url", ""),
                )
            )
            if kind in {"unknown", "disputed", "resolved", "closed", "open"}:
                # Terminal states take precedence at the same second.
                changes[cid].append((known, ts, kind in {"resolved", "closed"}, kind))
        for cid, changeset in changes.items():
            previous = (-1, False, "")
            for known, ts, terminal, kind in sorted(changeset):
                if (ts, terminal, kind) <= previous:
                    continue
                previous = (ts, terminal, kind)
                self.times[cid].append(known)
                self.values[cid].append((kind, known))

    def at(self, cid, ts):
        i = bisect_right(self.times.get(cid, ()), ts) - 1
        return self.values[cid][i] if i >= 0 else ("unknown", None)

    def dispute(self, cid, ts):
        kind, start = self.at(cid, ts)
        return start if kind == "disputed" else None

    @classmethod
    def load(cls, path):
        if not path:
            return cls()
        if Path(path).suffix in {".db", ".sqlite", ".sqlite3"}:
            with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
                return cls.from_intervals(
                    db.execute("SELECT condition_id, first_seen, last_seen FROM dispute_observations")
                )
        with Path(path).open(encoding="utf-8") as f:
            return cls(json.loads(line) for line in f if line.strip())

    @classmethod
    def from_intervals(cls, intervals):
        rows = []
        for cid, first, last in intervals:
            if first >= last:
                continue
            rows.extend(
                [
                    {"condition_id": cid, "kind": "disputed", "timestamp": first, "source": "Gamma 连续观测"},
                    {"condition_id": cid, "kind": "unknown", "timestamp": last + 1, "source": "观测截止"},
                ]
            )
        return cls(rows)


def observe(markets, store, now):
    """Conservative proxy when no archived events exist. No first-scan backfill."""
    old = store.get_meta("uma_observed", {}) if store else {}
    current = {}
    for market in markets:
        if market.closed or market.uma_status != "disputed":
            continue
        cid = market.condition_id
        last = old.get(cid)
        start = last["start"] if last and 0 <= now - last["last"] <= 600 else now
        current[cid] = {"start": start, "last": now}
    if store:
        store.record_disputes(current)
    return States(
        {"condition_id": cid, "timestamp": v["start"], "kind": "disputed", "source": "Gamma 首次连续观测"}
        for cid, v in current.items()
    )
