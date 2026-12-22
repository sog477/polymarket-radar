# 中文主题搜索：7 个中国用户场景实测

**这次回答什么**　一个中国用户输入中文主题后，能不能先找到对应的 Polymarket 合约，再看到「一搜弹出一堆消息」里哪些只是噪声、哪些只是近似命中、哪些值得打开原文核对？本轮用 7 个真实中文输入跑完整条路径：中文分词 → 本地词表翻成英文 → Gamma 公开搜索活跃事件 → 字面筛选（剔除统计与近似事件）→ 选手合约 → 读取公开成交 → 多源公开检索（中文原词 + 词表英文词，共 16 个渠道）→ 逐渠道字面筛选与「近似命中」分级 → 生成离线报告。所有数字来自 2026-12-20：价格、成交、候选排名是 14:23–14:25 UTC 的实时公开接口采集值，网页材料与渠道统计在 16:24–16:25 UTC 用当前规则联网刷新（`--refresh-materials`）。这是一次产品流程演示，不是准确率、漏检率或泛化评估。

## 先看结果

- 7 个输入全部被词表完整翻译（`unmapped` 为空），都找到至少 1 个候选事件并选中了具体合约。
- 每次活动都同时向 16 个渠道发检索：事件评论、Google News（中文 locale）、Bing News、Hacker News、Reddit、9 个 FinHOT 订阅（证监会、统计局、金融监管总局、第一财经、华尔街见闻、中新网、CNBC、雪球、同花顺），以及只对中文主题追加的 Google News · 英文 与 Bing News · 英文。16 个渠道中 14 个没有报错（其中 Hacker News 7 次都是 0 条），Reddit 7 次全部 403、雪球 7 次全部因 DTD 被拒。
- 自动检索到的 **522 条保留材料（新闻 507、事件评论 15；核心命中 416、近似命中 106）全部标为待核**。`status` 全为 `insufficient`，独立证据清单的支持 / 反证 / 背景 / 冲突全部为 0——这只说明还没有人逐条打开原文核实，不代表事件没有证据。
- 为了让 522 条不只是「一长串待核」，本轮新增**自动候选同事件簇**（`independence.candidates`，复核辅助，不计入证据）：522 条待核先单列事件评论 15、近似命中 100、明确疑似报价/预测市场 5（英伟达 2 条下注/题面、美联储 2 条 Polymarket 82.5%、停摆 1 条 Kalshi/Polymarket）、疑似概率措辞 9（美联储 5、黄金 3、OpenAI 1）；其余 393 条按标题平均连接聚类（阈值 0.30）得到 **50 个候选同事件簇，覆盖 224 条，169 条未成簇**。最大的簇：英伟达 33 条「暂停向中国交付合规 AI 芯片」（22 个来源标签，组内含 Reuters 原文并提到 Reuters）、7 条「暂停向东南亚四国交付 AI 服务器」；俄乌 20 条 The Hill「节日停火」、18 条 CNBC（组内含 Reuters）；美国政府停摆 17 条 PBS、11 条 CNN、9 条中文英为财情。6 组内文提到其他媒体，0 组命中官方/一手候选（唯一命中的国家统计局条目是近似命中，被先单列）。这些数字只缩小复核范围，不是独立证据数，也不代表立场。
- 噪声确实存在，但能被分开计量：7 个案例合计窗口内 **1,787** 条，暂不纳入 **1,265** 条（只含泛词 195、未命中 882、未出现主题数字 79、只命中部分主题词 109）；保留的 522 条里 106 条只是「近似命中」，页面用独立标签和筛选项与核心命中分开。例如「英伟达 恢复 中国 AI 芯片 出货」的 Google News 窗口内 55 条，36 条保留（核心 26、近似 10），19 条暂不纳入（仅泛词 4、未命中 2、只命中部分主题词 13）；「黄金 4000 美元」保留 27 条行情与机构预测，另有 79 条窗口内条目因标题没出现 4000 被暂不纳入。
- 上一版只保留 1 条旧闻的「中国 GDP 四季度」，现在保留 **35 条**：1 条核心命中 + 34 条近似命中，包括国家统计局《2026年三季度国内生产总值初步核算结果》、中新网《韩文秀：我国GDP规模和人均水平将迈上新台阶 实现新突破》、毕马威《中国经济观察》报道、渣打 Q4 风险评论、China Daily / TV BRICS 的前三季度数据等。它们都标有「近似命中」或「检查是否为原始文件」，仍需逐条打开核对，但不再只剩 1 条 10 月的旧闻。
- 也暴露了字面筛选的真实边界：「美国政府 停摆」只翻成 `shutdown`，把一个高尔夫赛事 `Will LIV Golf announce shutdown in 2026?` 误列为候选，还把「伊朗全国停摆」「Maryland unemployment system shutdown」「Google's latest service shutdown」「Anna's Archive shutdown」等异义词条保留；「黄金 4000 美元」把 `What will Gold (GC) hit__ by end of December?` 等近似事件剔除并列在页面上，却保留了「silver also rises by Rs 4000」这种数字误命中。

在线工作台里进入 http://127.0.0.1:8765/echo 的「中文搜索」页签即可体验同一流程；离线可先打开 [EchoMarket.html](../reports/echomarket/EchoMarket.html) 后点 7 个「中文搜索 · …」标签，或直接打开下面每个案例的单页。机器可读汇总在 [cn-cases.json](../reports/echomarket/cn-cases.json)。

## 7 个案例总表

