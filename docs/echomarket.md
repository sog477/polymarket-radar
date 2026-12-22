# EchoMarket · 消息溯源

EchoMarket 检查一条消息所依赖的证据。它按时间连接成交、帖子、报道、原始材料和平台通知。用户可以只看原始材料，逐条核对哪些事实仍有独立证据支持。系统没有下单功能，也不判断某个地址或作者是否在操纵舆论。

## 三分钟体验

下载项目后直接用浏览器打开 [EchoMarket.html](../reports/echomarket/EchoMarket.html)。页面包含归档的真实案例、合成演示和 7 个中文主题搜索案例（新闻、帖子和成交都是公开接口的实时快照，全部材料仍待人工核对）。真实案例展示证据不足的情形，合成演示提供一条完整的模拟传播链。点击图中的圆点或时间线记录，查看原文、先前引用、后续转引、可见成交与钱包。标记重叠时请使用完整时间线。页面中的交易哈希和钱包均可追溯到公开记录，虚构示例的地址除外。查看外部网站需要网络。

要核对或更改材料，请在项目根目录用 Python 3.11+ 启动工作台。

```bash
python -X utf8 -m polymarket_radar serve
```

用终端显示的地址打开 http://127.0.0.1:8765/echo （默认端口 8765 被占用时会自动换端口，以终端打印的 URL 为准）。页面上方有「切换功能 ▾」可回到 Radar 工作台（`/`）；页签栏内置「真实案例」「合成演示」和 7 个「中文搜索 · …」归档快照。只读启动时顶部会出现「只读模式」提示条：仍可浏览这些页签、导入/导出 JSON，在线调查区与 AI 按钮隐藏；要在线调查、做 AI 判读，请按下一节用 `--allow-scan` 重启。

进入合成演示，点选最后一篇报道，选择「核对这条来源」，将其剔除后重新分析。此时应该看不到完整循环（状态从「循环线索」变为「引用已核实」、结论「未观察到完整循环」）。旧版报告仍留在本页，新结果在一个新页签「修订 / <序号>」里（序号按页签位置，`/echo` 上第一次修订通常是「修订 / 10」，离线单文件里是「修订 / 4」）。刷新前请用「保存案卷」下载带逐笔数据的 JSON（修订页签才显示）。「导出 JSON」只含分析结果，不含完整逐笔成交。逐步的网页演示见 [demo-walkthrough.md](demo-walkthrough.md)。

## 调查其他市场

```bash
python -X utf8 -m polymarket_radar serve --allow-scan --db data/radar.db
```

只在本机开放。在自己的浏览器打开 http://127.0.0.1:8765/echo （端口以终端打印为准），粘贴 `https://polymarket.com/event/事件/子市场`，也可填单个市场 slug。事件有多个到期日时先选合约；默认方向是 Yes，不匹配时会提示选择。在「新调查」里可以修改方向和检索词。网页取最多三页成交，**实时调查默认会自动检索**。只查成交时取消自动检索并留空检索词。内置案例和导入快照不默认联网。

