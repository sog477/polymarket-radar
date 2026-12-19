"""离线规则分析器：没有 LLM Key 时的兜底，也用于回归测试。

它不追求语义精度，只保证整条链路可运行、可解释、可复现。
启用 LLM 后，事件抽取和群体态度仍要经过同样的原文引文核验。
"""

from __future__ import annotations

import math
import re
from typing import Any

from ..models import Document, DocAnalysis
from ..taxonomy import (
    EVENT_TYPES,
    EVENT_TYPE_STRONG_HINTS,
    NEGATION_PREFIXES,
    NEGATIVE_WORDS,
    POSITIVE_WORDS,
    detect_theme,
    infer_group,
    tier_weight,
)
from ..textutil import clamp, clip_text, split_sentences
from ..timeutil import iso, parse_dt

_CODE_PAREN_RE = re.compile(r"(?:^|[，。；：、\s（()向])([一-龥A-Za-z0-9·]{2,10})\s*[（(](\d{6})[）)]")
_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万亿|亿|万)\s*元?")

_NOISE_PATTERNS = (
    "校园招聘",
    "招聘启事",
    "招聘",
    "直播预告",
    "广告",
    "推广",
    "抽奖",
    "免责声明",
    "课程报名",
    "投资者关系活动记录表",
    "股东大会通知",
)
_ACTION_WORDS = ("公告", "披露", "签署", "签订", "中标", "发布", "获批", "减持", "增持", "回购", "问询", "立案", "处罚", "收购", "投产", "上线")


def _text_of(doc: Document) -> str:
    return f"{doc.title}\n{doc.content}"


def _sentiment(text: str) -> tuple[float, float, str]:
    """返回 (方向[-1,1], 强度[0,1], 情绪最强的原句)。"""
    pos = 0.0
    neg = 0.0
    best_sentence = ""
    best_abs = -1.0
    for sentence in split_sentences(text) or [text]:
        s_pos = 0.0
        s_neg = 0.0
        for word, weight in POSITIVE_WORDS.items():
            for match in re.finditer(re.escape(word), sentence):
                prefix = sentence[max(0, match.start() - 4) : match.start()]
                if any(p in prefix for p in NEGATION_PREFIXES):
                    s_neg += weight * 0.8
                else:
                    s_pos += weight
        for word, weight in NEGATIVE_WORDS.items():
            for match in re.finditer(re.escape(word), sentence):
                prefix = sentence[max(0, match.start() - 4) : match.start()]
                if any(p in prefix for p in NEGATION_PREFIXES) and not word.startswith(("不", "未", "没", "无")):
                    s_pos += weight * 0.6
                else:
                    s_neg += weight
        pos += s_pos
        neg += s_neg
        if abs(s_pos - s_neg) > best_abs:
            best_abs = abs(s_pos - s_neg)
            best_sentence = sentence
    stance = math.tanh((pos - neg) / 2.5)
    intensity = clamp((pos + neg) / 6.0 + 0.1)
    return stance, intensity, best_sentence


def _detect_event_type(title: str, text: str) -> tuple[str, float]:
    scores: dict[str, float] = {}
    for item in EVENT_TYPES:
        name = item["name"]
        score = 0.0
        for kw in item["keywords"]:
            if kw in title:
                score += 3.0
            elif kw in text:
                score += 1.0
        for kw in EVENT_TYPE_STRONG_HINTS.get(name, []):
            if kw in title:
                score += 3.0
            elif kw in text:
                score += 1.5
        if score:
            scores[name] = score
    if not scores:
        return "其他", 0.2
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], [i["name"] for i in EVENT_TYPES].index(kv[0])))
    top_name, top_score = ordered[0]
    second = ordered[1][1] if len(ordered) > 1 else 0.0
    confidence = clamp(top_score / (top_score + second + 2.0) + 0.15, 0.2, 0.95)
    return top_name, confidence


