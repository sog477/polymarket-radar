"""Chinese course report generated alongside the machine-readable scorecard."""
from .scorecard import PERIODS


def pct(value):
    return '—' if value is None else f'{value:.2%}'


def interval(bounds):
    return ' 至 '.join(map(pct, bounds)) if bounds else '—'


def render_markdown(report):
    v, broad = report['validation'], report['broad']
    groups, rank = v['cohorts'], v['ranking']
    a, b = (groups[level]['combined'] for level in ('60', '80'))
    gates, rub = report['gates'], report['originality']
    lines = [
        '# Polymarket Radar｜告警是否值得追查？', '',
        f"**核心结论：** 两段留出共 {a['days']} 天，60 分档日均 {a['daily']:.2f} 条。"
        f"80 分档的 {b['signals']} 个钱包里，{b['priced']} 个有完整四小时价格，其中 {b['up']} 个方向上涨、"
        f"{b['wins']} 个扣成本后盈利。现有数据支持把分数用作调查线索，不能据此判断谁掌握了非公开信息。", '',
        '面向预测市场研究员和调查记者。任务是从大额买入中筛出值得复核的记录，核查交易、资金和公告先后关系，'
        '并同时列出反证。下面分别衡量排查负担、事后表现和可交易性，不把三者合成一个分数。', '',
        '## 1. 每天会收到多少条告警？', '',
        '主样本是归档中的低价集中买入。每个门槛从头寻找首次越线，先按事件再按钱包去重，排除已接触的典型案例。'
        '两档有重叠，不能相加。分母包含零告警日，结果是历史去重工作量，不是线上推送量，也不覆盖 UMA 争议检测。', '',
        'UTC 训练期 2024-01-01 至 2025-06-30；首轮留出 2025-07-01 至 11-30；追加留出 2025-12-01 至 2026-01-31。'
        '模型在首轮解封前锁定，80 分为追加实验。均为历史回放，不是实时前瞻试验。', '',
        '|期间|日历天|60 分：条数 / 日均|80 分：条数 / 日均|60 / 80 有告警天数|60 / 80 单日最多|',
        '|---|---:|---:|---:|---:|---:|']
    for period, name in PERIODS.items():
        x, y = (groups[k][period] for k in ('60', '80'))
        lines.append(f"|{name}|{x['days']}|{x['signals']} / {x['daily']:.2f}|{y['signals']} / {y['daily']:.2f}|"
                     f"{x['active_days']} / {y['active_days']}|{x['max_daily']} / {y['max_daily']}|")
    lines += ['', '## 2. 80 分以上，多少钱包真的异常？', '',
              '**没有独立知情标签，真实异常人数未知。** 以分数自己定义异常再检验它，会得到循环论证。'
              '这里看三个可以从未来成交独立观察的结果：方向是否上涨、涨幅是否罕见、跟随是否盈利。', '',
              f"探索性定义：只用训练期 60 分档 {v['training_n']} 条双边可估记录，取四小时价差（退出价减入场价，保留正负号）的第 95 百分位，"
              f"即上涨 {100*v['training_p95_change']:.3f} 美分，严格超过才算大涨。它衡量罕见的顺向波动，不证明身份或动机。", '',
              '|留出门槛|钱包|有入场|双边可估|方向上涨|超过训练阈值|净盈利|净盈利率 Wilson 95% 区间|',
              '|---|---:|---:|---:|---:|---:|---:|---|']
    for level, s in [('60', a), ('80', b)]:
        lines.append(f"|{level}|{s['wallets']}|{s['entries']}|{s['priced']}|{s['up']}|{s['tail_up']}|"
                     f"{s['wins']}（{pct(s['hit'])}）|{interval(s['hit_ci'])}|")
    lines += ['', f"80 分档首轮盈利 {groups['80']['blind']['wins']}/{groups['80']['blind']['priced']}，"
              f"追加 {groups['80']['extra']['wins']}/{groups['80']['extra']['priced']}。若改成持有至结算，在有入场且兑付已知的记录中，"
              f"60 分档有 {a['settlement_payouts']}/{a['settlement_n']} 兑付为 1，80 分档为 {b['settlement_payouts']}/{b['settlement_n']}。"
              '这些分母不同，不可互换；零次命中不等于未来概率为零。', '',
              '## 3. 误报率是多少？', '',
              '**知情识别的误报率 FPR = FP / (FP + TN)，目前不可估。** 缺少对告警和未告警钱包统一做出的独立判断。'
              '把“跟随后四小时净盈利”当成目标，可算已告警且可计价记录中的未盈利占比（1 − 精确率），这不是 FPR。', '',
              '|留出门槛|未盈利 / 可估|未盈利占比与 95% 区间|缺入场 / 入场后缺退出|净收益均值与 95% 区间|零成本均值|缺退出按全损|',
              '|---|---:|---|---:|---|---:|---:|']
    for level, s in [('60', a), ('80', b)]:
        lines.append(f"|{level}|{s['priced']-s['wins']} / {s['priced']}|{pct(s['nonprofit'])}（{interval(s['nonprofit_ci'])}）|"
                     f"{s['signals']-s['entries']} / {s['entries']-s['priced']}|{pct(s['mean'])}（{interval(s['mean_ci'])}）|"
                     f"{pct(s['zero_cost'])}|{pct(s['exit_loss_stress'])}|")
    lines += ['', '每笔模拟 100 美元。告警后等 60 秒，在随后 30 分钟找同代币、其他钱包首个主动成交秒的中位价；实际入场后四小时再找退出价，最多等 30 分钟。'
              '每边滑点 0.005，按调整价 p 每边再扣 0.02 × p × (1−p)。成交不等于可执行报价。主结果不填补缺失，压力情景仅对已入场者计算。'
              '收益区间沿用归档逐条重抽 2,000 次的结果；同一新闻影响多个事件，区间可能偏窄。', '',
              '要测调查误报率，需从同一监控范围分层随机抽取告警与未告警地址，由两名不看分数和后续收益的评审按独立证据标注，'
              '分歧复核，资料不足单列。按抽样概率加权估计 FPR、精确率和召回率，另报无法判定比例。是否值得复查与是否知情仍是不同标签。', '',
              '## 4. 相对单看大额交易，规则提升多少？', '',
              f"**排序对照。** 同一批 {rank['n']} 条 60 分留出可估信号，以四小时净盈利为正类。按窗口买入金额从高到低排，AUC 为 {rank['amount']:.3f}；"
              f"换成异常分为 {rank['score']:.3f}，差值 **{rank['delta']:+.3f}**（配对 95% 区间 {rank['delta_ci'][0]:+.3f} 至 {rank['delta_ci'][1]:+.3f}）。"
              '区间跨零，未证明提升。这只评价已入选线索的优先级，不是全市场发现率。AUC 是正例排在负例前的比例，同分计半；按正负类分层、成对重抽 2,000 次。', '',
              f"**同秒过滤对照。** 另用 2026 年 11–12 月的 {broad['feed']:,} 行大额成交流。先固定单笔买入 ≥10,000 USDC、价格 ≤0.20，"
              f"按钱包、市场和方向取首次，共 {broad['screened']} 组。{broad['wallets']} 个钱包仅 {broad['verified']} 个有完整可见历史，"
              f"再限有归档成交序列的代币，剩 {broad['matched']['base']['stats']['signals']} 组。比较全部保留与首笔同秒过分数线；后续越线不追认。"
              '同一入场和费用假设，改为持有 30 分钟、进出各最多多等 300 秒，12 月 1 日切分且不跨界。成交序列可能含原钱包。', '',
              '|同秒规则|待查数|减少|盈利 / 可估|精确率变化|盈利召回率|未盈利样本被保留率（代理 FPR）|',
              '|---|---:|---:|---:|---:|---:|---:|']
    for key, label in [('base', '低价大单'), ('60', '再加 60 分'), ('80', '再加 80 分')]:
        m = broad['matched'][key]
        s = m['stats']
        lines.append(f"|{label}|{s['signals']}|{pct(m['reduction'])}|{s['wins']} / {s['priced']}|"
                     f"{100*m['precision_delta']:+.2f} 个百分点|{pct(m['recall'])}|{pct(m['proxy_fpr'])}|")
    lines += ['', '减少按全部候选算，其余指标只用双边可估样本。80 分只剩两笔可估，表面提升伴随漏掉多数盈利机会。存档行情集中于已筛出的市场，不能外推全站。', '',
              '**不设低价门槛的补充对照。** 在有成交序列的市场，每市场只看首次信号；同秒方向冲突则放弃。规则组允许稍后首次越线。两边时间、方向和覆盖不同，不能用收益差归因。', '',
              '|方法|市场数|同秒冲突|盈利 / 可估|30 分钟平均净收益|', '|---|---:|---:|---:|---:|']
    for key, label in [('large', '仅单笔买入 ≥10,000'), ('60', '低价大单后首次 ≥60'), ('80', '低价大单后首次 ≥80')]:
        s = broad['policies'][key]
        lines.append(f"|{label}|{s['signals']}|{s['statuses'].get('conflict', 0)}|{s['wins']} / {s['priced']}|{pct(s['mean_return'])}|")
    lines += ['', f"改用历史订单簿逐档模拟，80 分档每笔 100 美元的收益率为 {pct(gates['roi80']['100'])}，"
              f"1,000 美元为 {pct(gates['roi80']['1000'])}。其他研究中，Edge 有 {gates['edge_pass']}/{gates['edge_n']} 种方法、"
              f"NR27 有 {gates['nr_pass']}/{gates['nr_n']} 种参数组合通过各自门槛。不同研究不合并计数。", '',
              '## 5. 告警出现时价格是否已变？', '',
              '**告警前**：在大额样本的同一代币上，分别取严格早于告警、早于告警前一小时的最近成交秒中位价。排除触发钱包，每个时点最多回看 15 分钟，不用告警当秒或未来价格。', '',
              '|门槛|可比较 / 首次告警|已涨 / 已跌 / 持平|相对变化中位数|', '|---|---:|---:|---:|']
    for level, p in broad['pre_alert'].items():
        lines.append(f"|{level}|{p['n']} / {p['total']}|{p['up']} / {p['down']} / {p['n']-p['up']-p['down']}|{pct(p['median'])}|")
    lines += ['', '**告警后**：四小时留出样本没有同等覆盖的事前行情。下面只量化跟随延迟，不能据此倒推告警前已上涨。比较基准为钱包建仓窗口成交量加权均价。', '',
              '|门槛|有入场|信号至参考价中位秒数|高于窗口均价|相对高出超过 10%|', '|---|---:|---:|---:|---:|']
    for level, s in [('60', a), ('80', b)]:
        lines.append(f"|{level}|{s['entries']}|{s['entry_delay_median']:g}|{s['entry_above']}|{s['entry_over_10pct']}（{pct(s['entry_over_10pct']/s['entries'])}）|")
    lines += ['', '## 6. 课程验收：原创性与完成度', '',
              '两个已知案卷用于功能测试，不计入预测成功数。案卷展示峰值，首次告警可能更早。100 分是规则匹配程度，不是知情概率。', '',
              '|案卷|峰值分|首次越线 UTC|峰值 UTC|支持 / 反证条数|来源域名数|', '|---|---:|---|---|---:|---:|']
    for name, r in report['cases'].items():
        lines.append(f"|{name.upper()}|{r['score']}|{r['first']}|{r['peak']}|{len(r['support'])} / {len(r['counter'])}|{len(r['domains'])}|")
    lines += ['', f"**原创性证据：{rub['demonstrated']}/{rub['total']} 项有实证支持。** 以下是本次课程自评标准，等权计项，不是教师打分或行业首创认证。"
              '与只推送大额成交相比，设计重点是让研究员同时看到为什么值得查、哪些证据削弱判断，以及行情是否已经先动。', '']
    for title, passed in rub['criteria'].items():
        lines.append(f"- {title}：{ {True: '达到', False: '未达到', None: '未测'}[passed] }。")
    lines += ['', '|完成度|可量化验收条件（本次建议）|证据与判定|', '|---|---|---|',
              '|能用|两案均可用真实快照离线复现；五问有复算入口；离线验证零失败|两份案卷和本报告可复跑。测试状态以验证命令退出码为准；未测现场网络。|',
              '|有用|至少 5 名目标用户交叉盲测 20 个事件；相对大额列表，中位核查时间缩短 ≥30%，证据核对正确率不下降|目标用户明确；候选减少并不等于节省时间，尚无用户实测。|',
              '|可商品化|连续 3 个月，用户节约工时折价超过订阅费，且单客收入超过数据、算力和支持成本；商用授权齐全|没有付费及工时数据；随包 PendulumFlow 切片为 CC BY-NC 4.0，未另获许可不得商用。未通过。|', '',
              '## 复算与来源', '', '项目根目录，Python 3.11+，标准库。第一条生成本文与 JSON；第二条在临时副本中校验归档并运行测试。', '',
              '```powershell', 'python -m polymarket_radar scorecard', '```', '',
              '```powershell', 'python tools/verify_release.py', '```', '',
              '逐条读取[留出信号](../study/validation/radar-signals.csv)并核对[归档统计](../study/validation/robustness.json)；收益区间、成本情景、盘口和策略门槛取自归档。'
              '大额对照从 `study/broad.json.gz` 重新识别，案卷由 `data/cases/` 重建。详见[时间留出](radar-validation.md)、[盘口](radar-depth.md)、[许可与复现](research-release.md)和[统计 JSON](../reports/polymarket-radar/scorecard.json)。', '']
    return '\n'.join(lines)
