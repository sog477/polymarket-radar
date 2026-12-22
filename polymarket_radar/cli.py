"""CLI for Polymarket Radar.

Legacy commands (kept stable for tests and existing scripts):
  nvidia [--offline|--live] [--json]          low-odds accumulation replay
  scan [--condition ID] [--json]              one accumulation scan
  watch [--interval N] [--once] [--state P]   polling scan with JSON state dedupe

Full system commands:
  scorecard [--out PATH] [--md PATH] [--json]  offline statistical evaluation
  case <nvidia|uma|all> [--live] [--json|--text|--markdown] [--out PATH] [--db PATH] [--quiet]
  disputed [--run-once] [--json] [--db PATH]  one pass over open disputed UMA markets
  monitor [--kinds disputed,accumulation] [--interval N] [--once] [--db PATH]
  serve [--port 8765] [--db PATH] [--refresh-cases] [--allow-scan]
  export [--out-dir PATH]                     write both case reports as .md/.txt/.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import cases, investigate, monitor, render, replay, server
from .client import DataSourceError, PolymarketClient
from .detector import DisputedConfig, RadarConfig, detect_accumulation, find_candidates
from .models import Alert, Trade, iso_utc
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "data" / "nvidia_wallet_trades.json"
DEFAULT_DB = ROOT / "data" / "radar.db"
EXPORT_DIR = ROOT / "reports" / "polymarket-radar"
NVIDIA_WALLET = "0xdf8616e18da2ad636713f4bf4367794e810606bb"
NVIDIA_CONDITION = "0x27748e74503ff93d998d1e857980c43eca77c38efd61f642dd43d41a18525250"
EXPECTED_NVIDIA_HASHES = {
    "0x1baba00d7edd922917612667b4e24f1fe0dc170f63d0eea70c3a032f723f5839",
    "0x8175a6af1f58e2f12fe51537ff191aacb833642860359627bb45e216a037a3de",
    "0x8c19f3c106e942cf4400c29c5781624a2f755f1ad13a47f49f114115818d1d8c",
    "0xd59a9a53a0b6d7e747b4cc0aff24d476a1c0ab290c6c33d5402c10f2cdd9dce5",
}


def config(args: argparse.Namespace) -> RadarConfig:
    return RadarConfig(
        window_seconds=args.window_minutes * 60,
        min_notional=args.min_notional,
        max_vwap=args.max_price,
        min_trades=args.min_trades,
        min_score=getattr(args, "min_score", 60),
        min_concentration=args.min_concentration,
    )


def emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if isinstance(payload, list):
        if not payload:
            print("没有发现符合阈值的信号。没有报警不等于没有异常。")
        for item in payload:
            print_alert(item)
    else:
        print(payload)


def print_alert(alert: Alert) -> None:
    d = alert.to_dict()
    kind = render.KIND_LABELS.get(alert.kind, alert.kind)
    print(f"\n[RADAR {alert.score} · {kind}] {alert.market} / {alert.outcome}")
    print(f"钱包: {alert.wallet_name or '(无名)'} {alert.wallet}")
    print(f"买入: {alert.trade_count} 笔 | {alert.shares:,.6f} 份 | {alert.notional:,.6f} USDC")
    print(f"VWAP: {alert.vwap:.6f} | 窗口: {iso_utc(alert.window_start_at)} → {iso_utc(alert.as_of)}")
    print(f"首次达到阈值: {iso_utc(alert.first_alert_at)}")
    print("依据: " + "；".join(alert.reasons))
    for caveat in alert.caveats:
        print(f"限制: {caveat}")
    print(f"市场: {d['market_url']}")
    print("交易哈希: " + ", ".join(alert.transaction_hashes))


def read_fixture(path: Path) -> tuple[list[Trade], dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return [Trade.from_api(row) for row in payload["data"]], payload.get("meta", {})


# ---------------------------------------------------------------------------
# Legacy: nvidia / scan / watch
# ---------------------------------------------------------------------------


def cmd_nvidia(args: argparse.Namespace) -> int:
    if args.offline:
        trades, meta = read_fixture(FIXTURE)
        pages = 0
        complete = True
        source = meta.get("source", str(FIXTURE))
    else:
        batch = PolymarketClient().trades(wallet=NVIDIA_WALLET)
        trades, pages, complete = batch.trades, batch.pages, batch.complete
        source = "Polymarket Data API v2 /trades (live)"
    alerts = detect_accumulation(trades, config(args), history_complete=complete)
    nvidia = [a for a in alerts if a.condition_id == NVIDIA_CONDITION]
    hashes = {t.transaction_hash for t in trades}
    missing = sorted(EXPECTED_NVIDIA_HASHES - hashes)
    result = {
        "ok": bool(nvidia) and not missing and complete,
        "mode": "offline_replay" if args.offline else "live_verification",
        "source": source,
        "api_pages": pages,
        "history_complete": complete,
        "trade_rows": len(trades),
        "expected_hashes_found": len(EXPECTED_NVIDIA_HASHES) - len(missing),
        "missing_expected_hashes": missing,
        "alerts": [a.to_dict() for a in nvidia],
    }
    if args.json:
        emit(result, True)
    else:
        print(f"NVIDIA 信号验证 | {result['mode']} | {source}")
        print(f"真实成交行: {len(trades)} | 文章四个主哈希: {result['expected_hashes_found']}/4")
        emit(nvidia, False)
        accumulation_extra = sorted({
            h for alert in nvidia for h in alert.transaction_hashes
        } - EXPECTED_NVIDIA_HASHES)
        if accumulation_extra:
            print("补充: 同一累积窗口还有文章未列出的成交: " + ", ".join(accumulation_extra))
        if missing:
            print("缺失预期哈希: " + ", ".join(missing))
        print("结论: 抓到的是异常买入规则信号；领先公告的时间仅是事后外部标签，不是检测器输入。")
    return 0 if result["ok"] else 1


def cmd_scan(args: argparse.Namespace, client: PolymarketClient | None = None) -> list[Alert]:
    alerts, _ = monitor.scan_accumulation_markets(
        client or PolymarketClient(),
        config(args),
        condition=args.condition,
        pages=args.pages,
        max_candidates=args.max_candidates,
    )
    return alerts


def _load_seen(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return set(payload.get("emitted_alert_ids", []))
    except (OSError, json.JSONDecodeError) as exc:
        raise DataSourceError(f"状态文件无法读取，拒绝重复报警: {path}: {exc}") from exc


def _save_seen(path: Path, seen: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps({"emitted_alert_ids": sorted(seen)}, indent=2), encoding="utf-8")
    temporary.replace(path)


def cmd_scan_once(args: argparse.Namespace) -> int:
    alerts = cmd_scan(args)
    emit([a.to_dict() for a in alerts] if args.json else alerts, args.json)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    client = PolymarketClient()
    seen = _load_seen(args.state)
    print(f"开始轮询，每 {args.interval} 秒一次；Ctrl+C 停止。只读，不下单。")
    while True:
        try:
            alerts = [a for a in cmd_scan(args, client) if a.alert_id not in seen]
            emit([a.to_dict() for a in alerts] if args.json else alerts, args.json)
            for alert in alerts:
                seen.add(alert.alert_id)
            _save_seen(args.state, seen)
        except DataSourceError as exc:
            print(f"采集失败（下一轮重试）: {exc}", file=sys.stderr)
        if args.once:
            return 0
        time.sleep(args.interval)


# ---------------------------------------------------------------------------
# Forensic cases (full report) and export
# ---------------------------------------------------------------------------


def _report_payload(report: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(report, ensure_ascii=False, indent=2)
    if fmt == "markdown":
        return render.report_markdown(report)
    return render.report_text(report)


def _case_ids(value: str | None) -> list[str]:
    if not value or value == "all":
        return list(cases.CASE_SPECS)
    ids = [part.strip().lower() for part in value.split(",") if part.strip()]
    unknown = [cid for cid in ids if cid not in cases.CASE_SPECS]
    if unknown:
        raise ValueError(f"未知案例: {', '.join(unknown)}（可选 {', '.join(cases.CASE_SPECS)} 或 all）")
    return ids


def cmd_case(args: argparse.Namespace) -> int:
    ids = _case_ids(args.case_id)
    fmt = "json" if args.json else ("markdown" if args.markdown else "text")
    suffix = {"json": "json", "markdown": "md", "text": "txt"}[fmt]
    store = Store(args.db) if args.db else None
    outputs: list[str] = []
    written: list[str] = []
    try:
        for cid in ids:
            spec = cases.CASE_SPECS[cid]
            if args.live:
                print(f"[{cid}] 实时抓取并刷新快照（Gamma / Data API / CLOB / Polygon RPC …）…", file=sys.stderr)
                result = cases.refresh_snapshot(spec, verbose=not args.quiet)
                if not args.quiet:
                    cases.print_refresh_summary(result)
            report = cases.case_report(spec).to_dict()
            if store is not None:
                store.save_report(report, source="case")
            text = _report_payload(report, fmt)
            outputs.append(text)
            if args.out:
                out = Path(args.out)
                if len(ids) > 1:
                    out = out / f"{cid}.{suffix}"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text + "\n", encoding="utf-8")
                written.append(str(out))
                print(f"[{cid}] 已写入 {out}", file=sys.stderr)
        if not args.out:
            print("\n\n".join(outputs))
        elif args.json:
            # machine-readable stdout summary when --json is combined with --out
            print(json.dumps({"ok": True, "cases": ids, "out": written, "saved_to_db": bool(store)}, ensure_ascii=False))
    finally:
        if store is not None:
            store.close()
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    store = Store(args.db) if args.db else None
    try:
        for cid, spec in cases.CASE_SPECS.items():
            report = cases.case_report(spec).to_dict()
            if store is not None:
                store.save_report(report, source="case")
            for suffix, content in (
                ("md", render.report_markdown(report)),
                ("txt", render.report_text(report)),
                ("json", json.dumps(report, ensure_ascii=False, indent=2)),
            ):
                path = out_dir / f"{cid}.{suffix}"
                path.write_text(content + "\n", encoding="utf-8")
                written.append(str(path))
    finally:
        if store is not None:
            store.close()
    for path in written:
        print(f"已写入 {path}")
    return 0


# ---------------------------------------------------------------------------
# Disputed-market scan / unified monitor / web workbench
# ---------------------------------------------------------------------------


def _disputed_config(args: argparse.Namespace) -> DisputedConfig:
    return DisputedConfig(
        window_seconds=args.window_minutes * 60,
        min_notional=args.disputed_min_notional,
        min_price=args.min_price,
        max_price=args.disputed_max_price,
        fresh_wallet_hours=args.fresh_wallet_hours,
        min_score=args.min_score,
    )


def _print_outcomes(outcomes: list[monitor.ScanOutcome], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps([o.to_dict() for o in outcomes], ensure_ascii=False, indent=2))
        return
    for outcome in outcomes:
        status = "成功" if outcome.status == "ok" else "失败"
        print(f"[{outcome.kind}] {status} · {outcome.summary} · 耗时 {outcome.duration_seconds}s (scan_id={outcome.scan_id})")
        if outcome.error:
            print(f"  错误: {outcome.error}")
        for payload in outcome.alerts:
            flag = "新" if payload["alert_id"] in outcome.new_alert_ids else "已存在"
            print(f"  - [{payload['score']}] {payload['wallet_name'] or '(无名)'} {payload['outcome']} "
                  f"{payload['notional']:,.2f} USDC @ {payload['vwap']:.4f} · {payload['as_of_utc']} · {flag}")
            print(f"    {payload['market'][:90]}")
    if not any(o.alerts for o in outcomes):
        print("本轮没有触发阈值的告警。没有报警不等于没有异常。")


def _run_monitor_pass(args: argparse.Namespace, store: Store, *, kinds: tuple[str, ...],
                      client: Any | None = None) -> list[monitor.ScanOutcome]:
    radar_config = config(args) if hasattr(args, "min_notional") else RadarConfig()
    outcomes = monitor.run_scan_once(
        store,
        kinds=kinds,
        client=client,
        radar_config=radar_config,
        disputed_config=_disputed_config(args),
        states=monitor.States.load(args.events) if args.events else None,
        auto_report=args.auto_report,
        condition=getattr(args, "condition", None),
        pages=args.pages,
        max_candidates=args.max_candidates,
        max_markets=args.max_markets,
        history_pages=getattr(args, "history_pages", monitor.DEFAULT_HISTORY_PAGES),
        marker=(lambda line: print(line, file=sys.stderr)) if not getattr(args, "quiet", False) else None,
    )
    return outcomes


def cmd_disputed(args: argparse.Namespace) -> int:
    args.kinds = ("disputed",)
    store = Store(args.db)
    try:
        if not args.run_once:
            return _monitor_loop(args, store, kinds=("disputed",))
        outcomes = _run_monitor_pass(args, store, kinds=("disputed",))
        _print_outcomes(outcomes, as_json=args.json)
        return 0 if all(o.status == "ok" for o in outcomes) else 1
    finally:
        store.close()


def _notify_console(new_alerts: list[dict[str, Any]]) -> None:
    print(f"\a!!! 新告警 {len(new_alerts)} 条:")
    for a in new_alerts:
        print(f"  [{a['score']}] {a['wallet_name'] or '(无名)'} {a['outcome']} {a['notional']:,.2f} USDC @ {a['vwap']:.4f} :: {a['market'][:80]}")


def _monitor_loop(args: argparse.Namespace, store: Store, *, kinds: tuple[str, ...]) -> int:
    radar_config = config(args) if hasattr(args, "min_notional") else RadarConfig()
    return monitor.watch_loop(
        store,
        kinds=kinds,
        interval=args.interval,
        once=args.once,
        radar_config=radar_config,
        disputed_config=_disputed_config(args),
        states=monitor.States.load(args.events) if args.events else None,
        auto_report=args.auto_report,
        condition=getattr(args, "condition", None),
        pages=args.pages,
        max_candidates=args.max_candidates,
        max_markets=args.max_markets,
        history_pages=getattr(args, "history_pages", monitor.DEFAULT_HISTORY_PAGES),
        notify=_notify_console,
    )


def cmd_monitor(args: argparse.Namespace) -> int:
    kinds = tuple(part.strip().lower() for part in args.kinds.split(",") if part.strip())
    store = Store(args.db)
    try:
        return _monitor_loop(args, store, kinds=kinds)
    finally:
        store.close()


def cmd_serve(args: argparse.Namespace) -> int:
    store = Store(args.db)
    try:
        if args.refresh_cases:
            print("正在生成/刷新两篇案例的取证报告并写入数据库…", file=sys.stderr)
            results = monitor.populate_case_reports(store, refresh_live=args.live_refresh, verbose=not args.quiet)
            for row in results:
                print(f"  [{row['case_id']}] 评分 {row['score']} · 正 {row['suspicion']} / 反 {row['tempering']} · 时间线 {row['timeline']}", file=sys.stderr)
        elif not store.list_reports():
            print("数据库里还没有案卷；自动生成两篇案例报告（离线快照）…", file=sys.stderr)
            monitor.populate_case_reports(store)
        return server.serve(store, args.host, args.port, allow_scan=args.allow_scan, quiet=args.quiet)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def add_rules(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--window-minutes", type=int, default=120)
    parser.add_argument("--min-notional", default="1000", help="窗口内最低买入 USDC")
    parser.add_argument("--max-price", default="0.20", help="VWAP 上限")
    parser.add_argument("--min-trades", type=int, default=1)
    parser.add_argument("--min-concentration", default="0", help="可选硬门槛；默认只加分")


def add_scan_rules(parser: argparse.ArgumentParser) -> None:
    add_rules(parser)
    parser.add_argument("--condition", help="只扫描指定 condition ID；不传则读全局成交")
    parser.add_argument("--pages", type=int, default=2, help="每个请求最大页数，每页最多1000行")
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--json", action="store_true")


def add_monitor_rules(parser: argparse.ArgumentParser, *, default_kinds: str = "disputed,accumulation") -> None:
    parser.add_argument("--auto-report", action="store_true", help="为新增告警生成案卷并写入工作台")
    parser.add_argument("--events", type=Path, help="历史市场状态 JSONL，默认从首次观测争议开始")
    parser.add_argument("--kinds", default=default_kinds,
                        help="逗号分隔：disputed（争议市场重注）, accumulation（低赔率累积）")
    parser.add_argument("--window-minutes", type=int, default=120)
    parser.add_argument("--min-notional", default="1000", help="低赔率累积：窗口内最低买入 USDC")
    parser.add_argument("--max-price", default="0.20", help="低赔率累积：VWAP 上限")
    parser.add_argument("--min-trades", type=int, default=1)
    parser.add_argument("--min-concentration", default="0", help="低赔率累积：可选硬门槛")
    parser.add_argument("--disputed-min-notional", default="5000", help="争议市场重注：窗口内最低买入 USDC")
    parser.add_argument("--min-price", default="0.30", help="争议市场重注：VWAP 下限")
    parser.add_argument("--disputed-max-price", default="0.97", help="争议市场重注：VWAP 上限")
    parser.add_argument("--fresh-wallet-hours", type=int, default=24, help="争议市场重注：新钱包小时阈值")
    parser.add_argument("--min-score", type=int, default=60)
    parser.add_argument("--condition", help="低赔率累积：只扫描指定 condition ID")
    parser.add_argument("--pages", type=int, default=2, help="每个请求最大页数，每页最多1000行")
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--max-markets", type=int, default=8, help="争议市场：单轮最多检查多少个盘口")
    parser.add_argument("--history-pages", type=int, default=monitor.DEFAULT_HISTORY_PAGES,
                        help="候选钱包补拉历史的最大页数（每页1000行；超过则标记为历史不完整）")
    parser.add_argument("--interval", type=int, default=120)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite 路径")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--quiet", action="store_true", help="不打印逐个市场的扫描进度")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m polymarket_radar",
        description="Polymarket Radar：公开数据上的异常钱包发现 + 取证报告（只读，不下单）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    nvidia = sub.add_parser("nvidia", help="真实 NVIDIA 钱包历史回放/在线验证")
    nvidia.add_argument("--offline", action="store_true", help="使用已保存的真实 API 快照")
    nvidia.add_argument("--json", action="store_true")
    add_rules(nvidia)
    nvidia.set_defaults(func=cmd_nvidia)

    scan = sub.add_parser("scan", help="扫描一次低赔率累积；候选钱包会补拉全历史")
    add_scan_rules(scan)
    scan.set_defaults(func=cmd_scan_once)

    watch = sub.add_parser("watch", help="定时扫描低赔率累积并去重报警（JSON 状态文件）")
    add_scan_rules(watch)
    watch.add_argument("--interval", type=int, default=120)
    watch.add_argument("--once", action="store_true")
    watch.add_argument("--state", type=Path, default=ROOT / "data" / "radar-state.json")
    watch.set_defaults(func=cmd_watch)

    case = sub.add_parser("case", help="两篇博客案例的完整取证报告（默认离线快照；--live 重抓）")
    case.add_argument("case_id", nargs="?", default="all", help="nvidia | uma | all（默认 all）")
    case.add_argument("--live", action="store_true", help="先实时抓取并刷新 data/cases/<id>/ 快照，再生成报告")
    case.add_argument("--refresh", action="store_true", help="同 --live")
    case.add_argument("--json", action="store_true", help="输出报告 JSON")
    case.add_argument("--markdown", action="store_true", help="输出 Markdown")
    case.add_argument("--text", action="store_true", help="输出纯文本（默认）")
    case.add_argument("--out", help="写入文件（all 时视为目录）")
    case.add_argument("--db", type=Path, help="同时写入该 SQLite 数据库（如 data/radar.db）")
    case.add_argument("--quiet", action="store_true")
    case.set_defaults(func=cmd_case)

    export = sub.add_parser("export", help="把两篇案例报告导出为 md/txt/json 文件")
    export.add_argument("--out-dir", default=str(EXPORT_DIR))
    export.add_argument("--db", type=Path, help="同时写入该 SQLite 数据库")
    export.set_defaults(func=cmd_export)

    disputed = sub.add_parser("disputed", help="扫描开放中的 UMA 争议市场，找新钱包逆向重注")
    add_monitor_rules(disputed)
    disputed.add_argument("--run-once", action="store_true", help="只扫描一轮后退出（默认持续轮询）")
    disputed.set_defaults(func=cmd_disputed)

    mon = sub.add_parser("monitor", help="持续监控：disputed + accumulation 两类检测器写入 SQLite")
    add_monitor_rules(mon)
    mon.set_defaults(func=cmd_monitor)

    srv = sub.add_parser("serve", help="启动本地取证工作台（只读 HTTP，默认 127.0.0.1:8765）")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8765)
    srv.add_argument("--db", type=Path, default=DEFAULT_DB)
    srv.add_argument("--refresh-cases", action="store_true", help="启动前重新生成两篇案例报告并写入数据库")
    srv.add_argument("--live-refresh", action="store_true", help="与 --refresh-cases 合用：先实时抓取快照")
    srv.add_argument("--allow-scan", action="store_true", help="启用本地工作台的只读扫描和钱包取证请求")
    srv.add_argument("--quiet", action="store_true")
    srv.set_defaults(func=cmd_serve)
    replay.register(sub)
    from . import depth_cli
    depth_cli.register(sub)
    from .echo import app as echo
    echo.register(sub)
    from . import patterns
    patterns.register(sub)
    from . import oracle_evidence
    oracle_evidence.register(sub)
    investigate.register(sub, DEFAULT_DB)
    from . import scorecard
    scorecard.register(sub)
    return parser


def _validate(args: argparse.Namespace) -> None:
    # Convert after argparse so invalid decimal input is a friendly error.
    if hasattr(args, "min_notional"):
        args.min_notional = Decimal(args.min_notional)
        args.max_price = Decimal(args.max_price)
        args.min_concentration = Decimal(args.min_concentration)
        if args.min_notional <= 0 or not 0 < args.max_price < 1 or args.window_minutes < 1:
            raise ValueError("金额须>0，价格须在(0,1)，窗口须>=1分钟")
        if args.min_trades < 1 or not 0 <= args.min_concentration <= 1:
            raise ValueError("成交笔数须>=1，集中度过滤须在[0,1]")
    if hasattr(args, "disputed_min_notional"):
        args.disputed_min_notional = Decimal(args.disputed_min_notional)
        args.min_price = Decimal(args.min_price)
        args.disputed_max_price = Decimal(args.disputed_max_price)
        if args.disputed_min_notional <= 0 or not 0 < args.min_price < 1:
            raise ValueError("争议市场金额须>0，价格须在(0,1)")
        if not 0 < args.disputed_max_price <= 1 or args.disputed_max_price <= args.min_price:
            raise ValueError("争议市场 --disputed-max-price 须在 (min_price, 1]")
        if args.fresh_wallet_hours < 1 or not 0 <= args.min_score <= 100:
            raise ValueError("fresh-wallet-hours 须>=1，min_score 须在[0,100]")
    if hasattr(args, "pages") and (args.pages < 1 or args.max_candidates < 0):
        raise ValueError("pages须>=1，max_candidates须>=0")
    if hasattr(args, "history_pages") and args.history_pages < 1:
        raise ValueError("history-pages须>=1")
    if hasattr(args, "max_markets") and args.max_markets < 0:
        raise ValueError("max_markets须>=0")
    if hasattr(args, "interval") and args.interval < 1:
        raise ValueError("轮询间隔须>=1秒")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "case":
            args.live = bool(args.live or args.refresh)
        _validate(args)
        return int(args.func(args))
    except (DataSourceError, InvalidOperation, OSError, json.JSONDecodeError, KeyError, sqlite3.Error) as exc:
        message = "金额、价格和集中度必须是有效数字" if isinstance(exc, InvalidOperation) else str(exc)
        print(f"错误: {message}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已停止。")
        return 130