| 用户输入（场景） | 词表映射 → 英文检索 | 活跃事件 / 保留 / 排除 | 选中合约（方向 @ 价格 · 24h 成交） | 成交（保留 / 原始） | 待核材料（核心 + 近似） | 独立证据组（支持/反证/背景/冲突） | 自动候选同事件簇（簇 / 覆盖 / 单列 / 未成簇） |
|---|---|---:|---|---:|---:|---|---|
| 英伟达 恢复 中国 AI 芯片 出货（AI 芯片与中美科技博弈） | 英伟达→nvidia、恢复→resume、中国→china、AI→ai、芯片→chip、出货→shipment → `nvidia resume china ai chip shipment` | 1 / 1 / 0 | Will NVIDIA resume China AI chip shipments by December 31, 2027? · Yes 51.5¢（+9.0pp）· $700.70 · [单页](../reports/echomarket/cn-cases/nvidia-china/index.html) | 466 / 948，1 页末页 | 103（新闻；86 + 17） | 0 / 0 / 0 / 0 | 8 / 52 / 近似 17、报价 2 / 32 |
| 美联储 1月 利率 决议（2027 年 1 月是否加息） | 1 月→january、美联储→fed、利率→interest rate、决议→decision → `january fed interest rate decision` | 1 / 1 / 0 | Will the Fed increase interest rates by 25 bps after the January 2027 meeting? · Yes 84.5¢（+2.0pp）· $141,509.54 · [单页](../reports/echomarket/cn-cases/fed-january/index.html) | 1,709 / 2,942，3 页截断 | 31（新闻；31 + 0） | 0 / 0 / 0 / 0 | 3 / 8 / 报价 2、措辞 5 / 16 |
| 中国 GDP 四季度（2026 Q4 增速区间） | 中国→china、GDP→gdp、四季度→q4 → `china gdp q4` | 1 / 1 / 0 | Will China GDP growth in Q4 2026 be between 4.3% and 4.6%? · Yes 73.5¢（+8.0pp）· $999.86 · [单页](../reports/echomarket/cn-cases/china-gdp-q4/index.html) | 717 / 1,563，2 页末页 | 35（新闻；1 + 34） | 0 / 0 / 0 / 0 | 0 / 0 / 近似 34 / 1 |
| 黄金 4000 美元（12 月金价是否触及 4000） | 黄金→gold、美元→dollar、4000→4000 → `gold dollar 4000` | 20 / 2 / 18（赛事/短线 16、字面不符 2） | Will Gold (XAUUSD) hit (HIGH) $4,000 in December? · Yes 6.5¢（−1.5pp）· $58.01 · [单页](../reports/echomarket/cn-cases/gold-4000/index.html) | 174 / 407，1 页末页 | 27（新闻；27 + 0） | 0 / 0 / 0 / 0 | 3 / 6 / 措辞 3 / 18 |
| OpenAI 违约 AI 债务（AI 公司与债务风险） | OpenAI→openai、违约→default、AI→ai、债务→debt → `openai default ai debt` | 1 / 1 / 0 | Will OpenAI default before 2028? · Yes 6.5¢（当日涨跌缺失）· $178.56 · [单页](../reports/echomarket/cn-cases/openai-default/index.html) | 156 / 344，1 页末页 | 40（新闻 37、评论 3；18 + 22） | 0 / 0 / 0 / 0 | 1 / 3 / 评论 3、近似 22、措辞 1 / 11 |
| 俄乌 停火（年底前是否停火） | 俄乌→ukraine、停火→ceasefire → `ukraine ceasefire` | 1 / 1 / 0 | Russia x Ukraine ceasefire by December 31, 2026? · Yes 5.5¢（−0.15pp）· $17,922.56 · [单页](../reports/echomarket/cn-cases/ukraine-ceasefire/index.html) | 1,612 / 2,976，3 页截断 | 147（新闻 140、评论 7；114 + 33） | 0 / 0 / 0 / 0 | 16 / 79 / 评论 7、近似 27 / 34 |
| 美国政府 停摆（美国政治；也用来观察字面误伤） | 美国政府→shutdown、停摆→shutdown → `shutdown` | 5 / 4 / 1（字面不符） | Government shutdown by December 31, 2027? · Yes 55.5¢（−0.5pp）· $1,026.16 · [单页](../reports/echomarket/cn-cases/us-shutdown/index.html) | 557 / 912，1 页末页 | 139（新闻 134、评论 5；139 + 0） | 0 / 0 / 0 / 0 | 19 / 76 / 评论 5、报价 1 / 57 |

价格是 Gamma 合约首方向 Yes 的百分比（¢），涨跌为当日变化（百分点），成交是所选方向可见行数（保留为该方向，原始为接口返回的全部行，含另一方向与其他合约）。这些价格、涨跌与 24h 成交额是 14:23–14:25 UTC 采集当时的值，保存在各案例 `snapshot.json.gz` 的 `topic` 字段里；`cn-cases.json` 与离线重算都读取它，不会随后来的实时行情变化（例如 14:36 UTC 重查时英伟达合约已显示 52.0¢ / +9.5pp / $704.59，本表保留采集值）。「3 页截断」指接口返回满 3 页后停止翻页，后面的成交未取；其余 5 个案例翻到了接口末页。待核材料列括号里是「核心命中 + 近似命中」。最后一列是本轮新增的自动候选同事件簇（复核辅助，不计入证据）：格式为「簇数 / 簇覆盖条数 / 被单列条数与原因 / 未成簇条数」，例如英伟达是 8 个簇覆盖 52 条、17 条近似命中与 2 条明确报价被单列、32 条未成簇；中国 GDP 案例 35 条里 34 条是近似命中，只有 1 条进池，所以 0 簇。

## 中文搜索是怎么做的

1. **分词与翻译**：`sources.terms` 按最长匹配切出中文词（`英伟达恢复中国AI芯片出货` → 英伟达 / 恢复 / 中国 / AI / 芯片 / 出货），`english_query` 用本地固定词表把中文别名映射为英文（`1月`→`january`、`俄乌`→`ukraine`、`美国政府`/`停摆`→`shutdown`、`四季度`→`q4`），不调用大模型。词表之外的中文词保留原样记入 `unmapped`，不猜译。词表是一张固定别名表（`sources.py` 的 `GROUPS`），包含多词别名组（`ceasefire/truce/停火/休战`、`rate hike/加息`、`interest rate/利率`、`gdp/国内生产总值`、`q4/fourth quarter/4季度`、`chip/semiconductor/芯片/半导体`、`resume/恢复/重启`、`shipment/出货/发货/交付`、`default/违约`、`debt/债务`、`shutdown/政府停摆/美国政府/停摆/government shutdown` 等）；含空格的英文短语接受空格或连字符（`fourth quarter` / `fourth-quarter`），`US` 只匹配大写。另有少量补充词（`暂停`/`停供`→`suspend`、`批准`→`approve`、`出售`→`sell`、`协议`→`deal` 等）。
2. **搜索市场**：`echo-topics`（网页里是「搜相关市场」）把英文词提交 Gamma `/public-search?q=…&events_status=active`，最多看 40 个事件；排除已关闭、`active=false`、`EXCLUDED` 正则命中的赛事/短线类（如 `fed-updown-15m-1`、`exact-score:`、`highest-temperature-` 等）。
3. **字面筛选事件**：在标题 + slug + 各合约问题（不看长描述）上做 `query_match`。主题词分「具体词」与「泛词」（中国、我国、AI、价格、美元、经济、政策、增长等）以及「时间词」（月份）。多主题词至少命中 `min_groups` 个具体主题组（2 组→2、3–4 组→2、5–6 组→3；单组或只剩一组时 `required=1`）；主题里写了数字（如 4000、2027）要求事件文本确实出现该数字（`$4,000` 视为 `4000`）。被剔除的事件最多列 6 条到 `near_misses`，带原因，网页显示为「被字面筛选剔除的近似事件」。
4. **选合约排序**：每个事件的合约选项把事件标题一并纳入匹配（系列事件选项常只写 “CPI YoY be 3.4%?”），按词面命中权重（同一别名组只计一次）降序、24h 成交额降序、slug 升序；候选事件按选中合约得分、事件 24h 成交额排序。**候选排名只是缩小范围的线索，不代表真实性、操纵风险或准确率。**
5. **读成交 + 多方检索**：选定合约后取最多 3 页所选方向成交；检索窗口是目标成交首尾各放宽一天。检索同时用中文原词和词表英文词：中文原词查 Google News（`hl=zh-CN&gl=CN&ceid=CN:zh-Hans`）、Bing News、Hacker News、Reddit 和 9 个 FinHOT 订阅，事件评论直接读该事件；若原词含中文且 `english_query` 能给出不同的英文词，再查 Google News · 英文（`hl=en-US&gl=US&ceid=US:en`）与 Bing News · 英文。Google News 的查询在不超过 160 字时附加 `after:YYYY-MM-DD before:YYYY-MM-DD` 限定窗口。抓取器对 429/5xx 最多尝试 4 次（间隔 4/8/16 秒），响应超过 2 MB（国家统计局订阅 6 MB）或含 DTD 的订阅直接拒绝。
6. **逐渠道分拣与近似命中**：每个渠道的窗口内结果做同一套 `query_match`，并给最多 3 条示例：① 没命中任何具体主题词的记 `broad`（只含泛词）或 `none`（未命中）；② 主题带数字但条目没出现数字的记 `missing_number`；③ 命中主题组数 = 具体主题组数 + 命中月份时加 1；若 `required ≥ 2`、命中数刚好差 1 且（查询里有泛词/月份限定词时）至少命中一个限定词，则标为 `near`（近似命中，`match: "near"`）；其余不够 `required` 的记 `off_topic`（只命中部分主题词）。保留条目按「命中组数（超出 `required` 加 2）→ 时间新→原顺序」排序；近似命中在页面上带独立标签、独立筛选项，并提示「先确认是否同一话题」。

