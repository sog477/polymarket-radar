# 从告警到取证与验证

本次改动基于 sog477/polymarket-radar 的 e173fa5。使用 Python 3.11 或更高版本，在项目根目录运行。无需安装 Python 依赖或提供私钥。所有时间参数均为 UTC Unix 秒。

## 1. 工作台与自动报告

```bash
python -m polymarket_radar serve --allow-scan --db data/radar.db
```

打开终端显示的本地地址。粘贴钱包和可选的市场 ID 或 slug，点击“生成取证报告”。也可以从未关联案卷的告警直接点击“生成案卷”，保留原始告警方向和窗口。为防止长时间占用，一次只处理一个网页取证请求。页面等待时不要重复提交。默认不加 --allow-scan 时只能看已存报告。请保持本机访问，服务没有账户鉴权。

在另一终端启动持续监控，新增告警会生成报告并写入同一数据库。

```bash
python -m polymarket_radar monitor --auto-report --db data/radar.db
```

告警先入库。自动取证按顺序同步执行，可能延长轮询周期。失败原因写入扫描摘要，已有告警可从工作台手动重试。大规模采集建议分开运行扫描与批量取证。

用命令行调查指定市场的示例使用仓库内已有公开案例地址。

```bash
python -m polymarket_radar investigate 0x702f9be4acfd627eebb28b9bae80198a514d32e5 --condition 0x575d41dd1659790a3d92bcd3c078d5d6a9f0f5d16c9a828e600cc85d1d08ea37 --events examples/uma.jsonl --blocks 98589000 98591000
```

- 可连续传入多个钱包。省略市场时选最新成交市场，省略 --token 时优先选最强告警，随后按买入金额选择结果。未触发告警仍会生成画像。
- 默认按钱包、市场、结果代币生成稳定案卷编号。重复调查相同组合会刷新案卷。命令行同时将 JSON、Markdown、纯文本写到 reports/wallets，可用 --out-dir 指定目录。
- 取证调用成交、活动、持仓、价格、订单簿及 Polygon 公开接口。默认链上范围是首笔可见成交所在区块及之前一万块。可用 --blocks 指定起止区块或 --no-chain 关闭。无法获取成交回执时以当前区块为终点。通用报告只自动追踪 Polygon 侧，跨链上游需要额外证据。不会套用示例文章的事实或猜测通知时间。
- 默认每类成交最多 12 页，可设置 --history-pages。报告会记录数据缺口。活动或钱包历史不完整时隐藏不可靠的汇总盈亏。当前盘口、当前持仓和事后价格仅供复盘。

## 2. 按事件时间重建争议状态

--events 接受 JSONL 或由本版本监控生成的 SQLite 文件。每行包含 condition_id、timestamp、kind，可附 known_at、title、source、url。示例见 [uma.jsonl](../examples/uma.jsonl)，起止时间取自仓库 UMA 投票请求及其结算记录。投票请求可能晚于最早争议，属于保守代理。

- disputed 开始争议，resolved 或 closed 结束，open 表示重开，unknown 表示观测截止。notice、clarification、announcement 仅用于时间线。
- known_at 表示最早可用时间，默认等于事件时间。延迟公布时应单独填写。事件在可用时生效，过期消息不能覆盖更新的状态。结束秒排除，开始秒计入。跨轮次的买入不会合并。此前其他市场成交仍参与年龄和集中度计算。
- 未提供事件文件时，monitor 按 Gamma 连续观测记录起点。首次运行不追认之前的交易。市场离开列表或相邻成功观测间隔超过 600 秒会重新计时。回放已记录区间时，单次观测没有可验证的持续时间，故跳过。轮询之间仍可能漏掉状态变化。
- 回测未提供历史状态时跳过 UMA 检测，低价检测仍可根据成交运行。已知关闭和已结算时段不产生新信号。离线回测可用 --events data/radar.db 读取历史观测。持续监控建议使用默认观测模式，显式传入的事件文件仅在启动时读取一次。

## 3. 全市场历史归档与样本外验证

```bash
python -m polymarket_radar backtest --archive data/global.db --fetch-pages 100
```