- **检索**。向 Polymarket 提交市场标识，向 Google News、Bing News、Hacker News、Reddit 和 FinHOT 订阅发送公开检索词（默认取题目中前五个有效词；中文主题用中文原词，并额外用词表翻出的英文词再查 Google News · 英文（`hl=en-US&gl=US&ceid=US:en`）与 Bing News · 英文；中文 Google News 用 `hl=zh-CN&gl=CN&ceid=CN:zh-Hans`；Google News 查询在不超过 160 字时附加 `after:YYYY-MM-DD before:YYYY-MM-DD` 窗口算子）。事件评论最多取最近 100 条，可能讨论同一事件下的别的期限。评论内的原文链接和回复关系仅作为线索，程序不访问这些外链。新闻订阅每源至多解析 60 条、HN 和 Reddit 各至多 40 条；抓取器对 429/5xx 最多尝试 4 次（间隔 4/8/16 秒），响应超过 2 MB（国家统计局订阅 6 MB）或含 DTD 的订阅直接拒绝。只保留目标合约及方向成交首尾各放宽一天内的自动检索结果，且不超过指定截止时间；窗口内结果还要通过字面筛选（见下）。每个渠道分别记录解析总数、窗口命中、字面保留（核心 + 近似命中）、暂不纳入（仅泛词 / 未命中 / 未出现主题数字 / 只命中部分主题词）、示例和错误；错误、未命中和超限截断分开记，渠道可解析不等于命中。
- **FinHOT**。从 [oliverran/fin_hot 固定版本](https://github.com/oliverran/fin_hot/tree/d73025b6a9b0168f2c7f55ce8401656d48c65120) 选用 9 个 RSS/JSON 配置：[配置和 MIT 授权](../polymarket_radar/echo/finhot_sources.json)。包括证监会、国家统计局、金融监管总局、第一财经、华尔街见闻、中新网、CNBC、雪球、同花顺。按各源间隔在进程内缓存，基于关键词与部分中英文别名筛选；中文主题检索时同样按 `query_match` 分级，7 个案例的 9 条保留中 2 条核心、7 条近似命中（另 917 条暂不纳入）。没有移植上游后台或数据库。财经源无时区时按相应配置或本地 FinHot 的北京时间规则处理，只有日期的记录不推定为零点。
- **复核队列**。优先看疑似报价、转引和带链接的候选。摘录仅来自已取得的标题与摘要，不是全文理解。标出疑似回顾价、其他平台（如 Kalshi）、相似标题、时间不清和可能的原始文件。来源层级不是可信度或独立性结论。信息族谱只按有明确先后的链接展示；两端已核不等于证明读者受其影响。
- **核实**。打开原文核对是否同一合约、同一方向，检查发稿时间和原文引用。社交帖子可用[浏览器扩展](../extension/echomarket/README.md)补录。正文、链接、嵌入截图需要人工确认。即使是转载新闻，也可以同时指向独立材料。删除页面上与消息无关的链接。若原文只提及历史峰值，请标为直接引用并将当时报价留空。
- **保存**。在「新调查」中可载入当前资料，再添加 JSON 来源，或从之前的完整案卷重开。工作台仅在内存中分析，单次请求上限 16 MiB。超过此大小请用命令行。报告中出现「大额买入」可展开前 50 笔，门槛为同秒、同钱包、同哈希买入合计至少 1,000 USDC。该阈值不代表统计异常或操纵行为。

## 发现候选与批量抽样

「发现 24h 异动」从 Gamma 按 24 小时成交量取前三页活跃市场。每个事件只保留一个绝对涨跌最大的有效双向合约，按第一方向的绝对变化（百分点）、成交量排序。网页默认过滤部分体育、天气、币价等题目，可关闭。**不是全市场扫描，也不是循环概率榜。**

```powershell
python -m polymarket_radar echo-scan --pages 5 --comments --out reports/echo/scan-01
```

每页最多 100 条，可设 1–10 页。`--comments` 为可选的额外联网抽样：按排名取至多 200 个事件，每事件只查一页，遇 403/429 或连续五次错误停止。`comments.json` 只保留计数和错误类型，不存用户名和原文。`parsed` 为解析的非空事件评论，`with_url` 为带 http(s) 文本的条数，`with_market_percent` 为前 900 字中同时出现 Polymarket 或「预测市场」和百分数的条数，后两项可重合。它们不是已核实的引用，也不限于异动时段。

[2026-12-20 的一次实测](../reports/echomarket/sample/markets.json) 从 500 条市场记录筛出 175 个不同事件 ID，80 个通过新闻筛选。用[空白标注表](../reports/echomarket/sample/review.csv) 按事件 ID 和合约网址核对，填写复核人、标签、原文链接和理由。建议区分「已核实序列」「有引用但不完整」「原始材料同时出现」「覆盖不足」，不把缺数据视为反例。测查准率需另行独立标注并报告覆盖不足比例。重复扫描会刷新 JSON，但不会覆盖已有人工表，请每次换输出目录。

### 本次实测的覆盖缺口

- [批量评论记录](../reports/echomarket/sample/comments.json) 尝试 26 个事件，19 个网络错误，7 个请求没有解析出非空评论，连续失败后停止。其余 149 个未尝试，不能由此推断讨论热度或循环发生率。
- 另一次单市场实测，中本聪 2026 年到期合约取一页成交，1,000 行中 729 行属于 Yes。14 个渠道中 12 个能解析，Reddit 返回 403，雪球不是可用的订阅。调查时间窗内仅保留 3 条待核事件评论和 2 篇待核新闻，没有已核实的循环。这是实时抽查，不是下方历史案卷。
- Howard Lutnick 去留市场：旧关键词含 as、out，FinHOT 的 CNBC 订阅召回 9 条；同一批材料用新关键词重筛剩 1 条，网址含 Kalshi，程序提示核对其他平台，未计为 Polymarket 直引。这是单例回归检查，不是跨事件准确率。

## 中文主题搜索

中国用户可以直接输入中文主题（网页「中文搜索」页签或命令行 `echo-topics`），不必先知道 Polymarket 的英文题名：

```bash
python -X utf8 -m polymarket_radar echo-topics "英伟达 恢复 中国 AI 芯片 出货"
python -X utf8 -m polymarket_radar echo-topics "黄金 4000 美元" --json
```

1. **分词与词表翻译**：`sources.terms` 按最长别名切分中文（`英伟达恢复中国AI芯片出货` → 英伟达 / 恢复 / 中国 / AI / 芯片 / 出货），`english_query` 用本地固定词表翻译，例如 `1月`→`january`、`俄乌`→`ukraine`、`美国政府`/`停摆`→`shutdown`、`英伟达`→`nvidia`、`四季度`→`q4`。不调用大模型；词表之外的词保留原样记入 `unmapped`，不猜译。词表是一张固定别名表（见 `sources.py` 的 `GROUPS`），除单词外还含多词别名组（`gdp/国内生产总值/gross domestic product`、`q4/fourth quarter/4季度`、`ceasefire/truce/停火/休战`、`rate hike/加息`、`rate cut/降息`、`interest rate/利率`、`chip/semiconductor/芯片/半导体`、`resume/恢复/重启`、`shipment/出货/发货/交付`、`default/违约`、`debt/债务`、`shutdown/政府停摆/美国政府/停摆/government shutdown` 等）；含空格的英文短语接受空格或连字符（`fourth quarter` / `fourth-quarter`），`US` 只匹配大写。另有少量补充词（`暂停`/`停供`→`suspend`、`批准`→`approve`、`出售`→`sell`、`协议`→`deal` 等）。口语、简称、繁体或新词可能翻不出来。
2. **查活跃市场**：把英文词提交 Gamma `/public-search?q=…&limit_per_type=20&events_status=active`，最多看 40 个事件；排除已关闭、`active=false`、`EXCLUDED` 正则命中的赛事/短线类（如 `fed-updown-15m-1`、`exact-score:`、`highest-temperature-`）。
3. **字面筛选事件**：在标题 + slug + 各合约问题（不看长描述）上做 `query_match`。主题词分「具体词」「泛词」（中国、我国、AI、价格、美元、经济、政策、增长等）和「时间词」（月份）；具体主题组至少命中 `min_groups` 个（2 组→2、3–4 组→2、5–6 组→3；只剩一组时 `required=1`）。主题里写了数字（如 `4000`、`2027`）时，事件文本必须出现该数字（`$4,000` 视为 `4000`）。被剔除的事件最多列 6 条到 `near_misses`（如 `未出现数字 4000`、`未命中主题词`），离线页显示为「被字面筛选剔除的近似事件」。返回字段含 `observed_events`、`candidates_total`、`removed{closed,excluded,off_topic,no_market}`、`near_misses`、`note`。
4. **合约选项**：选项问题常只写 “CPI YoY be 3.4%?”，所以把事件标题拼入匹配文本；双向、价格不在 0–1 之间或 slug 不符的选项跳过。按词面命中权重（同一别名组只计一次）降序、24h 成交额降序排序。**排名只是缩小范围的线索，不代表事件真实性、操纵风险或预测准确率。**
5. **读成交并多方检索**：在网页里点一个候选，会调用 `collect.live(slug, outcome, 3)` 取所选方向最多 3 页成交，再用中文原主题做 `sources.enrich`。中文原词查 Google News、Bing News、Hacker News、Reddit、事件评论与 9 个 FinHOT 订阅；若原词含中文且能翻出不同的英文词，追加 Google News · 英文 与 Bing News · 英文，共 16 个渠道。每个渠道统一走 `query_match`：没命中具体主题词的记 `broad`/`none`，主题带数字而条目没出现的记 `missing_number`，命中主题组数 = 具体主题组数 + 命中月份（`required ≥ 2` 时差一个且命中泛词/月份限定词的记 `near` 近似命中），其余不够 `required` 的记 `off_topic`；保留条目按命中组数排序（超出 `required` 加 2）并给最多 3 条示例。近似命中带独立标签、独立筛选项，提示先确认是否同一话题。所有搜到的材料都是待核，仍需打开原文核对合约、方向与时间。
6. **已知边界**：`美国政府 停摆` 只剩 `shutdown` 一个别名组，`required=1`，会把 `Will LIV Golf announce shutdown in 2026?` 这类同词异义事件列为候选，并保留「伊朗全国停摆」「Maryland unemployment system shutdown」「Google's latest service shutdown」「Anna's Archive shutdown」等异义词条；繁体「停擺」与分写的 “shut down” 又会漏命中。`黄金 4000 美元` 保留 27 条高度重复的行情与机构观点，79 条窗口内条目因没写 4000 被计入 `missing_number`，近似事件 `What will Gold (GC) hit__ by end of December?` 与“炼金术”事件被剔除；保留里也有「silver also rises by Rs 4000」这种数字误命中。`中国 GDP 四季度` 从上一版的 1 条旧闻变为 35 条（1 条核心 + 34 条近似），但其中「前三季度 GDP」「人均/城市/中美 GDP 对比」仍需人工确认是否同一话题。保留材料数与独立证据数无关。

7 个真实中文输入（英伟达对华芯片、美联储 1 月利率、中国 GDP 四季度、黄金 4000 美元、OpenAI 违约、俄乌停火、美国政府停摆）的完整实测：输入 → 映射 → 候选与近似事件 → 选定合约 → 逐渠道筛选统计与示例 → 保留待核标题，见 [中文主题搜索：7 个中国用户场景实测](echomarket-cn-cases.md) 与 [cn-cases.json](../reports/echomarket/cn-cases.json)。

### 规则口径变化与旧报告

本轮加入了中文词表与 `echo-topics`，并把「多主题词至少命中 `min_groups` 个具体主题组、数字需出现在合约里、月份只作时间词、`美国` 映射为 `us` 且只匹配大写 `US`」这套字面筛选用于**所有渠道**（包括事件评论和 FinHOT 订阅）。随后又把词表扩成带多词别名组与连字符容错的别名表，追加 Google News · 英文 与 Bing News · 英文 两路检索、Google News 的 `after/before` 窗口算子、数字约束与「近似命中」分级（`near`），抓取器对 429/5xx 退避重试并拒绝超 2 MB（国家统计局订阅 6 MB）或含 DTD 的订阅，并新增 `tools/collect_cn_cases.py --refresh-materials`（保留 `trades`/`topic`，只重抓网页来源）。因此：

- `reports/echomarket/evidence-test.json`、`docs/echomarket-evidence-test.md` 以及 `reports/echomarket/evidence/{satoshi,live-satoshi,lutnick}.report.json` 最初是更早口径下的冻结记录（实时两份采集于 2026-12-20 10:43–10:48 UTC）。2026-12-21 用当前代码对三份原始快照做了一次**离线复算**：只新增 `independence.candidates`（自动候选同事件簇）并更新 `report_sha256`，材料、`channels`、人工分类、状态与所有原有计数不变（逐字段比对结果为「去掉 `candidates` 后与旧报告完全相等」）；Lutnick 案卷仍保留当时的 80 条与旧检索词 `Howard Lutnick out as Secretary`，其 `channels` 也是当时的统计（快照只保存了筛选后的材料，无法从中按新规则重筛，需要重新联网采集）；`evidence/*.index.html` 用当前模板渲染更新后的 `report.json`。旧的、没有 `candidates` 字段的报告在页面上会显示「旧报告没有自动候选同事件簇，请按当前规则重新计算案卷」，其余内容照常渲染。
- 7 个中文案例的候选、报价、成交与 `topic` 元数据是 14:23–14:25 UTC 的一次快照（保存在各案例 `snapshot.json.gz` 的 `topic` 字段，`report.json`、页面与 `cn-cases.json` 都直接读取它，不会在离线重算时被后来的实时行情覆盖）；网页材料与逐渠道统计在 16:24–16:25 UTC 用当前规则联网刷新（`--refresh-materials`，保留 `trades`/`topic`、只重抓 16 个渠道）。`--skip-existing` 完全离线，只按当前规则重算并重写 `report.json` 与 `index.html`，不联网、不改快照。归档 `reports/echomarket/report.json` 与 `echo --case satoshi` 的重算结果逐字节相同（现含 `independence.candidates`，归档材料全部已核，故该层为空）。
- 重新联网采集会得到不同的实时数字；只有 `tools/collect_cn_cases.py --skip-existing` 或 `echo --input <snapshot>` 才是对已有快照的离线复算。没有 `topic.selected` 的旧快照第一次用 `--skip-existing` 时会联网一次查 Gamma 候选并写回快照，之后即可完全离线。

## 命令行与复现

```bash
python -m polymarket_radar echo --case satoshi --out reports/echo/real
python -m polymarket_radar echo --case demo --out reports/echo/demo
python -m polymarket_radar echo --input reports/echo/real/snapshot.json.gz --as-of 2026-12-06T01:29:59Z --out reports/echo/before
python -m polymarket_radar echo --live will-satoshi-move-any-bitcoin-in-2026 --outcome Yes --trade-pages 3 --query "Polymarket Satoshi" --out reports/echo/search
```

`echo --live` 默认查源，传 `--trades-only` 可禁用自动查源（与 `--query` 互斥）。命令行还可用 `--finhot-db 路径` 只读查询本机 FinHot 的最近 5,000 条有网址的记录；网页不接受数据库路径。例：

```powershell
python -m polymarket_radar echo --case satoshi --finhot-db data/finhot.db --out reports/echo/local-news
```

替换为实际存在的数据库路径。数据库内容不会作为检索词上传；匹配到的标题和摘要会进入本地报告及快照，分享前先检查。每次使用新目录，避免覆盖旧报告。输出为交互式 `index.html`、机器可读的 `report.json` 和可复算的 `snapshot.json.gz`。参数 `--sources 文件.json` 可重复追加材料，`--feed 文件.xml` 支持本地 RSS 或 Atom。重新读取快照时不加 `--query` 即可离线复算。截止时间只限制纳入分析的记录，保存的快照仍是完整输入。按发布时刻回放无法复原网页的每次修改，也无法证明采集系统当时已收到信息。

输入为 JSON 或压缩 JSON。以下为虚构的最小结构。更完整的示例可用上述 demo 命令生成。

```json
{
  "title": "演示收购",
  "condition_id": "example",
  "outcome": "Yes",
  "synthetic": true,
  "trades": [
    {"condition_id":"example","outcome":"Yes","timestamp":1796110520,"proxy_wallet":"sample-a","transaction_hash":"tx-a","token_id":"1","side":"BUY","price":0.27,"size":5000}
  ],
  "documents": [
    {"kind":"post","ts":"2026-12-01T07:40:00Z","title":"模拟报价","url":"https://example.org/one","reviewed":true,"direct":true,"quote":27},
    {"kind":"news","ts":"2026-12-01T07:43:00Z","title":"模拟转载","url":"https://example.org/two","reviewed":true,"links":["https://example.org/one"]},
    {"kind":"primary","ts":"2026-12-01T07:50:00Z","title":"模拟公司澄清","url":"https://example.org/three","reviewed":true,"origin":"company-notice-1","relation":"counter"}
  ]
}
```

## 剥离赔率引用后的证据清单

每次分析会在 `report.json` 的 `independence` 字段和网页核查工作区输出逐条分类与理由。已核实的直接报价及经已核实材料链接到它的后续材料归为「已知依赖」；未审核材料、疑似报价或转引、未收录上游、时间顺序不明以及其下游材料归为「待核」。两类均不计作独立证据。明确已知依赖优先于待核；未审核的引用链接不会单独变成已确认依赖。

其余材料只有人工核实、标为 `primary`、填写同源组 `origin` 和立场 `relation`（支持、反证、背景），才作为「候选原始证据」计数；其他为「未归类」。相同同源组只计一次，若同组立场不一致单列为冲突，不同时计入支持和反证。一篇文章同时引用赔率与原始材料时按整篇排除，但已单独收录的原始材料仍可独立评估。时间截断发生在分类前。

**重要边界**：这是案卷内可审计的保守清单，不是自动证明独立性、真实性或事件概率；没有已知引用也可能有隐含依赖，不同来源组也可能共享同一消息源。没有支持材料不等于事件不真实。当前自动提示主要识别 Polymarket、中文“预测市场”、英文 `prediction market(s)` 及邻近百分数；提到其他平台（如 Kalshi）、摘要中没有报价数字或没有显式链接的传播只会列为待核提示，需要人工打开原文补充和核查。只对当前案卷的目标命题与人工标注立场统计，不逐条自动拆解文章中的不同事实主张，也不计算证据权重。

真实快照下的复算结果、检索噪声和口径限制见 [独立证据清单实测](echomarket-evidence-test.md)。

### 自动候选同事件簇（复核辅助，不计入）

人工口径要求逐条核实、标 `primary`、填 `origin` 与 `relation`，因此 7 个中文案例的 522 条自动材料全部停在「待核」，人工计数全为 0。为了让人不必逐条打开 500 多条搜索结果，`independence.candidates` 在**不改动**上述人工计数、`document_counts`、`groups` 与 `documents` 的前提下，对状态为 `uncertain` 的材料另做一层自动整理（模块 `polymarket_radar/echo/clusters.py`，`version: independence-clusters-1`，标题相似度阈值 `0.30`）：

1. **先单列，不参与归并**（按顺序判断）：事件评论/帖子（`kind == "post"` 或来源为 `Polymarket · 事件评论`）→ `comment`；近似命中（`match == "near"`）→ `near`；明确疑似报价或预测市场 → `odds`（已标 `candidate`、标题或摘要提到 Polymarket / Kalshi / PredictIt / Metaculus / Manifold / 预测市场 / 盘口 / 赔率 / 博彩，或 URL 是这些平台，或「placed a $10K bet」「bet against」等下注措辞，或「… by ……?」预测题面式标题）；只剩赔率/概率词 + 百分数、但看不出是市场报价还是机构预测的 → `wording`（如「概率达 65%」「29% chance of default」「odds hit 80%」；`at odds` 习语会先被去掉，单独的 `Shutdown odds shrink` 没有数字则留在池内）。
2. **标题归一化**：NFKC；去掉 ` - `、` | `、`｜`、`丨`、`_` 后的来源后缀、来源名、`[..]`、`^[^：:]{1,10}[：:]` 栏目前缀。
3. **词元与相似度**：小写；去数字千分位逗号；英文去复数 `s`（保留 `ss/us/is`）、去停用词；汉字取二元组并去常见新闻套话（「记者」「报道」「最新」等）；保留两位以上数字。两篇标题的 Jaccard 相似度。
4. **平均连接层次聚类**（不是单链接）：每次合并平均相似度最高的一对簇，簇间相似度按成员数加权更新，簇大小不足 2 的留在 `singletons`。
5. **每组给出复核提示**：`rank / size / documents / sources / source_count / first / first_t / last_t`；`primary` 是可能的一手/官方候选（来源层级 `T0`/`T1`、政府域名 `.gov/.gov.cn/.mil`、或标为 `primary`）；`upstream` 是组内标题/摘要提到的通讯社或大媒体（路透、美联社、法新社、彭博、FT、WSJ、NYT、CNBC、BBC、CNN、卫报、新华社、央视、中新社），`in_group` 标出组内本身就是该媒体的文档（自身来源不算「转引」）。

**实测（2026-12-21 离线重算，7 个中文案例）**：522 条待核 → 单列事件评论 15、近似命中 100、明确疑似报价/预测市场 5（英伟达两条 Quiver 下注/题面、美联储两条 Polymarket 82.5%、停摆一条 Bing 中文 Kalshi 26% / Polymarket 23%）、疑似概率措辞 9（美联储 5、黄金 3 条道富 65% 概率、OpenAI 1 条 CDS 29%）；393 条入池 → **50 个候选同事件簇，覆盖 224 条，169 条未成簇**。最大的几簇：英伟达 33 条「暂停向中国交付合规 AI 芯片」（22 个来源标签，组内含 Reuters 原文、3 条提到 Reuters）、7 条「暂停向东南亚四国交付 AI 服务器」（提到 FT）；俄乌 20 条 The Hill「节日停火」、18 条 CNBC（组内含 Reuters）、5 条 TDM、5 条 TDM；美国政府停摆 17 条 PBS、11 条 CNN、9 条中文英为财情、4 条 CBS；其余案例 1–3 簇不等（GDP 案例只有 1 条进入池，0 簇）。6 组内文提到其他媒体，`with_primary` 为 0（唯一命中官方的国家统计局条目是「近似命中」，被先单列）。把阈值从 0.24 扫到 0.36 做了对照，0.30 在「大簇不吞并无关报道」与「同题报道能归到一起」之间最稳。

**边界**：这只是复核顺序的辅助，**不是相关性、立场或独立性判断，不计入任何计数**。同一簇可能是同一报道的多次改写（核实后最多算 1 个来源组）；不同簇也可能共享同一匿名消息源；簇的大小与来源标签数不是独立证据数，更不是概率。页面上这一块单独放在「剥离赔率引用后的证据清单」下方，标题写明「待人工核实，不计入上方证据组」，每个簇带「待人工核实」标签，并列出被单列材料的折叠清单与原因。

## AI 判读（dfmodel，独立一层，不计入人工口径）

人工口径要求逐条核实、标 `primary`、填 `origin` 与 `relation`，7 个中文案例的 522 条自动材料因此全部停在「待核」，人工计数全为 0。为了不再靠人逐条打开 500 多条结果，EchoMarket 增加了一个可选的 **AI 判读层**（模块 `polymarket_radar/echo/ai.py`）：调用本机 magpie 网关的 **dfmodel**，让模型逐条阅读标题、来源、时间、链接、正文或摘要，以及程序给的确定性提示，给出结构化判读。结果写在 `report.json` 的 `ai_review` 字段和网页「AI 判读」区块，**始终是独立一层**：不改 `counts`、`independence`、`documents`，也不改人工计数。

### 怎么用

```bash
# 只判读，不改任何人工字段（结果在 report.json 的 ai_review 与 index.html 的「AI 判读」区块）
python -X utf8 -m polymarket_radar echo --input reports/echomarket/cn-cases/fed-january/snapshot.json.gz --ai --out reports/echo/ai-fed

# 先把 AI 判为可计入的材料写成草稿标注（reviewed_by=ai:<模型>）、重算，再输出
python -X utf8 -m polymarket_radar echo --input reports/echomarket/cn-cases/fed-january/snapshot.json.gz --ai-apply --out reports/echo/ai-fed-applied
```

- 参数：`--ai`（判读）、`--ai-apply`（隐含 `--ai`；把可计入的判定写入快照行 `reviewed_by: "ai:<模型>"`、`kind: "primary"`、`relation`、`origin` 并重算报告）、`--ai-model`（默认 `auto/dfmodel`）、`--ai-base-url`（默认 `http://127.0.0.1:3425/v1`）、`--ai-limit N`（本次最多判读条数，默认全部，按 `review_order` 优先：疑似报价、转引、带链接的候选排前）、`--ai-workers N`（并发，默认 4）、`--ai-no-cache`、`--ai-include-local`。`--ai-model` 等选项必须与 `--ai` 或 `--ai-apply` 一起用。
- 网页：用 `python -X utf8 -m polymarket_radar serve --allow-scan --db data/radar.db` 启动后，在「新调查」勾选「用本机 magpie 网关的 dfmodel 预判读材料」再提交，或在「AI 判读」区块点「让 AI 判读材料」「采纳 AI 判读为草稿标注（非人工）」。离线打开的归档页只读且只显示已有的 AI 判读，不显示按钮。本机 magpie 网关（默认 `http://127.0.0.1:3425/v1`）没开时按钮会显示 `AI 判读失败 · …`，不影响其他功能。
- 环境变量（见 `.env.example`）：`ECHO_AI_BASE_URL`、`ECHO_AI_MODEL`、`ECHO_AI_API_KEY`（本机 magpie 无需 Key）、`ECHO_AI_TIMEOUT`（默认 120 秒）、`ECHO_AI_WORKERS`、`ECHO_AI_LIMIT`、`ECHO_AI_CACHE`、`ECHO_AI_NO_CACHE`、`ECHO_AI_INCLUDE_LOCAL`。未设 `ECHO_AI_BASE_URL` 时，如果本机 `ANTHROPIC_BASE_URL` 指向 loopback 网关则用同一网关的 `/v1`，否则用 `http://127.0.0.1:3425/v1`；如果地址等于 `QODER_BASE_URL` 则自动回退模型名 `dfmodel` 与 `QODER_API_KEY`。
- 接口：OpenAI 兼容 `POST /v1/chat/completions`，`temperature: 0`，`tools=[submit_verdict]` 强制工具调用（`auto/dfmodel` 不遵守 `response_format`）；网关返回 400/404/422 或无法解析时自动退回普通 JSON 请求一次；429/5xx/网络错误最多重试一次。API Key 只放在请求头，错误信息里会脱敏；`ai_review` 里不保存 Key。

### 每条判读的字段

`ai_review.documents[]` 按 `review_order` 排列，字段：`id`（与 `report.json` 的 `documents[].id` 一致）、`relevant`（`same_event` / `related` / `other` / `unclear`）、`is_quote`（是否给出或引用市场赔率、盘口、胜率、押注或隐含概率）、`stance`（`support` / `counter` / `context` / `unknown`）、`origin`（模型给出的最终出处短名）、`origin_named`（模型是否真的给出了出处；`false` 表示 `origin` 只是回退成发布方域名，该条不按一手计）、`kind`（**由程序判定，不是模型给的**，见下）、`quote_value`（对应方向的市场报价 0–100 或 null）、`evidence`（从标题或摘要里**逐字**比对成功的片段，未通过则为空字符串）、`evidence_said`（模型原句，仅在没通过逐字比对时给出）、`evidence_verified`、`reason`（模型理由，截断到 240 字）、`confidence`（0–1）、`cached`、`returned_model`、`usage`；失败条目为 `id`、`failed: true`、`error`。

模型只返回 8 个字段（`relevant`、`is_quote`、`stance`、`origin`、`quote_value`、`evidence`、`reason`、`confidence`），`kind` 由程序按确定性规则算出来，模型自己写的 `kind`（如果有）被忽略：
- `comment`：帖子（`kind` 为 `post`）或来源以 `Polymarket · 事件评论` 开头的材料；
- `notice`：平台通知（`kind` 为 `notice`）；
- `primary`（一手）：人工已核实并标为一手的行（`reviewed_by` 不以 `ai:` 开头）、官方/政府源（`infer_tier` 为 `T0`/`T1`，或链接域名以 `.gov` / `.gov.cn` / `.mil` 结尾），或者**模型明确给出的 `origin` 就是这篇材料的发布方**（发布方取 Bing 跳转解码后的真实域名、Google News 用来源字段、否则用链接域名；比较时忽略大小写、`www.`、常见域名后缀、词序、标点、通用公司词（Financial Group 等），并有一张常见中英文媒体别名表，如 `finance.yahoo.com` 与 `Yahoo Finance`、`thenationalnews` 与 `The National`、`金十数据` 与 `jin10`、`e南洋` 与 `enanyang`、`ebc` 与 `EBC Financial Group` 视为同一家）；
- `relay`（转述）：其余情况——包括模型写的出处是别家（如「据 Reuters 报道」的转载），以及模型没给出可用出处、`origin` 只是回退成发布方域名（`origin_named: false`）的材料。未人工核实的行仅把 `kind` 填成 `primary` 不算一手。

程序不信任模型输出的类型和枚举：非法值会回退（`relevant` → `unclear`，`stance` → `unknown`，越界的数字 → null）；`origin` 去掉括号说明、统一小写、去 `www.` 与常见域名后缀，若模型写了抓取渠道名（Bing News、Google News 等）或把文章讨论的平台名（Polymarket 等）当发布方，则改用真实发布域名并记 `origin_named: false`（Bing News 的 `url=` 查询参数会解码出原始地址并展示给模型）；`evidence` 必须是标题或摘要中的真实子串（忽略空白与全半角标点），模型改写或编造的引文不会被当作已核实。

### AI 口径与人工口径的关系

- AI 层的 `group_counts` / `groups` 只统计**同时满足** `is_quote == false`、`relevant == "same_event"`、程序判 `kind == "primary"`（发布方即模型给出的出处，或官方源；`origin_named` 为真）、`stance ∈ {support, counter, context}`、`origin` 非空的条目；按 `origin` 去重分组，同组立场不一致记为 `conflict`。其余条目计入 `unclassified`。`_summary` 与 `apply_verdicts` 用同一条 `_kind` 规则对每条重新判定，两处口径始终一致。
- `counts` 另给出：`documents / selected / judged / failed / skipped / skipped_local / cached / quotes / same_event / related / other / unclear / eligible / unclassified / primary / evidence_verified / evidence_unverified`；`usage` 只累计实际请求（缓存命中不计），`elapsed_s` 为墙钟用时。
- 不加 `--ai-apply` 时，AI 判读只是参考，`counts`、`independence` 与人工层完全不变。加 `--ai-apply` 后，只有 AI 判为可计入的未核实行会被写成 `reviewed_by: "ai:<模型>"` 的草稿标注并进入 `independence` 的「候选原始证据」；**人工核实过的行（没有 `ai:` 前缀）永远不会被覆盖**；重跑时不再符合的行会撤销旧的 AI 标注，判读失败或本次没选到的行保留旧标注。只要报告里有 `ai:` 标注，`independence.caveat` 会追加「本清单含 N 条 AI 判读（reviewed_by 以 ai: 开头），不是人工核实，请抽查原文后再引用。」；没有 AI 标注时这一句不出现，旧报告字节不变。
- 从本机 FinHot 数据库读到的材料带 `local: true`；**默认不发送给模型**（`skipped_local` 会列出条数），只有显式 `--ai-include-local` 或网页对应选项才会发送。命令行 `--finhot-db` 的材料同理。
- 缓存默认写在 `reports/echo/ai-cache.json`（忽略目录），键包含 `VERSION`、`PROMPT_VERSION`、`base_url`、`model`、系统提示词与完整用户提示词；换模型或改提示词即失效。`--ai-no-cache` 不读也不写。

### 边界

AI 判读**不是人工核实**，不证明独立性、真实性或事件概率，也不计入上方人工计数。模型只读标题与摘要，不访问原文链接；很多材料只有标题和来源名，同一篇报道的多次改写可能被分到不同 `origin`；模型会误判、漏判或被措辞误导（实测中初版曾把「80% Odds of a January Fed Hike」这类没有 Polymarket 字样的市场赔率判成非报价，也把抓取渠道 Bing News 当成发布方）。引文已与标题/摘要逐字比对，但原文未访问。要计入正式证据，仍须打开原文人工核对。

### 真实案例实测（2026-12-21，本机 magpie `auto/dfmodel`）

- **美联储 1 月加息案例**（`fed-january`，31 条未核材料，提示词 `echo-ai-4`，`ai-review-4`）：约 55 秒，31/31 成功、0 失败；7 条判为报价引用（含「80% Odds」「Odds Hit 82%」「85% Odds」「Polymarket Bettors … 82.5%」等），同事件 16、相关 11、无关 4、信息不足 0；引文 31/31 逐字比对通过；程序判一手 24 条、`relay` 7 条；其中同时满足同事件、非报价、一手、有立场与来源组的有 6 条 → **AI 可计入来源组 5 个（支持 0 / 反证 0 / 背景 4 / 冲突 1）**，未归类 18。背景组是 Admirals（FOMC 纪要前瞻）、富途牛牛、金十数据、腾讯新闻（`news.qq`）的「一周展望」；冲突组是 CryptoRank 的两条（一条把官员表态判为支持、一条判为背景，同组立场不一致）。报价引用里 FinanceFeeds 的两条因为模型没给出可用出处、`origin` 只是回退成发布方域名（`origin_named: false`）按 `relay` 计、不进组；模型把出处写成别家（如 Goldman Sachs → 发布方 Crypto Briefing、`fx168` → 发布方搜狐、`x` → 发布方 Digg、`nyfed` → 发布方 Crypto Briefing）的条目同样按 `relay` 计；也有同一家没对上的（`abcnews.go` 对 Google News 来源字段里带副标题的「ABC News - Breaking News…」），它本来就是 `related`，不影响来源组。
- **英伟达对华芯片案例**（`nvidia-china`，103 条未核材料，提示词 `echo-ai-4`，`ai-review-4`）：约 177 秒，103/103 成功、0 失败；1 条判为报价引用（QuiverQuant，引述交易员押注另一期限，`related`）；同事件 32、相关 66、无关 4、信息不足 1；引文 103/103 逐字比对通过；程序判一手 75 条、`relay` 28 条；其中同时满足同事件、非报价、一手、有立场与来源组的有 26 条 → **AI 可计入来源组 21 个（支持 1 / 反证 18 / 背景 0 / 冲突 2）**，未归类 76。反证 18 组是报道「英伟达暂停对华 AI 芯片出货」的各家自有报道（Reuters、TechCrunch、The Times of India、Decrypt、Detroit News、SCMP、Yahoo Finance 等，`techcrunch`、`finance.yahoo` 各两条同组）；支持 1 组是 SHATTERED；冲突 2 组是 CryptoBriefing（一条支持、一条背景）与 Yahoo（两条反证、一条支持）。模型把出处写成别家（如 `ft` → 发布方 The Defiant / Benzinga、`reuters` → 发布方 CNBC / PrimeXBT / Daily Voice of Asia、`androidheadlines` → 发布方 MSN）的 6 条同事件条目按 `relay` 计、不进组。同一提示词连跑两次，模型给出的 `origin` 写法与 `relevant` 归类会有小幅漂移（尤其是通讯社稿件被模型写成 `reuters` / `ft` 而被程序判为 `relay`，或同一家媒体被写成 `yahoo` 与 `yahoo finance` 两个名字而分成两组），所以这些数字只能看量级，不能当稳定结果引用。
- 更早的提示词版本（`echo-ai-3`，`kind` 由模型自判）在同一批数据上给出 0 个可计入组，数字已作废；缓存键含 `VERSION`/`PROMPT_VERSION`，升版后旧缓存不再命中。更早的提示词版本还曾把 5 条无平台名的「Odds」标题判成非报价、把 `origin` 写成 `bing news`，`echo-ai-3` 已修正。
- 本次实测输出保存在忽略目录 `reports/_preview_check/ai-full-fed-v5/` 与 `reports/_preview_check/ai-full-nvidia-v5/`（各含 `report.json`、`index.html`、`snapshot.json.gz`），没有覆盖或新增归档到 `reports/echomarket/`；归档里的旧报告没有 `ai_review` 字段，页面上会显示「本报告还没有 AI 判读」。

## 检测口径

1. 在单一合约、单一方向内按秒、交易哈希、钱包、代币、方向、数量和价格去重。原始接口缺少逐项成交序号时，完全相同的真实成交也可能合并。只展示买方金额，不将对手方卖出额重复相加。成交均价按份数加权，取所有可见买卖行，与盘口中点和网站显示概率可能不同。首次出现的钱包仅相对本方向的档案。
2. 按 URL 去除追踪参数、片段与重复记录，优先保留人工核实版本，其他同标题记录只作提示。仅当发布顺序可确定时才连接前后引用。已审核链接表示资料依赖，不能证明读者或交易者受到影响。一个来源同时直引和转引时只计一次，归入直接引用。
3. `news` 和 `post` 可引用报价。Polymarket、英文 `prediction market(s)` 或「预测市场」与百分数相距不超过 90 个字符时仅作为候选。链接会传播候选提示。未经复核的候选不会触发循环。经核实的 `primary` 需填写同源组 `origin`，按 support、counter、context 分别统计，分别表示支持、反证、背景。`notice` 记录规则与平台通知。不同网站转载同一原始文件请使用相同来源组。默认最多 500 条材料。
4. 以发布时刻为界，两侧各取 30 分钟，忽略同秒。仅精确到分钟时填 `precision: "minute"`，忽略整分钟。时间窗越出档案或任一侧无成交，不满足循环条件。档案首尾覆盖不保证中间无缺档，各窗口可能重叠，禁止相加解读为新增存款。
5. 第一条直接报价前需出现大额买入，最后 5 分钟均价比此前 25 分钟至少高 5 个百分点。标注的当时报价 `quote` 以 0 至 100 的百分数填写，和最近 5 分钟均价相差须不超过 5 个百分点。后窗内必须有明确转引，买入金额达到前窗 1.5 倍，且均价提高至少 5 个百分点。首次转引后剩余观察时间至少 5 分钟，并相对发布前等长窗口再次满足上述两项变化。
6. 原报价后超过 30 分钟至 90 分钟内有另一条核实过的直接引用，报价提高至少 5 个百分点，并通过同样的临近均价检查。满足序列为 `trace`。若每条序列到再次报价时均已有原始材料或通知，则为 `mixed`。有直接引用但链条不足为 `partial`，无已核实引用为 `insufficient`。当前版本仅筛选所选方向走高的场景，门槛未经大样本校准，不能推断传言真假或交易动机。

### 动态提示和固定判定分开

图表首尾桶可能不完整，故不使用；出现缺桶时重置历史。用此前连续 12–48 个桶的价格变化中位数作基准，当前涨幅超出基准至少 `max(1 个百分点, 3 × 1.4826 × MAD)`，且买入金额至少是历史正中位数的 1.5 倍才提示。MAD 是相对中位数的绝对偏差的中位数。桶宽随案卷长度变化，所以只用于回顾。中本聪档案有 4 处提示、2 条有序引用边，仍然没有完整循环。动态提示不会改变上述固定判定。

## 真实案例与材料边界

[中本聪市场](https://polymarket.com/event/will-satoshi-move-any-bitcoin-in-2026) 的 [30,082 条原始记录](../study/satoshi-fills.json.gz) 覆盖 2026-12-05 10:53:20 至 12-06 05:29:18 UTC。排除 12,621 条另一方向记录及 312 条重复行，剩余 17,149 条 Yes 记录。首笔可见大额买入约 1,359.44 USDC，距离档案开头只有 12 秒，无法断言是行情的起点。

[资料清单](../polymarket_radar/echo/satoshi.json) 有 9 条人工摘编材料。帖子秒数来自公开状态 ID，Arkham 采用可见编辑版本。时间精确到分钟的材料按整分钟排除。报道涵盖 [The Block](https://www.theblock.co/news/ecosystems/2026-12-05-414-million-of-the-earliest-bitcoin-ever-mined-started-moving-for-the-first-time-this-week-450781) 与 [Tape & Odds](https://www.tapeandodds.com/satoshi-bitcoin-moved-odds/)，后者按网页发布时间而非文内报价时间入表。另附 [链上记录](https://mempool.space/tx/31fa458a6a5abf63a74c832ca904f2207a56cfa6fa1c8f73ff486e1f2dd93140)、[Arkham 表态](https://x.com/arkham/status/2129174152028307731)、[预告](https://ruleswatch.com/change/438674)及[正式澄清](https://ruleswatch.com/change/439510)。这批资料不能代表全网首发或完整传播路径。

这笔链上转移能证明资金移动，地址归属还有相反证据。三条行情引用均涉及早先的报价，未发现完整传播循环。窗口中买入增加也可能来自外部新闻、规则变化或流动性变化。

研究背景见 [Ibrahim 与 Zaki 关于预测市场价格异动和新闻引用的预印本](https://arxiv.org/abs/2609.06005)。本工具的时间窗、口径和阈值均为独立的探索性设计。