## 每个案例看到了什么噪声，怎么被分拣

下表每格是「渠道 解析总数 / 窗口命中 / 字面保留（核心 + 近似） / 暂不纳入（仅泛词、未命中、未出现主题数字、只命中部分主题词）」再加被暂不纳入的示例标题。全部 16 个渠道各自的统计、示例与错误见 [cn-cases.json](../reports/echomarket/cn-cases.json) 的 `channels`（其中 `examples` 是标题字符串；`report.json` 的 `examples` 是 `{title, reason}`）。

### 英伟达 恢复 中国 AI 芯片 出货 → `nvidia resume china ai chip shipment`

| 渠道 | 解析 | 窗口 | 保留（核心+近似） | 暂不纳入 | 说明与示例 |
|---|---:|---:|---:|---:|---|
| Google News（zh-CN） | 55 | 55 | 36（26 + 10） | 19（仅泛词 4、未命中 2、只命中部分主题词 13） | 只命中一个具体主题词的被剔除：《美国芯片出口管制收紧，国产算力加速补位》（只命中 芯片 1/2）、《别把国产芯片的信心，押在黄仁勋的去留上》（只命中 芯片 1/2）；未命中示例《黄仁勋缺席的GTC讲了哪些新故事？》 |
| Bing News | 1 | 1 | 1（1 + 0） | 0 | 保留 |
| Polymarket · 事件评论 | 2 | 2 | 0 | 2（未命中 2） | 两条都与主题无关：“Please help i am down”、“Sending luck to everyone trading this market 🍀…”（未命中主题词） |
| FinHOT 9 订阅 | 238 | 166 | 1（0 + 1） | 165（仅泛词 63、未命中 100、只命中部分主题词 2） | 证监会 13（泛词 11）、统计局 17（泛词 6）、金融监管总局 8、第一财经 8（泛词 3）、华尔街见闻 30（泛词 6）、中新网 30（近似 1、泛词 13、未命中 15、部分 1）、CNBC 30（泛词 12、未命中 17、部分 1）、同花顺 30（泛词 12）；雪球 DTD 不可解析。唯一保留的是中新网《中国科学院院士叶志镇：长三角半导体集群呈“一超多强”格局》（近似命中，12-20 13:17） |
| Google News · 英文 | 60 | 60 | 54（48 + 6） | 6（未命中 3、只命中部分 3） | 示例《Nvidia announces GPU location checks for cloud providers outside the US》（只命中 英伟达 1/2）、《Inspur-linked firms shipped $4 billion in servers to ByteDance after US blacklist…》（未命中） |
| Bing News · 英文 | 12 | 11 | 11（11 + 0） | 0 | 保留 |
| Hacker News / Reddit | 0 / 403 | — | — | — | HN 0 条；Reddit HTTP 403 Blocked |

保留 103 条新闻，主线很清楚：11-24～11-27「英伟达暂停向东南亚四国交付 AI 服务器」（The Defiant、TradingView、e南洋、中国经济网《英伟达：暂停发货！》、观察者网等）；12-01～12-02「特朗普支持英伟达对华售芯」（Crypto Briefing、e南洋）及 Quiver Quantitative 两条（一条报道交易者下注 $10K 赌 6 月 30 日前不恢复，另一条标题直接写 “NVIDIA resumes China AI chip shipments by…?”）；12-10 BBC《Nvidia 恢复黄仁勋执行长职务》与前瞻网《黄仁勋恢复CEO职务》（注意：这里「恢复」指黄仁勋复职，不是恢复对华出货）；12-14～12-17 路透独家《EXCLUSIVE: Nvidia halts China shipments of several AI chips that meet US export rules》（Bing News · 英文 11 条、Reuters、TechCrunch、Yahoo Finance ×5、CoinCodex、The Next Web、sdenews.cn《英伟达通知中国客户暂停交付四款合规AI芯片》等大量同题报道）；12-18～12-19 华为 2027 年 AI 芯片出货目标翻倍（Bing News、BlockBeats、RFI、世界新聞網）。

- 17 条近似命中示例：e南洋《黄仁勋回锅点燃AI股 英伟达股价狂飙31.5%》、The New York Times《Nvidia Halts Sales to Southeast Asia as U.S. Tightens China Restrictions》、KLSE Screener《租给中国就买不到 英伟达GPU祭新门槛》、凤凰网科技/同花顺财经《曝英伟达RTX 3070 Ti显卡进入复产测试阶段》、Notebookcheck CN《…将为中国市场恢复生产》、Crypto Briefing《Nvidia's H200 China export bids list two firms…》、CFR《How China Obtained Export-Controlled AI Chips…》、大紀元《分析：華為擬產200萬顆AI芯片》等。它们只差一个主题词，但「英伟达 + 恢复」也可能是「恢复职务 / 恢复生产（RTX 3070 Ti）」，需要人工确认是否同一话题。
- 10 条被标「相似标题，勿重复计证」，1 条被标「疑似回顾价，不宜作现价」（Bing News《消息人士：华为计划2027年AI芯片出货量翻番…》）。保留的标题方向相反（一边「暂停交付四款 AI 芯片」，一边「华为出货翻倍」），说明「字面命中主题」不等于「支持某个方向」，必须打开原文核对合约与方向。

