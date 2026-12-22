# Polymarket Radar — 原版案例及系统说明

> 本文保留原版基线和实测记录。新版争议时序、自动报告、测试及回测方法见 [研究功能指南](research.md)。

Polymarket Radar 是一个**只读**的公开数据取证系统：它持续监控 Polymarket 上"像是有信息优势的钱包"的成交，对可疑钱包做画像，追踪资金从哪条链、哪个地址流进来，计算订单流与流动性吸收，把外部事件时间线对齐，最后生成一份**正反并列**的取证报告。

它复现并工程化了两篇博客里的两个发现：

| 案例 | 博客文章 | 发现 |
|---|---|---|
| `nvidia` | [Polymarket délit d'initié — Jensen Huang / NVIDIA](https://deucalionn.vercel.app/polymarket-delit-initie-jensen-huang-nvidia/) | 新钱包在 Trump 发帖前 25 分 40 秒、以 0.065 均价集中买入低概率一侧 |
| `uma` | [Polymarket clarification UMA — Russie / UE](https://deucalionn.vercel.app/polymarket-clarification-uma-russie-ue/) | 新钱包在 UMA 澄清前 23 分 44 秒逆向重注 NO，资金来自 Tron 经 Relay 跨链 |

**三条底线**（贯穿全部代码与报告文案）：

1. **只读**：只发 GET 请求、只读公开接口；不下单、不签名、不发送任何交易。
2. **不断言**：输出是"异常迹象 + 削弱因素"的双向证据清单，不是内幕交易、欺诈或身份判断，也不是投资建议。
3. **不依赖任何第三方 Python 包**：只用标准库（`urllib`、`sqlite3`、`http.server`、`unittest`…），Python 3.11+（使用 `datetime.UTC`）。金额用 `Decimal`，时间戳统一 UTC epoch 秒。

---

## 1. 快速开始

在仓库根目录（`Finhot/`）执行：

```bash
# 1) 离线回放两篇案例的完整取证报告（不需要网络），并写入 SQLite
python -m polymarket_radar case all --db data/radar.db --quiet

# 2) 启动本地取证工作台（只读 HTTP，默认 127.0.0.1:8765）
python -m polymarket_radar serve --db data/radar.db

# 3) 实时扫一轮：开放中的 UMA 争议市场 + 低赔率累积
python -m polymarket_radar monitor --once --db data/radar.db

# 4) 实时扫一轮争议市场，只看结果（JSON）
python -m polymarket_radar disputed --run-once --max-markets 5 --pages 2 --history-pages 2 --quiet --json

# 5) 把两份案例报告导出为 md / txt / json 文件
python -m polymarket_radar export --out-dir reports/polymarket-radar --db data/radar.db
```

`serve` 启动后会在终端打印实际地址（例如 `http://127.0.0.1:8765/`）。**请在您自己的浏览器里打开这个地址。** 若默认端口已被本机其它程序占用，程序会打印提示并自动换到下一个空闲端口（如 `8766`、`8767`），以它打印的地址为准；也可用 `--port 9000` 显式指定。

工作台上的操作：

- `/`（仪表盘）：统计、告警列表（可按类型 / 最低分筛选）、案卷卡片、扫描记录表；带 `--allow-scan` 启动时统计块正下方有「扫描与自动监控」卡片——左栏 `触发一次扫描（实时网络）`（扫一轮就停），右栏 `开始自动监控` / `停止自动监控`（在服务后台线程里每隔 N 秒自动反复扫描，新告警自动生成案卷，不用命令行）。
- `/alerts?kind=disputed_whale&min_score=80`：仅告警列表。
- `/case/nvidia`、`/case/uma`：完整取证报告（12 个章节，含内联 SVG 价格图与时间线）。
- `/case/uma.json`、`/case/uma.md`、`/case/uma.txt`：同一报告的机器可读 / Markdown / 纯文本版本。

---

## 2. 系统架构

```text
公开数据源（全部免 Key）
  Data API v2 ── trades / activity / positions / value / prices-history
  Gamma API  ── markets（含 uma_resolution_status=disputed）/ events
  CLOB API   ── /book 订单簿快照
  Polygon RPC（多节点轮换）── 代理合约字节码、ERC-20 Transfer 日志、交易回执
  Relay API / TronGrid / Tronscan ── 跨链来源
  UMA Voting v2 subgraph（Goldsky）── 争议裁决计票
        │
        ▼
client.py / onchain.py / uma.py        只读 HTTP 客户端（重试、游标分页、Decimal 解析）
        │
        ▼
detector.py                            两类检测器（单遍滚动窗口，可解释打分）
        │  候选（部分成交）→ monitor.py 补拉钱包历史 → 最终门槛
        ▼
monitor.py                             轮询循环：scan → enrich → persist（scans / alerts 表）
        │
        ├── profile.py    钱包画像（代理类型、signer、年龄、集中度、余额、持仓）
        ├── funding.py    资金路径（pUSD 铸造、存款地址、Relay、Tron 直通）
        ├── analysis.py   订单流、价格跳变、盘口扫单模拟、事件时差、时间线合并
        └── pnl.py        已实现 vs 浮动盈亏、关键时点 latent marks
        │
        ▼
report.py                              双向取证报告（suspicion / tempering / 原文主张复核）
        │
        ├── render.py    中文纯文本 / Markdown
        ├── webui.py     服务端 HTML（无 CDN、无 JS 框架、内联 SVG 图表）
        └── store.py     SQLite（alerts / scans / reports / meta）
        │
        ▼
cli.py（9 个子命令）   server.py（本地 HTTP 工作台）
```

模块与行数（`wc -l`，约 8,000 行实现 + 2,400 行测试）：

| 模块 | 职责 |
|---|---|
| `models.py` | 领域对象（`Trade`、`Market`、`Alert`、`WalletProfile`、`FundingTrace`、`ForensicReport`、`EvidenceItem` …），`Decimal` 金额，UTC 秒时间戳 |
| `client.py` | Polymarket Data API v2 / Gamma / CLOB 客户端；`taker_only=false`、游标分页、`TradeBatch(rows, pages, complete)` |
| `onchain.py` | Polygon JSON-RPC 轮换、Relay 状态、TronGrid、Tronscan 的只读封装；EIP-1167 最小代理识别与 signer 提取 |
| `funding.py` | 资金路径装配（纯函数 `trace_from_evidence`，在线采集与离线快照共用同一逻辑） |
| `uma.py` | UMA 投票 subgraph 计票归一化 |
| `profile.py` | 钱包画像与活动/持仓统计 |
| `pnl.py` | 已实现盈亏、浮动盈亏、latent marks |
| `analysis.py` | 市场级订单流、价格跳变、流动性吸收模拟、时间线合并、时差 |
| `detector.py` | 两类检测器（低赔率累积、争议市场重注）及打分公式 |
| `monitor.py` | 两类扫描流程、候选补拉契约、SQLite 落库、`watch_loop` 心跳 |
| `report.py` | 两案例取证事实计算、双向证据、原文主张对比 |
| `cases.py` | 两案例定义、`data/cases/<id>/` 快照读取、`--live` 实时刷新、`case_report()` |
| `render.py` | 报告的中文纯文本 / Markdown 渲染；UI 复用的标签与格式化 |
| `store.py` | SQLite 持久化（线程安全，单连接 + `RLock`） |
| `webui.py` | 服务端 HTML 页面（仪表盘、告警、案卷 12 章、SVG 图） |
| `server.py` | `ThreadingHTTPServer` 工作台、只读路由、`POST /api/scan`、`ScanRunner` / `MonitorRunner`（`GET`/`POST /api/monitor` 启停自动监控）、端口检测 |
| `cli.py` | 9 个子命令与参数校验 |

---

## 3. 数据源与已验证的接口细节

全部公开、无需 API Key。

| 数据 | 接口 | 要点（实测） |
|---|---|---|
| 成交 | `GET https://data-api.polymarket.com/v2/trades` | 游标翻页，最多 1000 行/页；**必须 `taker_only=false`**（默认只返回 taker，会漏掉 NVIDIA 4 笔主成交中的 maker 单）；`filter_type=CASH&filter_amount=0.01` 过滤尘埃单；钱包历史加 `user=<wallet>&start=1`；按市场查用 `condition=<conditionId>`。钱包历史是**新到旧**排序，第一页 = 最近 1000 行。 |
| 活动 / 持仓 / 余额 | `/v2/activity`、`/v2/positions`、`/v2/value` | `activity`、`positions` 游标翻页后接 offset 翻页；`value` 取 `value` 字段。 |
| 价格历史 | `/v2/prices-history` | **CLOB 的 `/prices-history` 已退役（HTTP 410）**，改走 Data API；5 分钟桶（`bucket_seconds=300`）；注意 `interval=1m` 表示**一个月**而不是一分钟；游标分页。 |
| 市场元数据 | `GET https://gamma-api.polymarket.com/markets` | `?condition_ids=<cid>` 对已结算市场（如 NVIDIA）要先不带 `closed` 试一次，再带 `closed=true` 兜底；`?slug=<slug>` 同理。 |
| 争议市场列表 | `GET https://gamma-api.polymarket.com/markets?closed=false&uma_resolution_status=disputed` | 探测时约 46 个开放争议市场（如 "Will the US strike 14 countries in 2026?"、"Will Satoshi move any Bitcoin in 2026?"…），每页约 2 秒。 |
| 订单簿 | `GET https://clob.polymarket.com/book?token_id=<id>` | 返回 `bids`/`asks` 档位；已关闭市场返回 404（NVIDIA 即如此，报告标记"盘口不可用"）。 |
| Polygon 链上 | 公共 RPC（publicnode / drpc / 1rpc 轮换） | `eth_getCode` 识别 EIP-1167 最小代理并解出 signer；`eth_getLogs` 按块区间自适应二分（节点有区间上限）；`eth_getTransactionReceipt` 解 pUSD `Mint` 事件。公共节点**没有归档状态**，查不到部署区块。 |
| Relay 跨链 | `https://api.relay.link/intents/status/v3` | 返回 `success` 与 `originChainId → destinationChainId`；反向按地址查需要 Key，公开接口只能按 request id 查。 |
| Tron | TronGrid `https://api.trongrid.io`、Tronscan `https://apilist.tronscanapi.com` | TronGrid 有 429 限流，客户端重试；归一化为 `{tx_hash, timestamp, from, to, amount}`。 |
| UMA 计票 | Goldsky 公共 subgraph | 只能拿到**最终计票**（`revealedVotes.time` 等于请求时间），无法重建实时计票快照；文章里的实时快照作为带来源的外部事实单独记录。 |

已知的接口坑（都已在代码里处理并有测试）：

- 钱包历史可能极长：实测一个做市钱包 `0x9a3fa403…` 超过 15,000 笔（15 页 = 14,981 行、34 秒，`complete=False`；80 页在 100 秒内拉不完）。
- 市场成交 `condition` 查询同样新到旧，默认 `--pages 2` 只覆盖最近约 2000 行；旧市场（NVIDIA）要 `--pages 11` 左右才能翻到信号窗口。
- 条件查询结果里可能混有同一钱包其它市场的成交；检测器只按 `(wallet, condition_id, token_id)` 过滤。

---

## 4. 两类检测器

`detector.py` 里有两个互相独立、都可解释的规则族。**告警是异常信号，不是指控**；分数是启发式排序分，不是概率或统计置信度。

### 4.1 低赔率累积 `accumulation`（NVIDIA 型）

同一钱包、同一 outcome token、同一 BUY 方向，在滚动 120 分钟内：

- 至少 1 笔买入；
- 名义成交额 `Σ size × price ≥ 1000 USDC`；
- 成交量加权均价 `VWAP ≤ 0.20`。

打分（满分 100，达到 `--min-score 60` 才告警）：

| 项 | 分值 | 公式 |
|---|---|---|
| 低赔率 | 25 | `int(25 × (1 − VWAP / 0.20))` |
| 金额 | 25 | `min(25, int(25 × notional / 10,000))` |
| 窗口买入 | 10 | 窗口内独立买入哈希数每多一个加 3 分，首个 0 分，上限 10 |
| 集中度 | 20 | `int(20 × 钱包截至信号在本市场成交额 / 钱包全部已观察成交额)` |
| 新鲜度 | 20 | 首笔已观察成交距信号 ≤ 7 天给满；7–28 天线性衰减到 0 |

- `--min-concentration` 默认 0，即集中度**只加分不是硬门槛**（NVIDIA 真实钱包集中度 74.16%，加 `--min-concentration 0.90` 会被过滤掉）。
- **历史不完整时（`history_complete=False`）不给新鲜度和集中度加分**，并在 `caveats` 里注明；此时两项为 `None`。
- 同一 `(wallet, condition, token)` 只保留分数最高（并列取较晚）的一个窗口，同时记录**最早**达到阈值的时间 `first_alert_at`；`alert_id = sha256("wallet|condition|token")[:20]`，所以后续更强信号会更新同一条告警。

### 4.2 争议市场新钱包重注 `disputed_whale`（UMA 型）

面向 `uma_resolution_status=disputed` 的开放市场。同一钱包、同一 token、滚动 120 分钟内：

- `notional ≥ 5000 USDC`；
- `0.30 ≤ VWAP ≤ 0.97`（不是极端低概率，也不是无风险套利价）；
- 至少 1 笔 BUY。

打分（满分 100，达到 60 才告警）：

| 项 | 分值 | 公式 |
|---|---|---|
| 金额 | 20 | `min(20, int(20 × notional / 50,000))` |
| 价格区间 | 8 | VWAP 落在 `[0.30, 0.97]` 给 8 |
| 短时集中 | 8 | `min(8, 2 + 2 × 笔数)` |
| 争议语境 | 16 | 市场处于 UMA 争议裁决窗口给 16 |
| 集中度 | 20 | `int(20 × concentration)` |
| 新鲜度 | 28 | 首笔已观察成交距信号 ≤ 24 小时给满；24 小时–7 天线性衰减到 0 |

- **可观测上限 `DISPUTED_MAX_OBSERVABLE = 52`**（金额 20 + 价格 8 + 突发 8 + 语境 16）< 60：历史不完整的观察永远拿不到最终告警，必须先补拉钱包历史。
- 有历史时还有硬门槛：`concentration ≥ 0.5`（"单边重注"必须真的集中在这个市场）。
- `anchor_at`（公开通知 / 澄清时间）只用来在 `reasons` 里记录"窗口早于/晚于锚点多少秒"，**不参与打分**。
- `alert_id = sha256("disputed|wallet|condition|token")[:20]`，与 accumulation 的 ID 空间隔离。

### 4.3 候选补拉契约（两阶段打分）

全局 / 市场 / 争议市场扫描读到的只是部分成交，不能用它判断钱包年龄和集中度：

1. **筛查**：`find_candidates` / `find_disputed_candidates` 只用可见滚动窗口 + 硬触发找候选（`min_score=0`、`history_complete=False`）。
2. **补拉**：对每个候选（最多 `--max-candidates`）拉钱包历史 `client.trades(wallet=..., max_pages=history_pages)`，再用真实历史完整重算，只保留命中"同一 condition + 同一 token"的告警。
3. **截断即不完整**：`DEFAULT_HISTORY_PAGES = 12`（12,000 行）。超过 12 页的钱包（做市商级别）标记 `history_complete=False`：accumulation 拿不到年龄/集中度分（最高 60，很难过线），disputed 直接不可能过线；并在 `caveats` 注明"钱包历史未拉全"。可用 `--history-pages` 调大。
4. 市场成交分页没拉全（`batch.complete=False`）时，给告警追加 caveat："市场成交分页未拉全；钱包历史已补拉，但候选筛查可能不完整"。

### 4.4 工程细节

- 初版检测器对每个 trigger 重新扫描前向窗口，6,000 行要 3.1 秒且是 O(n²) 的 Decimal 运算；现改为**单遍扫描**：每个 `(wallet, condition, token)` 一个 `deque` 滚动窗口，按钱包维护累计成交额、每市场成交额、首见时间（`_BuyWindows` + 运行聚合）。15,000 行只需 0.7 秒，语义与旧实现完全一致（由测试锁定）。
- 排序键 `(timestamp, transaction_hash, key)`，同一笔成交重复出现不会双计。
- 所有阈值都可由 CLI 覆盖：`--window-minutes`、`--min-notional`、`--max-price`、`--min-trades`、`--min-concentration`；disputed 另有 `--disputed-min-notional`、`--min-price`、`--disputed-max-price`、`--fresh-wallet-hours`、`--min-score`。

---

## 5. 钱包画像（`profile.py`）

只用已观察证据，未知就留空（`None`），不猜：

- `proxy_kind`：`minimal_proxy`（EIP-1167）等，由 `eth_getCode` 判断；
- `signer`：从代理字节码解出的 EOA；`signer_tx_count`、`signer_balance_wei`、`signer_has_code`（NVIDIA 与 UMA 两个签名 EOA 都是 0 交易、0 余额、无代码）；
- `proxy_created_at`：公共 RPC 无归档状态，恒为 `None`；
- `first_trade_at`（首笔已观察成交）、`first_funding_at`（首笔链上入金）；`observed_age_hours` 与 `funding_age_hours` 分别相对信号时刻计算；
- `total_turnover`、`target_turnover`、`target_concentration`、`market_count`、`trade_count`（截至信号时刻）；
- `pusd_balance`（Data API `/value`）、`position_value`（`/positions` 汇总）、`target_position_size`、`target_position_value`、`realized_pnl`（Data API 持仓口径）；
- `wallet_url` / `signer_url`（Polygonscan）。

## 6. 资金路径追踪（`funding.py` + `onchain.py`）

从代理钱包回溯 pUSD 入金，拆成有序的 hop 列表，每条 hop 标注 `chain`（Tron / Polygon / Relay）与 `kind`（transfer / transfer_in / deposit / mint / bridge）：

1. 取代理钱包的 pUSD Transfer 入账日志（`eth_getLogs` 自适应块区间）；
2. 对 `from = 0x0` 的铸造，用交易回执解 `Mint` 事件，找出存款地址（`deposit` hop：存款地址 → pUSD 合约；`mint` hop：0x0 → 代理钱包）；
3. 向存款地址的上游看是谁交付的 USDC.e：常见是 Relay 求解器 `0xf70da978…`（`relay_used=True`）；若是普通地址转入则记为 `transfer_in`；
4. UMA 案例里，再用 TronGrid / Tronscan 查 Relay 请求对应的 Tron 源交易，**等额直通匹配**（10 分钟内同额进出）后接上 `Tron transfer` hop 与 `Relay bridge` hop；
5. 输出 `origin_summary`（一句话来源）、`deposit_addresses`、`mint_count`、`other_inflow_count`（非铸造的 pUSD 转入，如奖励/返佣，不计入主路径）、`caveats`。

两个案例的实测：

- **NVIDIA**：10 个 hop。2 次铸造（64.00 + 13,361.13 USDC，均经同一个存款地址 `0x23795e8d…`，由 Relay 求解器交付 USDC.e），另有 4 笔非铸造 pUSD 转入（1.2243、10.6735、4.2355、32.9）。`relay_used=False`（没有 Tron 源），来源摘要："Relay 求解器交付 USDC.e → Polymarket 存款地址 → pUSD 铸造 → 代理钱包（源链未验证）"。
- **UMA**：9 个 hop。Tron `TREnDyXHo4ZbhvEoWrVsKf51yv2awNXbxX` 转出 1,000.00 USDT（20:46:15Z）→ 15 秒后 Polygon 端交付 998.315214 USDC.e → pUSD 铸造 998.315214（20:46:28Z）；随后 74,816.3668 USDT → 4 秒后交付 74,689.483153 → 铸造 74,689.483153（21:18:13Z）。Tron 直通 2/2 匹配。`origin_summary`："Tron USDT → Relay 跨链 → Polygon USDC.e → pUSD 铸造 → 代理钱包"。

已知合约标签（`onchain.label`）：pUSD `0xc011a7e1…`、USDC.e `0x2791bca1…`、USDC `0x3c499c54…`、USDT `0xc2132d05…`、Exchange `0xe1111800…`、VAULT `0xc417fd8e…`、Relay 求解器 `0xf70da978…`。

## 7. 订单流、价格与流动性吸收（`analysis.py`）

围绕信号窗口 `[window_start_at, as_of]` 计算（全部剔除目标钱包，除非注明）：

- **信号前 1 小时 / 信号窗口内 / 信号后 1 小时 / 同一分钟**：其他钱包的买入与卖出笔数、钱包数、份额、USDC、VWAP；
- **每小时桶** `hourly_buckets`；信号前买入最多的钱包 `top_buy_wallets_before_signal`；信号前 24 小时大额买家 `prior_large_buyers_24h`；
- **价格**：`prices-history` 5 分钟桶 → 4 个标记价（信号前 1 小时、信号开始、信号结束、信号后 1 小时）、`price_moves`（显著跳变）、`price_series`（SVG 图数据）；
- **流动性吸收** `liquidity_absorption`：
  - 公开接口**没有历史订单簿快照**，所以文章说的"吸收了 34% / 74% 卖单流动性"**无法重算**，只能记为外部主张 `article_claimed_pct`；
  - 替代旁证 1：`subsequent_flow`——信号结束后 60 分钟内其他钱包在同结果的买卖规模；
  - 替代旁证 2：`target_share_of_observed_buys_pct`——目标钱包占窗口内已观察买入额的比例；
  - 替代旁证 3：`simulated`——**当前** CLOB 盘口的假设性扫单（按给定金额吃卖盘，输出成交量、VWAP、用了多少档、占全部卖单 USDC 的百分比）。UMA 实测：花 75,686.16 USDC 扫 NO 卖盘 → 成交 78,450.21 份、VWAP 0.96477、26/55 档、吃掉 5.40% 卖单（总卖单 1,400,335.06 USDC；买一 0.942 / 卖一 0.944，价差 0.002，92 个买档 / 55 个卖档）。这只是"当前盘口如果吃同样金额会怎样"，不是当时盘口。
- **事件时差** `event_gaps`：每个外部事件相对**最后一次买入**、首次买入、首次入金的秒数与文字描述；`leading_event` 是最后一个买入之后最近的公开事件。
- **时间线** `build_timeline`：把外部事件、链上事件（入金/铸造）、目标钱包成交、价格跳变、市场活动合并排序。事件类型：`background / announcement / press_release / resolution / official_statement / notice / clarification / oracle_request / onchain / wallet_fill / price_move / market_activity`。

## 8. 盈亏：已实现 vs 浮动（`pnl.py`）

对"该钱包在该 outcome token"计算，每个数字都写明口径：

- 买入：笔数、份额、成本、均价；
- 卖出：笔数、份额、所得、VWAP、首次/末次卖出时间；
- 赎回：由 `/activity` 的 REDEEM 行得出赎回份额与金额（按 $1 结算）；
- `realized_pnl_usdc` = 卖出所得 + 赎回 − 对应成本；`remaining_shares`、`remaining_cost_usdc`、`mark_price`、`mark_value_usdc`、`unrealized_pnl_usdc`；并与 Data API `/positions` 的 `realized_pnl` 并列（`api_position`）；
- `latent_marks`：在几个**关键外部时点**（如公告后 30 分钟、新闻稿、澄清后 5 分钟、卖出前）按价格历史标记的"如果那时卖出"的浮盈与百分比——**latent 不是已实现**，报告里两者分栏展示。

实测：

- **NVIDIA**：目标市场全部 34 笔买入 = 110,558.323208 份、成本 6,621.45 USDC；于 2026-11-23 16:01:14 UTC 赎回 110,558.323208 pUSD，**已实现 +103,936.88 USDC**。信号窗口那 5 笔（71,568.22 份、成本 4,651.93）按 $1 结算 = +66,916.29（+1,438.6%）。latent marks：Trump 帖后 30 分钟 0.0775 → +894.60（+19.2%）；新闻稿时 0.105 → +2,862.73（+61.5%）；结算前 0.9755 → +65,162.87（+1,400.8%）。
- **UMA**：3 笔买入 75,686.16 USDC；文章写作后从 2026-12-07 04:24:50 UTC 起 15 笔卖出，共 108,134.076668 份、所得 97,759.43 USDC、VWAP 0.9041；剩 0.923332 份按 0.943 计 0.87 USDC；**已实现 +22,073.92**（Data API `realized_pnl` 22,074.0013）。latent marks：澄清前 0.713 → +1,414.09（+1.87%）；22:05 0.9225 → +24,068.38（+31.8%）；卖出前 0.919 → +23,689.90（+31.3%）。

## 9. 双向取证报告（`report.py`）

对每个案例输出 15 个顶层键：`case_id, title, generated_at, market, alert, profile, funding, order_flow, liquidity, timeline, suspicion, tempering, pnl, limitations, sources, meta`。

**两个证据列表并列，各有稳定 code：**

`tempering`（削弱因素）与 `suspicion`（可疑迹象）由 `compute_facts` 根据事实自动生成（不是为案例写死的文案，任何 `CaseBundle` 都能跑）：

| suspicion code | 触发条件 |
|---|---|
| `fresh_wallet` | 首笔已观察成交距信号 ≤ 24h（或首笔入金很新） |
| `low_odds_contrarian` | 低赔率累积：VWAP ≤ 0.20 |
| `contradicts_oracle_vote` | 买入方向与 UMA 最终计票倾向相反 |
| `burst_size` | 单窗口大额（累积 ≥ 5,000 USDC 或争议重注） |
| `single_market_concentration` | 集中度 ≥ 0.9 |
| `monotheme` | 全部已观察成交集中在同一主题 |
| `probe_then_fund` | 小额试探后大额加码 |
| `timing_tight` | 最后买入距最近公开事件 ≤ 1 小时 |
| `pre_notice_funding` | 入金早于公开通知（如 UMA 早 212 秒 = 3 分 32 秒） |
| `signer_zero_tx` | 签名 EOA 0 交易 |
| `cross_chain_tron_relay` | Tron → Relay → Polygon 跨链路径 |
| `tron_passthrough` | Tron 转出与 Polygon 交付等额直通匹配 |
| `case_context_*` | 案例自带的外部语境（带来源的公开事实） |

| tempering code | 触发条件 |
|---|---|
| `prior_small_buys` | 信号前已在同市场小额建仓（NVIDIA：29 笔、1,969.51 USDC） |
| `prior_same_side_buyers` | 信号前已有其他大额同向买家 |
| `market_already_priced` | 信号前市场已有大量同方向成交（UMA 前 1 小时 423 笔 / 128 钱包 / 96,744.91 USDC，VWAP 0.6626） |
| `not_low_odds` | 买入价并非极端低概率（UMA VWAP 0.70） |
| `post_notice_actions` | 主要建仓发生在公开通知之后（UMA 通知 20:50:00Z → 末次买入 21:36:16Z = 46 分 01 秒） |
| `same_minute_buyers` | 同一分钟还有多个其他钱包同向买入（UMA 27 笔 / 21 钱包 / 3,982.42 USDC） |
| `post_signal_sellers` | 信号后同方向出现大量卖出（UMA 279 笔 / 105 钱包 / 52,884.92 USDC） |
| `funding_not_identity` | 链上资金路径不能证明身份关联（Relay 反向不可查） |
| `not_proof` | 规则信号不是内幕证据（每个案例都带） |
| `case_context_*` | 案例自带的外部语境（如公开规则、无关联证据） |

**原文主张复核** `meta.article_claims`：把博客原文的数字主张逐条对照本系统重算值，状态 `match`（一致）/ `close`（接近）/ `differs`（不一致）/ `outdated`（文章后已变化）/ `new`（新进展）/ `unverified`（公开数据无法核验）。

**固定的 `limitations`（每个案例 5 条，直说不可逾越的缺口）：**

1. 公开接口不提供历史订单簿快照：吸收比例只能引用外部主张或做当前盘口模拟；
2. 公共 Polygon RPC 无归档状态：查不到代理合约部署区块与时间，"钱包年龄"以首笔链上入金/首笔已观察成交为准；
3. Polymarket 市场页澄清通知、UMA 实时计票快照不是公开 API 可追溯数据，作为带来源的外部时间线事件记录，并与本系统重算值分栏展示；
4. 钱包历史来自 Data API v2 `/trades`（`taker_only=false`），若 API 漏记或分页未拉全则以 `history_complete` 标记；
5. 本报告是公开数据上的异常与时间相关性梳理，不构成内幕交易、欺诈或身份判断，也不构成投资建议。

## 10. UMA 争议市场上下文（`uma.py`）

- 从 Goldsky 公共 subgraph 取某投票请求的最终计票：`normalize_price_request` 归一出 YES / NO / Early 等选项的票数与投票人数；
- 只暴露最终计票，不能重建时点快照；所以博客里的"80.94% YES / 19.06% Early"只作为文章主张记录，本系统实测最终计票为 **84.27% YES（15,350,330.4，299 人）/ 15.73% Early（2,864,389.7，26 人）**，共 18,214,720.14 revealed，判为 `differs`；
- 案例里的 UMA 请求：`YES_OR_NO_QUERY-1796406832-0x490d0b…`（请求时间 2026-12-04 17:53:52 UTC，早于最后一笔买入 2 天 3 小时）；UMA 裁决公布于 2026-12-07 00:00:23 UTC（YES 胜出），但 Gamma 该市场至今仍是 `disputed` 且未 closed（`platform_status` 字段如实记录）。

---

## 11. 存储（`store.py`，SQLite WAL）

| 表 | 主键 | 说明 |
|---|---|---|
| `alerts` | `alert_id` | 检测器告警。列：`kind, wallet, wallet_name, condition_id, token_id, market, slug, outcome, score, trade_count, shares, notional, vwap, concentration, observed_age_hours, history_complete, first_seen_at, window_start_at, first_alert_at, as_of, source, case_id, payload(JSON), created_at, updated_at`；索引 `as_of DESC`、`(kind, score DESC)`、`case_id`。`payload` 是完整精度权威副本，REAL 列只用于排序筛选。 |
| `scans` | `scan_id` 自增 | 每次扫描：`kind, started_at, finished_at, status, markets_scanned, candidates, alerts_new, alerts_total, summary, error`。 |
| `reports` | `case_id` | 取证报告：`title, generated_at, alert_id, alert_kind, alert_score, report_json, updated_at`。 |
| `meta` | `key` | 键值 JSON：`monitor` 心跳（`pid, started_at, interval, kinds, once, last_tick_at, ticks, running, stopped_at`）等。 |

约定：

- `alerts` 按 `alert_id` upsert；`source` 有优先级——`case`（离线案卷）不被后续 `scan` 覆盖（`CASE WHEN alerts.source = 'case' THEN alerts.source ELSE excluded.source END`），`case_id` 用 `COALESCE` 保留首个非空值；
- 扫描表从 `running` 开始，结束时写 `ok` / `failed`；若进程中途被杀留下陈旧的 `running` 行，`run_scan_once` 开头调用 `abandon_stale_scans(older_than_seconds=3600)` 把它标成 `abandoned`（error："进程在扫描完成前退出"），`last_ok_scan` 只认 `ok`；
- 线程安全：一个共享连接（`check_same_thread=False`, `timeout=30.0`）+ `RLock`；**所有读取都在锁内完成 execute + fetch**（`_fetchall` / `_fetchone`），因为另一个线程在两步之间执行语句会重置游标；
- `summary()` 返回告警总数、按类型计数与最高分、报告列表、最近扫描。

---

## 12. 持续监控（`monitor.py`）

- `SCAN_KINDS = ("disputed", "accumulation")`；`ALERT_KINDS = ("accumulation", "disputed_whale")`（告警表里存的是检测器名，`disputed` 扫描产出 `disputed_whale` 告警）。
- `run_scan_once(store, kinds=..., client=..., ...)`：依次跑每个扫描类型；单个市场失败只记入 `stats.markets`、不中断（`scan_disputed_markets` 里逐市场 `try/except DataSourceError`）；任何异常都落成 `status='failed'` 的扫描行而不是抛出；每轮把新告警 `save_alert`，返回 `ScanOutcome`（含 `new_alert_ids`）。
- `watch_loop(...)`：每 `--interval` 秒（默认 120）调用一次 `run_scan_once`；成功打日志、失败"下一轮重试"；只把**本轮新增**的告警交给 `notify` 回调（CLI 里打印到控制台，不自动对外发消息）；写 `meta.monitor` 心跳；`--once` 只跑一轮；Ctrl+C 退出并写 `running=False`。
- `populate_case_reports(store, refresh_live=...)`：生成两案例报告并 upsert 进 `reports`。

## 13. 命令行速查

入口：`python -m polymarket_radar <command>`。全部命令支持 `-h`；错误输入返回退出码 2 并打印中文提示。

### 13.1 旧版三个命令（保持兼容）

| 命令 | 说明 |
|---|---|
| `nvidia [--offline] [--json] [规则参数]` | NVIDIA 钱包历史回放 / 在线验证。`--offline` 读 `data/nvidia_wallet_trades.json`（真实 API 快照，79 行）。命中文章 4 个主哈希，另发现第 5 笔 `0x3d047e14…`。 |
| `scan [--condition ID] [--pages N] [--max-candidates N] [--json] [规则参数]` | 扫一次低赔率累积；候选钱包补拉全历史。`--condition 0x27748e74…5250 --pages 11` 能从市场成交独立找回 NVIDIA 信号。 |
| `watch [--interval N] [--once] [--state PATH] [同 scan 参数]` | 定时扫描，`--state` JSON 文件按 `alert_id` 去重（默认 `data/radar-state.json`）。 |

### 13.2 完整系统命令

| 命令 | 说明 |
|---|---|
| `case [nvidia\|uma\|all] [--live\|--refresh] [--json\|--markdown\|--text] [--out PATH] [--db DB] [--quiet]` | 生成两篇案例的完整取证报告。默认**离线**读 `data/cases/<id>/` 快照；`--live` 先实时抓取并重写快照。`--out` 写文件（`all` 时视为目录）；`--db` 同时写入 SQLite。 |
| `export [--out-dir DIR] [--db DB]` | 把两份报告各写 `.md/.txt/.json` 六个文件（默认 `reports/polymarket-radar/`），可同时写库。 |
| `disputed [--run-once] [--json] [--db DB] [规则参数]` | 扫描开放中的 UMA 争议市场找 `disputed_whale`。不带 `--run-once` 时按 `--interval` 持续轮询。 |
| `monitor [--kinds disputed,accumulation] [--once] [--interval N] [--db DB] [--json] [--quiet] [规则参数]` | 统一监控循环，两类检测器写 SQLite。 |
| `serve [--host 127.0.0.1] [--port 8765] [--db DB] [--refresh-cases] [--live-refresh] [--allow-scan] [--quiet]` | 启动本地取证工作台（`/` Radar 与 `/echo` EchoMarket 两个页面）。库里没有报告时自动生成两份离线案卷；`--refresh-cases` 重新生成；配 `--live-refresh` 先实时抓快照；`--allow-scan` 才启用 `POST /api/scan`、`POST /api/monitor`（网页上启动/停止后台自动监控）、`POST /api/investigate` 与 EchoMarket 的在线调查 / AI 判读。 |

规则参数（`disputed` / `monitor` 通用）：

- accumulation：`--window-minutes 120`、`--min-notional 1000`、`--max-price 0.20`、`--min-trades 1`、`--min-concentration 0`；`--condition` 只扫指定市场；`--pages 2`（每次请求最大页数，每页 1000 行）；`--max-candidates 10`。
- disputed：`--disputed-min-notional 5000`、`--min-price 0.30`、`--disputed-max-price 0.97`、`--fresh-wallet-hours 24`、`--min-score 60`、`--max-markets 8`（单轮最多检查多少个市场）。
- 共同：`--history-pages 12`（候选钱包补拉历史的最大页数；超过则标记 `history_complete=False`）、`--interval 120`、`--db data/radar.db`、`--quiet`。

参数校验（`_validate`）：金额 > 0、价格在 (0,1)、`disputed_max_price ∈ (min_price, 1]`、窗口 ≥ 1 分钟、笔数 ≥ 1、集中度 ∈ [0,1]、`pages ≥ 1`、`max_candidates ≥ 0`、`max_markets ≥ 0`、`history_pages ≥ 1`、`interval ≥ 1`、`min_score ∈ [0,100]`。

示例输出（离线回放，写入 `data/radar.db` 后 `/api/health` 的摘要）：

```json
{
  "ok": true,
  "alerts": 2,
  "kinds": [
    {"kind": "accumulation", "count": 1, "max_score": 71},
    {"kind": "disputed_whale", "count": 1, "max_score": 100}
  ],
  "reports": ["nvidia", "uma"]
}
```

---

## 14. 本地取证工作台（`server.py` + `webui.py`）

标准库 `ThreadingHTTPServer`，HTTP/1.1，每个响应都带 `Content-Length`、`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`X-Frame-Options: DENY`；`HEAD` 只回响应头；默认只绑定 `127.0.0.1`。

| 路由 | 返回 |
|---|---|
| `GET /`、`/index.html`、`/alerts` | 工作台仪表盘 HTML（`?kind=`、`?min_score=` 筛选）。两个功能入口卡（① Radar `/`、② EchoMarket `/echo`）、4 个统计卡片（第 4 块「监控进程」按 `/api/monitor` 同源状态渲染 `监控进程运行中` / `监控进程未运行`）、「扫描与自动监控」卡片（仅 `--allow-scan`；两栏：① 单次扫描 `触发一次扫描（实时网络）`，② 自动监控 `监控类型` / `间隔（秒）` / `开始自动监控` / `停止自动监控`，与单次扫描共用页数等参数）、钱包取证表单（仅 `--allow-scan`）、案卷卡片、钱包关联与资金来源块、告警表（可按类型/最低分筛选）、扫描记录表。`--allow-scan` 时原生 JS：单次扫描提交后每 2.5 秒轮询 `/api/scans`，完成后自动刷新；自动监控每 3 秒轮询 `/api/monitor` 更新状态行、心跳（`最近心跳 … · 轮次 … · 间隔 … 秒 · 类型 …`）与统计块，轮次增加且用户没有正在输入表单时自动刷新页面。 |
| `GET /echo` | EchoMarket 页面（`echo.dashboard(allow_scan)`，内联 `board.html` 的样式与 JS；只读启动时显示只读提示条）。含 9 个页签：真实案例、合成演示、7 个中文搜索快照；`--allow-scan` 时显示在线调查区（链接调查、中文主题搜索、发现 24h 异动）与 AI 判读按钮。详见 `docs/echomarket.md`。 |
| `GET /case/<id>` | 案卷 HTML，12 章：市场、告警、钱包画像、资金路径、盈亏、订单流与流动性吸收、价格与事件时点（内联 SVG 折线图 + 事件标记）、事件时差、时间线（可按类型筛选）、正反证据、原文主张复核、数据缺口与来源；顶部有「导出：JSON · Markdown · 纯文本 · ← 返回总览」。 |
| `GET /case/<id>.json` / `.md` / `.txt` | 同一报告的 JSON / Markdown / 纯文本。`<id>` 须匹配 `^[a-z0-9][a-z0-9_-]{0,48}$`。 |
| `GET /api/health` | 服务状态、告警数、按类型计数、报告列表、最近扫描、监控心跳、`scan_api_enabled`、`scan_running`、`monitor_running`、`monitor_in_process`、`monitor_api_enabled`。 |
| `GET /api/alerts` | `?kind=accumulation\|disputed_whale&min_score=&case_id=&limit=100&offset=0`；返回 `count`（本页）、`total`（只按 kind 过滤的总数）、`filters`、`alerts`（含 `_case_id`）。未知 `kind` 被忽略（视为不过滤）。 |
| `GET /api/scans` | `?limit=20`：扫描记录、`scan_running`、`scan_error`、`last_request`（最近一次请求的 `kinds` 与选项）、`monitor` 心跳、`monitor_running`（本服务自动监控线程运行中，或数据库心跳指向另一个仍存活进程）。 |
| `GET /api/reports`、`GET /api/cases/<id>` | 报告元数据列表 / 单份完整报告 JSON（404 时给出 `available` 列表）。 |
| `GET /api/links` | `investigate.correlate(reports)`：跨案卷钱包的共同资金来源、时间窗内同向买入等关联（`wallets`、`common_sources`、`pairs`、`no_observed_transfers`、`caveat`）。 |
| `GET /api/summary` | `store.summary()`。 |
| `GET /api/monitor` | 只读，始终 200：`monitor_running`、`in_process`（本服务工作台线程在跑）、`foreign`（数据库 `monitor` 心跳的 `pid` 是另一个仍存活的进程，如命令行 `monitor`）、`active`（`in_process \|\| foreign`）、`stopping`、`scan_running`、`error`、`last_request`、`default_interval: 120`、`interval_range: [1, 86400]`、`scan_ranges`（与 `/api/scan` 同口径的选项范围）、`monitor`（`monitor` 元数据心跳：`running/pid/ticks/interval/kinds/last_tick_at/started_at/stopped_at/error/…`）。`/api/health` 同时给出 `monitor_running`、`monitor_in_process`、`monitor_api_enabled`。 |
| `GET /favicon.ico` | 204。 |
| `POST /api/scan` | 仅 `--allow-scan` 时可用：请求体 `{}`（默认两类）或 `{"kinds": ["accumulation"]}`，可选 `pages`(1–50)、`max_candidates`(1–100)、`max_markets`(1–50)、`history_pages`(1–100)、`condition`、`auto_report`(true/false)。202 返回 `started/kinds/auto_report/options/running/note` 并启动后台线程跑一次 `run_scan_once`（`auto_report` 为真时对新告警自动生成 `/case/wallet-…` 案卷）；已有扫描或取证在跑回 409（`started:false`）；未启用回 403 `scan_disabled`（并给提示）；非法 JSON / `kinds` 不是列表 / 未知类型 / 选项越界回 400；请求体超过 4096 字节回 413 并关闭连接。**先读完请求体再回复**，避免 Windows 上未读字节导致 TCP RST（`WinError 10053`）。扫描只发公开 GET，不下单。 |
| `POST /api/monitor` | 仅 `--allow-scan` 时可用（只读启动回 403 `{"started": false, "error": "monitor_disabled", "hint": "服务以只读模式启动；加 --allow-scan 才会启用 POST /api/monitor"}`）。请求体 `{"action": "start"\|"stop"\|"status", …}`，缺 `action` 视为 `start`；非 JSON / 非对象回 400 `invalid_json`，未知 `action` 回 400。`status` → 200 `{"ok": true, …_monitor_status()}`。`stop` → 200 `{"stopped": bool, "running", "stopping", "monitor", "note"}`（`stopped:false` 表示当前本来就没在本进程运行；`stopping:true` 表示正在等当前这一轮结束）。`start`：`kinds` 可选（默认两类），`interval` 1–86400 秒（缺省 120），其余扫描参数同 `/api/scan`（`pages`、`max_candidates`、`max_markets`、`history_pages`、`condition`、`auto_report`，非法回 400）；成功 202 `{"started": true, "kinds", "interval", "auto_report", "options", "running", "note"}` 并启动后台线程反复跑 `monitor.watch_loop(..., stop_event=…, pass_lock=scanner.report_lock)`，每轮写 `monitor` 心跳（`ticks` 递增），`auto_report` 为真时新告警自动生成 `/case/wallet-…` 案卷；冲突回 409 `{"started": false, "error": <reason>, "hint", "monitor_running"}`，`reason` 为 `running`（已在本进程运行）/ `scan_running`（一次性扫描在跑）/ `busy`（取证正在占用数据源）/ `foreign`（同一数据库已有另一个存活的监控进程）。自动监控运行期间 `POST /api/scan` 回 409 `monitor_running`；每轮扫描占用数据源时 `/api/investigate` 回 409。只发公开 GET，不下单。 |
| `POST /api/investigate` | 仅 `--allow-scan` 时可用：`{"wallet": "0x…", "condition"?: "0x… 或 slug", "alert_id"?: "…", "pages"?: 1–50, "chain"?: false}`（`no_chain: true` 等价 `chain: false`）。后台同步调用 `investigate.investigate` 并写入 SQLite，200 返回 `{"case_id"}`；未启用回 403 `{"error": "取证未开启"}`；已有扫描/取证任务回 409；非 JSON 回 415；`wallet` 缺失或非法、`alert_id` 不存在、`pages` 越界回 400；数据源错误回 502。与 `/api/scan` 共用同一把 `report_lock`。 |
| `POST /api/echo` | EchoMarket 调查接口（同源校验：`Origin` 存在时必须等于 `http://<Host>`，否则 403；非 `application/json` 回 415；请求体上限 16 MiB）。请求体 `{"mode": "live"\|"satoshi"\|"demo"\|"snapshot"\|"scan"\|"topics"\|"topic"\|"ai", …}`，交给 `echo.request(body, allow_scan)`：只读模式下联网模式与 `ai` 回 403（`联网查询需要使用 --allow-scan` / `AI 判读需要使用 --allow-scan`）；数据源错误回 502；字段错误回 400 `数据格式有误 …`；成功 200 返回与命令行 `echo --json` 相同的报告/候选/判读结构。 |
| 其它 `POST` | 非 `/api/*` 回 405 HTML；未知 `/api/*` 回 404 JSON；其它 GET 回 404（API 走 JSON，页面走 HTML 提示页）。 |
| `HEAD` | 与 GET 相同路径与响应头，无正文。 |

`GET /api/monitor` 与 `POST /api/monitor {"action":"stop"}` 在只读启动（无 `--allow-scan`）时：GET 仍 200 返回状态（`monitor_api_enabled: false`、`in_process: false`），POST 回 403 `monitor_disabled`。`--allow-scan` 启动时，网页上的「自动监控」状态行与「监控进程」统计块每 3 秒调用一次 `GET /api/monitor`；`in_process` 为真时启用 `停止自动监控` 按钮。判断 `foreign` 用 `_pid_alive(pid)`（Windows 走 `OpenProcess`/`GetExitCodeProcess`，其它系统 `os.kill(pid, 0)`），所以命令行 `monitor` 异常退出留下的过期心跳（`running: true` 但进程已不在）不会挡住网页启动自动监控。

**端口处理（Windows 专属坑）**：标准库 `HTTPServer.allow_reuse_address=True`；在 Windows 上这会让**第二个进程绑定一个已被监听的端口**并"成功"，然后由操作系统随意把连接分给任一 socket（实测曾出现本机另一个程序抢答 `/api/health`）。因此 `RadarHTTPServer` 在 Windows 上关闭 `allow_reuse_address`；`serve()` 启动前先用 `_port_in_use` 探测，被占用则 `pick_port` 自动向后找空闲端口并打印"端口 8765 已被其他程序占用，自动改用 8767。"，最终打印实际 URL。若显式指定端口且确实无法监听，打印中文错误并返回 1。

UI 安全：所有外部文本（钱包名、市场标题、文章主张）经 `esc()` 转义；链接经 `safe_url()` 只允许 `http(s)://`，拒绝 `javascript:` 与协议相对 `//host`；页面无任何外部资源（无 CDN、无字体、无图片），离线可用。

---

## 15. 两篇案例的离线回放结果

以下数字来自 `python -m polymarket_radar case all --db data/radar.db --quiet`（读取 `data/cases/nvidia/`、`data/cases/uma/` 里的真实公开快照，快照抓取于 2026-12-18 17:09–17:13 UTC）。

### 15.1 NVIDIA / Jensen Huang：低赔率集中买入（2026-11-23）

- 市场："Will Jensen Huang rejoin NVIDIA by December 31, 2026?"（`0x27748e74…5250`，已 resolved）
- 钱包：`ljhggk` `0xdf8616e18da2ad636713f4bf4367794e810606bb`（minimal proxy；signer `0x3e0f9ada…5953`，0 交易）
- 告警 `4674c5e842e92727aef8`，`accumulation`，**评分 71**
- 5 笔成交，71,568.22149 份，4,651.9344 USDC，VWAP 0.0650，集中度 74.16%，已观察年龄 81.49 小时，`history_complete=True`
- 窗口 2026-11-23 01:19:11Z → 02:28:20Z（首次达到 60 分在 01:54:31Z）；钱包首笔成交 2026-11-19 16:58:52Z，首笔链上入金 98.22 小时前
- 画像：总成交额 8,929.07、目标市场 6,621.45、3 个市场、49 笔成交；pUSD 余额 99,373.11；持仓 65,412.68
- 资金路径 10 hops、2 次铸造（64.00 + 13,361.13 USDC），`relay_used=False`
- 正 8 条：`fresh_wallet, low_odds_contrarian, burst_size, single_market_concentration, monotheme, probe_then_fund, timing_tight, signer_zero_tx`
- 反 4 条：`prior_small_buys, market_already_priced, funding_not_identity, not_proof`
- 时间线 48 条；价格序列 206 点；标记价：信号前 1h 0.0685 → 信号开始 0.0705 → 信号结束 0.0665 → 信号后 1h 0.0775
- 领先事件：Trump Truth Social 帖 02:54:00Z，**最后买入后 25 分 40 秒（1,540 秒）**；NVIDIA 新闻稿 13:30:00Z（+11 小时 01 分 40 秒）；市场结算 14:40:00Z（+12 小时 11 分）
- 盘口：已关闭，CLOB 404 → 吸收比例标 `unverified`；文章主张 34%；目标钱包占信号后 1 小时已观察买入额 62.5%；信号前 1 小时其他钱包 18 笔 / 9 钱包 / 643.77 USDC（VWAP 0.0704）
- 盈亏：34 笔买入 110,558.32 份成本 6,621.45，11-23 16:01:14Z 全部赎回，**已实现 +103,936.88**；窗口 5 笔按 $1 结算 +66,916.29（+1,438.6%）
- 原文 9 条主张：4 `match`（签名 EOA、Trump 帖时差、新闻稿时差、收益），2 `close`（笔数、份额/成本），2 `differs`（钱包年龄、主题集中度），1 `unverified`（流动性吸收 34%）

### 15.2 UMA 争议市场：新钱包逆向重注（2026-12-06）

- 市场："Russia military action against an EU country by December 31, 2026?"（`0x575d41dd…ea37`，仍开放、Gamma `uma_resolution_status=disputed`）
- 钱包：`Schwabdenis` `0x702f9be4acfd627eebb28b9bae80198a514d32e5`（minimal proxy；signer `0x1863fb1d…0d2`，0 交易）
- 告警 `4820a00f1e25019f8bf7`，`disputed_whale`，**评分 100**
- 3 笔买入，108,135 份 NO，75,686.161 USDC，VWAP 0.6999，集中度 100%，已观察年龄 0.53 小时（31 分 47 秒），`history_complete=True`
- 窗口 2026-12-06 21:04:29Z → 21:36:16Z；首笔入金 20:46:28Z（较首买早 18 分钟）
- 画像：总成交额 = 目标市场 75,686.16；pUSD 1.7365；持仓市值 48,644.32；Data API `realized_pnl` 22,074.0013
- 资金路径 9 hops：Tron `TREnDyXHo4…bxX` → Relay → Polygon 存款地址 `0x37097555…1483` → pUSD 铸造，`relay_used=True`，2 次铸造（998.315214 + 74,689.483153）
- 正 13 条：`fresh_wallet, contradicts_oracle_vote, burst_size, single_market_concentration, monotheme, probe_then_fund, timing_tight, pre_notice_funding（早 212 秒）, signer_zero_tx, cross_chain_tron_relay, tron_passthrough, case_context_notice, case_context_single_market`
- 反 11 条：`prior_same_side_buyers, market_already_priced, not_low_odds, post_notice_actions, same_minute_buyers, post_signal_sellers, case_context_prior_buyer, case_context_public_rule, case_context_no_link, funding_not_identity, not_proof`
- 时间线 34 条；价格序列 199 点；标记价：0.6315 → 0.7195 → 0.7265 → 0.92
- 时差：UMA 请求 2 天 3 小时前；老账户 `0xbe48…` 买 26,000 USDC NO @0.696 在 73 分钟前；**Polymarket 通知 20:50:00Z（首笔入金前 3 分 32 秒，最后买入前 46 分 01 秒）**；**澄清 22:00:00Z = 最后买入后 23 分 44 秒（1,424 秒）**
- 订单流：信号前 1 小时 423 笔 / 128 钱包 / 96,744.91 USDC（VWAP 0.6626）；信号后 1 小时买 516 笔 / 122 钱包 / 103,617.77 USDC，卖 279 笔 / 105 钱包 / 52,884.92 USDC；同一分钟买 27 笔 / 21 钱包 / 3,982.42 USDC，卖 7 笔 / 6 钱包 / 252.44 USDC
- 流动性：当前盘口模拟扫单 75,686 USDC → 78,450.21 份、VWAP 0.9648、26/55 档、占卖单 5.40%；文章主张 74%；目标钱包占信号后 1 小时已观察买入额 46.51%
- 盈亏：3 笔买入 75,686.16；文章之后 15 笔卖出 108,134.08 份所得 97,759.43（VWAP 0.9041）；**已实现 +22,073.92**；剩余 0.923332 份按 0.943 计 0.87
- 原文 9 条主张：5 `match`（总投入、首笔入金、大额入金、主买单、账户年龄），1 `close`（澄清时点），1 `differs`（UMA 实时计票），1 `outdated`（"尚未卖出"，文章后已卖出），1 `new`（2026-12-18 又买入 "Will Russia announce a new forced mobilization…" NO 57,294.99 份，成本 49,905.31）
- 后续状态：UMA 裁决 2026-12-07 00:00:23 UTC 公布（YES 胜出），但 Gamma 该市场仍未 closed，NO 现价约 0.9475

---

## 16. 快照与离线回放（`data/cases/`）

每个案例一个目录，全部是真实公开接口的原始响应，离线回放不触网：

```text
data/cases/nvidia/   activity.json book.json case.json chain.json context_trades.json
                     positions.json prices.json value.json wallet_trades.json
data/cases/uma/      (同上) + relay.json tron.json votes.json
```

- `case.json`：案例元数据——市场 slug、钱包、文章 URL、时间窗口与阈值、`events`（带来源的外部时间线：如 Trump 帖、NVIDIA 新闻稿、Polymarket 通知、澄清）、`article`（文章主张 `claims`、背景证据 `background_suspicion/background_tempering`、吸收比例主张等）、`platform_status`、`notes`。
- `context_trades.json`：信号窗口前后数天的全市场成交（NVIDIA 10,364 行 / 6.6 MB，UMA 6,006 行 / 4.0 MB），用于订单流与同行买家分析。
- `chain.json`、`relay.json`、`tron.json`：链上证据（日志、回执、代理字节码、Relay 状态、Tron 交易），`funding.trace_from_evidence` 用与在线采集**完全相同**的逻辑装配资金路径。
- `votes.json`：UMA 最终计票。
- `--live` / `--refresh`（`case`、`export` 的 `--refresh-cases` + `--live-refresh`）会重抓这些文件并覆写；要求 `case.json` 里的外部事件时间线（`events`）按 slug / 文本匹配保留。
- `data/nvidia_wallet_trades.json` 是旧版 `nvidia --offline` 用的真实钱包快照（79 行）。
- `.gitignore` 忽略 `data/*.db`、`data/radar-state.json`、`data/radar-*.json`；`data/cases/` 快照纳入版本管理以便离线评分。

---

## 17. 测试（385 个，全部离线、确定性、不触网）

```bash
python -X utf8 tools/verify_release.py              # 全量（含研究/回测/FinHot/NR27），约 25 秒，末尾 OK
python -X utf8 -m unittest discover -s tests        # 同一批 385 个 unittest
python -X utf8 -m unittest tests.test_radar_workbench -v  # 工作台/监控/存储/服务 73 个
python -X utf8 -m unittest tests.test_radar_forensics -v  # 链上/资金/检测/分析/画像/盈亏/UMA/报告 34 个
python -X utf8 -m unittest tests.test_polymarket_radar -v # 旧版检测器/客户端/CLI 15 个
```

| 测试模块 | 数量 | 覆盖 |
|---|---|---|
| `test_polymarket_radar.py` | 15 | 检测器 8（NVIDIA 真实快照命中 4 个主哈希、单笔大额可告警、小额/高价不告警、滚动窗口与 outcome 不混、不完整历史不宣称新钱包、候选筛查不用最终门槛、可选集中度硬门槛、重复成交不双计）、客户端 2（`taker_only=false` 与 `start=1`、游标分页与页数上限）、CLI 5（候选补拉、只返回目标市场、`nvidia --offline`、`watch` 去重、快照真实性） |
| `test_radar_forensics.py` | 34 | 链上助手 5（代理类型/signer、标签、Transfer 解码、Tron/Relay 归一化）、资金路径 4（Mint 回执单/拆分存款、存款匹配优先级、UMA 的 Tron→Relay→Polygon 路径、NVIDIA 无 Tron）、争议检测器 6（UMA 快照恰好命中 3 笔、语境分、未知历史上限、价格带与集中度门槛、卖单忽略且 anchor 不计分、候选筛查）、分析 6、画像/盈亏 6、UMA 3、案例报告 4（两份报告复现全部关键数字、双向且带免责） |
| `test_radar_workbench.py` | 73 | 客户端翻页 9、存储 5（upsert 去重与 case 来源保留、报告/元数据/摘要、扫描生命周期、陈旧扫描回收、多线程安全）、监控 14（两类扫描落库、去重、集中度门槛、失败只记录不抛出、候选补拉、历史页数上限 `history_pages`、单市场失败容错、不完整市场 caveat、心跳与只通知新告警、未知类型拒绝、失败继续、案卷落库、Ctrl+C 收尾、`stop_event` 停止与每轮 `pass_lock` 互斥）、渲染 3、WebUI 9（转义与 `safe_url`、评分/色调、SVG 合法、案卷 12 章、仪表盘空/满库与转义、两功能入口卡与 `/echo` 链接、手动取证表单、钱包关联块、扫描下拉/扫描表的扫描类型中文标签 `争议市场重注` / `低赔率累积`、「扫描与自动监控」卡片位置在案卷/告警/取证表单之前与自动监控控件、运行/停止状态渲染）、服务器 7（页面与安全头、案卷 html/json/md/txt、API 载荷与筛选语义、端口助手与同端口二次绑定失败、HEAD 无正文、只读模式 POST 403（含 `/api/monitor` `monitor_disabled`）、`GET /api/monitor` 只读与 CLI 心跳 `foreign` 判定）、扫描端点与选项校验（`/api/scan` 校验/冲突/完成、`/api/investigate` 钱包校验/409 互斥/链上开关/落库打开 `/case/wallet-…`）、自动监控端点与运行器 6（`POST /api/monitor` 校验/心跳/409 `running`/停止/重启、与一次性扫描 `scan_running` / 取证 `busy` / 外部监控进程 `foreign` 的冲突、监控每轮扫描时 `/api/investigate` 409 而轮间放行、一次性扫描进行中渲染禁用开始按钮、`MonitorRunner` 异常上报与 `stop_background` 收尾、`_pid_alive` 与 `clean_monitor_options` 校验）、`/echo` 页面与 `/api/echo`（只读提示、`/api/links`）、CLI 案卷 10、CLI 离线回放 3 |
| `test_echo.py` | 29 | EchoMarket 溯源引擎（不触网）：成交/报价窗口、新闻/帖子/通知去重与时间线、直接与间接引用、循环线索判定、快照/案卷导入导出、合成演示样例、CLI `echo` 输出 |
| `test_echo_ai.py` | 31 | 可选 dfmodel 预读层（`urlopen` 全部打桩、不触网）：`_kind` 规则、`origin_named` 与别名归一、`evidence_verified` 逐字比对、响应解析与 400/404/422 回退、重试与脱敏、缓存键失效、`apply_verdicts` 不覆盖人工标注、`ai:` 标注 caveat 追加、`--ai-limit/--ai-workers/--ai-no-cache/--ai-include-local` |
| `test_echo_finhot.py` | 32 | EchoMarket 发现与分流：FinHOT 9 个订阅源解析（无时区/仅日期、DTD 拒绝、截断与错误分开记）、中英检索词与 `query_match` 分级（核心/近似/暂不纳入）、24h 异动候选与过滤、事件评论、字面筛选与近似命中 |
| `test_echo_independence.py` | 17 | 独立证据清单（可审计的清单，不是概率）：直接/间接引用计数、来源组与立场冲突、依赖/待核/可计入/未归类、自动候选同事件簇不计入、`removed` 文案、人工核实后才进入计数 |
| `test_scorecard.py` | 12 | 课程统计验收指标（离线回归）：留出样本计数、命中率与 Wilson 区间、净收益分布、金额 vs 异常分排序 AUC 差值及配对区间、原创性/有用/可商品化口径 |
| `test_depth.py`、`test_edge_panel.py`、`test_radar_study.py`、`test_research.py`、`test_validation.py` | 28 / 21 / 21 / 20 / 10 | 盘口深度模拟、互斥结果组合（NR27 等）、信号校准研究、研究流水线、验证脚本 |
| `test_core.py`（FinHot 本体） | 42 | 关注度、态度、聚类、文本/信源、LLM 客户端、流水线与报告、启发式分析；AkShare 适配器录制样本 16（新闻联播 `date/title/content` 列与 8 位日期 3；龙虎榜未上榜不写 0、上榜去重、接口失败不写默认值 2；融资余额 5 日变化与交易所路由、历史不足/接口失败容错、代码规范化与交易所路由、只取到融资余额时不生成行情确认、报告融资余额摘要 5；千股千评排名不写入人气榜 1；涨停池命中/未中与情绪烈度 1；日线+资金流在未涨停时仍计入 1；`has_market_data` 与行情确认不被 0 值观察虚增 3。全部标准库 fake akshare） |

服务端测试用 `port=0` 取临时端口、`FakeClient` 注入、`client_factory` 假的扫描器；不会真的访问 Polymarket。`verify_release.py` 另跑 `test_nr.py` 6 个（NR27 实验）。逐步演示见 [给老师演示的网页教程](demo-walkthrough.md)。

---

## 18. 端到端实测记录（本机，Windows 11 + Git Bash，Python 3.13）

1. **离线回放**：`case all --db data/radar.db --quiet` → 2 条告警（`accumulation` 71、`disputed_whale` 100）、2 份报告（`nvidia`、`uma`）、0 条扫描记录。
2. **实时 disputed 扫描（小样本）**：`disputed --run-once --db data/_smoke.db --max-markets 3 --pages 1 --max-candidates 1 --history-pages 2 --quiet --json` → 8 秒，`ok`，市场 3、候选 0、告警 0；加 `--max-markets 5 --pages 2 --max-candidates 2` → 24 秒，市场 5、候选 1、告警 0。
3. **实时 accumulation 扫描（指定 NVIDIA 市场）**：`monitor --kinds accumulation --once --condition 0x27748e74…5250 --pages 11 --max-candidates 3 --history-pages 2 --quiet` → 32.8 秒，"候选 13 个，警报 1 条（新增 1 条）"，`[71] ljhggk Yes 4,651.93 USDC @ 0.0650`，集中度 0.74156，年龄 81.49 h，`history_complete=True`，来源 `accumulation_scan`——与离线案卷互相印证。
4. **工作台**：`serve --db data/radar.db --allow-scan --quiet` → 因本机 8765 已被其它程序占用，打印"端口 8765 已被其他程序占用，自动改用 8767。"并服务在 `http://127.0.0.1:8767/`。curl 验证：`/api/health`、`/api/alerts?kind=disputed_whale&min_score=80`（`count 1, total 1`）、`/api/scans`、`/api/reports`、`/`（约 20.8 KB）、`/alerts?kind=disputed_whale&min_score=80`、`/case/uma`（约 93 KB）、`/case/nvidia`、`/case/uma.md`、`/case/uma.txt`、`/case/nvidia.json`、`/favicon.ico`（204）、`/nope`（404 HTML）、`/api/nope`（404 JSON）、`HEAD /`（有 `Content-Length` 与安全头）；`POST /api/scan {"kinds":["accumulation"]}` → 202 后台启动，`GET /api/scans` 可见 `running:true` 后转为两条 `ok`（scan 3 disputed：8 市场 / 1 候选 / 0 告警；scan 4 accumulation：1 / 0 / 0）。
5. 工作台验证后停掉服务、删除 `data/_smoke.db`，`data/radar.db` 用 `case all` 重建为干净的 2 告警 + 2 报告 + 0 扫描。

（上述第 2、3 步的 `--pages/--max-candidates/--history-pages` 都是为控制耗时而缩小的小样本；默认值见第 13 节。）

---

## 19. 已知限制（如实列出）

**数据本身不可得（不可逾越）**

- 公开接口**没有历史订单簿快照**：无法重算当时"吸收了多少卖单流动性"；只能引用文章主张、做当前盘口扫单模拟、算事后成交占比。
- 公共 Polygon RPC **没有归档状态**：查不到代理合约部署区块/部署时间；"钱包年龄"只能用首笔链上入金或首笔已观察成交近似。
- Polymarket 市场页的**通知文本**与 **UMA 实时计票快照**不是公开 API；作为带来源的外部事件记录，与重算值分栏展示。
- Relay 反向查询（按地址查 intent）需要 API Key：只能从链上看到的 Relay 求解器交付 + Tron 端等额直通匹配去推断，`funding_not_identity` 永远成立——资金同源不等于同一人。
- UMA subgraph 只有最终计票，重建不了过程中的实时比例。
- TronGrid 有 429 限流（客户端重试）；不同区块浏览器的时间戳/口径可能有几秒差异。

**检测器与扫描**

- 规则是启发式排序分，不是概率、不是统计置信度；没有用事后收益训练或调参，也没有全市场基准率/误报率回测。阈值（60 分、1000/5000 USDC、120 分钟…）是经验值，都可从 CLI 调整。
- 全局成交是 REST 滚动窗口，不是完整链上流；`watch`/`monitor` 的覆盖受 API 延迟、保留窗口与 `--pages` 上限影响。默认 `--pages 2` 对热门市场只覆盖最近约 2000 行；旧市场要加页数（NVIDIA 约 11 页）。
- 候选钱包历史默认最多 12 页（12,000 行）；超长钱包（做市商）被标 `history_complete=False`、不参与最终告警——**宁可漏报，不拿有偏样本凑分**。可加 `--history-pages`。
- `accumulation` 扫描未指定 `--condition` 时读全局成交，`markets_scanned` 记为 1；指定单市场时 `--pages` 不够就找不到旧信号（这是分页上限，不是检测失败）。
- `disputed` 只覆盖 Gamma 标记 `closed=false & uma_resolution_status=disputed` 的市场（探测时约 46 个）；不覆盖已 closed 但曾争议的市场，也不覆盖非 UMA 的争议。
- 争议检测器要求有完整历史才能过 60 分（`DISPUTED_MAX_OBSERVABLE=52`），所以一个从未被观察过的新钱包第一次扫描不会直接出告警，必须先能拉到至少 12 页以内的完整历史。

**工作台**

- 无鉴权、默认仅绑定 `127.0.0.1`；不要把 `--host 0.0.0.0` 暴露到不可信网络。`POST /api/scan`、`POST /api/monitor`、`POST /api/investigate` 与 EchoMarket 的在线调查 / AI 判读默认关闭，只有 `--allow-scan` 才启用；单次扫描/取证只跑一轮只读任务，自动监控在**本服务进程内**的后台线程按间隔反复扫描（不是系统服务/守护进程：关掉本服务即停，页面上的 `停止自动监控` 也会停）；同一时刻只允许一个扫描/取证任务，同一数据库只允许一个监控（本服务的自动监控或命令行 `monitor` 二选一，另一个会被 409 拒绝）。只读启动时 `/echo` 仍可浏览 9 个内置页签与导入导出 JSON，但不能在线调查或 AI 判读。
- 默认端口 8765 在本机已被其它程序占用，`serve` 会自动换端口（见第 14 节），请以终端打印的 URL 为准。
- 工作台不自动对外发送消息；`monitor`/`watch` 只在终端打印/记库，接 Telegram、企业微信等通知渠道留给使用者（`watch_loop(notify=...)` 已预留回调）。
- UI 为服务端渲染 + 极少原生 JS，无前端构建、无外部资源；图表为内联 SVG，不做交互缩放。

**旧版 `watch`** 的状态是 JSON 文件（`data/radar-state.json`），与 SQLite 的 `monitor` 是两套去重；删除状态文件会重新报警。

---

## 20. 免责声明

本项目的全部分析基于公开链上与公开市场数据，输出的是**统计异常与时间相关性**，不是内幕交易、市场操纵、欺诈或任何地址真实身份的法律认定，也不构成投资建议。任何告警都需要人工回到原始交易哈希、市场规则与公开信息核实。
