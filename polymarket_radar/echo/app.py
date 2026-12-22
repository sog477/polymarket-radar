"""CLI and local UI entry points for EchoMarket."""

from __future__ import annotations

from functools import lru_cache
import gzip
import json
from pathlib import Path
import xml.etree.ElementTree as ET
from . import ai
from .collect import HERE, load, live, satoshi, simulation, ChooseMarket, feed
from .engine import analyze, canonical, clock
from .sources import enrich
from .review import annotate
from . import topics, watchlist


ROOT = HERE.parents[1]
CN_CASES_INDEX = ROOT / "reports" / "echomarket" / "cn-cases.json"


def builtin(name):
    if name == "satoshi":
        return satoshi()
    if name == "demo":
        return simulation()
    raise ValueError("未知内置案例")


def page(reports, online=None, topics=None):
    payload = json.dumps(
        dict(reports=reports, online=online, topics=topics or []),
        ensure_ascii=False, allow_nan=False,
    )
    return (
        (HERE / "board.html")
        .read_text(encoding="utf8")
        .replace("__ECHO_DATA__", payload.replace("<", "\\u003c"))
    )


def archived_cn_cases():
    """Recompute the 7 archived Chinese-topic cases from saved snapshots (no network).

    The combined offline page ``reports/echomarket/EchoMarket.html`` carries the
    same cases; reusing their snapshots here lets the served ``/echo`` page show
    them as tabs even before the user runs an online search.
    """
    try:
        index = json.loads(CN_CASES_INDEX.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    if not isinstance(index, dict) or not isinstance(index.get("cases"), list):
        return [], []
    reports, topics = [], []
    base = CN_CASES_INDEX.parent
    for entry in index["cases"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("files"), dict):
            continue
        rel = str(entry["files"].get("snapshot") or "")
        if not rel or ".." in Path(rel).parts:
            continue
        try:
            with gzip.open(base / rel, "rt", encoding="utf-8") as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("topic"), dict):
            continue
        try:
            reports.append(annotate(analyze(data)))
        except (ValueError, KeyError, TypeError):
            continue
        topics.append(data["topic"])
    return reports, topics


@lru_cache(maxsize=2)
def dashboard(online):
    cases = [simulation()]
    try:
        cases.insert(0, satoshi())
    except FileNotFoundError:
        pass
    reports = [annotate(analyze(d)) for d in cases]
    extra, topics = archived_cn_cases()
    return page(reports + extra, online, topics)


def _ai_options(body):
    """Options accepted from the local workbench page: no base_url or api_key (env only)."""
    raw = body.get("ai")
    opts = raw if isinstance(raw, dict) else {}
    kwargs = {}
    model = opts.get("model")
    if isinstance(model, str) and model.strip():
        kwargs["model"] = model.strip()[:80]
    for key in ("limit", "workers", "timeout"):
        if opts.get(key) not in (None, ""):
            kwargs[key] = opts[key]
    for key in ("use_cache", "include_local"):
        value = opts.get(key)
        if isinstance(value, bool):
            kwargs[key] = value
        elif isinstance(value, str):
            kwargs[key] = ai._flag(value)
    return kwargs