### 美联储 1月 利率 决议 → `january fed interest rate decision`

- 选中合约：`Will the Fed increase interest rates by 25 bps after the January 2027 meeting?`（Yes 84.5¢，24h 成交 $141,509.54）；事件只有一个候选。31 条保留全部是核心命中，没有近似命中。
- Google News（zh-CN）：解析 55、窗口 52、保留 6、暂不纳入 46（仅泛词 2、未命中 24、只命中部分主题词 20）。被剔除的如财联社《点阵图暗示美联储明年或再加息两次，沃什怎么看？》（只命中 美联储 1/2）、同花顺财经《美联储措辞转软 黄金长线买盘与投机盘分化》（只命中 美联储 1/2）；只含时间词的《美债市场惊现巨额押注：10年期收益率1月跌破4%？》（只含泛词 1月）。保留的 6 条包括金十数据《美联储决议全文：加息25个基点…》、Bing News《美联储明年1月加息概率飙升！…》、CryptoRank、DeFi Rate、Crypto Briefing、TradingView 等。
- Google News · 英文：解析 58、窗口 55、保留 20、暂不纳入 35（仅泛词 4、未命中 14、只命中部分 17）。示例：ABC News《Federal Reserve raises rates again, with 2 more hikes expected in 2027》（只命中 美联储 1/2）、Oklahoma Farm Report 与 Forbes 的利率展望（只命中 利率 1/2）。
- Bing News（中文）：5 / 2 / 保留 2（《美联储明年1月加息概率飙升！黄金3700下方窄幅震荡，今日别忘了PMI》、《一周展望：PCE携GDP数据把脉美联储1月加息，黄金能否在圣诞周“逆袭”？》）；Bing News · 英文：9 / 1 / 保留 1（《Fed Hike in January? Polymarket Bettors Put the Probability at 82.5%》）。
- FinHOT 9 订阅：解析 238、窗口 122、保留 2（均为 CNBC·Finance：《The Fed is rethinking how it signals interest rates. What could replace the ‘dot plot’?》《New York Fed President Williams says AI-driven inflation likely will require higher interest rates》），暂不纳入 120（仅泛词 13、未命中 103、只命中部分主题词 4）；统计局 7 条窗口内全部只含泛词「1月」，同花顺 30 条里 4 条只含泛词、24 条未命中、2 条只命中部分主题词，其余中文订阅 0 保留。事件评论 3 条全在窗口外（窗口 0）。
- 31 条待核材料中，核心叙事是 12 月美联储决议、沃什（Warsh）与威廉姆斯（Williams）的讲话、高盛与市场对 1 月加息的 80–85% 概率定价。其中 2 条（Bing News · 英文与 FinanceFeeds）直接写 Polymarket 82.5% 赔率，被标「核对报价、方向与时点」「核查是否指向同一预测市场」，程序未计入候选报价之外的支持证据；另有 1 组相似标题（金十数据/Bing News 的「一周展望」）。
- 局限示例：保留的 31 条里也有字面命中「利率 + 决议」但讲的是英国央行、欧洲央行、印尼央行的条目（tmgm《英国央行利率决议》《欧洲央行利率决议前》、FXStreet《Indonesian Rupiah moves little ahead of BI interest rate decision》、Equiti Global《Bank of England interest rate decision》），以及讲 12 月决议而不是 1 月的报道（TAPinto《Fed Raises Rate in December》、ABC News《Fed holds interest rates steady in 1st move since Iran war spiked oil prices》）。字面筛选能缩小范围，不能代替人工核对「是不是美联储、是不是 1 月」。

### 中国 GDP 四季度 → `china gdp q4`

- 选中合约：`Will China GDP growth in Q4 2026 be between 4.3% and 4.6%?`（Yes 73.5¢，24h 成交 $999.86）。
- 查询的 3 个词里「中国」是泛词（只作限定词），具体主题组是 `gdp` 与 `q4`，因此 `required=2`：同时写到 GDP 和四季度的才算核心命中；只命中 GDP 或只命中四季度、且带「中国/我国」等限定词的，标为近似命中。结果保留 **35 条（核心 1、近似 34）**。
- Google News（zh-CN）：解析 54、窗口 54、保留 23（1 + 22）、暂不纳入 31（仅泛词 12、未命中 7、只命中部分主题词 12）。唯一核心命中是 21财经《前三季度GDP增长4.6% 四季度经济有望延续改善》（10-20 07:00 UTC）。22 条近似命中包括 Sin Chew《中国三季度GDP按年增4.5% 高于预期》、京报网《前三季度GDP同比增长4.6%，在三大特点中读懂中国经济》、China Daily《China records 4.6% GDP growth in first three quarters of 2026》、新浪网《下周重磅日程：中国GDP、金融街论坛…》、Sohu《2026年中国人均GDP预计为1.55至1.58万美元…》、IndexBox《中国第三季度GDP增长4.5%…》、China Briefing、Moomoo、TV BRICS、BigGo Finance、36Kr、Sohu《出口增长连续超过30%，四季度中国经济有支撑》、腾讯新闻/证券日报《毕马威发布…四季度中国经济观察》、QQ News《高盛看涨中国…》、tmgm 渣打 Q4 评论等。被剔除的示例：《透视“十五五”开局之年中国经济三季报》（只含泛词 中国）、《前三季度GDP增速4.6%，如何完成全年目标？》（只命中 GDP 1/2）。
- Google News · 英文：解析 36、窗口 36、保留 8（0 + 8）、暂不纳入 28（仅泛词 11、未命中 9、只命中部分 8）。8 条全是近似命中：Exchange Rates UK、FourWeekMBA、China Daily、IndexBox、China Briefing、TV BRICS、BigGo Finance 与 FXStreet《China: Growth risks build in Q4 – Standard Chartered》；示例被剔除的《How Did China’s Economy Perform in October 2026?》《China’s Growth Rebounds to 4.5%…》《Why China’s stimulus keeps missing the mark》都只含泛词 中国。
- Bing News · 英文：6 / 2 / 保留 2（均为近似：《China economy misses expectations in weak start to fourth quarter》《China Annual GDP Growth 2026》）；Bing News（中文）0 条；事件评论 0 条；HN 0 条；Reddit 403。
- FinHOT 9 订阅：解析 238、窗口 212、保留 2（均为近似）、暂不纳入 210（仅泛词 56、未命中 153、只命中部分主题词 1）。两条保留是 **国家统计局·数据发布《2026年三季度国内生产总值初步核算结果》**（10-20 01:30，另标「检查是否为原始文件」）与 **中新网·财经《韩文秀：我国GDP规模和人均水平将迈上新台阶 实现新突破》**（12-20 10:44）。证监会 20 条（泛词 16、未命中 4）、金融监管总局 18 条（未命中 18）、第一财经 19 条（泛词 4、未命中 15）、华尔街见闻 30 条（泛词 1、未命中 28、部分 1）、CNBC 30 条（泛词 3、未命中 27）、同花顺 30 条（泛词 9、未命中 21）全部未达门槛；雪球 DTD。
- **启示**：上一版这里只剩 1 条 10 月的旧闻。现在页面给出 35 条分级待核清单：核心 1 条是「前三季度 GDP 4.6%、四季度有望改善」的旧闻；近似 34 条分两类——「前三季度 GDP」是合约所问 Q4 区间的最新官方基数与解读，「四季度展望」是机构对 Q4 的预测（如渣打风险上升、毕马威观察），还有少量人均/城市/中美 GDP 对比只是字面含 GDP 与「中国」。它们都不能直接证明 Q4 落在 4.3%–4.6%，但足以作为人工核对的起点；「近似命中」标签提醒先确认是不是同一话题。

