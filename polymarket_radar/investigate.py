"""Read-only wallet investigations, using the same report builder as curated cases."""

import json
import re
import time
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from itertools import combinations
from pathlib import Path

from . import cases, funding, onchain, render
from .client import DataSourceError, PolymarketClient
from .detector import detect_accumulation, detect_disputed_whales
from .report import CaseBundle, build_report
from .states import States
from .store import Store


def saved_alert(row):
    from dataclasses import fields

    from .models import Alert

    values = {f.name: row[f.name] for f in fields(Alert)}
    for name in ("shares", "notional", "vwap", "concentration", "observed_age_hours"):
        if values[name] is not None:
            values[name] = Decimal(str(values[name]))
    return Alert(**values)


def observed_states(store):
    return States.from_intervals(store.dispute_intervals())


def chain_for(wallet, trades, blocks):
    tracer = onchain.OnchainTracer(onchain.PolygonRPC(timeout=6, retries=0))
    if blocks is None:
        receipt = tracer.rpc.get_receipt(trades[0].transaction_hash) if trades else None
        end = int(receipt["blockNumber"], 16) if receipt else tracer.rpc.block_number()
        blocks = (max(0, end - 10000), end)
    evidence = funding.collect_chain_evidence(wallet, from_block=blocks[0], to_block=blocks[1], tracer=tracer)
    evidence["caveats"] = list(evidence.get("caveats") or []) + [
        f"仅核验 Polygon 区块 {blocks[0]} 至 {blocks[1]}，不保证覆盖首次入金。"
    ]
    return evidence