_NAME_PREFIXES = (
    "我们上调", "我们", "上调", "建议关注", "建议", "关注", "维持", "公司", "本次",
    "目前", "其中", "以及", "关于", "对于", "向", "据", "在", "对",
)


def _clean_entity_name(raw: str) -> str:
    name = (raw or "").strip()
    for prefix in _NAME_PREFIXES:
        if name.startswith(prefix) and len(name) > len(prefix) + 1:
            name = name[len(prefix) :]
    if "向" in name and len(name.rsplit("向", 1)[-1]) >= 2:
        name = name.rsplit("向", 1)[-1]
    return name


def _extract_entities(doc: Document, stock_names: dict[str, str]) -> list[dict[str, str]]:
    text = _text_of(doc)
    found: dict[str, dict[str, str]] = {}

    for match in _CODE_PAREN_RE.finditer(text):
        name, code = _clean_entity_name(match.group(1)), match.group(2)
        found[code] = {"name": name, "code": code, "role": "上市公司"}

    for match in _CODE_RE.finditer(text):
        code = match.group(1)
        if code in found:
            continue
        name = stock_names.get(code, "")
        found[code] = {"name": name, "code": code, "role": "上市公司"}

    if stock_names:
        # stock_names 约定为 code -> name；这里反转成 name -> code 做简称匹配。
        name_to_code = {
            name: code for code, name in stock_names.items() if name and len(name) >= 3
        }
        for name in sorted(name_to_code, key=len, reverse=True):
            if name not in text:
                continue
            code = name_to_code[name]
            if code in found:
                continue
            found[code] = {"name": name, "code": code, "role": "上市公司"}
            if len(found) >= 8:
                break

    return list(found.values())[:8]


def _extract_facts(text: str) -> list[dict[str, str]]:
    facts: list[dict[str, str]] = []
    for sentence in split_sentences(text):
        if len(sentence) < 8:
            continue
        has_number = bool(re.search(r"\d", sentence))
        has_action = any(word in sentence for word in _ACTION_WORDS)
        if not has_number and not has_action:
            continue
        facts.append({"text": sentence, "quote": sentence})
        if len(facts) >= 3:
            break
    return facts


def _magnitude(text: str) -> float:
    pct_values = [float(x) for x in _PCT_RE.findall(text)]
    amount_values: list[float] = []
    for value, unit in _AMOUNT_RE.findall(text):
        number = float(value)
        if unit == "万亿":
            number *= 10000
        elif unit == "万":
            number /= 10000
        amount_values.append(number)

    score = 0.3
    if pct_values:
        pct = max(pct_values)
        if pct >= 50:
            score = 0.8
        elif pct >= 20:
            score = 0.65
        elif pct >= 10:
            score = 0.5
        else:
            score = 0.35
    if amount_values:
        amount = max(amount_values)
        score = max(score, clamp(0.3 + 0.2 * math.log10(amount * 10 + 1), 0.3, 0.88))
    if any(word in text for word in ("重大", "巨额", "历史性", "创纪录")):
        score += 0.08
    return clamp(score, 0.2, 0.9)


def _surprise(text: str) -> float:
    if any(word in text for word in ("超预期", "好于预期")):
        return 0.8
    if any(word in text for word in ("不及预期", "低于预期")):
        return 0.82
    if any(word in text for word in ("首次", "意外", "突然", "罕见")):
        return 0.62
    if any(word in text for word in ("符合预期", "如期")):
        return 0.16
    if any(word in text for word in ("传闻", "据传", "知情人士")):
        return 0.32
    return 0.38


def _credibility(doc: Document, text: str) -> float:
    score = tier_weight(doc.tier) * 0.7 + 0.15
    if any(word in text for word in ("正式合同", "已签署", "已签订", "已获批", "公告", "披露")):
        score += 0.08
    if any(word in text for word in ("框架协议", "意向", "拟", "计划", "传闻", "据传", "知情人士", "正在接洽")):
        score -= 0.15
    return clamp(score, 0.15, 0.95)


