"""核心链路测试：关注度降级、群体态度、事件归并、报告生成。"""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from collections import Counter
from datetime import date
from pathlib import Path
from unittest import mock

from finhot.analyze.heuristic import HeuristicAnalyzer
from finhot.analyze.llm import LLMCallResult, LLMError, OpenAICompatClient
from finhot.cluster import build_events
from finhot.market import AkShareMarketProvider, _margin_exchange, _norm_code
from finhot.models import DocAnalysis, Document, Event, EventBundle, EventScore, MarketSnapshot
from finhot.pipeline import run_adhoc, run_demo
from finhot.report.builder import _event_data, build_report_data
from finhot.report.html import render_html
from finhot.report.markdown import _analyzer_label
from finhot.scoring.aggregate import score_event
from finhot.scoring.attention import compute_attention, market_confirmation
from finhot.scoring.attitude import aggregate_groups, collect_evidence, compute_dispersion, compute_emotion_heat
from finhot.sources import _clean_notice_title, _combine_dt, _fetch_cctv, _first, _s
from finhot.textutil import quote_in_source
from finhot.timeutil import parse_dt


NOW = parse_dt("2026-11-12T12:00:00+08:00")


def make_doc(
    doc_id: str,
    source: str,
    title: str,
    content: str,
    published_at: str,
    tier: str = "T1.5",
    group: str = "media",
) -> Document:
    return Document(
        id=doc_id,
        source=source,
        title=title,
        content=content,
        published_at=published_at,
        tier=tier,
        group=group,
    )


def make_event_doc(
    doc_id: str,
    title: str,
    summary: str,
    published_at: str,
    code: str = "999002",
    name: str = "示例智造",
    event_type: str = "重大合同",
    source: str = "巨潮资讯",
) -> Document:
    doc = Document(
        id=doc_id,
        source=source,
        title=title,
        content=summary,
        published_at=published_at,
        tier="T0",
        group="company",
    )
    doc.analysis = DocAnalysis(
        is_event=True,
        event_type=event_type,
        title=title,
        summary=summary,
        entities=[{"name": name, "code": code}],
        direction=0.5,
        confidence=0.8,
    ).to_dict()
    return doc


class FakeSeries:
    """最小 Series 替身：只实现适配器用到的 .tolist() 与迭代。"""

    def __init__(self, values: list) -> None:
        self._values = list(values)

    def tolist(self) -> list:
        return list(self._values)

    def __iter__(self):
        return iter(self._values)


class _FakeILoc:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def __getitem__(self, index: int) -> dict:
        return self._rows[index]


class FakeFrame:
    """最小 DataFrame 替身：只实现适配器用到的 columns/empty/iterrows/iloc/[col]。

    行对象用 dict 代替 pandas.Series（同样支持 in / [] / .get）。
    """

    def __init__(self, columns: list[str], rows: list) -> None:
        self.columns = list(columns)
        self._rows: list[dict] = []
        for row in rows or []:
            if isinstance(row, dict):
                self._rows.append(dict(row))
            else:
                self._rows.append(dict(zip(self.columns, row)))

    @property
    def empty(self) -> bool:
        return not self._rows

    def iterrows(self):
        return iter(list(enumerate(self._rows)))

    def __getitem__(self, column: str) -> FakeSeries:
        if column not in self.columns:
            raise KeyError(column)
        return FakeSeries([row.get(column) for row in self._rows])

    @property
    def iloc(self) -> _FakeILoc:
        return _FakeILoc(self._rows)


class Push2RateLimitError(Exception):
    """模拟东财 push2 限流（AkShare 抛出的异常名会写入 snapshot.warnings）。"""


def fake_akshare(**stubs) -> types.ModuleType:
    """用标准库构造伪 akshare 模块。

    值为异常实例时调用即抛出；为函数时调用并返回其结果；其它值原样返回。
    """
    module = types.ModuleType("akshare")
    for name, stub in stubs.items():
        if isinstance(stub, BaseException):
            def fn(*_args, _err=stub, **_kwargs):
                raise _err
        elif callable(stub):
            fn = stub
        else:
            def fn(*_args, _value=stub, **_kwargs):
                return _value
        setattr(module, name, fn)
    return module


# 以下列名取自 AkShare 1.20.38 实测输出（2026-12-18/21 探测）。
_HOT_COLUMNS = ["当前排名", "代码", "股票名称", "最新价", "涨跌额", "涨跌幅"]
_COMMENT_COLUMNS = [
    "序号", "代码", "名称", "最新价", "涨跌幅", "换手率", "市盈率", "主力成本",
    "机构参与度", "综合得分", "上升", "目前排名", "关注指数", "交易日",
]
_LIMIT_UP_COLUMNS = [
    "序号", "代码", "名称", "涨跌幅", "最新价", "成交额", "流通市值", "总市值", "换手率",
    "封板资金", "首次封板时间", "最后封板时间", "炸板次数", "涨停统计", "连板数", "所属行业",
]
_LHB_COLUMNS = [
    "序号", "代码", "名称", "收盘价", "涨跌幅", "买方机构数", "卖方机构数", "机构买入总额",
    "机构卖出总额", "机构买入净额", "市场总成交额", "机构净买额占总成交额比", "换手率",
    "流通市值", "上榜原因", "上榜日期",
]

# 实测录制的两融明细余额（2026-12-18、17、16、15、14、11 六个交易日）。
_SZSE_300144_BY_DATE = {
    "20261218": 782062874.0,
    "20261217": 801005574.0,
    "20261216": 794774210.0,
    "20261215": 781926653.0,
    "20261214": 780354617.0,
    "20261211": 771618308.0,
}
_SSE_600519_BY_DATE = {
    "20261218": 14515258665.0,
    "20261217": 14725558742.0,
    "20261216": 14650032744.0,
    "20261215": 14577680057.0,
    "20261214": 14665542718.0,
    "20261211": 14689056346.0,
}
_BSE_920201_BY_DATE = {
    "20261218": 11128103.0,
    "20261217": 10935598.0,
    "20261216": 12186199.0,
    "20261215": 12150717.0,
    "20261214": 12265727.0,
    "20261211": 12000691.0,
}