def _apply_rows(data, report, cutoff, labels):
    """Copy snapshot rows with AI labels written onto the rows the report actually kept.

    ``labels`` maps report document id -> label dict, or None to clear an earlier AI label.
    Rows dropped as duplicates or cut off by ``cutoff`` and all other fields are untouched.
    """
    rows = data.get("documents")
    if not isinstance(rows, list):
        return data
    cut = clock(cutoff) if cutoff is not None else None
    buckets = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        try:
            t = clock(row.get("ts"))
            if row.get("precision") == "minute":
                t -= t % 60
            key = canonical(row.get("url", ""))
        except (ValueError, TypeError):
            continue
        end = t + (59 if row.get("precision") == "minute" else 0)
        if cut is not None and end > cut:
            continue
        buckets.setdefault(key, []).append((row.get("reviewed") is True, t, i))
    kept = {}
    for key, items in buckets.items():
        # engine.documents keeps the first row after sorting by (not reviewed, t), stable.
        reviewed, t, i = min(items, key=lambda x: (not x[0], x[1], x[2]))
        kept[(key, t)] = i
    updated = [dict(row) if isinstance(row, dict) else row for row in rows]
    for doc in report.get("documents") or []:
        if doc.get("id") not in labels:
            continue
        i = kept.get((doc.get("key"), doc.get("t")))
        if i is None:
            continue
        label = labels[doc.get("id")]
        if label is None:
            updated[i].pop("reviewed_by", None)
            updated[i].update(reviewed=False, direct=False, quote=None,
                              relation="unknown", origin="")
        else:
            updated[i].update(label)
    return dict(data, documents=updated)


def ai_review(body, allow_scan):
    """Run the dfmodel pre-read for a report (or a snapshot) and return its own layer.

    With ``apply: true`` and a snapshot, eligible AI verdicts are also written back as
    ``reviewed_by: "ai:<model>"`` drafts and the inventory is recomputed with the
    AI-assisted caveat; human-reviewed rows are never overwritten.
    """
    if not allow_scan:
        raise PermissionError("AI 判读需要使用 --allow-scan")
    opts = _ai_options(body)
    snapshot = body.get("snapshot")
    if isinstance(snapshot, dict):
        data = snapshot
        if "documents" in body:
            if not isinstance(body["documents"], list):
                raise ValueError("documents 应为数组")
            data = dict(data, documents=body["documents"])
        cutoff = body.get("cutoff") or None
        result = annotate(analyze(data, cutoff))
        layer = ai.review(result, **opts)
        if body.get("apply") is True:
            labels, counts = ai.apply_verdicts(result["documents"], layer)
            data = _apply_rows(data, result, cutoff, labels)
            result = annotate(analyze(data, cutoff))
            result["ai_apply"] = counts
            result["ai_review"] = layer
            return {"result": result, "snapshot": data, "ai_review": layer, "ai_apply": counts}
        result["ai_review"] = layer
        return {"result": result, "snapshot": data, "ai_review": layer}
    report = body.get("report")
    if not isinstance(report, dict) or not isinstance(report.get("documents"), list):
        raise ValueError("需要含 documents 的报告，或含 trades 与 documents 的案卷")
    return {"ai_review": ai.review(report, **opts)}


def _attach_ai(result, body, allow_scan):
    if body.get("ai"):
        if not allow_scan:
            raise PermissionError("AI 判读需要使用 --allow-scan")
        result["ai_review"] = ai.review(result, **_ai_options(body))
    return result


