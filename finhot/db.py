"""SQLite 持久层。MVP 用单文件数据库，后续可平滑迁到 PostgreSQL。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from .models import (
    Document,
    DocAnalysis,
    Event,
    EventBundle,
    EventScore,
    Evidence,
    GroupScore,
    MarketSnapshot,
)
from .timeutil import iso, now_cst

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_tier TEXT NOT NULL,
    source_group TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    analysis_json TEXT,
    analyzed_at TEXT,
    event_id TEXT REFERENCES events(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_published ON documents(published_at);
CREATE INDEX IF NOT EXISTS idx_documents_event ON documents(event_id);
CREATE INDEX IF NOT EXISTS idx_documents_pending ON documents(analysis_json, published_at);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    theme TEXT NOT NULL DEFAULT '',
    primary_name TEXT NOT NULL DEFAULT '',
    primary_code TEXT NOT NULL DEFAULT '',
    direction REAL NOT NULL DEFAULT 0,
    magnitude REAL NOT NULL DEFAULT 0,
    surprise REAL NOT NULL DEFAULT 0,
    credibility REAL NOT NULL DEFAULT 0,
    first_published_at TEXT NOT NULL,
    last_published_at TEXT NOT NULL,
    doc_count INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_first ON events(first_published_at);

CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    group_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    stance REAL,
    intensity REAL NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    quote TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_evidence_event ON evidence(event_id);

CREATE TABLE IF NOT EXISTS market_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    entity_code TEXT NOT NULL DEFAULT '',
    captured_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_event ON market_snapshots(event_id, id);

CREATE TABLE IF NOT EXISTS scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    computed_at TEXT NOT NULL,
    attention REAL NOT NULL,
    dispersion REAL,
    emotion_heat REAL,
    mood REAL,
    stage TEXT NOT NULL,
    stage_reason TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL,
    rank_score REAL NOT NULL,
    groups_json TEXT NOT NULL,
    alerts_json TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scores_event ON scores(event_id, id);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    stats_json TEXT NOT NULL DEFAULT '{}'
);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def insert_document(self, doc: Document) -> bool:
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO documents
              (id, source, source_tier, source_group, title, content, url,
               published_at, fetched_at, content_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc.id,
                doc.source,
                doc.tier,
                doc.group,
                doc.title,
                doc.content,
                doc.url,
                iso(doc.published_at),
                iso(doc.fetched_at or now_cst()),
                doc.content_hash,
            ),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def save_analysis(self, doc_id: str, analysis: DocAnalysis) -> None:
        self.conn.execute(
            "UPDATE documents SET analysis_json = ?, analyzed_at = ? WHERE id = ?",
            (json.dumps(analysis.to_dict(), ensure_ascii=False), iso(now_cst()), doc_id),
        )
        self.conn.commit()

    def replace_events(self, events: list[Event], doc_event_map: dict[str, str]) -> None:
        """全量重建事件（MVP 数据量小；后续可改为窗口增量）。"""
        with self.conn:
            self.conn.execute("DELETE FROM events")
            self.conn.execute("UPDATE documents SET event_id = NULL")
            for event in events:
                self.conn.execute(
                    """
                    INSERT INTO events
                      (id, event_type, title, summary, theme, primary_name, primary_code,
                       direction, magnitude, surprise, credibility,
                       first_published_at, last_published_at, doc_count, meta_json,
                       created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event.id,
                        event.event_type,
                        event.title,
                        event.summary,
                        event.theme,
                        event.primary_name,
                        event.primary_code,
                        event.direction,
                        event.magnitude,
                        event.surprise,
                        event.credibility,
                        iso(event.first_published_at),
                        iso(event.last_published_at),
                        event.doc_count,
                        json.dumps(event.meta, ensure_ascii=False),
                        iso(now_cst()),
                        iso(now_cst()),
                    ),
                )
            for doc_id, event_id in doc_event_map.items():
                self.conn.execute("UPDATE documents SET event_id = ? WHERE id = ?", (event_id, doc_id))

    def save_market(self, event_id: str, snapshot: MarketSnapshot) -> None:
        self.conn.execute(
            "INSERT INTO market_snapshots (event_id, entity_code, captured_at, payload_json) VALUES (?, ?, ?, ?)",
            (
                event_id,
                snapshot.entity_code,
                iso(now_cst()),
                json.dumps(snapshot.to_dict(), ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def replace_evidence(self, event_id: str, evidence: Iterable[Evidence]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM evidence WHERE event_id = ?", (event_id,))
            for item in evidence:
                self.conn.execute(
                    """
                    INSERT INTO evidence
                      (event_id, group_name, kind, stance, intensity, weight, source,
                       quote, published_at, note)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event_id,
                        item.group,
                        item.kind,
                        item.stance,
                        item.intensity,
                        item.weight,
                        item.source,
                        item.quote,
                        item.published_at,
                        item.note,
                    ),
                )

    def save_score(self, score: EventScore) -> None:
        self.conn.execute(
            """
            INSERT INTO scores
              (event_id, computed_at, attention, dispersion, emotion_heat, mood,
               stage, stage_reason, confidence, rank_score, groups_json,
               alerts_json, detail_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                score.event_id,
                iso(score.computed_at),
                score.attention,
                score.dispersion,
                score.emotion_heat,
                score.mood,
                score.stage,
                score.stage_reason,
                score.confidence,
                score.rank_score,
                json.dumps({k: v.to_dict() for k, v in score.groups.items()}, ensure_ascii=False),
                json.dumps(score.alerts, ensure_ascii=False),
                json.dumps(score.detail, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def pending_documents(self, limit: int = 100) -> list[Document]:
        rows = self.conn.execute(
            """
            SELECT * FROM documents
            WHERE analysis_json IS NULL
            ORDER BY published_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_document(r) for r in rows]

    def analyzed_documents(self, since: str | None = None) -> list[Document]:
        sql = "SELECT * FROM documents WHERE analysis_json IS NOT NULL"
        params: list[Any] = []
        if since:
            sql += " AND published_at >= ?"
            params.append(iso(since))
        sql += " ORDER BY published_at ASC"
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_document(r) for r in rows]

    def all_documents(self) -> list[Document]:
        rows = self.conn.execute("SELECT * FROM documents ORDER BY published_at ASC").fetchall()
        return [self._row_to_document(r) for r in rows]

    def all_events(self) -> list[Event]:
        rows = self.conn.execute("SELECT * FROM events ORDER BY first_published_at DESC").fetchall()
        return [self._row_to_event(r) for r in rows]

    def documents_for_event(self, event_id: str) -> list[Document]:
        rows = self.conn.execute(
            "SELECT * FROM documents WHERE event_id = ? ORDER BY published_at ASC", (event_id,)
        ).fetchall()
        return [self._row_to_document(r) for r in rows]

    def latest_score(self, event_id: str) -> EventScore | None:
        row = self.conn.execute(
            "SELECT * FROM scores WHERE event_id = ? ORDER BY id DESC LIMIT 1", (event_id,)
        ).fetchone()
        return self._row_to_score(row) if row else None

    def latest_market(self, event_id: str) -> MarketSnapshot | None:
        row = self.conn.execute(
            "SELECT payload_json FROM market_snapshots WHERE event_id = ? ORDER BY id DESC LIMIT 1",
            (event_id,),
        ).fetchone()
        return MarketSnapshot.from_dict(json.loads(row["payload_json"])) if row else None

    def evidence_for_event(self, event_id: str) -> list[Evidence]:
        rows = self.conn.execute(
            "SELECT * FROM evidence WHERE event_id = ? ORDER BY weight DESC, id ASC", (event_id,)
        ).fetchall()
        return [
            Evidence(
                group=r["group_name"],
                kind=r["kind"],
                stance=r["stance"],
                intensity=r["intensity"],
                weight=r["weight"],
                source=r["source"],
                quote=r["quote"],
                published_at=r["published_at"],
                note=r["note"],
            )
            for r in rows
        ]

    def bundles(self) -> list[EventBundle]:
        out: list[EventBundle] = []
        for event in self.all_events():
            score = self.latest_score(event.id)
            if not score:
                continue
            out.append(
                EventBundle(
                    event=event,
                    score=score,
                    evidence=self.evidence_for_event(event.id),
                    market=self.latest_market(event.id),
                    documents=self.documents_for_event(event.id),
                )
            )
        return out

    def stats(self) -> dict[str, Any]:
        def one(sql: str) -> int:
            row = self.conn.execute(sql).fetchone()
            return int(row[0]) if row else 0

        return {
            "documents": one("SELECT COUNT(*) FROM documents"),
            "analyzed": one("SELECT COUNT(*) FROM documents WHERE analysis_json IS NOT NULL"),
            "events": one("SELECT COUNT(*) FROM events"),
            "scores": one("SELECT COUNT(*) FROM scores"),
            "evidence": one("SELECT COUNT(*) FROM evidence"),
        }

    def reset(self) -> None:
        with self.conn:
            for table in ("scores", "evidence", "market_snapshots", "documents", "events", "runs"):
                self.conn.execute(f"DELETE FROM {table}")

    def record_run(self, command: str, started_at: str, status: str, stats: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO runs (command, started_at, finished_at, status, stats_json) VALUES (?, ?, ?, ?, ?)",
            (command, iso(started_at), iso(now_cst()), status, json.dumps(stats, ensure_ascii=False)),
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    # 行转换
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_document(row: sqlite3.Row) -> Document:
        analysis = json.loads(row["analysis_json"]) if row["analysis_json"] else None
        return Document(
            id=row["id"],
            source=row["source"],
            tier=row["source_tier"],
            group=row["source_group"],
            title=row["title"],
            content=row["content"],
            url=row["url"],
            published_at=row["published_at"],
            fetched_at=row["fetched_at"],
            content_hash=row["content_hash"],
            event_id=row["event_id"],
            analysis=analysis,
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        return Event(
            id=row["id"],
            event_type=row["event_type"],
            title=row["title"],
            summary=row["summary"],
            theme=row["theme"],
            primary_name=row["primary_name"],
            primary_code=row["primary_code"],
            direction=row["direction"],
            magnitude=row["magnitude"],
            surprise=row["surprise"],
            credibility=row["credibility"],
            first_published_at=row["first_published_at"],
            last_published_at=row["last_published_at"],
            doc_count=row["doc_count"],
            meta=json.loads(row["meta_json"] or "{}"),
        )

    @staticmethod
    def _row_to_score(row: sqlite3.Row) -> EventScore:
        groups_raw = json.loads(row["groups_json"] or "{}")
        groups = {
            k: GroupScore(**v) for k, v in groups_raw.items()
        }
        return EventScore(
            event_id=row["event_id"],
            computed_at=row["computed_at"],
            attention=row["attention"],
            groups=groups,
            dispersion=row["dispersion"],
            emotion_heat=row["emotion_heat"],
            mood=row["mood"],
            stage=row["stage"],
            stage_reason=row["stage_reason"],
            confidence=row["confidence"],
            alerts=json.loads(row["alerts_json"] or "[]"),
            detail=json.loads(row["detail_json"] or "{}"),
            rank_score=row["rank_score"],
        )
