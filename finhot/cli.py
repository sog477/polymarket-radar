"""FinHot 命令行入口。

    python -m finhot.cli demo
    python -m finhot.cli run --limit 60
    python -m finhot.cli add --title "..." --content "..." --source 财联社 --tier T1.5
    python -m finhot.cli events
    python -m finhot.cli show evt_xxx
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import DEMO_DB, LIVE_DB, REPORTS_DIR, Settings, load_dotenv
from .db import Database
from .pipeline import PipelineResult, run_adhoc, run_demo, run_live
from .report import build_report_data, render_markdown
from .timeutil import iso, now_cst, parse_dt

FORMAT_CHOICES = ("md", "html", "both")


def _print_errors(errors: list[str], limit: int = 6) -> None:
    if not errors:
        return
    print("\n警告/错误：")
    for error in errors[:limit]:
        print(f"  - {error}")
    if len(errors) > limit:
        print(f"  ... 另有 {len(errors) - limit} 条")


def _write_report(data: dict[str, Any], out_dir: Path, formats: str) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = "demo" if data["meta"].get("is_demo") else ("adhoc" if data["meta"].get("mode") == "adhoc" else "live")
    stamp = parse_dt(data["meta"]["as_of"]).strftime("%Y%m%d-%H%M")
    base = f"finhot-{mode}-{stamp}"
    paths: list[Path] = []

    if formats in {"md", "both"}:
        md_text = render_markdown(data)
        md_path = out_dir / f"{base}.md"
        md_path.write_text(md_text, encoding="utf-8")
        (out_dir / f"{mode}-latest.md").write_text(md_text, encoding="utf-8")
        paths.append(md_path)

    if formats in {"html", "both"}:
        try:
            from .report.html import render_html

            html_text = render_html(data)
            html_path = out_dir / f"{base}.html"
            html_path.write_text(html_text, encoding="utf-8")
            (out_dir / f"{mode}-latest.html").write_text(html_text, encoding="utf-8")
            paths.append(html_path)
        except Exception as exc:  # noqa: BLE001
            print(f"HTML 报告生成失败（已保留 Markdown）：{type(exc).__name__}: {exc}")

    return paths


def _print_summary(result: PipelineResult, paths: list[Path]) -> None:
    ranked = sorted(result.bundles, key=lambda b: b.score.rank_score, reverse=True)
    print("")
    action = "报告" if result.analyzer == "report" else "完成"
    print(f"FinHot {result.mode} {action} ｜ 事件 {len(ranked)} 个 ｜ 分析器 {result.analyzer}")
    if ranked:
        avg = sum(b.score.attention for b in ranked) / len(ranked)
        print(f"平均关注度 {avg:.1f} ｜ 最高 {ranked[0].score.attention:.1f}")
        print("")
        for i, bundle in enumerate(ranked[:8], start=1):
            name = bundle.event.primary_name or bundle.event.theme or "未映射"
            code = f"({bundle.event.primary_code})" if bundle.event.primary_code else ""
            print(
                f"  {i}. {bundle.score.attention:5.1f}  {bundle.score.stage:4s}  "
                f"{name}{code}  {bundle.event.title[:42]}"
            )
    _print_errors(result.errors)
    if paths:
        print("\n报告：")
        for path in paths:
            print(f"  {path}")


def _run_and_report(result: PipelineResult, args, title: str | None = None) -> int:
    data = build_report_data(result, title=title or "FinHot 金融事件情绪雷达")
    paths = _write_report(data, Path(args.out), args.format)
    _print_summary(result, paths)
    return 0


def _cmd_demo(args) -> int:
    result = run_demo(
        db_path=args.db or DEMO_DB,
        use_llm=args.llm,
        reset=not args.keep,
    )
    return _run_and_report(result, args, title=args.report_title)


def _cmd_run(args) -> int:
    sources = [s.strip() for s in args.source.split(",") if s.strip()] if args.source else None
    result = run_live(
        db_path=args.db or LIVE_DB,
        sources=sources,
        limit=args.limit,
        use_llm=not args.no_llm,
        trade_date=args.date,
    )
    return _run_and_report(result, args, title=args.report_title)


def _cmd_add(args) -> int:
    result = run_adhoc(
        title=args.title,
        content=args.content,
        source=args.source,
        tier=args.tier,
        group=args.group or "",
        url=args.url or "",
        db_path=args.db or LIVE_DB,
        use_llm=not args.no_llm,
        with_market=not args.no_market,
        published_at=args.published_at,
    )
    return _run_and_report(result, args, title=args.report_title or f"FinHot 单事件评分 · {args.title}")


def _cmd_report(args) -> int:
    path = Path(args.db or LIVE_DB)
    if not path.exists():
        print(f"数据库不存在：{path}")
        return 1
    with Database(path) as db:
        bundles = db.bundles()
        stats = db.stats()
    if not bundles:
        print("数据库里还没有可报告的事件。先运行 demo 或 run。")
        return 1
    as_of = args.as_of
    if not as_of:
        as_of = max(
            (b.score.computed_at for b in bundles if b.score.computed_at),
            default=iso(now_cst()),
        )
    mode = args.mode or ("demo" if "demo" in path.name else "live")
    result = PipelineResult(
        db_path=path,
        as_of=iso(as_of),
        analyzer="report",
        mode=mode,
        stats=stats,
        errors=[],
        bundles=bundles,
    )
    return _run_and_report(result, args, title=args.report_title)


def _cmd_events(args) -> int:
    path = Path(args.db or LIVE_DB)
    if not path.exists():
        print(f"数据库不存在：{path}")
        return 1
    with Database(path) as db:
        bundles = sorted(db.bundles(), key=lambda b: b.score.rank_score, reverse=True)
    if not bundles:
        print("没有事件。")
        return 1
    print(f"{'ID':16s} {'关注度':>6s} {'阶段':>4s} {'情绪':>6s} {'置信':>5s}  标题")
    for bundle in bundles[: args.limit]:
        score = bundle.score
        mood = "—" if score.mood is None else f"{score.mood:+.2f}"
        print(
            f"{bundle.event.id:16s} {score.attention:6.1f} {score.stage:4s} "
            f"{mood:>6s} {score.confidence:5.2f}  {bundle.event.title[:50]}"
        )
    return 0


def _cmd_show(args) -> int:
    path = Path(args.db or DEMO_DB)
    if not path.exists():
        print(f"数据库不存在：{path}")
        return 1
    with Database(path) as db:
        bundles = db.bundles()
        stats = db.stats()
    matches = [
        b for b in bundles
        if b.event.id == args.event or b.event.id.startswith(args.event)
    ]
    if not matches:
        print(f"未找到事件：{args.event}")
        return 1
    bundle = matches[0]
    if args.json:
        print(json.dumps(bundle.to_dict(), ensure_ascii=False, indent=2))
        return 0
    result = PipelineResult(
        db_path=path,
        as_of=bundle.event.last_published_at,
        analyzer="report",
        mode="demo" if "demo" in path.name else "live",
        stats=stats,
        bundles=[bundle],
    )
    data = build_report_data(result)
    print(render_markdown(data))
    return 0


def _cmd_stats(args) -> int:
    path = Path(args.db or LIVE_DB)
    if not path.exists():
        print(f"数据库不存在：{path}")
        return 1
    with Database(path) as db:
        stats = db.stats()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


def _add_db_arg(parser: argparse.ArgumentParser) -> None:
    """允许 --db 放在子命令前或后；子命令未提供时不覆盖全局值。"""
    parser.add_argument("--db", default=argparse.SUPPRESS, help="数据库路径")


def _add_common_report_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", default=str(REPORTS_DIR), help="报告输出目录")
    parser.add_argument("--format", choices=FORMAT_CHOICES, default="both", help="报告格式")
    parser.add_argument("--report-title", default=None, help="报告标题")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="finhot",
        description="FinHot：A 股金融事件的关注度与群体情绪评分",
    )
    parser.add_argument("--db", default=None, help="数据库路径（默认按命令选择）")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="运行离线演示（虚构数据）")
    _add_db_arg(demo)
    demo.add_argument("--llm", action="store_true", help="演示时也调用 LLM（需配置 Key）")
    demo.add_argument("--keep", action="store_true", help="保留已有演示数据，不清库")
    _add_common_report_args(demo)
    demo.set_defaults(func=_cmd_demo)

    run = sub.add_parser("run", help="采集真实信源并生成报告")
    _add_db_arg(run)
    run.add_argument("--source", default="", help="逗号分隔：cls,em,ths,sina,notice,cctv")
    run.add_argument("--limit", type=int, default=80, help="最多采集多少篇材料")
    run.add_argument("--date", default=None, help="交易日 YYYYMMDD（公告/新闻联播用）")
    run.add_argument("--no-llm", action="store_true", help="强制使用规则分析")
    _add_common_report_args(run)
    run.set_defaults(func=_cmd_run)

    add = sub.add_parser("add", help="给一条自选事件/材料打分")
    _add_db_arg(add)
    add.add_argument("--title", required=True)
    add.add_argument("--content", required=True)
    add.add_argument("--source", default="用户输入")
    add.add_argument("--tier", default="T2", help="T0/T1/T1.5/T2/T3")
    add.add_argument("--group", default="", help="retail/institution/state/media/company")
    add.add_argument("--url", default="")
    add.add_argument("--published-at", default=None)
    add.add_argument("--no-market", action="store_true", help="不拉行情，只评信息面")
    add.add_argument("--no-llm", action="store_true")
    _add_common_report_args(add)
    add.set_defaults(func=_cmd_add)

    report = sub.add_parser("report", help="从已有数据库重新出报告，不重新评分")
    _add_db_arg(report)
    report.add_argument("--as-of", default=None)
    report.add_argument("--mode", choices=("demo", "live", "adhoc"), default=None)
    _add_common_report_args(report)
    report.set_defaults(func=_cmd_report)

    events = sub.add_parser("events", help="列出事件与最新评分")
    _add_db_arg(events)
    events.add_argument("--limit", type=int, default=30)
    events.set_defaults(func=_cmd_events)

    show = sub.add_parser("show", help="查看单个事件详情")
    _add_db_arg(show)
    show.add_argument("event", help="事件 ID 或前缀")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=_cmd_show)

    stats = sub.add_parser("stats", help="查看数据库统计")
    _add_db_arg(stats)
    stats.set_defaults(func=_cmd_stats)

    return parser


def _configure_console() -> None:
    """Windows 控制台/管道统一按 UTF-8 输出，避免中文报告路径乱码。"""
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"运行失败：{type(exc).__name__}: {exc}")
        if args.command == "run":
            print("提示：实盘模式需要先安装 akshare：python -m pip install -e \".[live]\"")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
