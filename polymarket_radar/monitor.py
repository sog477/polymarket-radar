"""Continuous monitoring loop: scan, enrich, persist, notify (never trade).

Two detector families are wired here:

* ``disputed``      — Gamma ``uma_resolution_status=disputed`` markets, screened
                      with :func:`find_disputed_candidates`, then enriched with
                      the wallet's full history before :func:`detect_disputed_whales`.
* ``accumulation``  — low-odds accumulation on one condition (or the global feed),
                      same enrichment contract as ``cli.cmd_scan``.

Every pass is recorded in the SQLite ``scans`` table and every alert is
upserted into ``alerts`` (deduplicated by ``alert_id``). When ``notify`` is
given it is called with the list of alerts that are *new in this pass*.
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Callable, Iterable

from . import cases
from .states import States, observe
from .client import DataSourceError, PolymarketClient
from .detector import (
    DisputedConfig,
    RadarConfig,
    detect_accumulation,
    detect_disputed_whales,
    find_candidates,
    find_disputed_candidates,
)
from .models import Alert
from .store import Store

SCAN_KINDS = ("disputed", "accumulation")
# Alert rows store the detector name, not the scan name (disputed → disputed_whale).
ALERT_KINDS = ("accumulation", "disputed_whale")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class ScanOutcome:
    kind: str
    scan_id: int | None
    status: str
    started_at: int
    finished_at: int
    markets_scanned: int = 0
    candidates: int = 0
    alerts: list[dict[str, Any]] = field(default_factory=list)
    new_alert_ids: list[str] = field(default_factory=list)
    error: str = ""
    summary: str = ""

    @property
    def duration_seconds(self) -> int:
        return max(0, self.finished_at - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "scan_id": self.scan_id,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "markets_scanned": self.markets_scanned,
            "candidates": self.candidates,
            "alerts_total": len(self.alerts),
            "alerts_new": len(self.new_alert_ids),
            "new_alert_ids": self.new_alert_ids,
            "error": self.error,
            "summary": self.summary,
        }


# ---------------------------------------------------------------------------
# Detector passes (client injectable for tests)
# ---------------------------------------------------------------------------


# Wallet history is paged newest-first at 1,000 rows (~1-2 s per page), so a
# market-maker wallet with tens of thousands of fills could stall a pass for
# minutes. 12 pages = 12,000 rows; a wallet that large is not "fresh", and a
# truncated history is reported as incomplete (unknown age/concentration get
# no points) instead of being silently scored from a biased sample.
DEFAULT_HISTORY_PAGES = 12


def scan_accumulation_markets(
    client: PolymarketClient | Any,
    config: RadarConfig,
    *,
    condition: str | None = None,
    pages: int = 2,
    max_candidates: int = 10,
    history_pages: int = DEFAULT_HISTORY_PAGES,
    states: States | None = None,
) -> tuple[list[Alert], int]:
    """One accumulation pass. Returns ``(alerts, candidate_count)``."""
    batch = client.trades(condition=condition, max_pages=pages)
    candidates = find_candidates(batch.trades, config)
    alerts: list[Alert] = []
    for candidate in candidates[:max_candidates]:
        history = client.trades(wallet=candidate.wallet, max_pages=max(1, history_pages))
        enriched = detect_accumulation(history.trades, config, history_complete=history.complete, states=states)
        alerts.extend(
            alert for alert in enriched
            if alert.condition_id == candidate.condition_id and alert.token_id == candidate.token_id
        )
    unique = {alert.alert_id: alert for alert in alerts}
    if not batch.complete:
        for alert in unique.values():
            alert.caveats.append("市场成交分页未拉全；钱包历史已补拉，但候选筛查可能不完整")
    ordered = sorted(unique.values(), key=lambda a: a.score, reverse=True)
    return ordered, len(candidates)


def scan_disputed_markets(
    client: PolymarketClient | Any,
    config: DisputedConfig,
    *,
    max_markets: int = 8,
    pages: int = 2,
    max_candidates: int = 10,
    history_pages: int = DEFAULT_HISTORY_PAGES,
    marker: Callable[[str], None] | None = None,
    states: States | None = None,
    observation_store: Store | None = None,
) -> tuple[list[Alert], dict[str, Any]]:
    """One pass over open disputed UMA markets. Returns ``(alerts, stats)``."""
    markets = client.disputed_markets()
    now = int(time.time())
    observed = observe(markets, observation_store, now)
    states = states or observed
    stats_observation = states is observed
    markets = markets[:max_markets] if max_markets > 0 else markets
    alerts: list[Alert] = []
    stats: dict[str, Any] = {
        "markets_scanned": 0,
        "candidates": 0,
        "incomplete_markets": 0,
        "markets": [],
    }
    for market in markets:
        stats["markets_scanned"] += 1
        try:
            batch = client.trades(condition=market.condition_id, max_pages=pages)
        except DataSourceError as exc:
            stats["markets"].append({"condition_id": market.condition_id, "error": str(exc)[:200]})
            continue
        active = states.dispute(market.condition_id, now)
        rows = [t for t in batch.trades if t.condition_id == market.condition_id
                and active is not None and active <= t.timestamp <= now]
        candidates = find_disputed_candidates(rows, config, states=states)
        stats["candidates"] += len(candidates)
        if not batch.complete:
            stats["incomplete_markets"] += 1
        if marker:
            marker(f"  {market.question[:60]}：候选 {len(candidates)}，成交 {len(batch.trades)} 行")
        for candidate in candidates[:max_candidates]:
            history = client.trades(wallet=candidate.wallet, max_pages=max(1, history_pages))
            enriched = detect_disputed_whales(
                [t for t in history.trades if t.timestamp <= now],
                config,
                history_complete=history.complete,
                states=states, since=active,
            )
            for alert in enriched:
                if (alert.condition_id == candidate.condition_id and alert.token_id == candidate.token_id
                        and active is not None and alert.window_start_at >= active):
                    if stats_observation:
                        alert.caveats.append("争议起点取 Gamma 首次连续观测，轮询之间状态不可验证")
                    if not batch.complete:
                        alert.caveats.append("市场成交分页未拉全；钱包历史已补拉，但候选筛查可能不完整")
                    alerts.append(alert)
        stats["markets"].append({
            "condition_id": market.condition_id,
            "question": market.question,
            "trades": len(batch.trades),
            "candidates": len(candidates),
            "complete": batch.complete,
        })
    unique = {alert.alert_id: alert for alert in alerts}
    return sorted(unique.values(), key=lambda a: a.score, reverse=True), stats


def _summary_text(kind: str, markets_scanned: int, candidates: int, alerts: int, new: int) -> str:
    if kind == "disputed":
        return (f"争议市场 {markets_scanned} 个，候选 {candidates} 个，"
                f"警报 {alerts} 条（新增 {new} 条）")
    return f"候选 {candidates} 个，警报 {alerts} 条（新增 {new} 条）"


def run_scan_once(
    store: Store,
    *,
    kinds: Iterable[str] = ("disputed",),
    client: PolymarketClient | Any | None = None,
    radar_config: RadarConfig | None = None,
    disputed_config: DisputedConfig | None = None,
    condition: str | None = None,
    pages: int = 2,
    max_candidates: int = 10,
    max_markets: int = 8,
    history_pages: int = DEFAULT_HISTORY_PAGES,
    marker: Callable[[str], None] | None = None,
    states: States | None = None,
    auto_report: bool = False,
) -> list[ScanOutcome]:
    """Run each requested detector once, persist alerts and scan rows."""
    store.abandon_stale_scans()
    client = client or PolymarketClient()
    radar_config = radar_config or RadarConfig()
    disputed_config = disputed_config or DisputedConfig()
    outcomes: list[ScanOutcome] = []
    for kind in kinds:
        started = int(time.time())
        scan_id = store.start_scan(kind)
        outcome = ScanOutcome(kind=kind, scan_id=scan_id, status="ok", started_at=started, finished_at=started)
        try:
            if kind == "disputed":
                alerts, stats = scan_disputed_markets(
                    client, disputed_config, max_markets=max_markets, pages=pages,
                    max_candidates=max_candidates, history_pages=history_pages, marker=marker, states=states, observation_store=store,
                )
                outcome.markets_scanned = int(stats["markets_scanned"])
                outcome.candidates = int(stats["candidates"])

            elif kind == "accumulation":
                alerts, candidates = scan_accumulation_markets(
                    client, radar_config, condition=condition, pages=pages,
                    max_candidates=max_candidates, history_pages=history_pages, states=states,
                )
                outcome.markets_scanned = 1
                outcome.candidates = int(candidates)
            else:
                raise ValueError(f"未知扫描类型: {kind}")
            payloads = [alert.to_dict() for alert in alerts]
            new_ids: list[str] = []
            for payload in payloads:
                if store.save_alert(payload, source=f"{kind}_scan"):
                    new_ids.append(payload["alert_id"])
            outcome.alerts = payloads
            outcome.new_alert_ids = new_ids
            outcome.summary = _summary_text(kind, outcome.markets_scanned, outcome.candidates,
                                            len(payloads), len(new_ids))
            if auto_report:
                from .investigate import investigate
                for alert in alerts:
                    if alert.alert_id in new_ids:
                        try:
                            timeline = states
                            if timeline is None and kind == "disputed":
                                observed = store.get_meta("uma_observed", {}).get(alert.condition_id)
                                if observed:
                                    timeline = States([{"condition_id": alert.condition_id,
                                                        "kind": "disputed", "timestamp": observed["start"],
                                                        "source": "Gamma 连续观测"}])
                            report = investigate(client, alert.wallet, condition=alert.condition_id,
                                                 trigger=alert, states=timeline, pages=history_pages)
                            store.save_report(report, source=f"{kind}_scan")
                            outcome.summary += f" · /case/{report.case_id}"
                        except Exception as exc:
                            outcome.summary += f" · {alert.alert_id} 报告未完成 {str(exc)[:100]}"
        except DataSourceError as exc:
            outcome.status = "failed"
            outcome.error = str(exc)[:500]
            outcome.summary = f"采集失败: {outcome.error[:160]}"
        except Exception as exc:  # noqa: BLE001 - a failing pass must never kill the loop
            outcome.status = "failed"
            outcome.error = f"{type(exc).__name__}: {exc}"[:500]
            outcome.summary = f"扫描异常: {outcome.error[:160]}"
        outcome.finished_at = int(time.time())
        store.finish_scan(
            scan_id,
            status=outcome.status,
            markets_scanned=outcome.markets_scanned,
            candidates=outcome.candidates,
            alerts_new=len(outcome.new_alert_ids),
            alerts_total=len(outcome.alerts),
            summary=outcome.summary,
            error=outcome.error,
        )
        outcomes.append(outcome)
    return outcomes


# ---------------------------------------------------------------------------
# Daemon loop
# ---------------------------------------------------------------------------


def watch_loop(
    store: Store,
    *,
    kinds: Iterable[str] = ("disputed", "accumulation"),
    interval: int = 120,
    once: bool = False,
    client: PolymarketClient | Any | None = None,
    radar_config: RadarConfig | None = None,
    disputed_config: DisputedConfig | None = None,
    condition: str | None = None,
    pages: int = 2,
    max_candidates: int = 10,
    max_markets: int = 8,
    history_pages: int = DEFAULT_HISTORY_PAGES,
    states: States | None = None,
    auto_report: bool = False,
    notify: Callable[[list[dict[str, Any]]], None] | None = None,
    log: Callable[[str], None] = print,
    stop_event: threading.Event | None = None,
    pass_lock: Any = None,
) -> int:
    """Scan every ``interval`` seconds until interrupted (or once).

    ``stop_event`` lets an embedding process (the web workbench) ask the loop
    to exit: it is checked before each pass and used to wait out ``interval``
    instead of ``time.sleep`` so a stop request wakes the loop immediately.
    ``pass_lock`` (any context manager, normally a ``threading.Lock``) is held
    only while one pass is running, so interactive jobs can still run between
    passes.
    """
    kinds = tuple(kinds)
    invalid = [k for k in kinds if k not in SCAN_KINDS]
    if invalid:
        raise ValueError(f"未知扫描类型: {', '.join(invalid)}（可选 {', '.join(SCAN_KINDS)}）")
    client = client or PolymarketClient()
    started = _now_iso()
    heartbeat = {
        "pid": os.getpid(),
        "started_at": started,
        "interval": interval,
        "kinds": list(kinds),
        "once": once,
        "last_tick_at": None,
        "ticks": 0,
    }
    store.set_meta("monitor", {**heartbeat, "running": True})
    stop_hint = "在网页点“停止自动监控”或 Ctrl+C 停止。" if stop_event is not None else "Ctrl+C 停止。"
    log(f"开始监控（{', '.join(kinds)}），每 {interval} 秒一次；只读，不下单。{stop_hint}")
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                return 0
            tick_started = _now_iso()
            with (pass_lock if pass_lock is not None else nullcontext()):
                if stop_event is not None and stop_event.is_set():
                    return 0
                outcomes = run_scan_once(
                    store,
                    kinds=kinds,
                    client=client,
                    radar_config=radar_config,
                    disputed_config=disputed_config,
                    condition=condition,
                    pages=pages,
                    max_candidates=max_candidates,
                    max_markets=max_markets,
                    history_pages=history_pages, states=states, auto_report=auto_report,
                )
            new_alerts: list[dict[str, Any]] = []
            for outcome in outcomes:
                if outcome.status != "ok":
                    log(f"[{outcome.kind}] 本轮失败（下一轮重试）: {outcome.error}")
                    continue
                log(f"[{outcome.kind}] {outcome.summary}")
                if outcome.new_alert_ids:
                    ids = set(outcome.new_alert_ids)
                    new_alerts.extend(a for a in outcome.alerts if a["alert_id"] in ids)
            if new_alerts and notify:
                notify(new_alerts)
            heartbeat["last_tick_at"] = tick_started
            heartbeat["ticks"] = int(heartbeat["ticks"]) + 1
            store.set_meta("monitor", {**heartbeat, "running": True})
            if once:
                return 0
            if stop_event is not None:
                if stop_event.wait(interval):
                    return 0
            else:
                time.sleep(interval)
    except KeyboardInterrupt:
        log("已停止。")
        return 130
    finally:
        store.set_meta("monitor", {**heartbeat, "running": False, "stopped_at": _now_iso()})


# ---------------------------------------------------------------------------
# Case reports -> store
# ---------------------------------------------------------------------------


def populate_case_reports(
    store: Store,
    *,
    case_ids: Iterable[str] | None = None,
    refresh_live: bool = False,
    client: PolymarketClient | None = None,
    tracer: Any | None = None,
    verbose: bool = False,
) -> list[dict[str, Any]]:
    """Build (or live-refresh and build) case reports and upsert them."""
    results: list[dict[str, Any]] = []
    ids = list(case_ids) if case_ids else list(cases.CASE_SPECS)
    for case_id in ids:
        spec = cases.CASE_SPECS.get(case_id)
        if spec is None:
            raise ValueError(f"未知案例: {case_id}（可选 {', '.join(cases.CASE_SPECS)}）")
        if refresh_live:
            cases.refresh_snapshot(spec, client=client, tracer=tracer, verbose=verbose)
        report = cases.case_report(spec)
        data = report.to_dict()
        store.save_report(data, source="case")
        results.append({
            "case_id": case_id,
            "title": data["title"],
            "score": (data.get("alert") or {}).get("score"),
            "suspicion": len(data["suspicion"]),
            "tempering": len(data["tempering"]),
            "timeline": len(data["timeline"]),
        })
    return results


__all__ = [
    "ALERT_KINDS",
    "SCAN_KINDS",
    "ScanOutcome",
    "populate_case_reports",
    "run_scan_once",
    "scan_accumulation_markets",
    "scan_disputed_markets",
    "watch_loop",
]