不指定市场，按 Data API v2 全局成交流由新向旧翻页，包含 maker 与 taker，金额下限 0.01 USDC。每页最多 1,000 行。每页与游标一起提交，重复执行继续向更早的时间回填。游标过期需要新建档案。更新最近时段请使用新档案。未指定 --split 时仅输出最早秒、最晚秒、去重行数。--start 在采集时只作为翻页停止条件，页面内超出范围的较早数据可作预热。

指定固定时间分界后执行验证。以下例子使用仓库快照做离线功能检查。

```bash
python -m polymarket_radar backtest --archive data/example.db --input data/cases/nvidia/wallet_trades.json --input data/cases/nvidia/context_trades.json --input data/cases/uma/wallet_trades.json --input data/cases/uma/context_trades.json --events examples/uma.jsonl --split 1796083200 --horizon 1800 --tolerance 600 --out reports/example.json
```

正式实验请换成全局档案，选择实际覆盖范围内部的 --split，并加 --enrich 补齐候选钱包早期历史。每个实验使用独立数据库。--input 可重复传入 v2 成交 JSON、JSONL 及对应 gzip 文件。输入时间按成交秒，无法重建提供方延迟或事后修订。

- 有明确完整标记、地址、行数及抓取时间的仓库钱包快照可直接用于该钱包的评分。--prefix 支持离线前缀，每行包含 wallet、complete=true、before_ts（等于全局档案首秒）、data（仅含更早的完整成交）。仅在已确认包含每个钱包全部历史时使用 --complete-history。它不能与 --enrich 同用。
- [start, split) 为样本内，[split, end) 为样本外。默认从首条记录至末条记录后一秒。使用固定规则，默认最低 60 分，不自动调参。请预先固定阈值、分界和观察期。每个钱包、市场、代币和检测器只保留实验期首次合格信号，不用后续最高分替换。首次触发在样本内的组合不会在样本外重复计数。
- 参考价取触发秒之后的下一笔同市场同代币成交。目标价取参考成交后至少 --horizon 秒的首笔成交。每次最多向后寻找 --tolerance 秒。跨界记录为 purged，缺成交记录为 no_entry 或 no_mark。默认观察期 3,600 秒，容差 300 秒。同秒成交按交易哈希及成交键排序，无法保证块内顺序。
- summary 中的 accumulation 和 disputed_whale 是最终信号。screen_ 前缀仅代表未完成钱包历史验证的初筛规则。large_buy 是单笔买入至少 1,000 USDC 的基准。up_rate 为可测样本后续价格上涨占比，mean_change_pp 为平均价格变动百分点。test_comparison 按同一观察期报告与大额买入基准的均值差，未按事件和流动性匹配，不支持因果解释。空组返回 null。
- coverage 给出档案规模、缺失历史的钱包和市场状态覆盖。检查页数上限、档案起点滚动窗口截断、缺失钱包历史及稀疏成交造成的选择偏差。后补历史的可得性受抓取时点及页数上限影响。一个钱包的成交会在内存中按时间排序，大型档案需要留足磁盘空间。
- 成交价不保证可执行，未扣手续费、价差及冲击成本。没有独立的内幕标签，无法估计真实内幕交易误报率。精选案例和短窗口数据只用于检查流程。

## 4. 多钱包关联

```bash
python -m polymarket_radar links --db data/radar.db --seconds 300 --out reports/links.json
```

工作台案卷上方也可打开 /api/links。扫描同一数据库里的报告，按链和来源地址分组。Polygon 只接受进入钱包或其存款地址的转账。已归档 Tron 路径按源地址区分大小写。过滤零地址、已知合约与 Relay，另可重复传 --exclude 地址过滤托管方。--as-of 限定已保存证据的时间上限。

common_sources 列出共享来源、交易哈希和金额。pairs 区分同源和同市场同方向的相近买入。时间接近仅使用各案卷窗口内成交。超过 20 个成员的来源只分组，不展开所有两两关系。未识别的交易所、公共奖励地址和路由服务可能造成假关联。没有观察到共同路径也无法排除关联。

## 5. 运行测试

```bash
python -m unittest discover -s tests
```

新增测试覆盖争议时序、延迟消息、轮次切换、回测隔离、分页恢复、告警去重、链上来源过滤、工作台读写开关和缺失数据。
