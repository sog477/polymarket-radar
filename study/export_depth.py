"""Human-readable ledger with a row for each passed or rejected signal."""

import csv
import json
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
groups = {
    "old80": "旧版80分",
    "new80": "新版80分仅改分",
    "filtered80": "新版80分全过滤",
    "new60": "新版60分仅改分",
    "filtered60": "新版60分全过滤",
    "nvidia": "NVIDIA",
    "uma": "俄欧争议",
    "satoshi": "中本聪",
}
labels = {"fixed": "固定30分钟", "profile": "分类退出", "filtered": "全过滤", "one_hour": "持有1小时"}
why = {
    "category": "市场类别",
    "information": "信息分低",
    "liquidity": "可交易性低",
    "missing_entry": "入场盘口缺失",
    "unknown_fee": "费率缺失",
    "chase": "追高",
    "opposite": "反向信号",
}
states = {
    "sold": "卖出",
    "skipped": "跳过",
    "settled": "余仓结算",
    "unknown_fee": "费率未知",
    "missing_entry": "入场盘口缺失",
    "open": "未定价",
    "assumed_hold": "缺盘口假定持有",
}


def pct(x):
    return f"{x:.4%}" if x is not None else ""


def utc(t):
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M:%S") if t else ""


def export(report):
    with (HERE / "radar-ledger.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(
            "实验 资金预算 市场 方向 信号UTC 异常分 信息分 可交易性 先前已评市场 钱包历史毛胜率 先前已评异常市场 异常市场毛胜率 触发窗口均价 跟随涨幅 过滤原因或基准组风险提示 结果 买入UTC 入场最高买价 入场最低卖价 最低卖价份额 卖盘总份额 买入均价 买入滑点 买入档数 买入份额 买入费 实际支出 计划退出UTC 退出最高买价 退出最低卖价 最高买价份额 买盘总份额 卖出均价 卖出滑点 卖出档数 卖出份额 卖出费 余仓份额 结算支付 净盈亏 净收益率 地址 市场ID".split()
        )
        for budget, experiments in report.items():
            for name, test in experiments.items():
                for scenario, group in ({"": test} if "orders" in test else test).items():
                    for x in group["orders"]:
                        s, a = x["signal"], x["scores"]
                        h = a["wallet_history"] or {}
                        b, v = x.get("buy", {}), x.get("sell", {})
                        w.writerow(
                            [
                                groups[name] + labels.get(scenario, ""),
                                budget,
                                s["slug"] or s["condition_id"],
                                s["outcome"],
                                utc(s["ts"]),
                                a["anomaly"],
                                a["information"],
                                a["tradability"],
                                h.get("assessed"),
                                pct(h.get("win_rate")),
                                h.get("alert_assessed"),
                                pct(h.get("alert_win_rate")),
                                s["vwap"],
                                pct(a.get("chase")),
                                "、".join(why.get(reason, reason) for reason in x["blocked"]),
                                states.get(x["status"], x["status"]),
                                utc(x.get("entry_ts")),
                                a.get("bid"),
                                a.get("ask"),
                                b.get("ask_top"),
                                b.get("ask_size"),
                                a.get("buy_vwap"),
                                a.get("buy_slip"),
                                len(b["fills"]) if b else None,
                                b.get("units"),
                                b.get("fees"),
                                x.get("spent"),
                                utc(x.get("exit_ts")),
                                v.get("best_bid"),
                                v.get("best_ask"),
                                v.get("bid_top"),
                                v.get("bid_size"),
                                v.get("vwap"),
                                v.get("slippage"),
                                len(v["fills"]) if v else None,
                                v.get("units"),
                                v.get("fees"),
                                x.get("residual"),
                                x.get("redemption"),
                                x.get("pnl"),
                                pct(x.get("net_return")),
                                s["wallet"],
                                s["condition_id"],
                            ]
                        )


if __name__ == "__main__":
    export(json.loads((HERE / "depth-results.json").read_text(encoding="utf8")))