### 黄金 4000 美元 → `gold dollar 4000`

这是「一搜弹出一堆消息」的典型：

- Gamma 活跃事件 20 个：16 个被当作赛事/短线类排除，2 个字面不符，保留 2 个。页面列出的近似事件：
  - `What will Gold (GC) hit__ by end of December?`（未出现数字 4000）
  - `Marathon Fusion's high-rate gold alchemy confirmed by...?`（未出现数字 4000——因为“gold”字面命中但讲的是炼金术，不是金价）
- 保留 2 个候选，选中的是 `Will Gold (XAUUSD) hit (HIGH) $4,000 in December?`（Yes 6.5¢，24h 成交 $58.01，词面命中 黄金/4000/gold）；另一个是 `Will Gold (XAUUSD) hit (HIGH) $4,000 Week of December 21 2026?`（8.5¢）。
- 查询里只有 `gold` 一个具体组（`美元`、`4000` 是泛词/数字），`required=1`，但窗口内条目必须出现数字 4000：Google News（zh-CN）44 / 44 / 保留 13、暂不纳入 31（仅泛词 1、未命中 1、未出现数字 29）；Google News · 英文 60 / 58 / 保留 10、暂不纳入 48（全部未出现数字 4000）；Bing News（中文）11 / 5 / 保留 3、暂不纳入 2（未出现数字）；Bing News · 英文 8 / 1 / 保留 1。
- FinHOT 9 订阅：解析 238、窗口 69、保留 0、暂不纳入 69（全部未命中主题词）；华尔街见闻、中新网、同花顺的 30 条解析记录全部在成交窗口外（窗口 0）；雪球 DTD；事件评论与 HN 0 条；Reddit 403。
- 27 条材料全部是新闻，没有事件评论或原始文件；来源高度集中（金十数据 ×5、Bing News ×3、investingLive ×3、黄金网 ×2、汇通财经 ×2、Cleveland 19 News ×2，其余各 1）。程序标了 3 组「相似标题，勿重复计证」（Bing News 与黄金网同题《黄金交易提醒…4000美元真要来了？》、Bing News 与汇通财经《机构重磅预测：2027年黄金或重返4000美元上方…》、Cleveland 19 News 同题重复）和 1 条「疑似回顾价，不宜作现价」。
- 标题示例：《Gold Weekly Forecast: High Rates Complicate the Road Back to $4,000》（FXEmpire，11-30）、Kitco《Gold’s fair value remains above $4,000…》、黄金网《WisdomTree：公允价值超4000美元…》、金十数据《美银警告黄金短期难站稳4000美元》《道富看好黄金2027年重启涨势：站上4000美元的概率达65%》《黄金跌破4200美元：三重压力齐升，空头盯上4000甚至3800》、investingLive《State Street sees gold at $4,000-$4,750 in 2027…》、Mitrade《黄金剑指4000美元关口》、汇通财经《黄金技术分析：金价是否已做好冲击4000美元的准备？》、TradingView《黄金跌破4000美元/盎司关口后，北京小克重金条出现抢购潮》、东方财富《金价重返4000美元！》。
- 保留里也有数字误命中：Bing News · 英文《Gold prices rise by Rs 1900; silver also rises by Rs 4000》（讲的是印度卢比计价的黄金与白银，4000 属于白银）。相反，79 条「没写 4000」的行情（如《现货黄金重回3700美元》《Gold to recover to $4,100 in 2027…》《Gold futures reached $3,840…》）被单独计入 `missing_number`，没有混进保留清单。
- **启示**：页面把 27 条都保留为待核，但「搜到 27 条」主要是同一金价话题的重复报道与机构观点，没有任何一条能证明「12 月会触及 4000」这一合约命题。它们只是线索，仍需人工打开原文、按合约期限和方向筛选。

### OpenAI 违约 AI 债务 → `openai default ai debt`

