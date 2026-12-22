"""Offline tests for the optional dfmodel pre-read (no network: urlopen is faked)."""

import gzip
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from polymarket_radar import cli, server
from polymarket_radar.store import Store
from polymarket_radar.echo import ai, app, sources

KEY = "sk-test-secret-key-0123456789"


def verdict(**over):
    base = dict(
        relevant="same_event", is_quote=False, stance="counter",
        origin="Reuters（由 MLQ.ai 转述）", quote_value=None,
        evidence="标题为“Nvidia halts China shipments”，报道称…",
        reason="报道称暂停出货，反证。", confidence=0.8,
    )
    base.update(over)
    return base


def reply(data, *, tool=True, model="group/auto-dfmodel", usage=None):
    message = {"role": "assistant", "content": ""}
    if tool:
        message["tool_calls"] = [{
            "id": "call_1", "type": "function",
            "function": {"name": "submit_verdict",
                         "arguments": data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)},
        }]
    else:
        message["content"] = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return {
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool else "stop"}],
        "usage": usage or {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    }


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def answer(data, **kw):
    """A urlopen replacement that returns a fresh response object for every call."""
    payload = json.dumps(reply(data, **kw), ensure_ascii=False).encode()

    def fake(request, timeout=None):
        return FakeResponse(payload)

    return fake


def case_doc(i, title, text="", **over):
    # The default publisher is reuters.com so the fixture verdict's origin ("reuters") is the
    # publisher: the program then marks the item first-hand rather than a relay.
    row = dict(ts=1796111300 + i * 60, kind="news", title=title, source="Reuters " + str(i),
               url="https://www.reuters.com/" + str(i), text=text, reviewed=False)
    row.update(over)
    return row


def report_of(docs, **extra):
    data = app.builtin("demo")
    data["documents"] = docs
    data.update(extra)
    return data