def margin_series(code_column: str, by_date: dict[str, dict[str, float]]):
    """返回按日期取两融明细的假函数；无数据的日期返回空表（与 SZSE/BSE 行为一致）。"""

    def fn(date: str) -> FakeFrame:
        rows = by_date.get(str(date))
        if not rows:
            return FakeFrame([code_column, "证券简称", "融资余额"], [])
        return FakeFrame(
            [code_column, "证券简称", "融资余额"],
            [
                {code_column: code, "证券简称": f"示例{code}", "融资余额": balance}
                for code, balance in rows.items()
            ],
        )

    return fn


def recorded_akshare(calls: Counter | None = None, **overrides) -> types.ModuleType:
    """一套完整的 AkShare 1.20.38 假接口。

    默认值模拟 2026-12-18 实盘回归时东财 push2 限流的状态：日线/资金流/人气榜抛
    Push2RateLimitError，千股千评/涨停池/龙虎榜为空表，两融明细用录制样本。
    """
    calls = calls if calls is not None else Counter()

    def counted(name: str, fn):
        def wrapper(*args, **kwargs):
            calls[name] += 1
            return fn(*args, **kwargs)

        return wrapper

    defaults = {
        "stock_zh_a_hist": Push2RateLimitError("push2 rate limited"),
        "stock_individual_fund_flow": Push2RateLimitError("push2 rate limited"),
        "stock_hot_rank_em": Push2RateLimitError("push2 rate limited"),
        "stock_comment_em": FakeFrame(_COMMENT_COLUMNS, []),
        "stock_zt_pool_em": FakeFrame(_LIMIT_UP_COLUMNS, []),
        "stock_lhb_jgmmtj_em": FakeFrame(_LHB_COLUMNS, []),
        "stock_margin_detail_szse": margin_series(
            "证券代码", {d: {"300144": v} for d, v in _SZSE_300144_BY_DATE.items()}
        ),
        "stock_margin_detail_sse": margin_series(
            "标的证券代码", {d: {"600519": v} for d, v in _SSE_600519_BY_DATE.items()}
        ),
        "stock_margin_detail_bse": margin_series(
            "证券代码", {d: {"920201": v} for d, v in _BSE_920201_BY_DATE.items()}
        ),
    }
    defaults.update(overrides)
    module = types.ModuleType("akshare")
    for name, stub in defaults.items():
        if isinstance(stub, BaseException):
            def fn(*_args, _err=stub, **_kwargs):
                raise _err
        elif callable(stub):
            fn = stub
        else:
            def fn(*_args, _value=stub, **_kwargs):
                return _value
        setattr(module, name, counted(name, fn))
    return module


def make_event(code: str, name: str = "测试股份") -> Event:
    return Event(
        id=f"evt_{code}",
        event_type="重大合同",
        title=f"{name}签订重大合同",
        summary="",
        theme="",
        primary_name=name,
        primary_code=code,
        direction=0.5,
        magnitude=0.3,
        surprise=0.3,
        credibility=0.8,
        first_published_at="2026-12-18T10:00:00+08:00",
        last_published_at="2026-12-18T10:00:00+08:00",
        doc_count=1,
    )


class AttentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.docs = [
            make_doc(
                "d1",
                "财联社",
                "低空经济政策落地",
                "政策支持低空经济基础设施建设。",
                "2026-11-12T08:00:00+08:00",
            ),
            make_doc(
                "d2",
                "券商研报",
                "低空经济点评",
                "政策力度超出预期，关注空管环节。",
                "2026-11-12T09:00:00+08:00",
                tier="T2",
            ),
        ]
        self.analyses = [DocAnalysis(is_event=True) for _ in self.docs]

    def test_missing_market_renormalizes_and_flags(self) -> None:
        result = compute_attention(self.docs, self.analyses, None, NOW)
        self.assertEqual(result.market.coverage, 0.0)
        self.assertAlmostEqual(result.coverage, 0.4, places=3)
        self.assertGreater(result.score, 0)
        self.assertIsNone(result.subscores["market_confirmation"])
        self.assertIsNone(result.subscores["hot_rank"])
        self.assertTrue(any("未接行情" in note for note in result.notes))

    def test_market_confirmation_is_monotonic(self) -> None:
        weak = MarketSnapshot(pct_chg=1.0, turnover_percentile=0.3, volume_ratio=1.1, sector_up_ratio=0.52)
        strong = MarketSnapshot(
            pct_chg=9.9,
            turnover_percentile=0.98,
            volume_ratio=3.8,
            limit_up=True,
            limit_up_streak=2,
            sector_up_ratio=0.82,
            hot_rank=3,
            lhb_institution_net_ratio=0.03,
        )
        weak_result = compute_attention(self.docs, self.analyses, [weak], NOW)
        strong_result = compute_attention(self.docs, self.analyses, [strong], NOW)
        self.assertGreater(strong_result.score, weak_result.score)
        self.assertGreater(strong_result.market.coverage, weak_result.market.coverage)
        self.assertGreater(strong_result.subscores["hot_rank"], 90)

    def test_partial_market_does_not_fake_missing_fields(self) -> None:
        partial = MarketSnapshot(pct_chg=5.0)
        result = compute_attention(self.docs, self.analyses, [partial], NOW)
        self.assertIsNone(result.market.components["turnover"])
        self.assertIsNone(result.market.components["volume_ratio"])
        self.assertIsNotNone(result.market.components["price_move"])
        self.assertAlmostEqual(result.market.coverage, 0.25, places=3)
        self.assertIsNotNone(result.market.score)
        self.assertTrue(any("字段不完整" in note for note in result.market.notes))

    def test_market_confirmation_none_without_data(self) -> None:
        confirmation = market_confirmation(MarketSnapshot())
        self.assertIsNone(confirmation.score)
        self.assertEqual(confirmation.coverage, 0.0)


