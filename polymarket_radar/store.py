"""SQLite persistence for alerts, scan runs and forensic reports.

Stdlib only (``sqlite3``). The store is the single source of truth for the
watch loop and the local web workbench: alerts are deduplicated by
``alert_id`` (the same wallet/condition/token triple always hashes to the same
id), reports are upserted by case id. Money is stored as REAL only for listing
and sorting; the full-precision payload JSON is the authoritative copy.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .models import Alert, ForensicReport

SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    wallet TEXT NOT NULL,
    wallet_name TEXT NOT NULL DEFAULT '',
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    market TEXT NOT NULL DEFAULT '',
    slug TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    trade_count INTEGER NOT NULL DEFAULT 0,
    shares REAL,
    notional REAL,
    vwap REAL,
    concentration REAL,
    observed_age_hours REAL,
    history_complete INTEGER NOT NULL DEFAULT 1,
    first_seen_at INTEGER,
    window_start_at INTEGER,
    first_alert_at INTEGER,
    as_of INTEGER,
    source TEXT NOT NULL DEFAULT 'scan',
    case_id TEXT,
    payload TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_as_of ON alerts(as_of DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_kind ON alerts(kind, score DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_case ON alerts(case_id);

CREATE TABLE IF NOT EXISTS dispute_observations (
    condition_id TEXT NOT NULL,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    PRIMARY KEY (condition_id, first_seen)
);

CREATE TABLE IF NOT EXISTS scans (
    scan_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    status TEXT NOT NULL DEFAULT 'running',
    markets_scanned INTEGER NOT NULL DEFAULT 0,
    candidates INTEGER NOT NULL DEFAULT 0,
    alerts_new INTEGER NOT NULL DEFAULT 0,
    alerts_total INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS reports (
    case_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    generated_at TEXT NOT NULL DEFAULT '',
    alert_id TEXT,
    alert_kind TEXT,
    alert_score INTEGER,
    report_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _now() -> int:
    return int(time.time())


class Store:
    """Thin SQLite wrapper; pass ``":memory:"`` or a file path."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # One connection shared with the web server's request threads and the
        # background scan thread; every statement goes through ``_lock``.
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._execute("PRAGMA journal_mode=WAL")
        self._execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._commit()

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def _fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        # execute + fetch must stay in one critical section: another thread
        # running a statement between the two can reset the cursor.
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def _fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def _commit(self) -> None:
        with self._lock:
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ alerts
    @staticmethod
    def _alert_payload(alert: Alert | dict[str, Any]) -> dict[str, Any]:
        return alert.to_dict() if isinstance(alert, Alert) else dict(alert)

    def save_alert(self, alert: Alert | dict[str, Any], *, source: str = "scan",
                   case_id: str | None = None) -> bool:
        """Insert or refresh one alert. Returns True when it was newly stored."""
        payload = self._alert_payload(alert)
        alert_id = str(payload["alert_id"])
        with self._lock:
            return self._save_alert_locked(payload, alert_id, source=source, case_id=case_id)

    def _save_alert_locked(self, payload: dict[str, Any], alert_id: str, *,
                           source: str, case_id: str | None) -> bool:
        exists = self._fetchone("SELECT 1 FROM alerts WHERE alert_id = ?", (alert_id,)) is not None
        now = _now()
        self._execute(
            """
            INSERT INTO alerts (
                alert_id, kind, wallet, wallet_name, condition_id, token_id, market, slug,
                outcome, score, trade_count, shares, notional, vwap, concentration,
                observed_age_hours, history_complete, first_seen_at, window_start_at,
                first_alert_at, as_of, source, case_id, payload, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(alert_id) DO UPDATE SET
                kind = excluded.kind,
                wallet_name = excluded.wallet_name,
                market = excluded.market,
                slug = excluded.slug,
                outcome = excluded.outcome,
                score = excluded.score,
                trade_count = excluded.trade_count,
                shares = excluded.shares,
                notional = excluded.notional,
                vwap = excluded.vwap,
                concentration = excluded.concentration,
                observed_age_hours = excluded.observed_age_hours,
                history_complete = excluded.history_complete,
                first_seen_at = excluded.first_seen_at,
                window_start_at = excluded.window_start_at,
                first_alert_at = excluded.first_alert_at,
                as_of = excluded.as_of,
                payload = excluded.payload,
                source = CASE WHEN alerts.source = 'case' THEN alerts.source ELSE excluded.source END,
                case_id = COALESCE(alerts.case_id, excluded.case_id),
                updated_at = excluded.updated_at
            """,
            (
                alert_id,
                str(payload.get("kind") or "accumulation"),
                str(payload.get("wallet") or ""),
                str(payload.get("wallet_name") or ""),
                str(payload.get("condition_id") or ""),
                str(payload.get("token_id") or ""),
                str(payload.get("market") or ""),
                str(payload.get("slug") or ""),
                str(payload.get("outcome") or ""),
                int(payload.get("score") or 0),
                int(payload.get("trade_count") or 0),
                payload.get("shares"),
                payload.get("notional"),
                payload.get("vwap"),
                payload.get("concentration"),
                payload.get("observed_age_hours"),
                1 if payload.get("history_complete", True) else 0,
                payload.get("first_seen_at"),
                payload.get("window_start_at"),
                payload.get("first_alert_at"),
                payload.get("as_of"),
                source,
                case_id,
                json.dumps(payload, ensure_ascii=False),
                now,
                now,
            ),
        )
        self._commit()
        return not exists

    def save_alerts(self, alerts: Iterable[Alert | dict[str, Any]], *, source: str = "scan",
                    case_id: str | None = None) -> tuple[int, int]:
        """Persist many alerts; returns ``(new_count, total_count)``."""
        items = list(alerts)
        new = sum(1 for alert in items if self.save_alert(alert, source=source, case_id=case_id))
        return new, len(items)

    def _alert_row(self, row: sqlite3.Row) -> dict[str, Any]:
        data = json.loads(row["payload"])
        data["_source"] = row["source"]
        data["_case_id"] = row["case_id"]
        data["_stored_at"] = row["created_at"]
        data["_updated_at"] = row["updated_at"]
        return data

    def list_alerts(self, *, kind: str | None = None, min_score: int | None = None,
                    case_id: str | None = None, limit: int = 100,
                    offset: int = 0) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if min_score is not None:
            clauses.append("score >= ?")
            params.append(int(min_score))
        if case_id:
            clauses.append("case_id = ?")
            params.append(case_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.extend([max(1, min(int(limit), 1000)), max(0, int(offset))])
        rows = self._fetchall(
            f"SELECT * FROM alerts {where} ORDER BY as_of DESC, score DESC LIMIT ? OFFSET ?",
            params,
        )
        return [self._alert_row(row) for row in rows]

    def get_alert(self, alert_id: str) -> dict[str, Any] | None:
        row = self._fetchone("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,))
        return self._alert_row(row) if row else None

    def count_alerts(self, *, kind: str | None = None) -> int:
        if kind:
            row = self._fetchone("SELECT COUNT(*) AS n FROM alerts WHERE kind = ?", (kind,))
        else:
            row = self._fetchone("SELECT COUNT(*) AS n FROM alerts")
        return int(row["n"]) if row else 0

    def alert_kinds(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT kind, COUNT(*) AS n, MAX(score) AS max_score FROM alerts GROUP BY kind ORDER BY kind"
        )
        return [{"kind": r["kind"], "count": int(r["n"]), "max_score": int(r["max_score"] or 0)} for r in rows]

    # ------------------------------------------------------------------ scans
    def start_scan(self, kind: str) -> int:
        with self._lock:
            cursor = self.conn.execute(
                "INSERT INTO scans (kind, started_at, status) VALUES (?, ?, 'running')", (kind, _now())
            )
            self.conn.commit()
            return int(cursor.lastrowid)

    def abandon_stale_scans(self, *, older_than_seconds: int = 3600) -> int:
        """Mark orphaned ``running`` rows as ``abandoned``; returns rows changed.

        A killed process (Ctrl+C twice, taskkill, power loss) never reaches
        ``finish_scan``, so its row would otherwise look like an eternal
        in-flight scan. Only rows started before the cutoff are touched, so a
        genuinely running pass is never disturbed.
        """
        cutoff = _now() - max(1, int(older_than_seconds))
        with self._lock:
            cursor = self.conn.execute(
                """UPDATE scans SET status = 'abandoned', finished_at = ?,
                          error = CASE WHEN error = '' THEN '进程在扫描完成前退出' ELSE error END
                   WHERE status = 'running' AND started_at < ?""",
                (_now(), cutoff),
            )
            self.conn.commit()
            return int(cursor.rowcount)

    def finish_scan(self, scan_id: int, *, status: str = "ok", markets_scanned: int = 0,
                    candidates: int = 0, alerts_new: int = 0, alerts_total: int = 0,
                    summary: str = "", error: str = "") -> None:
        self._execute(
            """UPDATE scans SET finished_at = ?, status = ?, markets_scanned = ?, candidates = ?,
               alerts_new = ?, alerts_total = ?, summary = ?, error = ? WHERE scan_id = ?""",
            (_now(), status, int(markets_scanned), int(candidates), int(alerts_new),
             int(alerts_total), summary[:4000], error[:2000], int(scan_id)),
        )
        self._commit()

    def latest_scans(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM scans ORDER BY scan_id DESC LIMIT ?", (max(1, int(limit)),)
        )
        return [dict(row) for row in rows]

    def last_ok_scan(self, kind: str | None = None) -> dict[str, Any] | None:
        if kind:
            row = self._fetchone(
                "SELECT * FROM scans WHERE status = 'ok' AND kind = ? ORDER BY scan_id DESC LIMIT 1", (kind,)
            )
        else:
            row = self._fetchone(
                "SELECT * FROM scans WHERE status = 'ok' ORDER BY scan_id DESC LIMIT 1"
            )
        return dict(row) if row else None

    # ------------------------------------------------------------------ reports
    def save_report(self, report: ForensicReport | dict[str, Any], *, source: str = "case") -> None:
        data = report.to_dict() if isinstance(report, ForensicReport) else dict(report)
        case_id = str(data["case_id"])
        alert = data.get("alert") or {}
        self._execute(
            """INSERT INTO reports (case_id, title, generated_at, alert_id, alert_kind, alert_score,
                                    report_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(case_id) DO UPDATE SET
                 title = excluded.title, generated_at = excluded.generated_at,
                 alert_id = excluded.alert_id, alert_kind = excluded.alert_kind,
                 alert_score = excluded.alert_score, report_json = excluded.report_json,
                 updated_at = excluded.updated_at""",
            (
                case_id,
                str(data.get("title") or ""),
                str(data.get("generated_at") or ""),
                alert.get("alert_id"),
                alert.get("kind"),
                alert.get("score"),
                json.dumps(data, ensure_ascii=False),
                _now(),
            ),
        )
        self._commit()
        if alert:
            self.save_alert(alert, source=source, case_id=case_id)

    def get_report(self, case_id: str) -> dict[str, Any] | None:
        row = self._fetchone("SELECT report_json FROM reports WHERE case_id = ?", (case_id,))
        if not row:
            return None
        return json.loads(row["report_json"])

    def get_report_meta(self, case_id: str) -> dict[str, Any] | None:
        row = self._fetchone("SELECT * FROM reports WHERE case_id = ?", (case_id,))
        if not row:
            return None
        return {
            "case_id": row["case_id"],
            "title": row["title"],
            "generated_at": row["generated_at"],
            "alert_id": row["alert_id"],
            "alert_kind": row["alert_kind"],
            "alert_score": row["alert_score"],
            "updated_at": row["updated_at"],
        }

    def list_reports(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """SELECT case_id, title, generated_at, alert_id, alert_kind, alert_score, updated_at
               FROM reports ORDER BY updated_at DESC, case_id"""
        )
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ meta
    def dispute_intervals(self):
        return self._fetchall("SELECT condition_id, first_seen, last_seen FROM dispute_observations")

    def record_disputes(self, current: dict[str, dict[str, int]]) -> None:
        """Keep each contiguous observed interval even after it leaves Gamma."""
        with self._lock, self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO dispute_observations VALUES (?,?,?)",
                ((cid, row["start"], row["last"]) for cid, row in current.items()),
            )
            self.set_meta("uma_observed", current)

    def set_meta(self, key: str, value: Any) -> None:
        self._execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self._commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self._fetchone("SELECT value FROM meta WHERE key = ?", (key,))
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return default

    # ------------------------------------------------------------------ summary
    def summary(self) -> dict[str, Any]:
        return {
            "alerts": self.count_alerts(),
            "kinds": self.alert_kinds(),
            "reports": self.list_reports(),
            "last_scan": (self.latest_scans(1) or [None])[0],
            "last_ok_scan": self.last_ok_scan(),
            "db_path": self.path,
        }


__all__ = ["Store", "SCHEMA"]