class NormalizeTests(unittest.TestCase):
    def doc(self, title="Nvidia halts China AI chip shipments", text="Reuters reported the halt."):
        return {"id": 0, "t": 1796111300, "title": title, "text": text,
                "url": "https://news.example/a", "source": "X"}

    def test_verbatim_evidence_and_quote_fragment(self):
        doc = self.doc()
        rec = ai.normalize_verdict(verdict(evidence="Nvidia halts China AI chip shipments"), doc)
        self.assertTrue(rec["evidence_verified"])
        self.assertEqual(rec["evidence"], "Nvidia halts China AI chip shipments")
        self.assertEqual(rec["evidence_said"], "")
        # The model wraps the quote in qualifiers: keep the longest real slice.
        rec = ai.normalize_verdict(
            verdict(evidence="标题为“Nvidia halts China AI chip shipments”，报道称亏损"), doc)
        self.assertTrue(rec["evidence_verified"])
        self.assertEqual(rec["evidence"], "Nvidia halts China AI chip shipments")
        self.assertIn("标题为", rec["evidence_said"])

    def test_paraphrase_or_url_is_not_verified(self):
        doc = self.doc()
        rec = ai.normalize_verdict(verdict(evidence="英伟达暂停对华AI芯片出货"), doc)
        self.assertFalse(rec["evidence_verified"])
        self.assertEqual(rec["evidence"], "")
        self.assertEqual(rec["evidence_said"], "英伟达暂停对华AI芯片出货")
        rec = ai.normalize_verdict(verdict(evidence="https://news.example/a"), doc)
        self.assertFalse(rec["evidence_verified"])
        rec = ai.normalize_verdict(verdict(evidence=""), doc)
        self.assertFalse(rec["evidence_verified"])

    def test_enums_numbers_origin_and_confidence_are_coerced(self):
        rec = ai.normalize_verdict(
            verdict(relevant="maybe", kind="blog", stance="against", quote_value="82.5%",
                    origin="Unknown", confidence=7, is_quote="true"), self.doc())
        self.assertEqual(rec["relevant"], "unclear")
        # The model's own kind is ignored; with no usable origin the item is a relay.
        self.assertEqual(rec["kind"], "relay")
        self.assertFalse(rec["origin_named"])
        self.assertEqual(rec["stance"], "unknown")
        self.assertEqual(rec["quote_value"], 82.5)
        self.assertEqual(rec["origin"], "news.example")  # junk origin falls back to the URL host
        self.assertEqual(rec["confidence"], 1.0)
        self.assertTrue(rec["is_quote"])
        rec = ai.normalize_verdict(
            verdict(origin="Bing News · 英文", quote_value=True, confidence="nan"), self.doc())
        self.assertEqual(rec["origin"], "news.example")  # channel labels are not publishers
        self.assertIsNone(rec["quote_value"])
        self.assertIsNone(rec["confidence"])
        rec = ai.normalize_verdict(verdict(quote_value=250, origin="路透社（转述自新华社）"), self.doc())
        self.assertIsNone(rec["quote_value"])
        self.assertEqual(rec["origin"], "路透社")
        self.assertTrue(rec["origin_named"])
        self.assertEqual(ai.normalize_verdict({"is_quote": True}, self.doc())["relevant"], "unclear")

    def test_publisher_is_preferred_over_channels_and_kept_in_origin(self):
        bing = {"url": "http://www.bing.com/news/apiclick.aspx?ref=FexRss"
                       "&url=https%3a%2f%2fwww.sohu.com%2fa%2f1115769210_114984&c=1",
                "source": "Bing News"}
        rec = ai.normalize_verdict(verdict(origin="Bing News"), dict(self.doc(), **bing))
        self.assertEqual(rec["origin"], "sohu")
        rec = ai.normalize_verdict(verdict(origin="bing news / financefeeds.com"), dict(self.doc(), **bing))
        self.assertEqual(rec["origin"], "financefeeds")
        google = {"url": "https://news.google.com/rss/articles/abc?oc=5", "source": "金十数据"}
        rec = ai.normalize_verdict(verdict(origin="Google News"), dict(self.doc(), **google))
        self.assertEqual(rec["origin"], "金十数据")
        rec = ai.normalize_verdict(verdict(origin="金十数据（Google News 聚合）"), dict(self.doc(), **google))
        self.assertEqual(rec["origin"], "金十数据")
        # A venue named in the headline is not the publisher; the real host wins.
        rec = ai.normalize_verdict(verdict(origin="polymarket"), self.doc())
        self.assertEqual(rec["origin"], "news.example")
        poly = dict(self.doc(), url="https://www.polymarket.com/event/example")
        rec = ai.normalize_verdict(verdict(origin="polymarket"), poly)
        self.assertEqual(rec["origin"], "polymarket")
        # Domain suffixes and spacing collapse so one outlet lands in one source group.
        self.assertEqual(ai.normalize_verdict(verdict(origin="Reuters.com"), self.doc())["origin"], "reuters")
        self.assertEqual(ai.normalize_verdict(verdict(origin="goldman sachs"), self.doc())["origin"], "goldmansachs")
        self.assertEqual(ai.normalize_verdict(verdict(origin="www.tmgm.com"), self.doc())["origin"], "tmgm")

    def test_user_prompt_shows_real_publisher_link_for_redirects(self):
        bing = dict(self.doc(), id=3, source="Bing News", url=(
            "http://www.bing.com/news/apiclick.aspx?ref=FexRss"
            "&url=https%3a%2f%2fnews.qq.com%2frain%2fa%2f20261220A0CCYJ00&c=1"))
        prompt = ai.user_prompt({"title": "Fed hike?", "outcome": "Yes"}, bing)
        self.assertIn("来源：Bing News", prompt)
        self.assertIn("发布链接：https://news.qq.com/rain/a/20261220A0CCYJ00", prompt)
        self.assertIn("不是发布方", prompt)
        google = dict(self.doc(), id=4, source="金十数据",
                      url="https://news.google.com/rss/articles/abc?oc=5")
        prompt = ai.user_prompt({"title": "Fed hike?", "outcome": "Yes"}, google)
        self.assertIn("Google News 跳转链接", prompt)
        self.assertIn("来源：金十数据", prompt)

    def test_kind_is_computed_from_program_data_not_the_model(self):
        # The model's own kind field is ignored whatever it says.
        doc = self.doc()
        for model_kind in ("primary", "report", "relay", "comment", "notice", "blog", None):
            rec = ai.normalize_verdict(verdict(kind=model_kind), doc)
            self.assertEqual(rec["kind"], "relay", model_kind)  # publisher news.example != reuters
        # Publisher is the named origin: first-hand, and word order/domain spelling do not matter.
        for url, origin in [("https://www.reuters.com/a", "reuters"),
                            ("https://finance.yahoo.com/a", "Yahoo Finance"),
                            ("https://www.theguardian.com/a", "Guardian"),
                            ("https://www.reuters.com/a", "Reuters.com")]:
            item = dict(doc, url=url)
            self.assertEqual(ai.normalize_verdict(verdict(origin=origin), item)["kind"], "primary", url)
        # Publisher is a different outlet: the model's report is a relay of someone else.
        self.assertEqual(ai.normalize_verdict(verdict(origin="ft.com"), doc)["kind"], "relay")
        # Official / government sources are first-hand even when they relay another origin.
        gov = dict(doc, url="https://www.sec.gov/news/press-release/2026-1")
        self.assertEqual(ai.normalize_verdict(verdict(origin="reuters"), gov)["kind"], "primary")
        tier = dict(doc, review={"tier": "T1"})
        self.assertEqual(ai.normalize_verdict(verdict(origin="reuters"), tier)["kind"], "primary")
        # Post, event comment, notice and a human-reviewed primary row are decided by type.
        for kind, expected in [("post", "comment"), ("notice", "notice")]:
            item = dict(doc, kind=kind)
            self.assertEqual(ai.normalize_verdict(verdict(origin="reuters"), item)["kind"], expected)
        comment = dict(doc, source="Polymarket · 事件评论")
        self.assertEqual(ai.normalize_verdict(verdict(origin="reuters"), comment)["kind"], "comment")
        human = dict(doc, kind="primary", reviewed=True)
        self.assertEqual(ai.normalize_verdict(verdict(origin="ft.com"), human)["kind"], "primary")
        # A previous AI draft label is not a human confirmation: the origin still decides.
        draft = dict(doc, kind="primary", reviewed=True, reviewed_by="ai:auto/dfmodel")
        self.assertEqual(ai.normalize_verdict(verdict(origin="ft.com"), draft)["kind"], "relay")
        # Same outlet written in Chinese or with a domain suffix still matches its publisher.
        for url, origin in [("https://www.jin10.com/a", "金十数据"),
                            ("https://www.sohu.com/a", "搜狐"),
                            ("https://finance.yahoo.com/a", "yahoofinance"),
                            ("https://www.enanyang.my/a", "e南洋")]:
            item = dict(doc, url=url)
            self.assertEqual(ai.normalize_verdict(verdict(origin=origin), item)["kind"], "primary", url)
        # Typing a row primary without reviewing it (and without an official source) is not enough,
        # and neither is a junk origin that merely fell back to the publisher.
        typed = dict(doc, kind="primary")
        self.assertEqual(ai.normalize_verdict(verdict(origin="reuters"), typed)["kind"], "relay")
        # The same row with a matching publisher is first-hand, reviewed or not.
        self.assertEqual(ai.normalize_verdict(
            verdict(origin="reuters"), dict(typed, url="https://www.reuters.com/a"))["kind"], "primary")
        for junk in ("", "unknown", "Bing News"):
            rec = ai.normalize_verdict(verdict(origin=junk), dict(doc, url="https://news.example/a"))
            self.assertEqual((rec["origin"], rec["kind"]), ("news.example", "relay"), junk)