- 选中合约：`Will OpenAI default before 2028?`（事件 `which-ai-companies-default-before-2028`，Yes 6.5¢，24h 成交 $178.56；当日涨跌字段缺失）。保留 40 条（新闻 37、评论 3；核心 18、近似 22）。
- 事件评论：解析 11、窗口 11、保留 3、暂不纳入 8（未命中 6、只命中部分 2）。被剔除的如 “Poolside will default welcome bond holder hold bond to 2028😀”（只命中 违约 1/2）、“Got $7B cash from Nvidia. Only $63M of debt. Unlikely”（只命中 债务 1/2）、“Junk bonds guaranteed by Nvidia will end up defaulting—feel free to verify this.”（未命中）。保留的 3 条（#3368961、#3368971、#3368983）都是事件级评论，页面提示「事件级评论，先核对是否讨论本合约」「引用原文未收录」；其中 #3368983 含 “Oracle’s bonds… 8% coupon” 被标为「核对报价、方向与时点」「核查是否指向同一预测市场」，是 1 条候选报价，但不是对所选合约的已核引用。
- Google News（zh-CN）：26 / 26 / 保留 8（1 + 7）、暂不纳入 18（仅泛词 6、未命中 4、只命中部分 8）；示例：《AI行业逆风加剧！软银信用风险飙升至2009年来最高水平》（只含泛词 AI）、《软银五年期信用违约互换利差升至约585个基点 创17年新高》（只命中 违约 1/2）、《从AI明星股到信用风险焦点，甲骨文或迎来2001年以来最惨一年》（只含泛词 AI）。
- Bing News（中文）：12 / 9 / 保留 8（3 + 5）、暂不纳入 1（只命中部分 1）；示例《OpenAI上市前商谈循环信贷额度扩容，部分银行态度谨慎》（只命中 OpenAI 1/2）。Google News · 英文：50 / 50 / 保留 16（8 + 8）、暂不纳入 34（仅泛词 12、未命中 5、只命中部分 17）；示例 Reuters《EXCLUSIVE: OpenAI faces resistance from banks…》、Bloomberg《SoftBank Credit Risk Hits Highest Since 2009 on OpenAI Concerns》（均只命中 OpenAI 1/2）。Bing News · 英文：8 / 6 / 保留 5（3 + 2）、暂不纳入 1（只命中部分）；示例《OpenAI Is Missing Its Growth Target…》。
- FinHOT 9 订阅：解析 238、窗口 65、保留 0、暂不纳入 65（仅泛词 11、未命中 54）；CNBC 30（泛词 9、未命中 21）、第一财经 8（泛词 2、未命中 6）、统计局 12、证监会 9、金融监管总局 6 全部未达门槛；华尔街见闻、中新网、同花顺窗口 0；雪球 DTD。HN 0 条；Reddit 403。
- 18 条核心命中与 22 条近似命中指向同一条产业链：软银 CDS / 信用风险创 2009 年以来新高（Bing News、Quartz、Dealroom、Bing News · 英文、Crypto Briefing、Livemint、MLQ.ai、凤凰网）、甲骨文债务保险与股价大跌（Blockonomi、Yahoo Finance、Bing News、Bing News · 英文、Hokanews、kalkine.ca）、英伟达收紧对 AI 基建的资金支持（金十数据《AI基建融资链开始松动！…债务违约风险蔓延》）、银行对 OpenAI 新增信贷趋于谨慎（Bing News、Unite.AI、Chosunbiz、qz.com）。另有 4 组相似标题、3 条疑似回顾价、3 条事件级评论、2 条引用原文未收录。
- **启示**：AI 债务风险的真实相关报道集中在软银、甲骨文、英伟达等「周边公司」，字面筛选能留下它们，但「OpenAI 会不会违约」这一合约没有直接报道；评论里的报价只是候选，程序未计入。40 条里 22 条是近似命中（只命中 OpenAI 或只命中债务/违约），同样需要先确认是否同一话题。

### 俄乌 停火 → `ukraine ceasefire`

这是「同一事件被很多渠道重复报道」的典型：

- 选中合约：`Russia x Ukraine ceasefire by December 31, 2026?`（Yes 5.5¢，24h 成交 $17,922.56）。查询两个词都是具体主题组且没有泛词/月份限定词，因此 `required=2`；只命中「俄乌」或只命中「停火」的条目都算近似命中（不要求额外限定词），所以近似命中多达 33 条。
- Google News（zh-CN）：解析 60、窗口 60、保留 59（46 + 13）、暂不纳入 1（未命中：《普京提议两件事，特朗普都支持》）；Bing News（中文）：12 / 9 / 保留 9（全部核心）；Google News · 英文：60 / 60 / 57（47 + 10）、暂不纳入 3（未命中：《Putin Says Trump Freed Russian State News Journalist Held by ICE》等）；Bing News · 英文：11 / 11 / 保留 11（全部核心）。
- 事件评论：解析 89、窗口 27、保留 7（1 + 6）、暂不纳入 20（未命中 20）。被剔除的是互骂与玩笑：“While you typed that, a russian soldier fell.”、“while you typed that 10 ukros got HIV!”、“it won't resolved solely on agreement which will obviously get violated”；保留的 7 条全部是事件级评论，其中 6 条近似（如 “Why they have so ugly clothes in ukraine…” 只命中 俄乌、“They might combine two ceasefires into one”、“Russia for the win, its over for "ukraine"!”），唯一核心命中是 “Putin is going to check NATO unity, he needs ceasefire with Ukraine.”。
- FinHOT 9 订阅：解析 238、窗口 136、保留 4（0 + 4）、暂不纳入 132（全部未命中）；华尔街见闻·快讯 2 条近似（《俄官员：乌克兰问题谈判前景仍不明朗》《乌克兰大敖德萨地区港口停运五个月，外汇收入损失约85亿美元》）、同花顺·快讯 2 条近似（《俄官员：乌克兰问题谈判前景仍不明朗》《乌方证实袭击克里米亚大桥》）；中新网 30、CNBC 22、统计局 9、金融监管总局 6、证监会 5、第一财经 4 全部未命中；雪球 DTD。HN 0 条；Reddit 403。
- 保留 147 条（新闻 140、评论 7）。来源包括 Bing News · 英文 ×11、Bing News ×9、CCTV 节目官网 ×8、凤凰网 ×7、TDM ×6、NBC News ×4、Al Jazeera ×4、美国之音 ×4、ThePaper.cn ×4、Reuters ×4、CBS News ×3、DW.com ×3、BBC ×3、京报网 ×3、The Kyiv Independent ×3、Bloomberg ×3、NPR ×3、Axios ×2、The Moscow Times ×2、中国新闻网 ×2、新浪新闻 ×2、新华网 ×2、The Guardian ×2、PBS ×2 等。
- 核心事件是 12-11 起的「节日停火」：特朗普称普京同意圣诞与新年停火并交换 3,404 名被俘人员（Axios、CNBC、Financial Times、CBS、The Hill、AP、ABC、The Moscow Times、DW、NBC、WSJ、The Washington Post、Al Jazeera）；泽连斯基表示支持（BBC、新华网、中国新闻网、联合早报）；俄方确认 12-25、新年与东正教圣诞三段停火（The Moscow Times、CBS、Al Jazeera、Reuters、BBC、DW、PBS、EWTN）；12-18 克里米亚大桥再遇袭（Reuters、Bloomberg、The Kyiv Independent、AFP）；12-20 教宗良十四世欢迎停火（Bing News · 英文、EWTN、Crux、NPR）。近似命中包括新京报/新浪《特朗普：普京同意在节日期间实施停火》（只命中 停火）、上观新闻《新年将至，俄乌都想歇歇手》、RFI《圣诞停火前夕克里米亚大桥再遭袭…》、凤凰网《泽连斯基：节日停火可成永久停火契机…》。程序标了 16 组「相似标题，勿重复计证」、5 条「疑似回顾价」、7 条「事件级评论」、2 条「引用原文未收录」，但 147 条都只是待核，**转发同一通稿不增加独立来源数**。

### 美国政府 停摆 → `shutdown`