class AttitudeTests(unittest.TestCase):
    def test_missing_group_is_not_fabricated(self) -> None:
        doc = make_doc(
            "state-1",
            "新闻联播",
            "国常会部署低空经济",
            "国务院常务会议部署低空经济基础设施建设。",
            "2026-11-12T09:00:00+08:00",
            tier="T1",
            group="state",
        )
        analysis = DocAnalysis(
            is_event=True,
            speaker_group="state",
            stance=-0.8,
            intensity=0.9,
            stance_quote="国务院常务会议部署低空经济基础设施建设",
            confidence=0.9,
        )
        evidence = collect_evidence([doc], [analysis], None, NOW)
        groups = aggregate_groups(evidence)
        self.assertIn("state", groups)
        self.assertLess(groups["state"].stance, -0.7)
        self.assertNotIn("retail", groups)
        self.assertNotIn("institution", groups)
        self.assertIsNone(compute_dispersion(groups))

    def test_dispersion_rises_when_groups_disagree(self) -> None:
        docs = [
            make_doc("r1", "东方财富股吧", "冲刺", "明天继续冲。", "2026-11-12T10:00:00+08:00", tier="T3", group="retail"),
            make_doc("s1", "新闻联播", "问询", "要求公司说明应收账款。", "2026-11-12T09:00:00+08:00", tier="T1", group="state"),
        ]
        analyses = [
            DocAnalysis(
                is_event=True,
                speaker_group="retail",
                stance=0.72,
                intensity=0.9,
                stance_quote="明天继续冲",
                confidence=0.8,
            ),
            DocAnalysis(
                is_event=True,
                speaker_group="state",
                stance=-0.78,
                intensity=0.8,
                stance_quote="要求公司说明应收账款",
                confidence=0.9,
            ),
        ]
        evidence = collect_evidence(docs, analyses, None, NOW)
        groups = aggregate_groups(evidence)
        dispersion = compute_dispersion(groups)
        self.assertIsNotNone(dispersion)
        self.assertGreater(dispersion, 30)

    def test_behavior_proxies_fill_retail_and_institution(self) -> None:
        market = MarketSnapshot(
            retail_net_ratio=0.10,
            institution_net_ratio=-0.06,
            lhb_institution_net_ratio=-0.02,
            margin_change_5d=-0.03,
        )
        evidence = collect_evidence([], [], market, NOW)
        groups = aggregate_groups(evidence)
        self.assertIn("retail", groups)
        self.assertIn("institution", groups)
        self.assertGreater(groups["retail"].stance, 0.4)
        self.assertLess(groups["institution"].stance, 0.0)
        self.assertNotIn("state", groups)

    def test_no_evidence_returns_empty(self) -> None:
        self.assertEqual(collect_evidence([], [], None, NOW), [])
        self.assertEqual(aggregate_groups([]), {})


class ClusterTests(unittest.TestCase):
    def test_same_contract_merges(self) -> None:
        docs = [
            make_event_doc(
                "a1",
                "示例智造签订5.2亿元设备合同",
                "合同金额5.2亿元，约占2025年营收32%。",
                "2026-11-11T19:40:00+08:00",
            ),
            make_event_doc(
                "a2",
                "示例智造签订5.2亿元设备合同",
                "合同金额5.2亿元，约占2025年营收32%。",
                "2026-11-12T09:10:00+08:00",
                source="券商研报",
            ),
        ]
        events, mapping = build_events(docs)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].doc_count, 2)
        self.assertEqual(len(mapping), 2)

    def test_distinct_contract_amounts_do_not_merge(self) -> None:
        docs = [
            make_event_doc(
                "b1",
                "示例智造签署能源设备采购合同",
                "合同金额5.2亿元，履行期限一年。",
                "2026-11-11T19:40:00+08:00",
            ),
            make_event_doc(
                "b2",
                "示例智造中标城市轨道项目",
                "合同金额8.1亿元，项目周期两年。",
                "2026-11-12T09:10:00+08:00",
                source="券商研报",
            ),
        ]
        events, _ = build_events(docs)
        self.assertEqual(len(events), 2)

    def test_different_entity_does_not_merge(self) -> None:
        docs = [
            make_event_doc("c1", "示例智造签订5.2亿元设备合同", "合同金额5.2亿元。", "2026-11-11T19:40:00+08:00"),
            make_event_doc(
                "c2",
                "示例智造签订5.2亿元设备合同",
                "合同金额5.2亿元。",
                "2026-11-11T20:40:00+08:00",
                code="999003",
                name="示例材料",
            ),
        ]
        events, _ = build_events(docs)
        self.assertEqual(len(events), 2)

    def test_outside_72h_does_not_merge(self) -> None:
        docs = [
            make_event_doc("d1", "示例智造签订5.2亿元设备合同", "合同金额5.2亿元。", "2026-11-08T08:00:00+08:00"),
            make_event_doc("d2", "示例智造签订5.2亿元设备合同", "合同金额5.2亿元。", "2026-11-11T12:00:00+08:00"),
        ]
        events, _ = build_events(docs)
        self.assertEqual(len(events), 2)

    def test_event_id_is_stable(self) -> None:
        docs = [
            make_event_doc("e1", "示例智造签订5.2亿元设备合同", "合同金额5.2亿元。", "2026-11-11T19:40:00+08:00"),
            make_event_doc("e2", "示例智造签订5.2亿元设备合同", "合同金额5.2亿元。", "2026-11-12T09:10:00+08:00"),
        ]
        first, _ = build_events(docs)
        second, _ = build_events(docs)
        self.assertEqual(first[0].id, second[0].id)


class TextAndSourceTests(unittest.TestCase):
    def test_quote_must_be_verbatim(self) -> None:
        source = "国务院常务会议11月11日召开，会议指出，要加快低空经济基础设施建设。"
        self.assertTrue(quote_in_source("国务院常务会议11月11日召开", source))
        self.assertTrue(quote_in_source("要加快低空经济基础设施建设", source))
        self.assertFalse(quote_in_source("会议决定全面禁止低空经济", source))

    def test_notice_title_does_not_repeat_company_name(self) -> None:
        self.assertEqual(
            _clean_notice_title("英力特", "英力特:股票交易异常波动公告"),
            "股票交易异常波动公告",
        )
        self.assertEqual(
            _clean_notice_title("海南矿业", "海南矿业股份有限公司关于发行股份购买资产的公告"),
            "关于发行股份购买资产的公告",
        )
        self.assertEqual(
            _clean_notice_title("侨源股份", "2026年11月11日投资者关系活动记录表"),
            "2026年11月11日投资者关系活动记录表",
        )

    def test_nan_is_not_treated_as_text(self) -> None:
        self.assertEqual(_s(float("nan")), "")
        self.assertEqual(_s("nan"), "")
        self.assertEqual(_first(float("nan"), "", "有效值"), "有效值")
        self.assertEqual(_first(float("nan"), None), "")