def _stage_hint(text: str) -> str:
    if any(word in text for word in ("传闻", "据传", "知情人士")):
        return "rumor"
    if any(word in text for word in ("澄清", "辟谣", "否认")):
        return "denied"
    if "完成" in text:
        return "completed"
    if any(word in text for word in ("实施", "落地", "投产", "量产")):
        return "implemented"
    if any(word in text for word in ("获批", "核准", "批准")):
        return "approved"
    if any(word in text for word in ("预案", "拟", "计划", "框架", "意向")):
        return "planned"
    if any(word in text for word in ("公告", "签署", "签订", "中标", "发布")):
        return "announced"
    return "unknown"


def _direction(text: str, event_type: str, stance: float) -> float:
    direction = math.tanh(stance * 1.2)
    if abs(direction) < 0.05:
        if event_type in {"政策支持", "增持回购", "重大合同", "业绩预告"}:
            return 0.15
        if event_type in {"股东减持", "监管问询", "立案调查", "诉讼仲裁"}:
            return -0.15
    return direction


def _is_noise(text: str, event_type: str, entities: list[dict], facts: list[dict]) -> bool:
    if any(pattern in text for pattern in _NOISE_PATTERNS):
        return not any(word in text for word in ("合同", "订单", "业绩", "政策", "减持", "增持", "回购", "立案", "问询"))
    if event_type == "其他" and not entities and not facts and not re.search(r"\d", text):
        return True
    return False


class HeuristicAnalyzer:
    name = "heuristic"

    def __init__(self, stock_names: dict[str, str] | None = None):
        self.stock_names = stock_names or {}

    def analyze(self, doc: Document) -> DocAnalysis:
        text = _text_of(doc)
        event_type, type_conf = _detect_event_type(doc.title, text)
        entities = _extract_entities(doc, self.stock_names)
        facts = _extract_facts(doc.content or doc.title)
        stance, intensity, quote = _sentiment(text)
        credibility = _credibility(doc, text)
        group = doc.group or infer_group(doc.source)
        magnitude = _magnitude(text)
        surprise = _surprise(text)
        direction = _direction(text, event_type, stance)
        theme = detect_theme(text, doc.title)
        stage = _stage_hint(text)

        unknowns: list[str] = []
        if not entities:
            unknowns.append("未能映射到具体上市公司")
        if not re.search(r"\d", text):
            unknowns.append("原文未给出可量化数字")
        if stage in {"planned", "rumor"}:
            unknowns.append("事件仍处计划或传闻阶段，执行存在不确定性")

        is_event = not _is_noise(text, event_type, entities, facts)
        sender_group = group if group in {"retail", "institution", "state", "media", "company"} else "unknown"
        sender_stance = None if sender_group in {"company", "unknown"} else round(stance, 3)

        confidence = 0.4 + 0.15 * tier_weight(doc.tier)
        confidence += 0.1 if entities else 0
        confidence += 0.05 if facts else 0
        confidence += 0.05 if type_conf > 0.6 else 0
        confidence = clamp(confidence, 0.25, 0.78)

        return DocAnalysis(
            is_event=is_event,
            event_type=event_type,
            event_type_confidence=round(type_conf, 3),
            title=clip_text(doc.title, 80) if doc.title else clip_text(doc.content, 80),
            summary=clip_text(" ".join([s for s in split_sentences(doc.content or doc.title)[:2]]), 160),
            theme=theme,
            entities=entities,
            facts=facts,
            direction=round(direction, 3),
            magnitude=round(magnitude, 3),
            surprise=round(surprise, 3),
            credibility=round(credibility, 3),
            stage_hint=stage,
            speaker_group=sender_group,
            stance=sender_stance,
            intensity=round(intensity, 3),
            stance_quote=quote if sender_stance is not None else "",
            stance_note="规则词典判断" if sender_stance is not None else "",
            unknowns=unknowns[:3],
            warnings=["离线规则分析，未启用 LLM 语义判断"],
            confidence=round(confidence, 3),
            analyzer="heuristic",
        )