def request(body, allow_scan=False):
    if not isinstance(body, dict):
        raise ValueError("请输入 JSON 对象")
    mode = body.get("mode")
    query = body.get("query")
    if mode == "ai":
        return ai_review(body, allow_scan)
    if (mode in ("live", "scan", "topics", "topic") or query) and not allow_scan:
        raise PermissionError("联网查询需要使用 --allow-scan")
    if mode == "scan":
        return watchlist.scan()
    if mode == "topics":
        return {"topics": topics.search(body.get("query") or body.get("topic"))}
    if mode == "topic":
        topic = body.get("query") or body.get("topic")
        found = topics.search(topic)
        wanted = str(body.get("slug") or "").strip()
        pick = next((c["selected"] for c in found["candidates"]
                     if c["selected"]["slug"] == wanted), None)
        if pick is None:
            pick = found["candidates"][0]["selected"] if found["candidates"] and not wanted else None
        if pick is None:
            if wanted:
                try:
                    data = live(wanted, str(body.get("outcome") or "Yes"), 3)
                except ChooseMarket as exc:
                    return {"choices": exc.choices}
            else:
                return {"topics": found}
        else:
            try:
                data = live(pick["slug"], str(body.get("outcome") or pick["outcomes"][0]), 3)
            except ChooseMarket as exc:
                return {"choices": exc.choices}
        # Keep the capture-time option details (price, change, volume, matched terms) so an
        # offline replay of this snapshot shows the candidates as they were when searched.
        data["topic"] = topics.topic_meta(found, pick["slug"] if pick else None)
        if not data["topic"]["event_slug"]:
            data["topic"]["event_slug"] = str(data.get("event_slug") or "")
        data["query"] = str(query or found["input"])
        enrich(data, data["query"], cutoff=body.get("cutoff") or None)
        result = annotate(analyze(data, body.get("cutoff") or None))
        return {"result": _attach_ai(result, body, allow_scan), "snapshot": data, "topics": found}
    if mode == "live":
        try:
            data = live(body.get("slug"), str(body.get("outcome") or "Yes"), 3)
        except ChooseMarket as exc:
            return {"choices": exc.choices}
    elif mode == "snapshot":
        data = body.get("snapshot")
        if not isinstance(data, dict) or not isinstance(data.get("trades"), list):
            raise ValueError("需要含 trades 的原始案卷 JSON")
    else:
        data = builtin(mode)
    if "documents" in body:
        data["documents"] = body["documents"]
    if query or (mode == "live" and body.get("auto", True)):
        enrich(data, query, cutoff=body.get("cutoff") or None)
    result = annotate(analyze(data, body.get("cutoff") or None))
    return {"result": _attach_ai(result, body, allow_scan), "snapshot": data}


def register(sub):
    watchlist.register(sub)
    topics.register(sub)
    p = sub.add_parser(
        "echo", help="EchoMarket • 追踪赔率引用、传播来源与报道前后的成交"
    )
    src = p.add_mutually_exclusive_group()
    src.add_argument("--case", choices=["satoshi", "demo"])
    src.add_argument(
        "--input", type=Path, help="含 trades 与 documents 的 JSON 或 JSON.GZ"
    )
    src.add_argument(
        "--live", metavar="URL_OR_SLUG", help="从 Polymarket 链接或 slug 获取成交并自动检索材料"
    )
    p.add_argument("--outcome", help="目标方向，实时查询默认 Yes")
    p.add_argument("--trades-only", action="store_true", help="关闭实时模式的自动来源检索")
    p.add_argument("--finhot-db", type=Path, help="只读匹配本地 FinHot 新闻数据库")
    p.add_argument("--trade-pages", type=int, default=3)
    p.add_argument(
        "--query",
        help="指定多源检索词（联网，包括公开新闻、社区和 FinHOT），候选需人工核实",
    )
    p.add_argument(
        "--sources",
        action="append",
        default=[],
        type=Path,
        help="追加来源 JSON，支持浏览器采集包",
    )
    p.add_argument(
        "--feed", action="append", default=[], type=Path, help="本地 RSS 或 Atom 文件"
    )
    p.add_argument("--as-of", help="按资料所标时间截断，ISO 日期需带时区")
    p.add_argument(
        "--ai",
        action="store_true",
        help="用本机 magpie 网关的 dfmodel 逐条判读标题与摘要，结果写入 ai_review（非人工核实，不改人工计数）",
    )
    p.add_argument(
        "--ai-apply",
        action="store_true",
        help="把 AI 判为同事件/非报价/程序判一手（发布方即来源组或官方源）/有立场与来源组的材料写成 reviewed_by=ai:<模型> 草稿并重算（隐含 --ai）",
    )
    p.add_argument("--ai-model", help="模型名，默认 auto/dfmodel（或环境变量 ECHO_AI_MODEL）")
    p.add_argument("--ai-base-url", help="OpenAI 兼容地址，默认本机 magpie http://127.0.0.1:3425/v1")
    p.add_argument("--ai-limit", type=int, help="本次最多判读多少条（默认全部，按 review_order 优先）")
    p.add_argument("--ai-workers", type=int, help="并发请求数（默认 4）")
    p.add_argument("--ai-no-cache", action="store_true", help="不读取也不写入 AI 判读缓存")
    p.add_argument(
        "--ai-include-local",
        action="store_true",
        help="允许把 --finhot-db 导入的本地数据库材料也发给本机模型（默认跳过）",
    )
    p.add_argument("--out", type=Path, default=Path("reports/echo"))
    p.set_defaults(func=run)