- 选中合约：`Government shutdown by December 31, 2027?`（Yes 55.5¢，24h 成交 $1,026.16）。活跃事件 5 个、保留 4 个、字面不符 1 个（`Will the GOP use 'Nuclear Option' to break filibuster by...?`，未命中主题词，列在页面的近似事件里）。
- 4 个候选：`government-shutdown-by`（选中）、`how-many-government-shutdowns-by-december-31-2027`（`Will there be no government shutdown by December 31, 2027?` Yes 41.5¢）、`how-long-will-the-december-2026-government-shutdown-last`（`Will the December 2026 government shutdown last 1 day or more?` 0.15¢）、以及 **`will-liv-golf-announce-shutdown-in-2026`（`Will LIV Golf announce shutdown in 2026?` Yes 90.6¢）**。
- 局限示例：词表把「美国政府」和「停摆」都映射到 `shutdown`，两者合并成同一个别名组，`required=1`；`shutdown` 是通用英文词，LIV Golf 的「停摆/解散」与政府停摆毫无关系，却拿了满分 3 分并被列出。页面如实显示这个候选，用户需要自己看出它不是政府停摆。
- Google News（zh-CN）：解析 60、窗口 60、保留 56、暂不纳入 4（未命中 4，如《特朗普与民主党之争将如何影响乌克兰》《美议员：美政府企图绕过国会，推进对以军售》《美參院在最後期限前通過法案 避免政府停擺》——最后一条是繁体「停擺」，不匹配简体的「停摆」）；Bing News（中文）：11 / 8 / 保留 8。Google News · 英文：60 / 60 / 59 / 暂不纳入 1（未命中：《Will the US government shut down? Here's what to know》——“shut down” 分写不命中 “shutdown”）；Bing News · 英文：11 / 11 / 保留 11。事件评论：15 / 14 / 保留 5、暂不纳入 9（“Poor man. God bless you.”、“Lets go!!”等未命中主题词）。
- FinHOT 9 订阅：解析 238、窗口 156、保留 0、全部未命中；雪球 DTD；HN 0 条；Reddit 403。
- 保留 139 条（新闻 134、评论 5）。主线是「特朗普威胁若政府停摆将从全球撤军并停止对乌援助」「12 月 12 日凌晨大限」「两党拨款谈判」「众院通过临时拨款法案」「参院最后时刻通过拨款案、特朗普签署短期拨款法案至 2027 年 3 月 19 日」等，来源横跨中美港台与东南亚中文媒体，重复度极高（9 组相似标题）。5 条评论里 #3362752 在讲联邦资金到期日，#3369655 在讲参院通过法案，其余是 “Why would it shutdown in december lol?” 这类闲聊；1 条 Bing News《美国政府停摆大限逼近 参众两院拨款方案现分歧》被标「核对报价、方向与时点」「核查是否指向同一预测市场」，是 1 条候选报价；另有 2 条疑似回顾价、2 条引用原文未收录。
- 保留里的异义噪声（`required=1` 无法排除）：美国之音《面对美国经济压力，伊朗宣布再次实施全国范围停摆》、Bing News · 英文《Maryland unemployment system shutdown deepens financial strain for jobless workers》《Google’s latest service shutdown says a lot about where it’s headed》《Anna’s Archive shutdown: Social media mourns…》。
- **启示**：字面筛选能剔除评论区的闲聊与无关新闻，但对一个英文多义词（shutdown）无法判断「政府」这个语境；繁体「停擺」与分写的 “shut down” 又会漏命中。需要人工或未来更细的主题词组合来兜底。

## 各渠道覆盖与故障（全部 7 次检索合计）

- **16 个渠道**每次都在线调用：事件评论、Google News、Bing News、Hacker News、Reddit、9 个 FinHOT 订阅、Google News · 英文、Bing News · 英文。每案例的 `channels` 都完整记录了 `total / window / kept / truncated / dropped / required / screened{focused,near,broad,none,missing_number,off_topic} / examples`（错误渠道只记 `error`）。合计：解析 2,641、窗口 1,787、保留 522、暂不纳入 1,265（仅泛词 195、未命中 882、未出现主题数字 79、只命中部分主题词 109），`truncated` 全为 0。
- **Reddit**：7 次全部 `HTTP Error 403: Blocked`（不带凭据的公开 JSON 被拒），未绕过。
- **FinHOT · 雪球·今日话题**：7 次全部「不支持含 DTD 的订阅」（RSS 含 DTD，解析器拒绝），未启用外部 XML 解析。
- **Hacker News**：7 次全部解析 0 条（中文主题在 HN 无结果）。
- **FinHOT 9 订阅合计**：7 次共解析 1,666 条、窗口 926 条、保留 9 条（核心 2 + 近似 7）、暂不纳入 917（仅泛词 143、未命中 767、只命中部分 7）。核心 2 条是美联储案例的 CNBC·Finance；近似 7 条是国家统计局 1（GDP）、中新网 2（英伟达、GDP）、华尔街见闻 2（俄乌）、同花顺 2（俄乌）。3 个中文官方订阅（证监会、统计局、金融监管总局）与 4 个中文财经快讯（第一财经、华尔街见闻、中新网、同花顺）只有上述 3 条近似命中，其余全部未达门槛。这说明这些中文字段的定位是「中文财经快讯」，并不能替代英文/全球新闻源。
- **Google News 中文 locale**：7 次解析 55 / 55 / 54 / 44 / 26 / 60 / 60 条（英伟达、美联储、GDP、黄金、OpenAI、俄乌、停摆），保留 36 / 6 / 13 / 23 / 8 / 59 / 56 条，是相关结果最多的渠道，也是噪声最多的渠道；中文查询使用 `hl=zh-CN&gl=CN&ceid=CN:zh-Hans`。
- **Google News 英文**：7 次解析 60 / 58 / 36 / 60 / 50 / 60 / 60 条，保留 54 / 20 / 8 / 10 / 16 / 57 / 59 条；对「中国 GDP 四季度」贡献了 8 条近似命中，对英伟达贡献 54 条（48 核心 + 6 近似）。
- **Bing News 中文 / 英文**：中文解析 1 / 5 / 0 / 11 / 12 / 12 / 11 条，保留 1 / 2 / 0 / 3 / 8 / 9 / 8 条；英文解析 12 / 9 / 6 / 8 / 8 / 11 / 11 条，保留 11 / 1 / 2 / 1 / 5 / 11 / 11 条。
- **抓取重试与限制**：`collect.fetch` 对 429/5xx 最多 4 次尝试，间隔 4/8/16 秒（`collect.RETRY_CODES`）；响应上限 2 MB（国家统计局订阅 6 MB）；RSS/Atom 每 feed 至多 60 条；含 DTD 的订阅拒绝；HN 与 Reddit 各至多 40 条。
- **成交分页**：美联储（2,942 行）与俄乌（2,976 行）在 3 页处 `truncated`，页面 coverage 写明「分页截断」；其余 5 个案例翻到了接口末页。截断只影响「最近可见成交」的完整性，不影响已列出的窗口内材料。
- **实时性**：所有价格、成交、排名与 `topic` 候选元数据都是 2026-12-20 14:23–14:25 UTC 的一次快照，会随市场变化。网页材料与逐渠道统计在 16:24–16:25 UTC 用当前规则联网刷新（`tools/collect_cn_cases.py --refresh-materials`：保留快照里的 `trades` 与 `topic`，清空 `documents`/`channels` 后只重跑 `sources.enrich`，不重新查 Gamma，所以价格与候选不变）；`--skip-existing` 完全离线，只按当前规则重算并重写 `report.json`/`index.html`，不联网、不改快照。