class SourceAdapterTests(unittest.TestCase):
    """新闻联播适配器：AkShare 1.20.x 的 date/title/content 列与 8 位日期。"""

    def test_combine_dt_normalizes_eight_digit_date(self) -> None:
        self.assertEqual(_combine_dt("20261218", "19:00:00"), "2026-12-18T19:00:00+08:00")
        self.assertEqual(_combine_dt("2026-12-18", "19:00:00"), "2026-12-18T19:00:00+08:00")
        self.assertEqual(_combine_dt("20261218", None), "2026-12-18T00:00:00+08:00")

    def test_cctv_parses_akshare_1_20_columns(self) -> None:
        frame = FakeFrame(
            ["date", "title", "content"],
            [
                {"date": "20261218", "title": "我国经济运行总体平稳", "content": "新闻联播报道，经济运行总体平稳。"},
                {"date": "20261218", "title": "", "content": "国际简讯：多国关注能源价格。"},
                {"date": "20261218", "title": "", "content": ""},
            ],
        )
        fake = fake_akshare(news_cctv=frame)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            docs = _fetch_cctv(5, "20261218")
        self.assertEqual(len(docs), 2)
        self.assertEqual(docs[0].title, "新闻联播：我国经济运行总体平稳")
        self.assertEqual(docs[0].published_at, "2026-12-18T19:00:00+08:00")
        self.assertEqual(docs[0].tier, "T1")
        self.assertEqual(docs[0].group, "state")
        self.assertEqual(docs[0].content, "新闻联播报道，经济运行总体平稳。")
        # 只有正文没有标题时用正文兜底，不能生成“新闻联播：”这样的空标题。
        self.assertTrue(docs[1].title.startswith("新闻联播：国际简讯"))
        self.assertNotEqual(docs[1].title.strip(), "新闻联播：")
        self.assertEqual(docs[1].published_at, "2026-12-18T19:00:00+08:00")

    def test_cctv_still_accepts_chinese_columns(self) -> None:
        frame = FakeFrame(
            ["日期", "标题", "内容"],
            [{"日期": "2026-12-17", "标题": "国常会部署稳增长", "内容": "国务院常务会议部署稳增长措施。"}],
        )
        fake = fake_akshare(news_cctv=frame)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            docs = _fetch_cctv(5, "20261218")
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].title, "新闻联播：国常会部署稳增长")
        self.assertEqual(docs[0].published_at, "2026-12-17T19:00:00+08:00")