def investigate(
    client,
    wallet,
    *,
    condition=None,
    states=None,
    pages=12,
    chain=True,
    blocks=None,
    trigger=None,
    token=None,
):
    wallet = wallet.lower()
    if not re.fullmatch(r"0x[0-9a-f]{40}", wallet):
        raise ValueError("请输入 0x 开头的 40 位十六进制钱包地址")
    states = states or States()
    gaps = []

    def optional(name, call, default=None):
        try:
            return call()
        except (DataSourceError, onchain.OnchainError, OSError, ValueError, KeyError) as exc:
            gaps.append(f"{name}不可用，{str(exc)[:125]}")
            return default

    batch = client.trades(wallet=wallet, max_pages=pages)
    history = sorted((t for t in batch.trades if t.wallet == wallet), key=lambda t: t.timestamp)
    if not batch.complete:
        gaps.append("钱包历史被截断，不估算年龄和集中度，盈亏仅反映可见交易。")
    if not condition:
        if not history:
            raise ValueError("未查到成交，请提供 --condition 以调查指定市场")
        condition = history[-1].condition_id
    market = (
        client.market_by_condition(condition.lower())
        if condition.lower().startswith("0x")
        else client.market_by_slug(condition)
    )
    cid = market.condition_id
    target = [t for t in history if t.condition_id == cid and (not token or t.token_id == token)]
    if not target:
        gaps.append("可见历史中未找到该钱包在指定市场的成交，无法推断其交易行为。")
    if trigger is None:
        opts = {"history_complete": batch.complete, "states": states}
        alerts = detect_accumulation(history, **opts) + detect_disputed_whales(history, **opts)
        trigger = max(
            (a for a in alerts if a.condition_id == cid and (not token or a.token_id == token)),
            key=lambda a: (a.score, a.as_of),
            default=None,
        )
    if trigger:
        token = trigger.token_id
    elif not token:
        totals = defaultdict(Decimal)
        for t in target:
            if t.side == "BUY":
                totals[t.token_id] += t.notional
        token = (
            max(totals, key=totals.get)
            if totals
            else (target[-1].token_id if target else next(iter(market.token_ids), None))
        )
    if not token or (market.token_ids and token not in market.token_ids):
        raise ValueError("无法匹配该市场的结果代币")
    ref = (
        trigger.as_of
        if trigger
        else max((t.timestamp for t in target if t.token_id == token), default=int(time.time()))
    )
    if states.at(cid, ref)[0] == "unknown":
        gaps.append("无历史状态记录，未按当前市场状态追溯 UMA 争议分。")
    context = optional("市场流水", lambda: client.trades(condition=cid, max_pages=pages))
    rows = [t for t in context.trades if t.condition_id == cid] if context else []
    if not context or not context.complete:
        gaps.append("市场流水不完整，同向交易与订单流统计仅作参考。")
    prices = optional(
        "历史价格", lambda: client.prices_history(token, start=max(1, ref - 86400), end=ref + 86400), []
    )
    book = optional("当前订单簿", lambda: client.book(token))
    activity, ac = optional("活动", lambda: client.activity(wallet, max_pages=pages), (None, False))
    positions, pc = optional("持仓", lambda: client.positions(wallet, max_pages=pages), (None, False))
    if not ac or not pc:
        gaps.append("活动或持仓分页未完成，赎回与收益可能缺失。")
    value = optional("余额", lambda: client.value(wallet))
    evidence = optional("链上资金", lambda: chain_for(wallet, history, blocks)) if chain else None
    if not evidence:
        gaps.append("本次没有可用的链上资金记录，不表示没有入金。")
    trace = funding.trace_from_evidence(evidence, wallet) if evidence else None
    key = sha256(f"{wallet}|{cid}|{token}".encode()).hexdigest()[:24]
    bundle = CaseBundle(
        case_id="wallet-" + key,
        title=f"{wallet[:10]}… · {market.question}",
        market=market,
        wallet=wallet,
        wallet_trades=history,
        context_trades=rows,
        prices=prices,
        focus_token=token,
        events=list(states.events.get(cid, [])),
        alert=trigger,
        history_complete=batch.complete,
        context_complete=bool(context and context.complete),
        book=book,
        funding=trace,
        chain=evidence,
        onchain_events=cases._mark_events(evidence or {}, activity or []),
        activity=activity,
        positions=positions,
        position_value=value,
    )
    report = build_report(bundle)
    report.sources = [
        s
        for s in report.sources
        if any(host in s["url"] for host in ("polymarket.com", "polygonscan.com"))
        and (evidence or "polygonscan.com" not in s["url"])
    ]
    if trigger and not set(trigger.transaction_hashes).issubset({r.transaction_hash for r in target}):
        gaps.append("告警成交未全部出现在刷新后的历史中，窗口明细无法完整重建。")
    report.limitations[:0] = gaps + [
        "市场元数据、持仓和订单簿为采集时快照。盈亏与后续事件仅用于复盘，未进入告警评分。"
    ]
    report.meta["state_at_reference"] = states.at(cid, ref)
    report.meta["reference_at"] = ref
    if trace:
        # A bounded RPC window cannot establish wallet age from the first returned inflow.
        report.suspicion[:] = [i for i in report.suspicion if i.code != "fresh_wallet"]
        if (
            batch.complete
            and report.profile.observed_age_hours is not None
            and report.profile.observed_age_hours <= 168
        ):
            from .models import EvidenceItem

            report.suspicion.append(
                EvidenceItem(
                    "suspicion",
                    "fresh_wallet",
                    "首次观察到成交距信号较近",
                    f"距信号 {report.profile.observed_age_hours:.1f} 小时，仅以可见成交计。",
                )
            )
    report.meta["gaps"] = gaps
    if not target or not batch.complete or not ac or report.pnl["sell_shares"] > report.pnl["buy_shares"]:
        report.pnl["realized_pnl_usdc"] = None
        report.pnl["unrealized_pnl_usdc"] = None
    if not target:
        report.suspicion.clear()
        report.tempering.clear()
    return report


