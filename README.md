# Polymarket Radar

从 Polymarket 公开成交中发现异常钱包，追踪资金路径，将建仓时间与公告、争议和结算记录对齐。每份案卷同时列出支持与削弱判断的证据。项目只读，无需私钥，没有下单功能。

**研究结论**　截至本次归档，尚无策略通过每笔等额净收益率稳定超过 40% 的验证。异常分用于排查线索，不能解释为知情概率或胜率。历史模拟无法保证未来收益。

## 本地快速开始

使用 Python 3.11 或更高版本，在项目根目录执行。Radar 核心功能、随包样本回放和测试均使用标准库。FinHot 为独立的 A 股研究子项目，使用方法见下半部分。

```bash
# 将 NVIDIA 与 UMA 两个离线案例写入本地数据库
python -m polymarket_radar case all --db data/radar.db --quiet

# 打开只读工作台，在浏览器访问终端显示的本地地址
python -m polymarket_radar serve --db data/radar.db
```

如需在线取证，退出上面的服务后执行 `python -m polymarket_radar serve --allow-scan`。只在本机使用，工作台没有账户鉴权。运行 `python -m polymarket_radar --help` 可以查看所有子命令。

## 功能与研究记录

| 用途 | 入口 |
|---|---|
| 从告警生成案卷，分析任意钱包、共同资金来源和 UMA 争议时间 | [取证与历史回放](docs/research.md) |
| 复盘 NVIDIA 和 UMA 两个原始案例 | [基线说明](docs/polymarket-radar.md) · [公开快照](data/cases/) · [案卷](reports/polymarket-radar/) |
| 比较协同建仓、跨候选下注、投票、提案与公告前后的交易 | [模式分析](docs/patterns.md) · [初期跟单实验](docs/signal-study.md) |
| 区分异常程度、信息优势和可交易性，按订单簿深度模拟成交 | [盘口复盘](docs/radar-depth.md) · [逐笔账本](study/radar-ledger.csv) |
| 检查 780 条去重信号与两段样本外结果 | [校准研究](docs/radar-validation.md) · [信号表](study/validation/radar-signals.csv) |
| 复核跨事件钱包、资金来源、卖盘补回与 UMA 争议 | [策略复核](docs/radar-edge.md) · [方法与来源](study/edge/research.md) |
| 对比互斥结果组合与相对价格策略 | [NR27 实验](study/edge/NR27/README.md) · [协议](study/edge/NR27/protocol.json) · [逐笔账本](study/edge/NR27/ledger.csv) |

## 离线验证

```bash
# 校验研究文件，运行主项目及 NR27 测试
python tools/verify_release.py

# 加入各阶段离线复算，在临时副本中核对结果
python tools/verify_release.py --replay
```

[复现指南与数据许可](docs/research-release.md)列出了分步命令、覆盖范围与依赖。源码使用 [MIT 许可](LICENSE)。第三方数据适用各自许可，其中 PendulumFlow 盘口切片采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅限署名非商业使用。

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

FinHot 的测试位于 `tests/test_core.py`。在仓库根目录运行 `python tools/verify_release.py` 可同时检查 Radar、FinHot 和 NR27。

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