class MarketAdapterTests(unittest.TestCase):
    """AkShare 行情适配器：龙虎榜/千股千评/涨停池/两融/资金流，全部用录制样本 + 标准库假接口。"""

    def _provider(self, fake, code: str = "", trade_date: str = "20261218") -> AkShareMarketProvider:
        provider = AkShareMarketProvider(trade_date=trade_date, with_sector=False)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            if code:
                return provider.get_snapshot(make_event(code))
            return provider

    def test_lhb_unlisted_keeps_none_and_listed_ratio_is_deduplicated(self) -> None:
        day = "2026-12-18"
        lhb = FakeFrame(
            _LHB_COLUMNS,
            [
                # 002197 同一天同金额重复两条（同原因）+ 不同上榜原因同统计一条 → 只算一次。
                {"代码": "002197", "机构买入净额": 80_000_000, "市场总成交额": 700_000_000, "上榜原因": "日涨幅偏离值达7%", "上榜日期": day},
                {"代码": "002197", "机构买入净额": 80_000_000, "市场总成交额": 700_000_000, "上榜原因": "日涨幅偏离值达7%", "上榜日期": day},
                {"代码": "002197", "机构买入净额": 80_000_000, "市场总成交额": 700_000_000, "上榜原因": "连续三日涨幅偏离值累计达20%", "上榜日期": day},
                # 300144 两天上榜：按净买额合计/成交额合计加权，而不是把每日比值相加。
                {"代码": "300144", "机构买入净额": 30_000_000, "市场总成交额": 300_000_000, "上榜日期": "2026-12-17"},
                {"代码": "300144", "机构买入净额": -10_000_000, "市场总成交额": 100_000_000, "上榜日期": day},
                # 300692 上榜但机构净买为 0：是真实的 0 值观察，但不单独构成行情数据。
                {"代码": "300692", "机构买入净额": 0, "市场总成交额": 500_000_000, "上榜日期": day},
            ],
        )
        calls: Counter = Counter()
        fake = recorded_akshare(calls, stock_lhb_jgmmtj_em=lhb)
        provider = AkShareMarketProvider(trade_date="20261218", with_sector=False)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            listed = provider.get_snapshot(make_event("002197"))
            weighted = provider.get_snapshot(make_event("300144"))
            zero = provider.get_snapshot(make_event("300692"))
            unlisted = provider.get_snapshot(make_event("000506"))

        self.assertAlmostEqual(listed.lhb_institution_net_ratio, 80_000_000 / 700_000_000, places=6)
        self.assertAlmostEqual(weighted.lhb_institution_net_ratio, 20_000_000 / 400_000_000, places=6)
        self.assertEqual(zero.lhb_institution_net_ratio, 0.0)
        self.assertFalse(zero.has_market_data)
        self.assertIsNone(market_confirmation(zero).score)
        self.assertEqual(market_confirmation(zero).coverage, 0.0)

        # 核心修复：未上榜 → None，而不是 0.0；不生成“机构 +0.0%”假证据。
        self.assertIsNone(unlisted.lhb_institution_net_ratio)
        self.assertEqual(collect_evidence([], [], unlisted, NOW), [])
        self.assertFalse(unlisted.has_market_data)
        self.assertIsNone(market_confirmation(unlisted).score)
        self.assertFalse(any("龙虎榜" in w for w in unlisted.warnings))
        # 整表只请求一次。
        self.assertEqual(calls["stock_lhb_jgmmtj_em"], 1)

    def test_lhb_error_is_warned_without_default_zero(self) -> None:
        fake = recorded_akshare(stock_lhb_jgmmtj_em=RuntimeError("lhb down"))
        snapshot = self._provider(fake, "000506")
        self.assertIsNone(snapshot.lhb_institution_net_ratio)
        self.assertTrue(any("龙虎榜失败: RuntimeError" in w for w in snapshot.warnings))
        self.assertEqual(collect_evidence([], [], snapshot, NOW), [])

    def test_margin_five_day_change_and_exchange_routing(self) -> None:
        calls: Counter = Counter()
        fake = recorded_akshare(calls)
        provider = AkShareMarketProvider(trade_date="20261218", with_sector=False)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            szse = provider.get_snapshot(make_event("300144"))
            sse = provider.get_snapshot(make_event("600519"))
            bse = provider.get_snapshot(make_event("920201"))
            not_underlying = provider.get_snapshot(make_event("000506"))

        self.assertAlmostEqual(szse.margin_change_5d, 782062874 / 771618308 - 1, places=6)
        self.assertAlmostEqual(sse.margin_change_5d, 14515258665 / 14689056346 - 1, places=6)
        self.assertAlmostEqual(bse.margin_change_5d, 11128103 / 12000691 - 1, places=6)
        self.assertIsNone(not_underlying.margin_change_5d)
        self.assertFalse(any("融资余额" in w for w in not_underlying.warnings))
        # 每个交易所只从 12-18 回看到 12-11 共 6 个工作日，并跨股票复用缓存。
        self.assertEqual(calls["stock_margin_detail_szse"], 6)
        self.assertEqual(calls["stock_margin_detail_sse"], 6)
        self.assertEqual(calls["stock_margin_detail_bse"], 6)

    def test_margin_is_tolerated_when_history_short_or_api_fails(self) -> None:
        short_series = margin_series(
            "证券代码", {"20261218": {"300144": 782062874.0}, "20261217": {"300144": 801005574.0}}
        )
        fake_short = recorded_akshare(stock_margin_detail_szse=short_series)
        snapshot = self._provider(fake_short, "300144")
        self.assertIsNone(snapshot.margin_change_5d)
        self.assertTrue(any("融资余额历史不足" in w for w in snapshot.warnings))

        fake_sse_down = recorded_akshare(
            stock_margin_detail_sse=ValueError("Length mismatch: Expected axis has 0 elements")
        )
        snapshot = self._provider(fake_sse_down, "600519")
        self.assertIsNone(snapshot.margin_change_5d)
        self.assertTrue(any("未取到融资余额明细" in w for w in snapshot.warnings))

        # 锚定日（12-18）读不到时向前顺延到有数据的最近交易日，不报错也不写 0。
        by_date: dict[str, dict[str, float]] = {
            d: {"600519": 1000.0 + i} for i, d in enumerate(["20261217", "20261216", "20261215", "20261214", "20261211", "20261210"])
        }

        def sse_flaky(date: str) -> FakeFrame:
            if date == "20261218":
                raise ValueError("Length mismatch")
            return margin_series("标的证券代码", {date: by_date[date]})(date)

        fake_flaky = recorded_akshare(stock_margin_detail_sse=sse_flaky)
        snapshot = self._provider(fake_flaky, "600519")
        self.assertNotIn("融资余额失败", " ".join(snapshot.warnings))
        # 最新有效交易日顺延到 12-17（余额 1000），5 个交易日前为 12-10（余额 1005）。
        self.assertAlmostEqual(snapshot.margin_change_5d, 1000 / 1005 - 1, places=6)

    def test_code_normalization_and_exchange_routing(self) -> None:
        self.assertEqual(_norm_code("SZ000506"), "000506")
        self.assertEqual(_norm_code("920201.0"), "920201")
        self.assertEqual(_norm_code(519.0), "000519")
        self.assertEqual(_norm_code(""), "")
        self.assertEqual(_margin_exchange("600519"), "sse")
        self.assertEqual(_margin_exchange("000506"), "szse")
        self.assertEqual(_margin_exchange("300144"), "szse")
        self.assertEqual(_margin_exchange("920201"), "bse")
        self.assertEqual(_margin_exchange("830799"), "bse")
        self.assertEqual(_margin_exchange(""), "")

    def test_margin_only_is_not_market_confirmation_or_market_data(self) -> None:
        szse = {
            d: {"300692": v}
            for d, v in {
                "20261218": 500_000_000.0,
                "20261217": 480_000_000.0,
                "20261216": 460_000_000.0,
                "20261215": 440_000_000.0,
                "20261214": 420_000_000.0,
                "20261211": 400_000_000.0,
            }.items()
        }
        fake = recorded_akshare(
            stock_margin_detail_szse=margin_series("证券代码", szse),
            stock_zt_pool_em=FakeFrame(_LIMIT_UP_COLUMNS, [{"代码": "920571", "名称": "北证示例", "连板数": 3, "涨停统计": "5/3"}]),
        )
        snapshot = self._provider(fake, "300692")
        self.assertAlmostEqual(snapshot.margin_change_5d, 0.25, places=6)
        # 涨停池查到了别的股票 → limit_up=False；但没有任何价格/成交字段。
        self.assertIs(snapshot.limit_up, False)
        self.assertFalse(snapshot.has_market_data)
        confirmation = market_confirmation(snapshot)
        self.assertIsNone(confirmation.score)
        self.assertEqual(confirmation.coverage, 0.0)
        self.assertEqual(confirmation.components, {})
        # 单独 limit_up=False 不生成假的情绪烈度 0 分项。
        _, heat_components = compute_emotion_heat({}, 0.0, None, snapshot)
        self.assertIsNone(heat_components["limit_up"])

        # 融资余额是机构态度的行为代理（权重 0.15 → 会输出 institution 组），
        # 但不进入关注度行情确认；告警仍应提示未接行情。
        docs = [make_event_doc("e1", "示例科技签订5.2亿元设备合同", "合同金额5.2亿元。", "2026-12-18T10:00:00+08:00", code="300692")]
        now = parse_dt("2026-12-21T11:00:00+08:00")
        score, evidence, attention = score_event(make_event("300692"), docs, snapshot, None, now)
        self.assertEqual([e.source for e in evidence], ["融资融券"])
        self.assertAlmostEqual(evidence[0].stance, 0.848, places=2)  # tanh(0.25*5)
        self.assertEqual(score.groups["institution"].evidence_count, 1)
        self.assertAlmostEqual(score.groups["institution"].confidence, 0.146, places=3)
        self.assertNotIn("retail", score.groups)
        self.assertIsNone(score.emotion_heat)
        self.assertIsNone(attention.subscores["market_confirmation"])
        self.assertEqual(attention.market.coverage, 0.0)
        self.assertTrue(any("未接行情" in note for note in attention.notes))
        self.assertIn("no_market_data", [a["code"] for a in score.alerts])

    def test_margin_summary_line_in_report(self) -> None:
        score = EventScore(
            event_id="evt_300144",
            computed_at="2026-12-21T11:00:00+08:00",
            attention=10.0,
            groups={},
            dispersion=None,
            emotion_heat=None,
            mood=None,
            stage="信号不足",
            stage_reason="",
            confidence=0.3,
            alerts=[],
            detail={},
            rank_score=10.0,
        )
        with_margin = _event_data(
            EventBundle(
                event=make_event("300144"),
                score=score,
                market=MarketSnapshot(margin_change_5d=782062874 / 771618308 - 1, limit_up=False),
            )
        )
        self.assertIn("融资余额5日 +1.4%", with_margin["market_summary"])
        self.assertNotIn("龙虎榜", with_margin["market_summary"])
        no_margin = _event_data(
            EventBundle(
                event=make_event("300144"),
                score=score,
                market=MarketSnapshot(lhb_institution_net_ratio=0.0, limit_up=False),
            )
        )
        self.assertEqual(no_margin["market_summary"], "")

    def test_comment_rank_never_written_to_hot_rank(self) -> None:
        hot = FakeFrame(
            _HOT_COLUMNS,
            [
                {"当前排名": 47, "代码": "SZ000506", "股票名称": "招金黄金"},
                {"当前排名": 101, "代码": "SZ300692", "股票名称": "中赋科技"},
            ],
        )
        comment = FakeFrame(
            _COMMENT_COLUMNS,
            [
                {"代码": "300144", "名称": "宋城演艺", "机构参与度": 30.03, "目前排名": 1929, "关注指数": 84.0},
                {"代码": "000506", "名称": "招金黄金", "机构参与度": 24.26, "目前排名": 2670, "关注指数": 88.0},
                {"代码": "300692", "名称": "中赋科技", "机构参与度": 29.22, "目前排名": 2093, "关注指数": 67.6},
            ],
        )
        calls: Counter = Counter()
        fake = recorded_akshare(calls, stock_hot_rank_em=hot, stock_comment_em=comment)
        provider = AkShareMarketProvider(trade_date="20261218", with_sector=False)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            s_300144 = provider.get_snapshot(make_event("300144"))
            s_000506 = provider.get_snapshot(make_event("000506"))
            s_300692 = provider.get_snapshot(make_event("300692"))

        # 千股千评的“目前排名”是数千名的全市场排名，绝不能写进 1–100 的人气榜字段。
        self.assertIsNone(s_300144.hot_rank)
        self.assertAlmostEqual(s_300144.institution_participation, 0.3003, places=4)
        self.assertEqual(s_300144.attention_index, 84.0)
        self.assertEqual(s_000506.hot_rank, 47)  # 来自人气榜而不是千股千评的 2670
        self.assertAlmostEqual(s_000506.institution_participation, 0.2426, places=4)
        self.assertEqual(s_000506.attention_index, 88.0)
        self.assertTrue(s_000506.has_market_data)
        self.assertIsNone(s_300692.hot_rank)  # 人气榜第 101 名超出 1–100，不入表
        self.assertAlmostEqual(s_300692.institution_participation, 0.2922, places=4)
        self.assertEqual(calls["stock_hot_rank_em"], 1)
        self.assertEqual(calls["stock_comment_em"], 1)
        # 机构参与度/关注指数/融资余额都不是价格成交确认，不能独自抬高行情覆盖率。
        self.assertFalse(s_300144.has_market_data)
        self.assertIsNone(market_confirmation(MarketSnapshot(institution_participation=0.3, attention_index=84.0)).score)

    def test_limit_up_pool_hit_miss_and_emotion_heat(self) -> None:
        pool = FakeFrame(
            _LIMIT_UP_COLUMNS,
            [
                {"代码": "920571", "名称": "北证示例", "连板数": 3, "涨停统计": "5/3", "涨跌幅": 29.98},
                {"代码": "300144", "名称": "创业示例", "连板数": float("nan"), "涨停统计": "4/2", "涨跌幅": 20.0},
            ],
        )
        fake = recorded_akshare(stock_zt_pool_em=pool)
        provider = AkShareMarketProvider(trade_date="20261218", with_sector=False)
        with mock.patch.dict(sys.modules, {"akshare": fake}):
            hit = provider.get_snapshot(make_event("920571"))
            fallback = provider.get_snapshot(make_event("300144"))
            miss = provider.get_snapshot(make_event("000506"))

        self.assertIs(hit.limit_up, True)
        self.assertEqual(hit.limit_up_streak, 3)
        self.assertTrue(hit.has_market_data)
        self.assertEqual(market_confirmation(hit).score, 99.0)  # 75 + 8*3
        self.assertEqual(market_confirmation(hit).coverage, 0.05)
        self.assertEqual(compute_emotion_heat({}, 0.0, None, hit)[1]["limit_up"], 99.0)

        self.assertIs(fallback.limit_up, True)
        self.assertEqual(fallback.limit_up_streak, 2)  # 连板数缺失时取“4/2”的斜杠后数字
        self.assertEqual(compute_emotion_heat({}, 0.0, None, fallback)[1]["limit_up"], 91.0)

        # 未命中涨停池 → limit_up=False，但没有任何其它行情字段时不能算“有行情”。
        self.assertIs(miss.limit_up, False)
        self.assertEqual(miss.limit_up_streak, 0)
        self.assertIsNone(miss.lhb_institution_net_ratio)
        self.assertIsNone(miss.margin_change_5d)
        self.assertFalse(miss.has_market_data)
        self.assertIsNone(market_confirmation(miss).score)
        self.assertIsNone(compute_emotion_heat({}, 0.0, None, miss)[1]["limit_up"])

    def test_hist_and_flow_still_count_when_limit_up_false(self) -> None:
        # 000506 式快照：日线 + 资金流成功，涨停池未命中；limit_up=False 只在有实质字段时
        # 才作为 0 值分项参与行情确认。
        hist_rows = []
        for i, (amount, volume) in enumerate(zip([100, 110, 120, 130, 140, 150, 160, 1000], [10, 10, 10, 10, 10, 10, 10, 20])):
            hist_rows.append(
                {
                    "日期": f"2026-12-{8 + i:02d}",
                    "成交量": volume,
                    "成交额": amount,
                    "涨跌幅": -2.44 if i == 7 else 1.0,
                    "换手率": 2.37 if i == 7 else 1.5,
                }
            )
        hist = FakeFrame(
            ["日期", "股票代码", "开盘", "收盘", "最高", "最低", "成交量", "成交额", "振幅", "涨跌幅", "涨跌额", "换手率"],
            hist_rows,
        )
        flow = FakeFrame(
            ["日期", "收盘价", "涨跌幅", "主力净流入-净额", "主力净流入-净占比", "超大单净流入-净额", "超大单净流入-净占比",
             "大单净流入-净额", "大单净流入-净占比", "中单净流入-净额", "中单净流入-净占比", "小单净流入-净额", "小单净流入-净占比"],
            [
                {"日期": "2026-12-17", "小单净流入-净占比": -5.0, "大单净流入-净占比": 1.0, "超大单净流入-净占比": 0.5},
                {"日期": "2026-12-18", "小单净流入-净占比": -15.88, "大单净流入-净占比": 2.5, "超大单净流入-净占比": 1.37},
            ],
        )
        pool = FakeFrame(_LIMIT_UP_COLUMNS, [{"代码": "920571", "名称": "北证示例", "连板数": 3, "涨停统计": "5/3"}])
        fake = recorded_akshare(stock_zh_a_hist=hist, stock_individual_fund_flow=flow, stock_zt_pool_em=pool)
        snapshot = self._provider(fake, "000506")

        self.assertEqual(snapshot.pct_chg, -2.44)
        self.assertEqual(snapshot.turnover_pct, 2.37)
        self.assertEqual(snapshot.turnover_percentile, 1.0)
        self.assertEqual(snapshot.volume_ratio, 2.0)
        self.assertEqual(snapshot.retail_net_ratio, -0.1588)
        self.assertEqual(snapshot.institution_net_ratio, 0.0387)
        self.assertIs(snapshot.limit_up, False)
        self.assertIsNone(snapshot.lhb_institution_net_ratio)
        self.assertIsNone(snapshot.hot_rank)
        self.assertTrue(snapshot.has_market_data)

        confirmation = market_confirmation(snapshot)
        self.assertAlmostEqual(confirmation.coverage, 0.80, places=3)  # turnover .35 + volume .15 + price .25 + limit .05
        self.assertEqual(confirmation.score, 56.5)
        self.assertEqual(confirmation.components["limit_up"], 0.0)
        self.assertIsNone(confirmation.components["lhb"])
        self.assertEqual(compute_emotion_heat({}, 0.0, None, snapshot)[1]["limit_up"], 0.0)
        sources = [e.source for e in collect_evidence([], [], snapshot, NOW)]
        self.assertEqual(sources, ["行情数据", "行情数据"])
        self.assertFalse(any("龙虎榜" in e.source for e in collect_evidence([], [], snapshot, NOW)))


