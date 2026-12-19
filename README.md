# Polymarket Radar（含 FinHot）

本仓库包含两个互相独立、都只用 Python 标准库的项目：

1. **Polymarket Radar**（`polymarket_radar/`，本仓库主角）—— Polymarket 公开数据上的异常钱包发现与取证报告系统：只读、不下单，两类检测器、钱包画像、链上资金路径、订单流与流动性吸收、事件时间线、正反并列的取证报告、SQLite 存储、本地 Web 工作台。
2. **FinHot**（`finhot/`，较早的项目，保留在本仓库）—— A 股金融事件的“关注度 + 群体态度”评分器。

---

## Polymarket Radar

只读、无第三方依赖。它持续监控 Polymarket 公开成交，用两类检测器发现"像是有信息优势的钱包"（低赔率累积、UMA 争议市场新钱包重注），做钱包画像、链上资金路径追踪、订单流与流动性吸收分析、事件时间线对齐，并输出正反并列的取证报告与本地 Web 工作台。

它复现并工程化了两篇博客里的两个发现（NVIDIA / Jensen Huang 低赔率集中买入；UMA 争议市场新钱包逆向重注），全部基于真实公开数据快照离线回放，`--live` 可重抓。

要求：Python 3.11+。零第三方依赖。

```bash
# 1) 离线回放两篇案例的完整取证报告（不触网），并写入 SQLite
python -m polymarket_radar case all --db data/radar.db --quiet

# 2) 启动本地取证工作台（只读 HTTP，默认 127.0.0.1:8765；被占用会自动换端口，以终端打印的 URL 为准）
python -m polymarket_radar serve --db data/radar.db

# 3) 实时扫一轮：开放中的 UMA 争议市场 + 低赔率累积
python -m polymarket_radar monitor --once --db data/radar.db

# 4) 把两份案例报告导出为 md / txt / json
python -m polymarket_radar export --out-dir reports/polymarket-radar --db data/radar.db

# 5) 测试（131 个，全部离线、确定性、不触网，约 6 秒）
python -m unittest discover -s tests
```

