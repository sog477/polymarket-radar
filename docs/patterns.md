# 复盘与跟随模拟

Python 3.11+，标准库。以下命令从项目根目录运行。只读研究，未接入交易。完整包自带 study 目录，补丁仅含程序、测试和文档。

## 复现

```bash
python study/run.py
python -m polymarket_radar patterns --input study/patterns.json.gz --input study/satoshi-fills.json.gz --input data/cases/uma/context_trades.json --input data/cases/nvidia/context_trades.json --evidence study/evidence.json --as-of 1797669138 --out study/pattern-results.json
python -m unittest discover -s tests
```

首个命令覆盖 6 个案例及独立筛选的大额成交档案。已核实钱包按地址保存成交，null 为未能补全。仅在完整钱包上调用检测器。quotes 为价格观察数据，不能用作完整钱包历史。宽样本成交档案来自 /v2/trades，taker_only=false，filter_type=CASH，filter_amount=10000，limit=1000，从新到旧按 cursor 翻至返回 has_more=false。该接口本次可见范围止于 11 月 1 日。候选钱包通过 user、start=1、filter_amount=0.01、limit=1000 补查，按本次分页预算，未到底的标为空。对触发市场另按 condition、filter_amount=0.01 取回至少截至最早待观察信号的成交。历史结算用 Gamma 已关闭市场的代币 ID 匹配价格，数据截至 2026-12-19 08:32:18 UTC。大单筛查脚本仅用于这组快照，普通回测使用下方 backtest。

## 自有档案

```bash
python -m polymarket_radar backtest --archive data/study.db --input data/cases/nvidia/wallet_trades.json --input data/cases/nvidia/context_trades.json --input data/cases/uma/wallet_trades.json --input data/cases/uma/context_trades.json --events examples/uma.jsonl --split 1796083200 --min-score 80 --paper --stake 100 --delay 60 --horizon 1800 --tolerance 300 --slip 0.005 --fee 0.02 --out reports/paper.json
```

paper.radar 和 paper.large_buy 分列最终信号与普通大额买入。每个市场取实验期内首次过线，跨样本边界剔除。更换 --min-score 后重新运行，不能直接筛选较低门槛生成的订单。价格为后续成交代理。mean_return 为单笔收益率小数，realized_drawdown 为固定金额按已退出交易累积的最大回撤金额。原 summary 仍按旧版价格变化计算，不能当作净收益。

## 证据输入

patterns 使用 --input 多次合并 v2 JSON、JSONL 或对应 gzip，按交易键去重。--as-of 为研究截止秒。--evidence 是 JSON 对象，下列字段按需提供，空对象可单独运行协同筛查。所有时间为 UTC 秒。结构示例使用占位地址。

```json
{
  "markets":{"c1":{"event_id":"rank","exclusive":true},"c2":{"event_id":"rank","exclusive":true}},
  "funding":[{"wallet":"0xa","source":"0xf","chain":"Polygon","amount":3000,"tx":"0x1","timestamp":100}],
  "exclude":["0xexchange"],
  "actions":[{"actor":"0xa","condition_id":"c1","role":"vote","outcome":"No","timestamp":200,"known_at":500,"reference":"vote-id"}],
  "links":[{"actor":"0xa","wallet":"0xb","timestamp":150,"known_at":300,"reference":"verified-proxy-record"}],
  "announcements":[{"condition_id":"c1","kind":"notice","timestamp":400,"known_at":420}]
}
```

- coordinated 使用 --seconds 300 的同市场同代币滚动净买入。至少两个地址各达到 --minimum 1000，至少两笔交易哈希。相邻窗口保留优先有资金佐证、其次成员较多的代表。资金边仅输入已经确认流入指定钱包的转账，公共来源标 public=true。按链区分，过滤已知合约、排除名单和超过 20 个成员的来源。可把原 links 命令的 common_sources 中 transfers 转成此格式，补入外层 chain 与 source。
- exclusions 仅对明确标为互斥的同组不同合约统计 No，--window 默认 86400 秒。累计买入减卖出后，净份额为正且现金净流出达到 --minimum 的至少两个候选结果才报告。保留最大窗口，可能含对冲或正常套利。
- interests 将 vote 或 proposal 与同一市场、严格早于 timestamp 的净 Yes/No 份额比较。主地址精确匹配，代理钱包须有 links 证据，不能用相同昵称代替。负余额列为 incomplete_inventory。known_at 控制证据可见性。仅比较成交可见的相对方向，不能恢复真实持仓或确定利益冲突。
- announcement_flows 以 max(timestamp,known_at) 为界，按 --around 3600 比较之前两段与之后一段净流量，未到观察终点时 post 留空。输入未覆盖的时间无法区分无成交与缺数据，解释异常前须核对覆盖。
- 各项可独立运行。未提供所需证据的空结果不能解读为不存在关联。回放结果可能包含事后挑选的区间，仅用于调查。

## 刷新 UMA 提案及揭票

```bash
python -m polymarket_radar oracle-evidence --mapping study/oracle-map.json --base study/evidence.json --out reports/refreshed.json
```

此步需要网络，输出替换 base 的 actions，保留其余字段。复制上方 patterns 命令并改用 --evidence reports/refreshed.json 即可重新比对。映射文件为数组，proposal 需要 condition_id、oracle（standard 或 managed）、request_id 和提案交易哈希 reference，vote 需要 condition_id 及以太坊主网投票 request_id。分别使用 Polygon OO 和主网投票子图。请按市场核对请求，不按相近时间自动绑定。附带映射仅覆盖示例的具体轮次。