class MarketDataFlagTests(unittest.TestCase):
    """has_market_data 与行情确认口径：0 值观察不能单独虚增覆盖率。"""

    def test_zero_observations_do_not_count_as_market_data(self) -> None:
        snapshots = [
            MarketSnapshot(limit_up=False, limit_up_streak=0),
            MarketSnapshot(lhb_institution_net_ratio=0.0),
            MarketSnapshot(limit_up=False, limit_up_streak=0, lhb_institution_net_ratio=0.0),
            MarketSnapshot(margin_change_5d=0.02),
            MarketSnapshot(institution_participation=0.30, attention_index=84.0, prior_attention=88.0),
        ]
        for snapshot in snapshots:
            with self.subTest(snapshot=snapshot):
                self.assertFalse(snapshot.has_market_data)
                confirmation = market_confirmation(snapshot)
                self.assertIsNone(confirmation.score)
                self.assertEqual(confirmation.coverage, 0.0)
                self.assertEqual(confirmation.components, {})
                # 资金流（小单/大单）与龙虎榜都不存在时，不能凭空生成“行情数据”行为证据。
                self.assertFalse(any(e.source == "行情数据" for e in collect_evidence([], [], snapshot, NOW)))
        # 只有 limit_up=False / 机构参与度 / 关注指数时，没有任何行为证据。
        for snapshot in (
            MarketSnapshot(limit_up=False, limit_up_streak=0),
            MarketSnapshot(institution_participation=0.30, attention_index=84.0, prior_attention=88.0),
        ):
            self.assertEqual(collect_evidence([], [], snapshot, NOW), [])

    def test_real_fields_and_nonzero_lhb_still_count(self) -> None:
        for snapshot in (
            MarketSnapshot(limit_up=True, limit_up_streak=1),
            MarketSnapshot(lhb_institution_net_ratio=0.05),
            MarketSnapshot(lhb_institution_net_ratio=-0.05),
            MarketSnapshot(pct_chg=1.0),
            MarketSnapshot(turnover_pct=2.0),
            MarketSnapshot(turnover_percentile=0.5),
            MarketSnapshot(volume_ratio=1.5),
            MarketSnapshot(sector_up_ratio=0.6),
            MarketSnapshot(hot_rank=47),
            MarketSnapshot(retail_net_ratio=0.05),
            MarketSnapshot(institution_net_ratio=0.03),
        ):
            with self.subTest(snapshot=snapshot):
                self.assertTrue(snapshot.has_market_data)

    def test_attention_coverage_not_inflated_by_zero_observations(self) -> None:
        docs = [
            make_doc("d1", "财联社", "低空经济政策落地", "政策支持低空经济基础设施建设。", "2026-11-12T08:00:00+08:00"),
            make_doc("d2", "券商研报", "低空经济点评", "政策力度超出预期。", "2026-11-12T09:00:00+08:00", tier="T2"),
        ]
        analyses = [DocAnalysis(is_event=True) for _ in docs]
        baseline = compute_attention(docs, analyses, None, NOW)
        self.assertAlmostEqual(baseline.coverage, 0.4, places=3)

        for snapshot in (
            MarketSnapshot(limit_up=False, limit_up_streak=0),
            MarketSnapshot(lhb_institution_net_ratio=0.0),
            MarketSnapshot(limit_up=False, lhb_institution_net_ratio=0.0),
            MarketSnapshot(margin_change_5d=0.02),
            MarketSnapshot(institution_participation=0.30, attention_index=84.0),
        ):
            with self.subTest(snapshot=snapshot):
                result = compute_attention(docs, analyses, [snapshot], NOW)
                self.assertEqual(result.subscores["market_confirmation"], None)
                self.assertEqual(result.market.coverage, 0.0)
                self.assertAlmostEqual(result.coverage, 0.4, places=3)
                self.assertTrue(any("未接行情" in note for note in result.notes))

        # limit_up=False 与真实涨跌幅同现时，0 值分项才生效，覆盖率 = price .25 + limit .05。
        mixed = compute_attention(docs, analyses, [MarketSnapshot(limit_up=False, pct_chg=2.0)], NOW)
        self.assertAlmostEqual(mixed.market.coverage, 0.30, places=3)
        self.assertEqual(mixed.subscores["market_confirmation"], 17.5)
        self.assertEqual(mixed.market.components["limit_up"], 0.0)

        # 只有人气榜时：人气榜是真实字段，关注度可以计入 hot_rank 子项，但没有价格/成交确认。
        hot_only = compute_attention(docs, analyses, [MarketSnapshot(hot_rank=47)], NOW)
        self.assertIsNone(hot_only.subscores["market_confirmation"])
        self.assertEqual(hot_only.market.coverage, 0.0)
        self.assertEqual(hot_only.subscores["hot_rank"], 54.0)
        self.assertAlmostEqual(hot_only.coverage, 0.55, places=3)
        self.assertTrue(any("缺少价格/成交确认" in note for note in hot_only.notes))


