"""OpenAI 兼容接口的 LLM 分析器，带原文引文核验与规则兜底。

支持 DeepSeek、Qwen、Kimi、OpenAI 等兼容 /chat/completions 的服务。
不依赖第三方 SDK，避免把运行时环境绑死在某个供应商上。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from ..config import Settings
from ..models import Document, DocAnalysis
from ..taxonomy import EVENT_TYPE_NAMES, PARTICIPANTS
from ..textutil import clamp, clip_text, quote_in_source, unsupported_numbers
from .heuristic import HeuristicAnalyzer
from .prompts import build_analysis_prompt

_STAGE_VALUES = {"rumor", "planned", "announced", "approved", "implemented", "completed", "denied", "unknown"}


class LLMError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class LLMCallResult:
    data: dict[str, Any]
    model: str
    usage: dict[str, Any]
    raw_content: str


class OpenAICompatClient:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: int = 60):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def _endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"

    def _mask(self, text: str) -> str:
        if self.api_key and len(self.api_key) > 6:
            return text.replace(self.api_key, "***")
        return text

    def chat_json(self, system: str, user: str) -> LLMCallResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.1,
            "max_tokens": 1800,
            "response_format": {"type": "json_object"},
        }
        try:
            return self._post(payload)
        except LLMError as exc:
            if exc.status in (400, 404, 422):
                payload.pop("response_format", None)
                return self._post(payload)
            raise

    def _post(self, payload: dict[str, Any]) -> LLMCallResult:
        req = urllib.request.Request(
            self._endpoint(),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "FinHot/0.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            raise LLMError(self._mask(f"LLM HTTP {exc.code}: {detail}"), status=exc.code) from exc
        except Exception as exc:  # noqa: BLE001 - 统一转成可读错误
            raise LLMError(self._mask(f"LLM 请求失败: {exc}")) from exc

        try:
            payload_obj = json.loads(body)
            content = payload_obj["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001
            raise LLMError(f"LLM 响应结构异常: {body[:300]}") from exc

        data = _parse_json_content(content)
        return LLMCallResult(
            data=data,
            model=self.model,
            usage=payload_obj.get("usage") or {},
            raw_content=content,
        )


def _parse_json_content(content: str) -> dict[str, Any]:
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start < 0:
            raise LLMError("LLM 未返回 JSON")
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise LLMError(f"LLM JSON 解析失败: {text[:200]}") from exc
    if not isinstance(value, dict):
        raise LLMError("LLM 返回的顶层不是对象")
    return value


def _as_float(value: Any, default: float, low: float = 0.0, high: float = 1.0) -> float:
    try:
        return clamp(float(value), low, high)
    except (TypeError, ValueError):
        return default


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


class LLMAnalyzer:
    name = "llm"

    def __init__(self, client: OpenAICompatClient, fallback: HeuristicAnalyzer | None = None):
        self.client = client
        self.fallback = fallback or HeuristicAnalyzer()
        self.name = f"llm:{client.model}"

    def analyze(self, doc: Document) -> DocAnalysis:
        system, user = build_analysis_prompt(doc)
        try:
            result = self.client.chat_json(system, user)
        except Exception as exc:  # noqa: BLE001
            analysis = self.fallback.analyze(doc)
            analysis.warnings.append(f"LLM 调用失败，已回退规则分析：{exc}")
            analysis.analyzer = "heuristic_fallback"
            return analysis
        return self._to_analysis(doc, result.data)

    def _to_analysis(self, doc: Document, data: dict[str, Any]) -> DocAnalysis:
        if not data.get("is_event", False):
            return DocAnalysis(
                is_event=False,
                title=clip_text(doc.title, 80),
                summary="",
                speaker_group=doc.group or "unknown",
                warnings=[str(data.get("reason") or "模型判定为非事件")],
                confidence=0.6,
                analyzer=self.name,
            )

        warnings: list[str] = []
        source_text = doc.text
        facts_in = _as_list(data.get("facts"))
        facts: list[dict[str, str]] = []
        for item in facts_in[:5]:
            if not isinstance(item, dict):
                continue
            quote = str(item.get("quote") or "").strip()
            text = str(item.get("text") or "").strip()
            if not quote or not text:
                continue
            if not quote_in_source(quote, source_text):
                warnings.append("事实引文未通过原文核验，已丢弃")
                continue
            facts.append({"text": text, "quote": quote})
        if not facts:
            warnings.append("没有可核验的事实引文")

        entities: list[dict[str, str]] = []
        for item in _as_list(data.get("entities"))[:8]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            code = str(item.get("code") or "").strip()
            if code and not re.fullmatch(r"\d{6}", code):
                code = ""
            if name or code:
                entities.append({"name": name, "code": code, "role": str(item.get("role") or "其他").strip()})

        impact = data.get("impact") if isinstance(data.get("impact"), dict) else {}
        event_type = str(data.get("event_type") or "其他").strip()
        if event_type not in EVENT_TYPE_NAMES:
            event_type = "其他"
        stage_hint = str(impact.get("stage_hint") or "unknown").strip()
        if stage_hint not in _STAGE_VALUES:
            stage_hint = "unknown"

        speaker_group = str(data.get("speaker_group") or doc.group or "unknown").strip()
        if speaker_group not in {*PARTICIPANTS, "company", "unknown"}:
            speaker_group = doc.group or "unknown"

        stance: float | None = None
        intensity = 0.0
        stance_quote = ""
        stance_note = ""
        group_stance = data.get("group_stance") if isinstance(data.get("group_stance"), dict) else None
        if group_stance and speaker_group in PARTICIPANTS:
            stance_quote = str(group_stance.get("quote") or "").strip()
            if stance_quote and not quote_in_source(stance_quote, source_text):
                warnings.append("群体态度引文未通过原文核验，态度分已置空")
                stance_quote = ""
            else:
                stance = _as_float(group_stance.get("stance"), 0.0, -1.0, 1.0)
                intensity = _as_float(group_stance.get("intensity"), 0.0, 0.0, 1.0)
                stance_note = str(group_stance.get("note") or "").strip()
                if not stance_quote:
                    warnings.append("群体态度缺少原文引文，置信度下调")

        summary = clip_text(str(data.get("summary") or "").strip(), 180)
        fact_text = summary + " " + " ".join(f["text"] for f in facts)
        missing_numbers = unsupported_numbers(fact_text, source_text)
        if missing_numbers:
            warnings.append("以下数字未在原文找到，可能为模型补全：" + "、".join(missing_numbers[:5]))

        unknowns = [str(x).strip() for x in _as_list(data.get("unknowns")) if str(x).strip()][:4]
        confidence = _as_float(data.get("confidence"), 0.65, 0.1, 0.95)
        confidence -= 0.05 * min(2, len(warnings))
        if not facts:
            confidence -= 0.15
        confidence = clamp(confidence, 0.1, 0.95)

        return DocAnalysis(
            is_event=True,
            event_type=event_type,
            event_type_confidence=_as_float(data.get("event_type_confidence"), 0.6, 0.1, 0.99),
            title=clip_text(str(data.get("title") or doc.title).strip(), 80),
            summary=summary,
            theme=str(data.get("theme") or "").strip()[:30],
            entities=entities,
            facts=facts,
            direction=_as_float(impact.get("direction"), 0.0, -1.0, 1.0),
            magnitude=_as_float(impact.get("magnitude"), 0.3),
            surprise=_as_float(impact.get("surprise"), 0.3),
            credibility=_as_float(impact.get("credibility"), 0.5),
            stage_hint=stage_hint,
            speaker_group=speaker_group,
            stance=stance,
            intensity=intensity,
            stance_quote=stance_quote,
            stance_note=stance_note,
            unknowns=unknowns,
            warnings=warnings[:6],
            confidence=round(confidence, 3),
            analyzer=self.name,
        )


def build_analyzer(
    settings: Settings,
    stock_names: dict[str, str] | None = None,
    prefer_llm: bool = True,
):
    fallback = HeuristicAnalyzer(stock_names=stock_names)
    if prefer_llm and settings.llm_enabled:
        client = OpenAICompatClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            timeout=settings.request_timeout,
        )
        return LLMAnalyzer(client=client, fallback=fallback)
    return fallback