## 这些结果不能说明什么

- **不是评估。** 7 个案例是一次人工选的演示，不是随机抽样；没有人工标注相关性/准确性，不能据此计算查准率、召回率或漏检率，也不能推断「中文搜索整体有效/无效」。
- **保留 ≠ 相关，更 ≠ 证据。** 保留只表示标题字面命中足够的主题词（核心）或差一个主题词（近似）。英伟达案例既有《Nvidia 恢复黄仁勋执行长职务》，也有《英伟达通知中国客户暂停交付四款合规AI芯片》，方向相反；GDP 35 条里 34 条只是近似命中；黄金 27 条几乎全是重复行情；俄乌评论里的近似命中甚至是无关玩笑。自动摘录与相似标题不算已核证据，`status=insufficient`、独立证据组全 0 是「尚未人工核实」的流程结果。**新增的自动候选同事件簇也一样**：cluster 只说明标题字面相似（同一报道的改写、同一通讯社稿的多家转载都会进同一簇），不说明相关、立场或独立；50 个簇、224 条覆盖、来源标签数都不能当作独立证据数，簇内也会混入较宽的报道（例如英伟达 33 条簇里混进了 qz.com 谈出口管制的文章）。它只把「从 522 条里挑哪几条先看」变成「先看哪 50 簇、再逐条打开」。
- **字面边界是真实的。** `shutdown` 误列 LIV Golf 且保留多种异义 shutdown；繁体「停擺」与分写的 “shut down” 漏命中；`黄金 4000 美元` 的近似事件（Gold (GC)、炼金术）说明数字会剔除近似事件，也会被「silver Rs 4000」这类同数字误命中；「英伟达 + 恢复」会同时命中「黄仁勋复职」和「RTX 3070 Ti 复产」。词表固定、不猜译，口语、简称、繁体或新词可能留在 `unmapped` 或翻不出来；7 个案例全部映射成功，不代表其他主题也能。
- **渠道缺口。** Reddit 403、雪球 DTD、HN 空结果、中文订阅只有 9 条保留、Google News 的分页截断都在每个案例的 `channels` 里逐条记录了；缺失的渠道不能当作「没有相关消息」。

## 怎么复现

```bash
# 只查候选（联网，只读 Gamma 公开搜索；打印词表映射、排除统计与近似事件）
python -X utf8 -m polymarket_radar echo-topics "黄金 4000 美元"
python -X utf8 -m polymarket_radar echo-topics "俄乌 停火" --json

# 重新采集 7 个案例（联网：Gamma 搜索 + 成交 + 16 个渠道；写入 reports/echomarket/cn-cases/）
python -X utf8 tools/collect_cn_cases.py

# 保留快照里的成交与 topic，只联网重抓网页材料并重算（本版 16:24–16:25 UTC 的刷新用的就是它）
python -X utf8 tools/collect_cn_cases.py --refresh-materials

# 只刷新某一个案例
python -X utf8 tools/collect_cn_cases.py --refresh-materials --only china-gdp-q4

# 不联网，仅用已有快照按当前规则离线重算报告与页面（含 cn-cases.json）
python -X utf8 tools/collect_cn_cases.py --skip-existing

# 单独离线回放某一个案例（不需要网络）
python -X utf8 -m polymarket_radar echo --input reports/echomarket/cn-cases/gold-4000/snapshot.json.gz --out reports/echo/gold-4000-replay
```

`tools/collect_cn_cases.py` 对每个案例依次跑 `topics.search`（Gamma）→ 取首候选或指定 slug → `collect.live(slug, outcome, 3)` → 用 `topics.topic_meta` 把中文主题与候选的采集时详情（报价、涨跌、24h 成交额、得分、词面命中）写入 `data["topic"]` → `sources.enrich(data, 中文原词)`（内部同时检索中文原词与词表英文词）→ `annotate(analyze(data))`，并把快照、报告与单页写入 `reports/echomarket/cn-cases/<key>/`。`--refresh-materials` 读已有快照，保留 `trades` 与 `topic`，只重抓 `sources.enrich` 并重写报告/页面，不重新查 Gamma；`--skip-existing` 直接读快照离线重算，不联网（没有 `topic.selected` 的旧快照第一次会联网查一次 Gamma 候选并写回快照）。`cn-cases.json` 的 `query / candidates / selected / near_misses` 都取自快照元数据，`documents[].match` 标明核心（空）或 `near`，`independence.candidates` 是自动候选层的计数（`uncertain / comments / near / odds / wording / pooled / groups / grouped / singletons / with_primary / with_upstream`；完整分簇在各自的 `report.json` 的 `independence.candidates.groups` 里）。7 个案例齐全时会同时重写 [EchoMarket.html](../reports/echomarket/EchoMarket.html)（含归档中本聪、合成演示与 7 个中文案例，共 9 个报告、7 条历史查询）和 `evidence/*.index.html`。`cn-cases.json` 顶层的 `generated_utc`（本轮离线重算写入于 2026-12-21 03:04 UTC）是汇总文件的写入时间，各案例的数字以 `collected`（16:24:48–16:25:31 UTC）与快照 SHA-256 为准。

- 数据与时间：网页材料的 `collected` 为 UTC 2026-12-20 16:24:48 至 16:25:31；原文时间用 Unix 秒，统一按 UTC 渲染。
- 页面：先在浏览器打开 [EchoMarket.html](../reports/echomarket/EchoMarket.html)，切到任一「中文搜索 · …」标签，或直接打开各案例 `index.html`。页面顶部显示「中文主题路径」（词表映射、未映射、活跃事件 / 保留 / 排除、近似事件），计数区显示「其中近似命中 N 条」，筛选器有「近似命中」一项，「数据覆盖」区显示每个渠道的解析 / 窗口 / 保留（其中近似命中）/ 暂不纳入（仅泛词、未命中、未出现主题数字、只命中部分主题词）统计与示例。核查工作区的「剥离赔率引用后的证据清单」下方新增「自动候选同事件簇（待人工核实，不计入上方证据组）」：先给出待核条数与被单列的四类数量，再按簇列出标题来源按钮、条数、来源标签数、起止时间、可能的一手/官方候选与组内提到的媒体，并附被单列材料与原因的折叠清单。页面为单文件，不联网也能看。
- 重新联网采集会覆盖快照与 `cn-cases.json`；如果只是校对，请用 `--skip-existing`（不联网）或先用 `git` 保留一份副本。