- 完整文档：[docs/polymarket-radar.md](https://github.com/sog477/polymarket-radar/blob/main/docs/polymarket-radar.md)（架构、数据源与接口细节、两类检测器公式、画像/资金/订单流/盈亏/报告、SQLite 表结构、9 个命令、Web 路由、两案例全部实测数字、已知限制、免责声明）
- 两案例导出报告：可直接在 GitHub 上阅读 [reports/polymarket-radar/nvidia.md](https://github.com/sog477/polymarket-radar/blob/main/reports/polymarket-radar/nvidia.md) 与 [reports/polymarket-radar/uma.md](https://github.com/sog477/polymarket-radar/blob/main/reports/polymarket-radar/uma.md)（同目录下另有 `.txt` / `.json`）
- 真实公开数据快照：[data/cases/](https://github.com/sog477/polymarket-radar/tree/main/data/cases)（Data API v2、Gamma、CLOB、Polygon RPC、Relay、Tron、UMA subgraph）

**它不判断内幕交易、不识别真实身份、不下单，也不是投资建议。**

---

# FinHot（同一仓库内的另一个子项目）

FinHot 是一个面向 A 股金融事件的“关注度 + 群体态度”评分器。它把一条事件拆成两个问题：

1. **市场有多关注它？** 信息源覆盖、材料新鲜度、行情确认、人气榜。
2. **谁在用什么态度看它？** 散户、机构、国家/政策、媒体四组，各自给方向分，并标出证据不足。

它适合做每日事件复盘、选题和情绪观察。它**不是**荐股工具，不输出目标价、买卖建议或收益预测。

当前演示报告（虚构公司、虚构行情）：

- [HTML 看板](reports/demo-latest.html)
- [Markdown 报告](reports/demo-latest.md)

> 演示数据只用于验证评分链路，不代表任何真实标的或真实事件。

---

## 1. 快速开始

要求：Python 3.10+。离线演示**不需要安装任何第三方包**。

```bash
python -m finhot.cli demo
```

默认同时生成 Markdown 和 HTML，输出到 `reports/`。直接打开：

```text
reports/demo-latest.html
```

常用变体：

```bash
python -m finhot.cli demo --format md
python -m finhot.cli demo --format html
python -m finhot.cli demo --keep
```

`--keep` 保留已有演示数据库，不清库；重复运行会按内容哈希去重。

---

## 2. 给一条自己的材料打分

```bash
python -m finhot.cli add --title "示例智造(999002)签订5.2亿元设备合同" --content "示例智造公告，公司与某能源集团签订设备采购合同，合同金额5.2亿元，约占2025年营收32%。" --source 巨潮资讯 --tier T0 --group company --no-market
```

参数：

| 参数 | 说明 |
|---|---|
| `--tier` | `T0` 法定披露、`T1` 官方、`T1.5` 财经快讯、`T2` 研报/海外、`T3` 社区 |
| `--group` | `retail` / `institution` / `state` / `media` / `company`；不填则按来源推断 |
| `--published-at` | ISO 时间；不填则用当前时间 |
| `--no-market` | 不拉行情，只评信息面；没有安装 AkShare 时建议加 |
| `--no-llm` | 强制使用规则分析 |

生成后可以重新出报告，不重新分析：

```bash
python -m finhot.cli report --db data/finhot.db --format both
```

查看事件列表和单个事件：

```bash
python -m finhot.cli events --db data/finhot.db
python -m finhot.cli show evt_xxxxxxxx --db data/finhot.db
python -m finhot.cli show evt_xxxxxxxx --db data/finhot.db --json
```

---

## 3. 实盘采集

实盘适配器使用 AkShare。建议在项目内建虚拟环境，避免污染现有 Python：

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[live]"
.venv/Scripts/python.exe -m finhot.cli run --limit 60
```

采集源：

| 代码 | 来源 | 层级 | 默认群体 |
|---|---|---|---|
| `cls` | 财联社快讯 | T1.5 | 媒体 |
| `em` | 东方财富快讯 | T1.5 | 媒体 |
| `ths` | 同花顺快讯 | T1.5 | 媒体 |
| `sina` | 新浪财经快讯 | T1.5 | 媒体 |
| `notice` | 巨潮资讯公告 | T0 | 公司（只作事实，不打态度） |
| `cctv` | 新闻联播 | T1 | 国家/政策 |

只采某几个源：

```bash
.venv/Scripts/python.exe -m finhot.cli run --source cls,notice,cctv --limit 40
```

实盘模式会尝试读取股票日线、资金流、人气榜、涨停池、龙虎榜、行业板块等行情字段。**每个字段独立容错**：取不到就留空，评分层按可用字段重新归一化，并把警告写进报告，不会把缺失值当成 0。

> AkShare 的上游接口和字段名可能随版本变化。若某个字段缺失，先看报告中的“警告/错误”，再调整 `finhot/sources.py` 或 `finhot/market.py` 的列名映射。

---

## 4. 配置 LLM（可选）

不配置也能跑：默认规则分析器完全离线。配置后，用 OpenAI 兼容接口做事件识别、摘要、事实抽取和群体态度判断。

```bash
copy .env.example .env
```

编辑 `.env`：

```dotenv
FINHOT_LLM_BASE_URL=https://api.deepseek.com/v1
FINHOT_LLM_API_KEY=sk-你的key
FINHOT_LLM_MODEL=deepseek-chat
```

常见兼容地址：

| 服务 | Base URL | 模型示例 |
|---|---|---|
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| Kimi | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |

安全约定：

- `.env` 已在 `.gitignore` 中忽略；不要把 Key 写进 README、报告或提交记录。
- LLM 输出必须通过“原文引文校验”：事实和态度引文不能是来源原文的子串时，会被丢弃或降权。
- LLM 调用失败会自动回退规则分析，报告里会标明回退状态。
- 没有配置 Key 时，`run` 自动使用规则分析；`demo --llm` 才会强制尝试 LLM。

---

## 5. 分数怎么读

每条事件包含：

- **关注度 0–100**：信息广度、材料数量、新鲜度、行情确认、人气榜的加权分。缺失字段会重新归一化，并降低置信度。
- **四组态度 −1…+1**：负数偏空、正数偏多；`—` 表示没有足够证据，**不是 0，也不是中性**。
- **分歧度 0–100**：群体之间越不一致越高；只有一组有证据时显示“无法判断”。
- **情绪烈度 0–100**：散户走极端、群体分歧、换手、热榜、涨停等共同构成。
- **阶段**：首发 / 发酵 / 高潮 / 退潮 / 平稳 / 信号不足。阶段只描述注意力生命周期，不区分利好利空。
- **置信度 0–1**：信源覆盖、行情深度、群体覆盖、引文质量、分析器质量的合成。

一个实用的读法：

1. 先看**阶段**：首发和发酵是信息扩散期，高潮要警惕拥挤，退潮要警惕“故事结束”。
2. 再看**分歧度**：机构和国家同向、散户反向，往往比单一情绪分更有信息量。
3. 最后看**关注度**：高关注只是“被看见”，不是“值得买”。关注度低但国家/机构态度强，可能是尚未扩散的线索。

详细公式见 [评分模型](docs/评分模型.md)，信源与证据口径见 [信源与态度证据](docs/信源与态度证据.md)。

---

## 6. 项目结构

```text
finhot/
  sources.py          财经快讯/公告/新闻联播采集与预筛
  analyze/
    heuristic.py      离线规则分析器
    llm.py            OpenAI 兼容接口 + 引文校验 + 回退
    prompts.py        反幻觉提示词
  cluster.py          72 小时事件归并、金额签名防误并
  market.py           行情/资金流/热榜/龙虎榜适配器
  scoring/
    attention.py      关注度
    attitude.py       群体态度、分歧度、烈度、告警
    stage.py          发酵阶段
    aggregate.py      事件级合成与置信度
  report/
    builder.py        报告数据整理
    markdown.py       Markdown 渲染
    html.py           自包含 HTML 看板
  db.py               SQLite 持久化
  pipeline.py         demo / live / adhoc 三条链路
  cli.py              命令行入口
```

SQLite 表：`documents`、`events`、`evidence`、`market_snapshots`、`scores`、`runs`。每篇材料按内容哈希去重；事件按最早材料锚定 ID，后续新增报道不会改变事件身份。

---

## 7. 测试

```bash
python -m unittest discover -s tests -v
```

覆盖：

- 关注度缺失行情时的重新归一化与告警；
- 行情确认的单调性、部分字段缺失不填 0；
- 群体态度聚合、缺失群体、分歧度、资金流代理；
- 同一合同归并、不同金额/不同主体/超 72 小时不误并；
- 事件 ID 稳定性；
- 引文校验、NaN 处理；
- demo 端到端、HTML 转义、单条材料回退；
- LLM 兼容接口在不支持 `response_format` 时的重试。

FinHot 本体的测试（`tests/test_core.py`）全部通过；全仓库当前共 131 个测试（FinHot 26 个 + Polymarket Radar 105 个），`python -m unittest discover -s tests` 一次跑完。

---

## 8. 设计取舍

### 从 AIHOT-A-Share 借鉴的

- 信源分层：T0 法定披露、T1 官方、T1.5 快讯、T2 研报/海外、T3 社区。
- 反幻觉纪律：事实必须有原文，区分确认事实、预期、推断和未知。
- 热度衰减：短窗口、半衰期、独立信源组，不让同一篇通稿刷高热度。
- 选题判断：实质、增量、可信、共鸣、可行动。

### 没有照搬的

- 没有复制 AIHOT 的名称、Logo、品牌或整段代码。
- 没有把股吧/雪球热帖当成事实或“市场强度”。
- 没有做买卖建议、目标价、收益预测。
- 没有把“讨论很多”直接等同于“情绪很热”：讨论热度、行情确认、群体态度是三件事。

### FinHot 新增的

- 把事件拆成“关注度”和“四组态度”，分别解释。
- 用可追溯证据链支撑每个群体分数：文本引文 + 资金行为代理。
- 缺失群体显示“—”，缺失行情自动降级，不伪造中性。
- 事件归并加入金额签名，避免同一公司的不同合同被硬并。
- 同时输出 Markdown 和自包含 HTML，离线可读。

---

## 9. 边界与风险

- 信源覆盖不等于全网人数；快讯和研报只代表被采集到的部分。
- T3 社区可能有水军、机器人、反串和噪声；它只作为“散户文本证据”的一种，且权重最低。
- 小单/大单是**行为代理**，不是真实散户/机构席位；龙虎榜和融资余额也有口径限制。
- 事件主体映射依赖名称/代码识别，未映射的事件可能只有题材分。
- 规则分析器是离线兜底，语义理解有限；LLM 也可能误读措辞。所有分数都应回到证据链核对。
- 当前没有历史回测，不能据此声称评分具有预测能力。

**本工具只用于研究和信息整理，不构成任何投资建议。**
