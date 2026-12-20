# 研究版复现指南

本版在原仓库 `e173fa5` 的基础上合并了 Radar 的历次功能更新、研究样本、逐笔账本与 NR27。FinHot 保留在原目录。默认在线功能仅查询公开数据。离线复算不需要 API 密钥、钱包、交易账户或网络。

## 一条命令验证

请在仓库根目录使用 Python 3.11 或更新版本。此次完整复算在 Linux 和 Python 3.12 上验证。

```bash
python tools/verify_release.py --replay
```

程序先验证 Edge 与 NR27 的文件清单及 NR27 规则摘要，再将测试所需的代码和样本复制到临时目录。主测试套件有 231 项，NR27 另有 6 项。复算结束后，程序比对研究目录内的 CSV、JSON 与清单文件，删除临时副本。若只需校验和测试，可去掉 `--replay`。跨平台换行或浮点表示差异也可能造成字节校验失败，请核对报错文件，保留原始归档。

## 分步运行

下列命令分别执行时会在当前项目写入研究输出，建议在干净的副本中运行。表中的链接可以直接查看各阶段的方法、样本和局限。

| 阶段 | 命令 | 研究记录 |
|---|---|---|
| 案卷与异常监控 | `python -m polymarket_radar --help` | [取证、历史状态与关联](research.md) |
| 异常评分 | `python study/run.py` | [成交价代理及其局限](signal-study.md) |
| 盘口执行 | `python study/run_depth.py` | [逐档模拟与费用](radar-depth.md) |
| 按时间分割 | `python study/validation/evaluate.py` | [780 条信号、两个留出期](radar-validation.md) |
| 成本与缺失 | `python study/validation/robustness.py` | [逐笔明细](../study/validation/radar-signals.csv) |
| 旧评分与榜单 | `python study/validation/prior.py` 和 `python study/validation/topics.py` | [重点市场](../study/validation/radar-focus.csv) |
| 钱包、共同资金源与争议 | `python study/edge/run_all.py` | [研究复核](radar-edge.md) · [数据字典](../study/edge/research.md) |
| 互斥组合与相对价格 | 进入 `study/edge/NR27` 后运行 `python replay.py` 和 `python check.py` | [实验协议与结论](../study/edge/NR27/README.md) |

原版案例说明、旧报告和早期成交代理实验保留各自的历史口径。当前连续买入分按独立交易哈希计算。使用 `study/rescored.json` 查看重算结果，`study/results.json` 保留旧规则的信号。各阶段有重叠样本，不能将事件数或收益直接相加。NR27 只观察 2026 年 2 至 6 月每月的 27 日，合计五天，未启动第二时段确认。没有策略通过稳定盈利门槛。

## 数据许可与范围

- [项目源码](../LICENSE)沿用 MIT 许可。第三方数据的署名和使用条件单独适用。
- [PendulumFlow](https://archive.pendulumflow.com/credits) 提供的历史盘口经筛选、方向还原、截取与压缩。随包的 `study/depth-events.json.gz` 沿用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅限署名非商业使用。[原始档案清单](../study/depth-sources.json)保留了来源及摘要。
- [SII-WANGZJ 的交易与市场数据](https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data)随附[原始 MIT 许可](../study/validation/DATA-LICENSE.txt)。[Joseph3222 的分钟盘口](https://huggingface.co/datasets/Joseph3222/polymarket-orderbook)来自 [pmxt](https://archive.pmxt.dev/)，使用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，本项目筛选、重排并压缩了相应样本。其他资金、公告和争议数据的出处见[来源表](../study/edge/research.md)。
- 归档包含离线重算所需的样本与采集脚本，未包含上游全量 Parquet 文件。按原始档案重建时需额外安装 DuckDB，参考各阶段说明。上游数据可能更新，重新下载不保证逐字节相同。

## 合并记录

合并保留原包中的所有交易切片、实验规则和结果。NR27 并入 `study/edge/NR27/`，调整了 `previous.py` 对前轮数据的定位以及对相同排除表的处理，修正了 `test_nr.py` 的文件关闭问题，同步更新这两个文件的校验值。原始规则摘要仍见 [locked.sha256](../study/edge/NR27/locked.sha256)。Git 保留研究账本原始换行，避免检出后校验值发生变化。

| 原始输入 | SHA-256 |
|---|---|
| radar-edge.zip | `cdcec3b0bd16da73d30ef2a6b784e234a506b099f066f789b9b2a582eea91b59` |
| radar-NR27.zip | `daba44022460f42c79df5b208336f1eddadf80ce617bbc540ac53b64be477663` |