def run(args):
    if args.trades_only and args.query:
        raise ValueError("--trades-only 与 --query 不能同时使用")
    ai_flags = (args.ai_model, args.ai_base_url, args.ai_limit, args.ai_workers,
                args.ai_no_cache, args.ai_include_local)
    if not args.ai and not args.ai_apply and any(x not in (None, False) for x in ai_flags):
        raise ValueError("--ai-model/--ai-base-url/--ai-limit/--ai-workers/--ai-no-cache/--ai-include-local 需要与 --ai 一起使用")
    if (args.ai_limit is not None and args.ai_limit < 0) or (args.ai_workers is not None and args.ai_workers < 1):
        raise ValueError("--ai-limit 需为非负整数，--ai-workers 需为正整数")
    if args.live:
        data = live(args.live, args.outcome or "Yes", args.trade_pages)
    elif args.input:
        data = load(args.input)
    else:
        data = builtin(args.case or "satoshi")
    if not isinstance(data, dict) or not isinstance(data.get("trades"), list):
        raise ValueError("请输入含 trades 的案卷")
    if (
        args.outcome
        and args.outcome.casefold() != str(data.get("outcome", "Yes")).casefold()
    ):
        raise ValueError(
            "方向变化需要重新核对引用。请修改输入案卷和方向对应的 sources。"
        )
    docs = data.setdefault("documents", [])
    if not isinstance(docs, list):
        raise ValueError("documents 应为数组")
    for path in args.sources:
        more = load(path)
        if isinstance(more, dict):
            more = more.get("documents", [more])
        if not isinstance(more, list):
            raise ValueError("来源应为对象或数组")
        docs.extend(more)
    for path in args.feed:
        try:
            docs.extend(feed(path.read_bytes(), path.name))
        except ET.ParseError as exc:
            raise ValueError("订阅格式错误") from exc
    online = bool(args.query or (args.live and not args.trades_only))
    if online or args.finhot_db:
        enrich(data, args.query, online=online, db=args.finhot_db, cutoff=args.as_of)
    result = annotate(analyze(data, args.as_of))
    if args.ai or args.ai_apply:
        layer = ai.review(
            result,
            model=args.ai_model,
            base_url=args.ai_base_url,
            limit=args.ai_limit,
            workers=args.ai_workers,
            use_cache=False if args.ai_no_cache else None,
            include_local=True if args.ai_include_local else None,
        )
        if args.ai_apply:
            labels, counts = ai.apply_verdicts(result["documents"], layer)
            data = _apply_rows(data, result, args.as_of, labels)
            result = annotate(analyze(data, args.as_of))
            result["ai_apply"] = counts
        result["ai_review"] = layer
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf8", newline="\n",
    )
    (args.out / "index.html").write_text(page([result]), encoding="utf8")
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    (args.out / "snapshot.json.gz").write_bytes(gzip.compress(raw, mtime=0))
    summary = {
        "report": str(args.out / "index.html"),
        "status": result["status"],
        "counts": result["counts"],
        "channels": result["channels"],
    }
    if "ai_review" in result:
        layer = result["ai_review"]
        summary["ai"] = dict(model=layer["model"], counts=layer["counts"],
                             group_counts=layer["group_counts"])
        if "ai_apply" in result:
            summary["ai"]["apply"] = result["ai_apply"]
    print(json.dumps(summary, ensure_ascii=False))
    return 0