class ClientTests(unittest.TestCase):
    def cfg(self, **over):
        base = dict(base_url="http://127.0.0.1:3425/v1", model="auto/dfmodel", cache=None,
                    timeout=5, workers=1, limit=0, use_cache=False, include_local=False)
        base.update(over)
        return ai.Settings(**base)

    def test_forced_tool_call_and_content_fallback(self):
        client = ai.Client(self.cfg())
        with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())) as open_:
            rec = client.judge({"id": 3, "title": "Nvidia halts shipments", "text": ""}, "u")
        body = json.loads(open_.call_args.args[0].data)
        self.assertEqual(body["tool_choice"]["function"]["name"], "submit_verdict")
        self.assertEqual(body["model"], "auto/dfmodel")
        self.assertEqual(rec["id"], 3)
        self.assertFalse(rec["cached"])
        self.assertEqual(rec["returned_model"], "group/auto-dfmodel")
        self.assertEqual(rec["usage"]["total_tokens"], 150)
        # A gateway that rejects forced tools gets one plain JSON request.
        seen = []

        def fake(request, timeout=None):
            seen.append(json.loads(request.data))
            if "tools" in json.loads(request.data):
                raise HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(b"tools not supported"))
            return FakeResponse(json.dumps(reply(verdict(), tool=False)).encode())

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake):
            rec = client.judge({"id": 1, "title": "t", "text": ""}, "u")
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1]["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", seen[1])
        self.assertEqual(rec["relevant"], "same_event")

    def test_unparseable_answer_switches_to_plain_once_then_succeeds(self):
        calls = []

        def fake(request, timeout=None):
            payload = json.loads(request.data)
            calls.append(payload)
            if "tools" in payload:
                return FakeResponse(json.dumps(reply("我觉得这条是反证", tool=False)).encode())
            return FakeResponse(json.dumps(reply(verdict(), tool=False)).encode())

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake):
            rec = ai.Client(self.cfg()).judge({"id": 1, "title": "t", "text": ""}, "u")
        self.assertEqual(len(calls), 2)
        self.assertEqual(rec["stance"], "counter")

    def test_transient_retry_and_no_retry_on_client_errors(self):
        # 400/404/422 try the plain-JSON request once; 401 is not retried; 429/503 retry once.
        for code, expected in [(429, 2), (503, 2), (400, 2), (401, 1)]:
            calls = []

            def fake(request, timeout=None):
                calls.append(1)
                raise HTTPError(request.full_url, code, "err", {}, io.BytesIO(b"boom"))

            with patch.object(ai.urllib.request, "urlopen", side_effect=fake), \
                    patch.object(ai.time, "sleep") as sleep:
                with self.assertRaises(ai.AIError):
                    ai.Client(self.cfg()).judge({"id": 1, "title": "t", "text": ""}, "u")
            self.assertEqual(len(calls), expected, code)
        # A transient failure followed by success is not surfaced.
        answers = [HTTPError("u", 502, "bad gateway", {}, io.BytesIO(b"")),
                   FakeResponse(json.dumps(reply(verdict())).encode())]

        def fake(request, timeout=None):
            item = answers.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake), \
                patch.object(ai.time, "sleep"):
            rec = ai.Client(self.cfg()).judge({"id": 1, "title": "t", "text": ""}, "u")
        self.assertEqual(rec["stance"], "counter")

    def test_api_key_is_sent_and_masked_in_errors(self):
        client = ai.Client(self.cfg(api_key=KEY))
        seen = {}

        def fake(request, timeout=None):
            seen["auth"] = request.get_header("Authorization")
            raise HTTPError(request.full_url, 401, "no", {}, io.BytesIO(("bad key " + KEY).encode()))

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake):
            with self.assertRaises(ai.AIError) as err:
                client.judge({"id": 1, "title": "t", "text": ""}, "u")
        self.assertEqual(seen["auth"], "Bearer " + KEY)
        self.assertNotIn(KEY, str(err.exception))
        self.assertIn("***", str(err.exception))
        # No key configured: no Authorization header.
        with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())) as open_:
            ai.Client(self.cfg()).judge({"id": 1, "title": "t", "text": ""}, "u")
        self.assertIsNone(open_.call_args.args[0].get_header("Authorization"))

    def test_resolve_settings_defaults_and_qoder_fallback(self):
        env = {"ANTHROPIC_BASE_URL": "http://localhost:3425", "QODER_BASE_URL": "http://127.0.0.1:8791/v1",
               "QODER_API_KEY": KEY, "ECHO_AI_BASE_URL": "", "ECHO_AI_MODEL": "", "ECHO_AI_API_KEY": "",
               "ECHO_AI_CACHE": "", "ECHO_AI_NO_CACHE": "", "ECHO_AI_INCLUDE_LOCAL": "",
               "ECHO_AI_TIMEOUT": "", "ECHO_AI_WORKERS": "", "ECHO_AI_LIMIT": ""}
        with patch.dict("os.environ", env, clear=False):
            cfg = ai.resolve_settings(load_env=False)
            self.assertEqual((cfg.base_url, cfg.model), ("http://localhost:3425/v1", "auto/dfmodel"))
            self.assertEqual(cfg.api_key, "")
            cfg = ai.resolve_settings(base_url="http://127.0.0.1:8791/v1", load_env=False)
            self.assertEqual((cfg.base_url, cfg.model, cfg.api_key),
                             ("http://127.0.0.1:8791/v1", "dfmodel", KEY))
            self.assertEqual((cfg.workers, cfg.timeout, cfg.include_local), (4, 120, False))
            env2 = dict(env, ECHO_AI_BASE_URL="http://127.0.0.1:8791/v1", ECHO_AI_MODEL="qoder-2/dfmodel",
                        ECHO_AI_TIMEOUT="30", ECHO_AI_WORKERS="2", ECHO_AI_LIMIT="5",
                        ECHO_AI_NO_CACHE="1", ECHO_AI_INCLUDE_LOCAL="true")
            with patch.dict("os.environ", env2, clear=False):
                cfg = ai.resolve_settings(load_env=False)
            self.assertEqual((cfg.model, cfg.timeout, cfg.workers, cfg.limit),
                             ("qoder-2/dfmodel", 30, 2, 5))
            self.assertFalse(cfg.use_cache)
            self.assertTrue(cfg.include_local)
        with patch.dict("os.environ", {"ANTHROPIC_BASE_URL": "", "QODER_BASE_URL": ""}, clear=False):
            self.assertEqual(ai.resolve_settings(load_env=False).base_url, ai.DEFAULT_BASE_URL)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.docs = [
            case_doc(0, "Nvidia halts China AI chip shipments", "Reuters reported the halt."),
            case_doc(1, "Nvidia halts China AI chip shipments, Reuters reports",
                     "Reuters reported the halt, analysts said."),
            case_doc(2, "Unrelated weather story", "It rained."),
        ]
        self.data = report_of(self.docs)
        self.report = app.annotate(app.analyze(self.data))

    def run_review(self, answers, **kwargs):
        """answers: list of reply dicts or exceptions, consumed per network call."""
        state = {"calls": [], "n": 0}

        def fake(request, timeout=None):
            body = json.loads(request.data)
            state["calls"].append(body)
            i = state["n"]
            state["n"] += 1
            item = answers[i % len(answers)]
            if isinstance(item, Exception):
                raise item
            return FakeResponse(json.dumps(item).encode())

        if "cache" not in kwargs:
            kwargs["use_cache"] = False
        with patch.object(ai.urllib.request, "urlopen", side_effect=fake), patch.object(ai.time, "sleep"):
            layer = ai.review(self.report, **kwargs)
        return layer, state

    def test_counts_groups_and_order(self):
        answers = [
            reply(verdict()),  # doc 0: same_event counter, Reuters
            reply(verdict(origin="reuters", stance="support")),  # doc 1: same group conflict
            reply(verdict(relevant="other", stance="unknown", origin="weather.example")),
        ]
        layer, state = self.run_review(answers, workers=1)
        self.assertEqual(len(state["calls"]), 3)
        self.assertEqual(self.report["review_order"], [0, 1, 2])
        ids = [v["id"] for v in layer["documents"]]
        self.assertEqual(ids, [0, 1, 2])
        c = layer["counts"]
        self.assertEqual((c["documents"], c["selected"], c["judged"], c["failed"], c["skipped"]),
                         (3, 3, 3, 0, 0))
        self.assertEqual((c["same_event"], c["related"], c["other"], c["unclear"]), (2, 0, 1, 0))
        self.assertEqual((c["eligible"], c["unclassified"]), (2, 1))
        self.assertEqual(c["primary"], 2)  # doc 2 names weather.example, not its publisher reuters
        self.assertEqual(layer["group_counts"], dict(support=0, counter=0, context=0, conflict=1))
        self.assertEqual(layer["groups"], [dict(origin="reuters", documents=[0, 1], stance="conflict",
                                                stances=["counter", "support"])])
        self.assertEqual(layer["usage"], dict(prompt_tokens=300, completion_tokens=150, total_tokens=450))
        self.assertEqual(layer["returned_models"], ["group/auto-dfmodel"])
        self.assertIn("不是人工核实", layer["caveat"])
        self.assertEqual(layer["version"], ai.VERSION)
        # The manual counts and the independence inventory are untouched by the pre-read.
        again = app.annotate(app.analyze(self.data))
        self.assertEqual(self.report["counts"], again["counts"])
        self.assertEqual(self.report["independence"]["counts"], again["independence"]["counts"])

    def test_quote_is_not_eligible_and_limit_prefers_review_order(self):
        layer, state = self.run_review(
            [reply(verdict(is_quote=True, quote_value=63)), reply(verdict())], workers=1, limit=2)
        self.assertEqual([v["id"] for v in layer["documents"]], [0, 1])
        self.assertEqual(layer["counts"]["quotes"], 1)
        self.assertEqual(layer["counts"]["eligible"], 1)
        self.assertEqual(layer["skipped"], [2])
        self.assertEqual(len(state["calls"]), 2)
        # With no review_order the documents are read in report order.
        report = dict(self.report)
        report.pop("review_order")
        with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())):
            layer = ai.review(report, limit=1, workers=1, use_cache=False)
        self.assertEqual([v["id"] for v in layer["documents"]], [0])
        self.assertEqual(layer["skipped"], [1, 2])

    def test_cache_hit_costs_no_call_and_no_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache.json"
            first, state = self.run_review([reply(verdict())], cache=cache, workers=1)
            self.assertEqual(len(state["calls"]), 3)
            self.assertEqual(first["counts"]["cached"], 0)
            self.assertTrue(cache.exists())
            saved = json.loads(cache.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 1)
            self.assertEqual(len(saved["entries"]), 3)
            # Second call: same prompt, cache hit, zero network requests.
            with patch.object(ai.urllib.request, "urlopen", side_effect=AssertionError("network used")):
                second = ai.review(self.report, cache=cache, workers=1)
            self.assertEqual(second["counts"]["cached"], 3)
            self.assertEqual(second["usage"], dict(prompt_tokens=0, completion_tokens=0, total_tokens=0))
            self.assertTrue(all(v["cached"] for v in second["documents"]))
            self.assertEqual([v["evidence"] for v in second["documents"]],
                             [v["evidence"] for v in first["documents"]])
            # A different model name changes the key, so cached verdicts are not reused.
            with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())) as open_:
                third = ai.review(self.report, cache=cache, model="auto/glm", workers=1)
            self.assertEqual(open_.call_count, 3)
            self.assertEqual(third["counts"]["cached"], 0)

    def test_partial_and_total_failure(self):
        calls = []

        def flaky(request, timeout=None):
            user = json.loads(request.data)["messages"][1]["content"]
            calls.append(user)
            if "https://www.reuters.com/0" in user:
                raise HTTPError(request.full_url, 500, "down", {}, io.BytesIO(b"down"))
            return FakeResponse(json.dumps(reply(verdict())).encode())

        with patch.object(ai.urllib.request, "urlopen", side_effect=flaky), patch.object(ai.time, "sleep"):
            layer = ai.review(self.report, workers=1, use_cache=False)
        self.assertEqual(len(calls), 4)  # doc 0 fails twice (one retry); docs 1 and 2 succeed
        self.assertEqual(layer["counts"]["failed"], 1)
        self.assertEqual(layer["counts"]["judged"], 2)
        failed = next(v for v in layer["documents"] if v.get("failed"))
        self.assertEqual(failed["id"], 0)
        self.assertIn("HTTP 500", failed["error"])
        # When every call fails the review raises instead of returning an empty layer.
        with patch.object(ai.urllib.request, "urlopen", side_effect=lambda request, timeout=None: (
                _raise(HTTPError(request.full_url, 503, "down", {}, io.BytesIO(b"down"))))), \
                patch.object(ai.time, "sleep"):
            with self.assertRaises(OSError) as err:
                ai.review(self.report, workers=1, use_cache=False)
        self.assertIn("AI 判读失败", str(err.exception))

    def test_local_documents_are_not_sent_unless_opted_in(self):
        docs = [dict(self.docs[0], local=True), dict(self.docs[1], local=True), self.docs[2]]
        data = report_of(docs)
        report = app.annotate(app.analyze(data))
        sent = []

        def fake(request, timeout=None):
            sent.append(json.loads(request.data)["messages"][1]["content"])
            return FakeResponse(json.dumps(reply(verdict())).encode())

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake):
            layer = ai.review(report, workers=1, use_cache=False)
        self.assertEqual(layer["skipped_local"], [0, 1])
        self.assertEqual(layer["skipped"], [0, 1])
        self.assertEqual([v["id"] for v in layer["documents"]], [2])
        self.assertEqual(len(sent), 1)
        self.assertNotIn("Nvidia halts China AI chip shipments", " ".join(sent))
        self.assertIn("Unrelated weather story", sent[0])
        with patch.object(ai.urllib.request, "urlopen", side_effect=fake):
            layer = ai.review(report, workers=1, include_local=True, use_cache=False)
        self.assertEqual(layer["skipped_local"], [])
        self.assertEqual(layer["counts"]["judged"], 3)
        self.assertEqual(len(sent), 4)

    def test_prompt_contents_and_no_secret_in_layer(self):
        anchor = dict(self.docs[0], title="Polymarket 显示收购概率 27%",
                      text="预测市场 Polymarket 的报价是 27%。")
        relay = dict(self.docs[1], title="快讯：收购传闻升温", text="快讯称收购临近，未给出文件。",
                     links=[anchor["url"]], match="near")
        data = report_of([anchor, relay])
        report = app.annotate(app.analyze(data))
        by_title = {d["title"]: d for d in report["documents"]}
        self.assertTrue(by_title[anchor["title"]]["candidate"])
        self.assertTrue(by_title[relay["title"]]["relay_hint"])
        relay_doc = by_title[relay["title"]]

        def fake(request, timeout=None):
            self.assertNotIn("api_key", json.loads(request.data)["messages"][0]["content"].lower())
            return FakeResponse(json.dumps(reply(verdict())).encode())

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake):
            layer = ai.review(report, workers=1, use_cache=False)
        self.assertEqual(layer["counts"]["judged"], 2)
        text = ai.user_prompt(report, relay_doc)
        for marker in ("快讯：收购传闻升温", "已人工核实：否", "疑似报价=否", "疑似转引=是",
                       "近似命中=是", "https://www.reuters.com/1"):
            self.assertIn(marker, text)
        quoted = ai.user_prompt(report, by_title[anchor["title"]])
        self.assertIn("疑似报价=是", quoted)


