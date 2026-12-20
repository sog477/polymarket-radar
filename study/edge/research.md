# 复现实验

在项目根目录运行 `python study/edge/run_all.py`，需要 Python 3.11 或更新版本。只读本地切片并覆盖研究输出。执行 `python -m unittest discover -s tests` 做回归检查。无需接入钱包。没有修改实时告警、下单或评分代码。

## 快照复算与原始重建

- 所有表按 UTC。交易、入金、信号和订单中的时间戳为 Unix 秒。CSV 的收益率是小数，空值代表未定。事件表和订单表用 eid 关联，F 表示原币，R 表示买另一枚代币。交易行可属于多条规则。深度切片 F0 对应信号结束后 60 秒可见的分钟末，F1800 是再过 30 分钟。缺行不沿用旧盘口。逐档买卖使用原项目 depth.sweep。费用按每份 rate × p × (1−p) 预留，预算包含费用。费率是情景假设，未逐市场核实。分钟快照缺少撤单、排队、接收延迟和撮合保证。
- results.json 记录方法、dev 或 test、预算和延迟。mean 只取已完结交易，lower 和 upper 给未定份额按 0 和 1 计算的全入场范围。drop_best、by_day、cluster_floor 都使用下界。drawdown_stakes 为按信号顺序累加等额净损益的最大回落，单位是单笔预算。存在并发、退出时间不同，不能解读为逐时账户净值回撤。日块重采样枚举 5⁵ 种组合，尾部水平为 0.05/12，只作筛查。五天数据无法给出可靠的长期统计保证。
- wallets.json.gz 为列名加紧凑行数组。wallet_results.json 中 roi 仅计算有进出成交参考的交易，floor 将未退出仓位按零处理。hybrid 使用结算补余，hybrid_min 和 hybrid_max 给出剩余缺口的边界。钱包旧样本只观察能够在切分前完成的一小时交易，不使用后续兑付标签。训练期候选仍有成交活跃度选择偏差。钱包、UMA 成交代理均没有订单簿保证。某些 token 有市场关闭标记但价格仍接近 0 或 1，仅使用闭市且精确的二元或平分标签，或用 Gamma 已 resolved 的代币兑付核对。
- early.csv 的 retained_usd 等于可见的净 Yes 份数扣除正净 No 份数后乘以 Yes 买入均价，不是链上账户余额。胜方来自事后挑选的事件。funding.csv 的 tx1 与 tx2 是两笔下注哈希，入金来源是公开整理表，不能据此认定共同控制或违法。
- source 是额外的原始采集与切片脚本，常规复算不使用。上游接口会改变，保留的切片和校验清单为本次复算基准。原始重建需 DuckDB 2.0.1、支持稀疏文件的本地盘、充足空间和公开网络。切换到 study/edge/source 的干净副本（保持目录层级），依次运行 bootstrap.py、acquire.py、extract.py、quotes.py、uma_fetch.py、uma_slice.py、fundget.py、fund.py、umadata.py、umaprints.py、size_uma.py、gamma.py、wallet_slice.py、wallet_panel.py、market_labels.py、outlier.py。重复钱包两天复核先跑上一层 wallets.py 得到 wallet_trades.csv，再在 source 中运行 repeat_days.py、repeat_depth.py。不要将上游新版本直接覆盖本次切片。原始下载量超过 25 GB。稀疏 users.parquet 只可在已经下载的区间过滤查询，不能全表扫描。
- 采集时的并发顺序与脚本串行重建可不同。研究设计和附加实验详见中文报告。对历史数据没有做前瞻预注册。

## 公开来源与署名

1. [Wang 等，SII-WANGZJ/Polymarket_data](https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data)，2026-12-14 版，成交和市场元数据。许可见 ../validation/DATA-LICENSE.txt。
2. [Joseph3222 的分钟订单簿](https://huggingface.co/datasets/Joseph3222/polymarket-orderbook)，原始记录来自 [pmxt](https://archive.pmxt.dev/)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。这里按时间与合约筛选、压缩和重排。2、3 月档案订阅不全，部分日期存在小时缺口。
3. [DineshKumar8399 盘口观测](https://huggingface.co/datasets/DineshKumar8399/polymarket-orderbook-dataset)，CC BY 4.0。用于测试市场代码匹配，未用作成交价格。
4. [Qaisss 首次入金整理表](https://huggingface.co/datasets/Qaisss/polymarket_wallet_risk_fact)，不附原表，仅保留筛查证据。没有独立验证入金交易哈希。
5. [Polymarket Gamma](https://gamma-api.polymarket.com/markets)、[费用公式](https://docs.polymarket.com/trading/fees)、UMA Goldsky 两个 Polygon 子图地址见 polymarket_radar/oracle_evidence.py。争议记录保留请求 ID 和争议交易哈希。未使用裁决结果构造入场信号。
6. [马杜罗公告时间依据](https://www.cftc.gov/media/13761/EnfGannonKenVanDykeComplaint042326/download)、[和平奖](https://www.nobelprize.org/uploads/2025/10/press-peaceprize2025.pdf)、[Axiom 报道](https://www.theblock.co/news/ecosystems/2026-02-26-zachxbt-investigation-into-alleged-employee-insider-trading-391423)。后者为媒体时间，无法确认为首发。
7. [公开策略讨论](https://www.reddit.com/r/algotrading/comments/1yj0z2s/backtested_resting_limit_orders_vs_market_orders/)、[成交容量与价格效率预印本](https://arxiv.org/abs/2612.15568)。仅作假设来源。

## 可验证性与局限

- 原始档案 7 天的 1,843 条日内候选在跨日按事件去重后得到 1,748 条。复核用的 8 月 8 日和 9 日不加入这一统计。2 月和 3 月为开发期，其余五天为历史评估期。原先的 780 条信号不包含在这个计数中。
- 历史策略筛查规则分别在 protocol.json 和 replay_edge.py 的 variants 中。协议只是在分析中记录，还没有外部时间戳预注册。多人同步要求同方向有至少 5 个单笔达到 100 美元的主动买方钱包，主动净买入额为主目标金额的两倍或以上。买盘支撑要求 2 美分内买盘金额至少 500 美元、达到卖盘两倍、价差不超过 2 美分且最高买价至少 5 美分。限追价要求卖一不超过主目标均价的 110%，价差不超过 2 美分。
- 早期记录的 UMA 计划因无匹配双边报价，无法按原方案执行。替代的逐笔买入、容量敏感性和单事件盘口核验均为探索性实验，不属于该协议的确认。容量估算没有用同秒买卖两侧重复计量，只取 taker 主动买；未假定自己能排在已成交订单之前。
- 8 月 8、9 日的重复钱包复核取实际交易时间向上取整到下一分钟整点，再延迟 60 或 120 秒，等待一小时后尝试卖出，排除每日最后 62 分钟的信号以避免跨日。报价分钟结束才计入，严格要求对应分钟有更新，不把沉默等同于空盘口。每笔按预算计回报，未成交余额保留现金。
- 校验时在 study/edge 目录用 `sha256sum -c checksums.txt`。本报告使用可离线复算的中间切片，而非原始全市场镜像。上层项目中较早的模型及研究仍保留原有说明。