class LLMClientTests(unittest.TestCase):
    def test_retries_without_response_format(self) -> None:
        class FakeClient(OpenAICompatClient):
            def __init__(self) -> None:
                super().__init__("https://example.invalid/v1", "test-key", "test-model")
                self.calls: list[dict] = []

            def _post(self, payload: dict) -> LLMCallResult:
                self.calls.append(dict(payload))
                if "response_format" in payload:
                    raise LLMError("provider does not support response_format", status=400)
                return LLMCallResult(data={"ok": True}, model="test-model", usage={}, raw_content="{}")

        client = FakeClient()
        result = client.chat_json("system", "user")
        self.assertEqual(result.data, {"ok": True})
        self.assertEqual(len(client.calls), 2)
        self.assertIn("response_format", client.calls[0])
        self.assertNotIn("response_format", client.calls[1])


class PipelineAndReportTests(unittest.TestCase):
    def test_demo_end_to_end_and_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = run_demo(db_path=Path(tmp) / "demo.db", use_llm=False)
            self.assertEqual(len(result.bundles), 5)
            self.assertEqual(result.errors, [])
            self.assertTrue(all(bundle.score.attention > 0 for bundle in result.bundles))
            self.assertTrue(all(bundle.score.groups for bundle in result.bundles))

            data = build_report_data(result)
            self.assertEqual(data["overview"]["total_events"], 5)
            self.assertEqual(data["overview"]["total_docs"], 21)  # 22 篇中 1 篇招聘噪声未进入事件
            self.assertGreater(data["overview"]["avg_attention"], 0)

            html = render_html(data)
            self.assertIn("<!DOCTYPE html>", html)
            self.assertIn("示例航空", html)
            self.assertIn("散户", html)
            self.assertIn("国家/政策", html)
            self.assertNotIn("<script", html.lower())
            self.assertNotIn("<link", html.lower())

    def test_html_escapes_event_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = run_demo(db_path=Path(tmp) / "demo.db", use_llm=False)
            data = build_report_data(result)
            data["events"][0]["event"]["title"] = "<script>alert(1)</script>"
            html = render_html(data)
            self.assertNotIn("<script>alert(1)</script>", html)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_adhoc_noise_returns_no_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = run_adhoc(
                "示例科技启动2027届校园招聘",
                "示例科技启动2027届校园招聘，面向算法、产品、运营等岗位。",
                source="财联社",
                tier="T1.5",
                db_path=Path(tmp) / "adhoc.db",
                use_llm=False,
                with_market=False,
            )
            self.assertEqual(result.bundles, [])

    def test_adhoc_event_returns_only_its_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = run_adhoc(
                "示例智造(999002)签订5.2亿元设备合同",
                "示例智造(999002)公告，公司与某能源集团签订设备采购合同，合同金额5.2亿元，约占2025年营收32%。",
                source="巨潮资讯",
                tier="T0",
                group="company",
                db_path=Path(tmp) / "adhoc.db",
                use_llm=False,
                with_market=False,
            )
            self.assertEqual(len(result.bundles), 1)
            self.assertIn("5.2亿元", result.bundles[0].event.summary)

    def test_report_mode_analyzer_label(self) -> None:
        self.assertIn("已保存评分", _analyzer_label("report"))