def _raise(exc):
    raise exc


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.docs = [case_doc(i, "Nvidia halts China AI chip shipments " + str(i), "Reuters reported the halt.")
                     for i in range(4)]
        # Index 3 is a human-reviewed direct quote and must never be overwritten.
        self.docs[3] = dict(self.docs[3], reviewed=True, direct=True, quote=41, kind="news")
        self.data = report_of(self.docs)
        self.report = app.annotate(app.analyze(self.data))

    def layer(self):
        judged = [
            dict(id=0, relevant="same_event", is_quote=False, kind="primary", stance="counter",
                 origin="reuters", failed=False),
            dict(id=1, relevant="same_event", is_quote=True, kind="report", stance="unknown",
                 origin="reuters", failed=False),
            dict(id=2, relevant="related", is_quote=False, kind="report", stance="context",
                 origin="yahoo finance", failed=False),
        ]
        return dict(model="auto/dfmodel", documents=judged)

    def test_apply_labels_only_eligible_unreviewed_documents(self):
        layer = self.layer()
        labels, counts = ai.apply_verdicts(self.report["documents"], layer)
        self.assertEqual(counts, dict(applied=1, skipped=2, kept_human=1))
        self.assertEqual(labels[0]["reviewed_by"], "ai:auto/dfmodel")
        self.assertEqual((labels[0]["kind"], labels[0]["relation"], labels[0]["origin"]),
                         ("primary", "counter", "reuters"))
        self.assertNotIn(1, labels)
        self.assertNotIn(3, labels)
        self.assertTrue(self.report["documents"][3]["reviewed"])
        # The review report itself was not mutated.
        self.assertNotIn("reviewed_by", self.report["documents"][0])

    def test_only_program_computed_primary_verdicts_are_eligible(self):
        # The model's own kind field no longer counts: what counts is whether the program marks
        # the row first-hand (publisher is the named origin, or an official source).
        docs = [dict(d) for d in self.docs]
        docs[1] = dict(docs[1], kind="post")  # a post is a comment, whatever it says
        docs[2] = dict(docs[2], url="https://www.sec.gov/news/press-release/2026-2")  # official
        data = report_of(docs)
        report = app.annotate(app.analyze(data))
        layer = dict(model="auto/dfmodel", documents=[
            dict(id=0, relevant="same_event", is_quote=False, kind="primary", stance="counter",
                 origin="ft.com", origin_named=True, failed=False),  # publisher reuters: a relay
            dict(id=1, relevant="same_event", is_quote=False, kind="primary", stance="support",
                 origin="reuters", origin_named=True, failed=False),  # a post: comment
            dict(id=2, relevant="same_event", is_quote=False, kind="report", stance="context",
                 origin="reuters", origin_named=True, failed=False),  # official host: first-hand
            dict(id=3, relevant="same_event", is_quote=False, kind="primary", stance="counter",
                 origin="reuters", origin_named=False, failed=False)])  # human row stays human
        labels, counts = ai.apply_verdicts(report["documents"], layer)
        self.assertEqual(counts, dict(applied=1, skipped=2, kept_human=1))
        self.assertEqual(sorted(labels), [2])
        self.assertEqual((labels[2]["kind"], labels[2]["relation"], labels[2]["origin"]),
                         ("primary", "context", "reuters"))
        # The layer's own counts agree with apply: only doc 2 is first-hand and eligible.
        judged = [dict(id=0, relevant="same_event", is_quote=False, kind="relay", stance="counter",
                       origin="ft.com", origin_named=True, failed=False),
                  dict(id=1, relevant="same_event", is_quote=False, kind="comment", stance="support",
                       origin="reuters", origin_named=True, failed=False),
                  dict(id=2, relevant="same_event", is_quote=False, kind="primary", stance="context",
                       origin="reuters", origin_named=True, failed=False),
                  dict(id=3, relevant="same_event", is_quote=False, kind="primary", stance="counter",
                       origin="reuters", origin_named=False, failed=False)]  # fallback origin: relay
        cfg = dict(base_url="http://127.0.0.1:3425/v1", model="auto/dfmodel", cache=None,
                   timeout=5, workers=1, limit=0, use_cache=False, include_local=False)
        summary = ai._summary(ai.Settings(**cfg), report["documents"], [0, 1, 2, 3], [], [], judged, 0.1)
        self.assertEqual(summary["counts"]["primary"], 1)
        self.assertEqual(summary["counts"]["eligible"], 1)
        self.assertEqual(summary["groups"], [dict(origin="reuters", documents=[2], stance="context",
                                                  stances=["context"])])

    def test_apply_through_request_recomputes_with_ai_caveat(self):
        seen = {}
        def by_title(request, timeout=None):
            user = json.loads(request.data)["messages"][1]["content"]
            if "shipments 0" in user:
                return FakeResponse(json.dumps(reply(verdict(origin="reuters", stance="counter"))).encode())
            if "shipments 2" in user:
                return FakeResponse(json.dumps(reply(verdict(relevant="related", stance="context"))).encode())
            return FakeResponse(json.dumps(reply(verdict(is_quote=True, quote_value=41))).encode())

        with patch.object(ai.urllib.request, "urlopen", side_effect=by_title):
            out = app.request(dict(mode="ai", snapshot=self.data, apply=True,
                                   ai=dict(limit=0, use_cache=False)), True)
        seen["result"] = out["result"]
        self.assertEqual(out["ai_apply"], dict(applied=1, skipped=2, kept_human=1))
        self.assertEqual(out["result"]["ai_review"]["counts"]["judged"], 4)
        rows = out["snapshot"]["documents"]
        self.assertEqual(rows[0]["reviewed_by"], "ai:auto/dfmodel")
        self.assertEqual(rows[0]["relation"], "counter")
        self.assertNotIn("reviewed_by", rows[1])
        self.assertNotIn("reviewed_by", rows[3])
        self.assertEqual(rows[3]["quote"], 41)
        # Only the AI-labelled primary row is newly eligible; the human direct quote is still dependent.
        a = out["result"]["independence"]
        self.assertEqual(a["counts"], dict(support=0, counter=1, context=0, conflict=0))
        self.assertEqual(a["groups"][0]["documents"], [0])
        self.assertEqual(a["groups"][0]["origin"], "reuters")
        self.assertIn("1 条 AI 判读", a["caveat"])
        self.assertEqual(out["result"]["documents"][0]["reviewed_by"], "ai:auto/dfmodel")
        # Without apply the snapshot rows and the independence counts are unchanged.
        with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())):
            plain = app.request(dict(mode="ai", snapshot=self.data, ai=dict(use_cache=False)), True)
        self.assertNotIn("ai_apply", plain)
        self.assertEqual(plain["snapshot"]["documents"], self.data["documents"])
        self.assertEqual(plain["result"]["independence"]["counts"],
                         self.report["independence"]["counts"])

    def test_apply_is_idempotent_and_clears_stale_ai_labels(self):
        # The real flow: write labels into rows, re-analyse, confirm reviewed_by shows up.
        labels, _ = ai.apply_verdicts(self.report["documents"], self.layer())
        rows = [dict(row) for row in self.data["documents"]]
        idx = {d["id"]: i for i, d in enumerate(self.report["documents"])}
        for did, label in labels.items():
            rows[idx[did]].update(label)
        labelled = app.annotate(app.analyze(dict(self.data, documents=rows)))
        self.assertEqual(labelled["independence"]["counts"]["counter"], 1)
        self.assertIn("AI 判读", labelled["independence"]["caveat"])
        self.assertEqual(labelled["documents"][0]["reviewed_by"], "ai:auto/dfmodel")
        # A second pass with the same verdicts keeps the label and reports it as AI.
        again_labels, counts = ai.apply_verdicts(labelled["documents"], self.layer())
        self.assertEqual(counts, dict(applied=1, skipped=2, kept_human=1))
        self.assertEqual(again_labels[0]["reviewed_by"], "ai:auto/dfmodel")
        # A re-run where doc 0 is now judged a quote withdraws the previous AI label.
        layer = dict(model="auto/dfmodel", documents=[
            dict(id=0, relevant="same_event", is_quote=True, stance="unknown", origin="reuters", failed=False),
            dict(id=1, failed=True)])
        cleared, counts = ai.apply_verdicts(labelled["documents"], layer)
        self.assertIsNone(cleared[0])
        self.assertEqual(counts["applied"], 1)
        # The AI draft label written above does not make the row human-confirmed primary: if a
        # re-run names a different origin, its eligibility is recomputed and the label withdrawn.
        relabelled = self.layer()
        for v in relabelled["documents"]:
            if v["id"] == 0:
                v["origin"] = "ft.com"
        cleared, counts = ai.apply_verdicts(labelled["documents"], relabelled)
        self.assertIsNone(cleared[0])
        self.assertEqual(counts["applied"], 1)
        # A skipped or failed verdict keeps the earlier label instead of silently erasing it.
        layer = dict(model="auto/dfmodel", documents=[dict(id=0, failed=True)])
        kept, counts = ai.apply_verdicts(labelled["documents"], layer)
        self.assertEqual(kept, {})
        self.assertEqual(counts["applied"], 0)

    def test_human_reviewed_ai_row_is_respected_as_human(self):
        docs = [dict(case_doc(0, "Human confirmed AI row"), reviewed=True, kind="primary",
                     relation="support", origin="sec.gov", reviewed_by="human:reviewer")]
        data = report_of(docs)
        report = app.annotate(app.analyze(data))
        labels, counts = ai.apply_verdicts(report["documents"], self.layer())
        self.assertEqual(counts["kept_human"], 1)
        self.assertEqual(labels, {})
        a = report["independence"]
        self.assertEqual(a["counts"]["support"], 1)
        self.assertNotIn("AI 判读", a["caveat"])


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.data = app.builtin("demo")
        self.data["title"] = "Nvidia resume China AI chip shipments by December 31, 2027?"
        self.data["documents"] = [case_doc(i, "Nvidia halts China AI chip shipments " + str(i))
                                  for i in range(3)]
        self.answers = [reply(verdict(evidence="Nvidia halts China AI chip shipments 0"))] * 3

    def test_cli_without_ai_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertEqual(cli.main(["echo", "--case", "demo", "--out", str(out)]), 0)
            before = (out / "report.json").read_bytes()
            self.assertNotIn(b"ai_review", before)
            # --ai needs the AI to run; a failing endpoint must not write a misleading report.
            with patch.object(ai.urllib.request, "urlopen", side_effect=OSError("no gateway")):
                self.assertEqual(cli.main(["echo", "--case", "demo", "--ai", "--ai-no-cache",
                                           "--ai-workers", "1", "--out", str(out)]), 2)
            self.assertEqual(before, (out / "report.json").read_bytes())

    def test_cli_ai_writes_layer_and_keeps_manual_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertEqual(cli.main(["echo", "--case", "demo", "--out", str(out)]), 0)
            base = json.loads((out / "report.json").read_text(encoding="utf-8"))
            with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict(evidence=""))):
                self.assertEqual(cli.main(["echo", "--case", "demo", "--ai", "--ai-no-cache",
                                           "--out", str(out)]), 0)
            full = json.loads((out / "report.json").read_text(encoding="utf-8"))
            layer = full.pop("ai_review")
            self.assertEqual(full, base)
            self.assertEqual(layer["counts"]["judged"], len(base["documents"]))
            page = (out / "index.html").read_text(encoding="utf-8")
            for marker in ("AI 判读", "dfmodel", "aiReview", "非人工核实"):
                self.assertIn(marker, page)
            raw = json.loads(gzip.open(out / "snapshot.json.gz", "rt", encoding="utf-8").read())
            self.assertEqual(raw["documents"], app.builtin("demo")["documents"])

    def test_cli_ai_apply_updates_snapshot_and_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            snap = out / "case.json"
            data = app.builtin("demo")
            data["title"] = "Nvidia resume China AI chip shipments by December 31, 2027?"
            data["documents"] = [case_doc(i, "Nvidia halts China AI chip shipments " + str(i))
                                 for i in range(3)]
            snap.write_text(json.dumps(data), encoding="utf-8")
            with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict(evidence=""))):
                # --ai-apply implies --ai; --ai-model / --ai-base-url are not needed here.
                self.assertEqual(cli.main(["echo", "--input", str(snap), "--ai-apply", "--ai-no-cache",
                                           "--out", str(out)]), 0)
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["ai_apply"], dict(applied=3, skipped=0, kept_human=0))
            self.assertEqual(report["independence"]["counts"], dict(support=0, counter=1, context=0, conflict=0))
            self.assertEqual(report["independence"]["groups"][0]["origin"], "reuters")
            self.assertIn("3 条 AI 判读", report["independence"]["caveat"])
            self.assertEqual([d.get("reviewed_by") for d in report["documents"]],
                             ["ai:auto/dfmodel"] * 3)
            raw = json.loads(gzip.open(out / "snapshot.json.gz", "rt", encoding="utf-8").read())
            labels = [r.get("reviewed_by") for r in raw["documents"]]
            self.assertEqual(labels, ["ai:auto/dfmodel"] * 3)
            self.assertEqual(raw["documents"][0]["relation"], "counter")
            # Replaying the saved snapshot reproduces the labelled report, including the caveat.
            self.assertEqual(cli.main(["echo", "--input", str(out / "snapshot.json.gz"), "--out", str(out)]), 0)
            replay = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(replay["independence"], report["independence"])
            self.assertEqual(replay["counts"], report["counts"])
            self.assertEqual(replay["documents"], report["documents"])

    def test_cli_ai_apply_never_overwrites_human_rows_on_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict(evidence=""))):
                self.assertEqual(cli.main(["echo", "--case", "demo", "--ai-apply", "--ai-no-cache",
                                           "--out", str(out)]), 0)
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["ai_apply"], dict(applied=0, skipped=0, kept_human=4))
            self.assertNotIn("AI 判读", report["independence"]["caveat"])
            self.assertNotIn("reviewed_by", json.dumps(report["documents"]))

    def test_cli_ai_flags_require_ai(self):
        with patch.object(ai.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            for flags in (["--ai-model", "x"], ["--ai-limit", "2"], ["--ai-workers", "0", "--ai"],
                          ["--ai-limit", "-1", "--ai"]):
                self.assertEqual(cli.main(["echo", "--case", "demo", "--out", "unused"] + flags), 2)

    def test_request_ai_mode_and_attach(self):
        for body in (dict(mode="ai"), dict(mode="demo", ai=True), dict(mode="ai", report={"documents": []})):
            with self.assertRaises(PermissionError):
                app.request(body)
        with patch.object(ai, "review", return_value={"version": "x"}) as review:
            out = app.request(dict(mode="demo", ai=dict(limit=2, use_cache=False)), True)
            self.assertEqual(out["result"]["ai_review"], {"version": "x"})
            self.assertEqual(review.call_args.kwargs, {"limit": 2, "use_cache": False})
            with self.assertRaises(ValueError):
                app.request(dict(mode="ai"), True)
            with self.assertRaises(ValueError):
                app.request(dict(mode="ai", report={"documents": "x"}), True)

    def test_finhot_db_documents_are_not_sent_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "news.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE documents(source,title,content,url,published_at)")
            # Naive timestamps are read as local time (+08), so 15:45 is 07:45Z, inside the demo window.
            for i, stamp in enumerate(["2026-12-01 15:45:00", "2026-12-01 15:30:00", "2026-12-01 15:20"]):
                conn.execute("INSERT INTO documents VALUES (?,?,?,?,?)",
                             ("local", "Nvidia halts China AI chip shipments local " + str(i),
                              "LOCAL SECRET BODY", "https://local.example/%d" % i, stamp))
            conn.commit()
            conn.close()
            data = app.builtin("demo")
            data["title"] = "Nvidia resume China AI chip shipments by December 31, 2027?"
            data["documents"] = [case_doc(0, "Nvidia halts China AI chip shipments 0")]
            with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())) as open_:
                sources.enrich(data, "Nvidia halts China AI chip shipments", online=False, db=db)
                local = [d for d in data["documents"] if d.get("local") is True]
                self.assertEqual(len(local), 3)
                report = app.annotate(app.analyze(data))
                layer = ai.review(report, workers=1, use_cache=False)
            sent = " ".join(json.loads(call.args[0].data)["messages"][1]["content"]
                            for call in open_.call_args_list)
            self.assertNotIn("LOCAL SECRET", sent)
            self.assertNotIn("local 0", sent)
            self.assertEqual(len(open_.call_args_list), 1)
            self.assertEqual(layer["counts"]["skipped_local"], 3)
            self.assertEqual(sorted(layer["skipped_local"]),
                             sorted(d["id"] for d in report["documents"] if d.get("local")))
            self.assertEqual(layer["counts"]["judged"], 1)
            # Explicit opt-in sends them.
            with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict())) as open_:
                layer = ai.review(report, workers=1, include_local=True, use_cache=False)
            self.assertEqual(layer["counts"]["skipped_local"], 0)
            self.assertEqual(layer["counts"]["judged"], 4)
            self.assertEqual(len(open_.call_args_list), 4)
            self.assertIn("LOCAL SECRET", " ".join(
                json.loads(call.args[0].data)["messages"][1]["content"] for call in open_.call_args_list))

    def test_server_ai_route_errors_and_success(self):
        with Store(":memory:") as db:
            srv = server.make_server(db, port=0)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                def post(obj):
                    req = Request(f"http://127.0.0.1:{srv.server_port}/api/echo",
                                  data=json.dumps(obj).encode(),
                                  headers={"Content-Type": "application/json"})
                    try:
                        with urlopen(req, timeout=10) as r:
                            return r.status, json.load(r)
                    except HTTPError as err:
                        return err.code, json.load(err)

                status, body = post({"mode": "ai", "report": {"documents": []}})
                self.assertEqual(status, 403)
                self.assertIn("--allow-scan", body["error"])
            finally:
                srv.shutdown()
                thread.join()
                srv.server_close()
        with Store(":memory:") as db:
            srv = server.make_server(db, port=0, allow_scan=True)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(ai.urllib.request, "urlopen", side_effect=OSError("gateway down")):
                    status, body = post({"mode": "ai", "report": app.annotate(app.analyze(self.data))})
                self.assertEqual(status, 502)
                self.assertIn("AI 判读失败", body["error"])
                with patch.object(ai.urllib.request, "urlopen", side_effect=answer(verdict(evidence=""))):
                    status, body = post({"mode": "ai", "report": app.annotate(app.analyze(self.data)),
                                         "ai": {"use_cache": False}})
                self.assertEqual(status, 200)
                self.assertEqual(body["ai_review"]["counts"]["judged"], 3)
            finally:
                srv.shutdown()
                thread.join()
                srv.server_close()

    def test_template_carries_ai_section_and_fallback(self):
        r = app.annotate(app.analyze(self.data))
        page = app.page([r])
        for marker in ("aiReview", "AI 判读", "让 AI 判读材料", "采纳 AI 判读为草稿标注",
                       "本报告还没有 AI 判读", "用本机 magpie 网关的 dfmodel 预判读材料", "aiRun"):
            self.assertIn(marker, page)
        r["ai_review"] = dict(
            version=ai.VERSION, model="auto/dfmodel", returned_models=["group/auto-dfmodel"],
            prompt_version=ai.PROMPT_VERSION, generated="2026-12-21T09:00:00+00:00", elapsed_s=1.2,
            counts=dict(documents=3, selected=3, judged=2, failed=1, skipped=0, skipped_local=0,
                        cached=0, quotes=1, same_event=1, related=0, other=0, unclear=1, eligible=1,
                        unclassified=1, evidence_verified=1, evidence_unverified=1),
            group_counts=dict(support=0, counter=1, context=0, conflict=0),
            groups=[dict(origin="reuters", documents=[0], stance="counter", stances=["counter"])],
            documents=[dict(id=0, relevant="same_event", is_quote=False, kind="report", stance="counter",
                            origin="reuters", quote_value=None, evidence="Nvidia halts China AI chip "
                            "shipments 0", evidence_said="", evidence_verified=True,
                            reason="反证", confidence=0.9, cached=False),
                       dict(id=1, failed=True, error="HTTP 500")],
            skipped=[], skipped_local=[], usage=dict(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            caveat=ai.CAVEAT)
        page = app.page([r], True)
        for marker in ("AI 判为可计入的来源组", "AI 判读·非人工", "引文已逐字比对", "HTTP 500",
                       "仅 AI 口径", "引文：「", "同源组 ",
                       "Nvidia halts China AI chip shipments 0", "reuters"):
            self.assertIn(marker, page)
        # Every dynamic AI string is escaped in the data blob.
        r["ai_review"]["documents"][0]["reason"] = "</script><img src=x>"
        page = app.page([r])
        self.assertNotIn("<img src=x>", page)
        self.assertIn("\\u003c/script>", page)


if __name__ == "__main__":
    unittest.main()