def correlate(reports, seconds=300, exclude=(), as_of=None):
    """Join independently observed source edges, never infer beneficial ownership."""
    ignore = {s.lower() for s in exclude} | set(onchain.LABELS)
    sources, buying = defaultdict(dict), defaultdict(set)
    wallets, evidence_wallets = set(), set()
    for report in reports:
        meta = report["meta"]
        wallet = meta["wallet"].lower()
        wallets.add(wallet)
        trace = report.get("funding") or {}
        destinations = {wallet} | {d.lower() for d in trace.get("deposit_addresses", [])}
        for hop in trace.get("hops", []):
            if hop["kind"] not in ("transfer", "transfer_in") or not hop.get("tx_hash"):
                continue
            ts, chain = hop.get("timestamp"), hop["chain"]
            if ts is None or (as_of is not None and ts > as_of) or Decimal(str(hop["amount"])) <= 0:
                continue
            src = hop["from_address"]
            if chain == "Polygon":
                src = src.lower()
                if hop["to_address"].lower() not in destinations:
                    continue
            elif chain != "Tron" or hop["kind"] != "transfer":
                continue
            evidence_wallets.add(wallet)
            if not src or src.lower() in ignore or src.lower() == wallet:
                continue
            sources[(chain, src)][(wallet, hop["tx_hash"])] = {
                "wallet": wallet,
                "tx": hop["tx_hash"],
                "timestamp": ts,
                "amount": hop["amount"],
                "asset": hop["asset"],
            }
        for fill in meta.get("window_fills", []):
            if as_of is None or fill["timestamp"] <= as_of:
                buying[(report["market"]["condition_id"], meta["token_id"])].add(
                    (fill["timestamp"], wallet, fill["tx_hash"])
                )
    groups, links = [], defaultdict(list)
    for (chain, src), txs in sorted(sources.items()):
        members = sorted({k[0] for k in txs})
        if len(members) < 2:
            continue
        groups.append(
            {"chain": chain, "source": src, "members": members, "transfers": [txs[k] for k in sorted(txs)]}
        )
        if len(members) <= 20:
            for pair in combinations(members, 2):
                links[pair].append({"type": "shared_source", "chain": chain, "source": src})
    for (cid, token), fills in sorted(buying.items()):
        latest = {}
        matched = set()
        for ts, w, tx in sorted(fills):
            latest = {k: v for k, v in latest.items() if ts - v[0] <= seconds}
            for other, (prev, oldtx) in latest.items():
                pair = tuple(sorted((w, other)))
                if w != other and pair not in matched:
                    links[pair].append(
                        {
                            "type": "same_side",
                            "condition_id": cid,
                            "token": token,
                            "seconds": ts - prev,
                            "transactions": [oldtx, tx],
                        }
                    )
                    matched.add(pair)
            latest[w] = ts, tx
    return {
        "wallets": len(wallets),
        "no_observed_transfers": sorted(wallets - evidence_wallets),
        "common_sources": groups,
        "pairs": [{"wallets": k, "evidence": links[k]} for k in sorted(links)],
        "caveat": "仅限已采集的资金路径及报告窗口。已过滤已知合约及 Relay，公共服务仍可能造成同源。超过 20 个地址的来源只列组。关联不证明共同控制。",
    }


def command(args):
    if args.blocks and not 0 <= args.blocks[0] <= args.blocks[1]:
        raise ValueError("区块范围无效")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    with Store(args.db) as store:
        states = States.load(args.events) if args.events else observed_states(store)
        for w in args.wallet:
            report = investigate(
                PolymarketClient(),
                w,
                condition=args.condition,
                token=args.token,
                states=states,
                pages=args.history_pages,
                chain=not args.no_chain,
                blocks=args.blocks,
            )
            store.save_report(report, source="investigate")
            d = report.to_dict()
            for suffix, value in [
                ("json", json.dumps(d, ensure_ascii=False, indent=2)),
                ("md", render.report_markdown(d)),
                ("txt", render.report_text(d)),
            ]:
                (args.out_dir / f"{report.case_id}.{suffix}").write_text(value, encoding="utf8")
            print(f"{report.case_id}  {args.out_dir}  数据提示 {len(d['meta']['gaps'])} 条")
    return 0


def links_command(args):
    if args.seconds < 0:
        raise ValueError("时间窗口不能为负")
    with Store(args.db) as store:
        reports = [store.get_report(m["case_id"]) for m in store.list_reports()]
    if not reports:
        raise ValueError("数据库暂无报告，请先运行 investigate 或 case")
    data = correlate(reports, args.seconds, args.exclude, args.as_of)
    output = json.dumps(data, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding="utf8")
    else:
        print(output)
    return 0


def register(sub, db):
    p = sub.add_parser("investigate", help="按钱包和市场生成取证报告，可批量输入")
    p.add_argument("wallet", nargs="+")
    p.add_argument("--db", type=Path, default=db)
    p.add_argument("--condition", help="condition ID 或 slug，默认最近一次交易的市场")
    p.add_argument("--token")
    p.add_argument("--history-pages", type=int, default=12)
    p.add_argument("--events", type=Path)
    p.add_argument("--blocks", nargs=2, type=int, metavar=("FROM", "TO"))
    p.add_argument("--no-chain", action="store_true")
    p.add_argument("--out-dir", type=Path, default=Path("reports/wallets"))
    p.set_defaults(func=command)
    p = sub.add_parser("links", help="分析数据库中案卷的共同资金来源和同步交易")
    p.add_argument("--db", type=Path, default=db)
    p.add_argument("--seconds", type=int, default=300)
    p.add_argument("--as-of", type=int)
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--out", type=Path)
    p.set_defaults(func=links_command)
