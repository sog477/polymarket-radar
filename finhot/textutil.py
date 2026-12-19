"""文本与数值工具：引文核验、数字核验、中文标题相似度。"""

from __future__ import annotations

import math
import re
from typing import Iterable, Sequence

_WS_RE = re.compile(r"[\s　]+")
_NUM_RE = re.compile(r"\d+(?:[,，]\d{3})*(?:\.\d+)?%?")
_SENT_RE = re.compile(r"(?<=[。！？!?；;])|\n+")


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def safe_div(a: float, b: float, default: float = 0.0) -> float:
    return a / b if b else default


def _match_form(text: str) -> str:
    s = _WS_RE.sub("", text or "")
    table = str.maketrans(
        {
            "“": '"',
            "”": '"',
            "‘": "'",
            "’": "'",
            "，": ",",
            "。": ".",
            "；": ";",
            "：": ":",
            "（": "(",
            "）": ")",
            "【": "[",
            "】": "]",
            "—": "-",
            "–": "-",
        }
    )
    return s.translate(table)


def quote_in_source(quote: str, source: str) -> bool:
    """宽松但可靠的引文核验：忽略空白与全半角标点差异。"""
    q = _match_form(quote)
    return bool(q) and q in _match_form(source)


def extract_numbers(text: str) -> list[str]:
    out: list[str] = []
    for token in _NUM_RE.findall(text or ""):
        cleaned = token.replace(",", "").replace("，", "")
        if cleaned not in out:
            out.append(cleaned)
    return out


def unsupported_numbers(text: str, source: str) -> list[str]:
    """返回文本中无法在来源里找到的数字（提示可能的编造，不直接判错）。"""
    src = _match_form(source).replace(",", "")
    missing: list[str] = []
    for token in extract_numbers(text):
        core = token.rstrip("%")
        if core and core not in src and token not in src:
            if token not in missing:
                missing.append(token)
    return missing


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT_RE.split(text or "") if p and p.strip()]
    return [p for p in parts if len(p) >= 4]


def clip_text(text: str, limit: int = 120) -> str:
    text = _WS_RE.sub(" ", (text or "").strip())
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


_STOP_CHARS = set("的了和与及或在是也都就而及其这那为以及对于关于公司股份有限集团中国")


def chinese_ngrams(text: str, n: int = 2) -> set[str]:
    cleaned = re.sub(r"[^一-龥A-Za-z0-9]", "", text or "")
    cleaned = "".join(ch for ch in cleaned if ch not in _STOP_CHARS)
    if len(cleaned) < n:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + n] for i in range(len(cleaned) - n + 1)}


def jaccard(a: str, b: str, n: int = 2) -> float:
    sa, sb = chinese_ngrams(a, n), chinese_ngrams(b, n)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def weighted_available_mean(
    items: Sequence[tuple[float | None, float]],
) -> tuple[float | None, float]:
    """按可用项加权平均，返回 (值, 权重覆盖率[0,1])。"""
    total_w = sum(w for value, w in items if value is not None)
    if total_w <= 0:
        return None, 0.0
    weighted = sum(float(value) * w for value, w in items if value is not None)
    all_w = sum(w for _, w in items)
    return weighted / total_w, (total_w / all_w if all_w else 0.0)


def weighted_std(values: Sequence[float], weights: Sequence[float]) -> float | None:
    if not values:
        return None
    total = sum(weights)
    if total <= 0:
        return None
    mean = sum(v * w for v, w in zip(values, weights)) / total
    var = sum(w * (v - mean) ** 2 for v, w in zip(values, weights)) / total
    return math.sqrt(max(0.0, var))


def signed_bar(score: float, width: int = 10) -> str:
    """把 [-1, 1] 的方向分画成有符号条，0 在中间。"""
    score = max(-1.0, min(1.0, score))
    half = max(1, width // 2)
    filled = int(round(abs(score) * half))
    if score >= 0:
        return "·" * half + "█" * filled + "·" * (half - filled)
    return "·" * (half - filled) + "█" * filled + "·" * half


def score_bar(score: float, width: int = 20) -> str:
    score = max(0.0, min(100.0, score))
    filled = int(round(score / 100.0 * width))
    return "█" * filled + "░" * (width - filled)


def fmt_pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


def dedupe_keep_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out
