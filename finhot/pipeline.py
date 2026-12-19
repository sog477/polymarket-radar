"""端到端流水线：采集 → 分析 → 归并 → 评分。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .analyze import build_analyzer
from .cluster import build_events as cluster_events
from .config import DEMO_DB, LIVE_DB, Settings
from .db import Database
from .market import AkShareMarketProvider, StaticMarketProvider, load_stock_names
from .models import Document, EventBundle, EventScore
from .scoring import score_event
from .sources import fetch_documents
from .taxonomy import infer_group, infer_tier
from .timeutil import iso, now_cst, parse_dt

DEMO_FIXTURE = Path(__file__).resolve().parent / "data" / "demo_events.json"


@dataclass
class PipelineResult:
    db_path: Path
    as_of: str
    analyzer: str
    mode: str
    stats: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    bundles: list[EventBundle] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


def load_demo_fixture(path: Path | str | None = None) -> dict[str, Any]:
    fixture_path = Path(path) if path else DEMO_FIXTURE
    return json.loads(fixture_path.read_text(encoding="utf-8"))


def documents_from_fixture(payload: dict[str, Any]) -> list[Document]:
    docs: list[Document] = []
    for item in payload.get("documents", []):
        tier = str(item.get("tier") or "").upper() or infer_tier(
            str(item.get("source") or ""), str(item.get("group") or "")
        )
        group = str(item.get("group") or "") or infer_group(str(item.get("source") or ""))
        docs.append(
            Document(
                id=str(item.get("id") or ""),
                source=str(item.get("source") or "未知来源"),
                tier=tier,
                group=group,
                title=str(item.get("title") or ""),
                content=str(item.get("content") or ""),
                url=str(item.get("url") or ""),
                published_at=str(item.get("published_at") or iso(now_cst())),
                fetched_at=iso(now_cst()),
            )
        )
    return docs


def ingest_documents(db: Database, docs: list[Document]) -> int:
    inserted = 0
    for doc in docs:
        if db.insert_document(doc):
            inserted += 1
    return inserted


def analyze_pending(db: Database, analyzer, limit: int | None = None) -> dict[str, Any]:
    pending = db.pending_documents(limit=limit or 100000)
    analyzed = 0
    events = 0
    errors: list[str] = []
    for doc in pending:
        try:
            analysis = analyzer.analyze(doc)
            db.save_analysis(doc.id, analysis)
            analyzed += 1
            if analysis.is_event:
                events += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{doc.id}: {type(exc).__name__}: {exc}")
    return {
        "pending": len(pending),
        "analyzed": analyzed,
        "events": events,
        "errors": errors,
    }


def rebuild_events(db: Database) -> tuple[list, dict[str, str], dict[str, float]]:
    """重建事件并保留上一轮事件关注度，供阶段趋势使用。"""
    prior_attention: dict[str, float] = {}
    for event in db.all_events():
        score = db.latest_score(event.id)
        if score:
            prior_attention[event.id] = score.attention
    events, mapping = cluster_events(db.analyzed_documents())
    db.replace_events(events, mapping)
    return events, mapping, prior_attention


def score_all(
    db: Database,
    provider,
    as_of,
    prior_attention: dict[str, float] | None = None,
) -> list[EventScore]:
    scores: list[EventScore] = []
    prior_attention = prior_attention or {}
    for event in db.all_events():
        documents = db.documents_for_event(event.id)
        if not documents:
            continue
        market = provider.get_snapshot(event) if provider else None
        if market is not None:
            db.save_market(event.id, market)
        prior = db.latest_score(event.id)
        prior_value = prior.attention if prior else prior_attention.get(event.id)
        score, evidence, _ = score_event(event, documents, market, prior_value, as_of)
        db.replace_evidence(event.id, evidence)
        db.save_score(score)
        scores.append(score)
    return scores


def _finish(db_path: Path, as_of, analyzer: str, mode: str, db: Database, errors: list[str], extra: dict | None = None) -> PipelineResult:
    return PipelineResult(
        db_path=db_path,
        as_of=iso(as_of),
        analyzer=analyzer,
        mode=mode,
        stats=db.stats(),
        errors=errors,
        bundles=db.bundles(),
        extra=extra or {},
    )


def run_demo(
    db_path: Path | str | None = None,
    use_llm: bool = False,
    reset: bool = True,
    fixture_path: Path | str | None = None,
) -> PipelineResult:
    path = Path(db_path or DEMO_DB)
    fixture = load_demo_fixture(fixture_path)
    as_of = parse_dt(fixture.get("as_of") or now_cst())
    settings = Settings.from_env(path)
    analyzer = build_analyzer(settings, prefer_llm=use_llm)
    docs = documents_from_fixture(fixture)

    with Database(path) as db:
        if reset:
            db.reset()
        inserted = ingest_documents(db, docs)
        analysis_stats = analyze_pending(db, analyzer)
        _, _, prior = rebuild_events(db)
        provider = StaticMarketProvider(fixture.get("markets", {}))
        score_all(db, provider, as_of, prior)
        errors = analysis_stats.get("errors", [])
        return _finish(
            path,
            as_of,
            analyzer.name,
            "demo",
            db,
            errors,
            extra={
                "inserted": inserted,
                "analysis": analysis_stats,
                "fixture_label": fixture.get("label", "演示数据"),
                "fixture_note": fixture.get("note", ""),
            },
        )


def run_live(
    db_path: Path | str | None = None,
    sources: list[str] | None = None,
    limit: int = 80,
    use_llm: bool = True,
    trade_date: str | None = None,
) -> PipelineResult:
    path = Path(db_path or LIVE_DB)
    as_of = now_cst()
    settings = Settings.from_env(path)
    docs, fetch_errors = fetch_documents(sources=sources, limit=limit, date=trade_date)
    stock_names = load_stock_names()
    analyzer = build_analyzer(settings, stock_names=stock_names, prefer_llm=use_llm)

    with Database(path) as db:
        inserted = ingest_documents(db, docs)
        analysis_stats = analyze_pending(db, analyzer)
        _, _, prior = rebuild_events(db)
        provider = AkShareMarketProvider(trade_date=trade_date)
        score_all(db, provider, as_of, prior)
        errors = fetch_errors + analysis_stats.get("errors", [])
        return _finish(
            path,
            as_of,
            analyzer.name,
            "live",
            db,
            errors,
            extra={
                "inserted": inserted,
                "analysis": analysis_stats,
                "sources": sources or ["cls", "em", "ths", "sina", "notice", "cctv"],
                "limit": limit,
            },
        )


def run_adhoc(
    title: str,
    content: str,
    source: str = "用户输入",
    tier: str = "T2",
    group: str = "",
    url: str = "",
    db_path: Path | str | None = None,
    use_llm: bool = True,
    with_market: bool = True,
    published_at: str | None = None,
) -> PipelineResult:
    path = Path(db_path or LIVE_DB)
    as_of = now_cst()
    settings = Settings.from_env(path)
    stock_names = load_stock_names() if with_market else {}
    analyzer = build_analyzer(settings, stock_names=stock_names, prefer_llm=use_llm)
    doc = Document(
        id="",
        source=source,
        tier=tier.upper(),
        group=group or infer_group(source),
        title=title,
        content=content,
        url=url,
        published_at=published_at or iso(as_of),
        fetched_at=iso(as_of),
    )

    with Database(path) as db:
        inserted = ingest_documents(db, [doc])
        analysis_stats = analyze_pending(db, analyzer)
        _, _, prior = rebuild_events(db)
        provider = AkShareMarketProvider() if with_market else None
        score_all(db, provider, as_of, prior)
        errors = analysis_stats.get("errors", [])
        bundles = [b for b in db.bundles() if doc.id in (b.event.meta.get("doc_ids") or [])]
        result = _finish(
            path,
            as_of,
            analyzer.name,
            "adhoc",
            db,
            errors,
            extra={"inserted": inserted, "analysis": analysis_stats, "query_doc": doc.id},
        )
        if bundles:
            event_id = bundles[0].event.id
            result.bundles = [b for b in result.bundles if b.event.id == event_id]
        else:
            result.bundles = []
        return result