class HeuristicTests(unittest.TestCase):
    def test_noise_is_not_an_event(self) -> None:
        doc = make_doc(
            "noise",
            "财联社",
            "示例科技启动2027届校园招聘",
            "示例科技启动2027届校园招聘，欢迎应届生投递。",
            "2026-11-12T10:20:00+08:00",
        )
        analysis = HeuristicAnalyzer().analyze(doc)
        self.assertFalse(analysis.is_event)

    def test_abnormal_move_is_market_event(self) -> None:
        doc = make_doc(
            "abnormal",
            "巨潮资讯",
            "英力特(000635) 股票交易异常波动公告",
            "英力特股票交易异常波动，公司自查并说明。",
            "2026-11-12T20:00:00+08:00",
            tier="T0",
            group="company",
        )
        analysis = HeuristicAnalyzer().analyze(doc)
        self.assertTrue(analysis.is_event)
        self.assertEqual(analysis.event_type, "市场异动")

    def test_investor_relations_record_is_noise(self) -> None:
        doc = make_doc(
            "ir-record",
            "巨潮资讯",
            "侨源股份(301286) 2026年11月11日-2026年11月12日投资者关系活动记录表",
            "侨源股份投资者关系活动记录表，公司介绍经营情况。",
            "2026-11-12T20:00:00+08:00",
            tier="T0",
            group="company",
        )
        analysis = HeuristicAnalyzer().analyze(doc)
        self.assertFalse(analysis.is_event)

    def test_policy_is_detected_as_state_event(self) -> None:
        doc = make_doc(
            "policy",
            "新闻联播",
            "国务院常务会议部署低空经济基础设施建设",
            "国务院常务会议指出，要加快低空经济基础设施建设，完善空域管理。",
            "2026-11-11T19:05:00+08:00",
            tier="T1",
            group="state",
        )
        analysis = HeuristicAnalyzer().analyze(doc)
        self.assertTrue(analysis.is_event)
        self.assertEqual(analysis.event_type, "政策支持")
        self.assertEqual(analysis.speaker_group, "state")


if __name__ == "__main__":
    unittest.main()
