"""核心链路测试：关注度降级、群体态度、事件归并、报告生成。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from finhot.analyze.heuristic import HeuristicAnalyzer
from finhot.analyze.llm import LLMCallResult, LLMError, OpenAICompatClient
from finhot.cluster import build_events
from finhot.models import Document, DocAnalysis, MarketSnapshot
from finhot.pipeline import run_adhoc, run_demo
from finhot.report.builder import build_report_data
from finhot.report.html import render_html
from finhot.report.markdown import _analyzer_label
from finhot.scoring.attention import compute_attention, market_confirmation
from finhot.scoring.attitude import aggregate_groups, collect_evidence, compute_dispersion
from finhot.sources import _clean_notice_title, _first, _s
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
