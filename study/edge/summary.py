"""Build a compact Chinese table from the recorded outcomes, without new selection."""

from replay_edge import *


def run():
    names = [
        "跟随大额买入",
        "反向买入",
        "跟随20美分以下",
        "反向20美分以下",
        "跟随持续消耗卖盘",
        "反向持续消耗卖盘",
        "卖盘补回后反向",
        "多人同步跟随",
        "三类重点市场",
        "过去交易至少两次盈利",
        "买盘支撑",
        "限制追价",
    ]
    data = json.loads((HERE / "results.json").read_text())
    table = []
    for title, method in zip(names, P["methods"], strict=True):
        for stake in (100, 1000):
            for delay in (60, 120):
                r = data[method][f"test_{stake}_{delay}"]
                table.append(
                    {
                        "方法": title,
                        "预算美元": stake,
                        "延迟秒": delay,
                        "模拟费率参数": 0.05 if delay == 60 else 0.07,
                        "候选事件": r["signals"],
                        "入场数": r["entered"],
                        "可结算数": r["closed"],
                        "盈利数": r["wins"],
                        "已知平均净收益率": r["mean"],
                        "全部入场下界": r["lower"],
                        "全部入场上界": r["upper"],
                        "剔除最大赢家后下界": r["drop_best"],
                        "累计回撤（笔预算）": r["drawdown_stakes"],
                        "未取到入场盘口": r["paths"].get("missing_entry", 0),
                        "无卖盘": r["paths"].get("empty_asks", 0),
                        "未取到退出盘口": r["paths"].get("missing_exit", 0),
                        "无买盘": r["paths"].get("empty_bids", 0),
                        "只卖出部分": r["paths"].get("partial_exit", 0),
                        "通过所有情景": data[method]["pass_screen"],
                    }
                )
    write("radar-edge-summary", table)


if __name__ == "__main__":
    run()
