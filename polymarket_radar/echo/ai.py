"""Optional AI pre-read through the local magpie gateway's dfmodel (DeepSeek-Flash).

Each document's title, abstract, source, time, link and the deterministic program hints
are sent to an OpenAI-compatible ``/chat/completions`` endpoint (by default the magpie
gateway at http://127.0.0.1:3425/v1 with model ``auto/dfmodel``) and turned into a
structured verdict: is it about the same event, does it quote market or betting odds,
its stance on the selected outcome, the origin of the claim, the odds value, verbatim
evidence, a reason and a confidence. Whether a material is first-hand (``kind ==
"primary"``: the publisher is the origin the model named, or an official/government
source), a relay, a comment or a notice is decided by this layer from program data,
not by the model. Materials the layer marks ``primary``, about the same event, not
quoting odds, with a stance in support/counter/context and a non-empty origin group
are counted in the AI layer (never in the manual layer).

This layer is a reading aid, not human verification. By default it never edits the manual
``counts`` / ``report['documents']`` / ``report['independence']``; its output lives in
``report['ai_review']`` with its own counts and caveat. Only the explicit opt-in
``apply_verdicts`` (CLI ``--ai-apply``, workbench「采纳 AI 判读为草稿标注」) writes
``reviewed_by: "ai:<model>"`` labels onto snapshot rows, and ``independence`` then says
so in its caveat. Documents imported from a local
FinHot SQLite database (``local: true``) are not sent to the model unless explicitly
opted in.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

from finhot.config import load_dotenv
from finhot.textutil import quote_in_source

VERSION = "ai-review-4"
PROMPT_VERSION = "echo-ai-4"
DEFAULT_BASE_URL = "http://127.0.0.1:3425/v1"
DEFAULT_MODEL = "auto/dfmodel"
QODER_MODEL = "dfmodel"
DEFAULT_WORKERS = 4
DEFAULT_TIMEOUT = 120
MAX_CACHE_ENTRIES = 5000
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = ROOT / "reports" / "echo" / "ai-cache.json"

CAVEAT = (
    "AI 判读由模型逐条阅读标题与摘要后给出，不是人工核实，不计入上方人工口径，"
    "也不证明独立性、真实性或事件概率。材料往往只有标题和来源名；模型可能误判、"
    "漏判或被措辞误导，引文已与标题和摘要比对但原文链接未经访问。计入证据前请人工抽查。"
)

_RELEVANT = ("same_event", "related", "other", "unclear")
_OFFICIAL_TIERS = ("T0", "T1")
_OFFICIAL_SUFFIXES = (".gov", ".gov.cn", ".mil")
_STANCES = ("support", "counter", "context", "unknown")
_STANCE_SET = ("support", "counter", "context")
_RELATION = {"support": "support", "counter": "counter", "context": "context"}
_LINK = re.compile(r"https?://\S+", re.I)
_JUNK_ORIGINS = {"unknown", "n/a", "na", "none", "null", "未知", "无法确认", "无法判断", "不明",
                 "无", "不详", "未确定", "未知来源", "不确定"}
# Channel labels returned by the collectors are not publishers.
_AGGREGATORS = {"bing news", "bing news · 英文", "google news", "google news · 英文", "hacker news",
                "reddit", "bing.com", "news.google.com", "news.ycombinator.com"}
# A venue an article talks about is not the publisher of the article.
_VENUES = {"polymarket", "kalshi", "predictit", "manifold", "metaculus"}
# Chinese outlet names the model may write where the collector stored the domain (or the reverse),
# and common domain abbreviations. Applied only when comparing publisher with origin.
_OUTLET_ALIASES = {
    "金十数据": "jin10", "富途牛牛": "futunn", "财联社": "cls", "华尔街见闻": "wallstreetcn",
    "新浪财经": "sina", "腾讯新闻": "qq", "东方财富": "eastmoney", "搜狐": "sohu", "网易": "163",
    "澎湃新闻": "thepaper", "界面新闻": "jiemian", "联合早报": "zaobao", "彭博": "bloomberg",
    "路透社": "reuters", "观察者网": "guancha", "微博": "weibo", "同花顺": "10jqka",
    "同花顺财经": "10jqka", "纽约时报": "nytimes", "纽约时报中文网": "nytimes",
    "凤凰网": "ifeng", "凤凰网科技": "ifeng", "大纪元": "epochtimes",
    "世界新闻网": "worldjournal", "世界新聞網": "worldjournal",
    "e南洋": "enanyang", "南洋商报": "enanyang",
    "nytimes": "newyorktimes", "scmp": "southchinamorningpost", "wsj": "wallstreetjournal",
    "ft": "financialtimes",
}
# Generic company words that do not tell one outlet from another ("EBC Financial Group" = "ebc").
_OUTLET_NOISE = {"the", "news", "group", "financial", "inc", "ltd", "corp", "co", "holdings",
                 "media", "international", "global", "press", "daily", "online", "official", "company"}
# Domain suffixes dropped so "reuters.com" and "Reuters" land in the same origin group.
_TLD = (".com", ".org", ".net", ".gov", ".edu", ".cn", ".in", ".io", ".co", ".uk",
        ".markets", ".news")

SYSTEM = """你是 EchoMarket 的证据判读助手。你会收到一个预测市场合约（问题与所选方向）和一条待核材料（标题、来源、类型、时间、链接、正文或摘要，以及程序给的提示）。请只依据给出的文字判断这条材料对该合约方向意味着什么，不要用材料之外的记忆补充事实，不要估算事件概率，也不要给投资建议。

请按下面的顺序判读，然后调用 submit_verdict 工具提交一个 JSON 对象：
1. is_quote：材料给出、引用或转述任何市场赔率、盘口、胜率、押注或隐含概率（Polymarket、Kalshi、PredictIt、Manifold 等预测市场，博彩公司，CME FedWatch，期货或期权等市场定价）→ true。只要标题或正文出现 Odds / odds / 概率 / probability / chance / 赔率 / 胜率 / 押注 / bettors / 盘口 / 定价 / price 并带一个数字，且这个数字说的是市场、交易员或盘口给出的概率，就填 true，并在 quote_value 填该数字（0 到 100）；没有数字但明确说市场、交易员或盘口在定价、赔率或押注（如「markets price high odds」「betting odds rise」）也填 true，quote_value 填 null。不要因为没有写 Polymarket 字样就填 false，例如「80% Odds of a January Fed Hike」「Rate Hike Odds Hit 82%」「85% Odds」「What the 80% Odds Leave Out」。分析师、投行、机构、民调或媒体自己的预测（如「高盛预计」「分析师预测」「调查显示」「市场预期升温」）不算报价 → false。
2. relevant："same_event" 材料讨论的正是本合约所指事件、同一期限、同一方向；"related" 相关背景但不是同一事件/期限/方向；"other" 别的事件或无关；"unclear" 信息不足无法判断。
3. stance：材料对“所选方向成立”的立场："support" 支持；"counter" 反证；"context" 相关背景但不直接支持或反对；"unknown" 无法判断或无关。is_quote=true 时 stance 必须填 context 或 unknown，因为市场赔率和交易员押注不是对事件的支持或反证。预测、观点、评论同样不算支持或反证；只有材料陈述的事实或一手信息能支持或反证时，才用 support / counter。
4. origin：该说法或数据的最终出处短名（小写域名或机构短名，如 reuters、nvidia.com、federalreserve.gov、goldmansachs）。程序会用“发布方是不是 origin”来判断这条材料是一手还是转述：文章本身就是该媒体的首发报道或原话，写该媒体自己；文章是转述别人的报道或别人的声明（如「Reuters reports」「据 FT 报道」「某官员称」），写被转述的原始出处，不要写转述媒体。同一出处的转载、转述都用同一个名字；来源字段或链接若是 Bing News、Google News、Hacker News、Reddit 等抓取渠道，写文章真正的发布媒体或原始出处，不要写渠道名；不要写人名；只写短名，不要加括号说明。
5. quote_value：材料给出与所选方向对应的市场报价（0 到 100 的百分数）时填数字，否则 null。
6. evidence：从标题或正文中逐字摘录不超过 60 字的原文片段，支撑你的判断；不得改写、不得翻译、不得编造。
7. reason：一句中文理由（不超过 80 字）。
8. confidence：0 到 1 的小数，表示你对上述判断的把握。

只调用工具，不要输出其他文字。"""

_PLAIN_TAIL = "只输出一个 JSON 对象，字段名与上面相同，不要 markdown、不要解释文字。"

TOOL = {
    "type": "function",
    "function": {
        "name": "submit_verdict",
        "description": "提交对一条材料的证据判读",
        "parameters": {
            "type": "object",
            "properties": {
                "relevant": {
                    "type": "string", "enum": list(_RELEVANT),
                    "description": "same_event=正是本合约所指事件、同一期限、同一方向；related=相关背景但不是同一事件/期限/方向；other=别的事件或无关；unclear=信息不足",
                },
                "is_quote": {
                    "type": "boolean",
                    "description": "材料给出、引用或转述市场赔率/胜率/押注/隐含概率（含标题里 Odds、概率、probability 带数字且指市场，或明确说市场在定价/押注）为 true；分析师、机构、民调或媒体自己的预测为 false",
                },
                "stance": {
                    "type": "string", "enum": list(_STANCES),
                    "description": "相对所选方向：support 支持 / counter 反证 / context 背景 / unknown 不明；市场赔率、预测、评论不算支持或反证",
                },
                "origin": {
                    "type": "string",
                    "description": "该说法或数据的最终出处短名（小写域名或机构短名）；转述别人写被转述的原始出处，自己首发写自己；不写抓取渠道名，不写人名，不加括号",
                },
                "quote_value": {
                    "type": ["number", "null"],
                    "description": "与所选方向对应的市场报价百分数 0-100；不是报价就 null",
                },
                "evidence": {
                    "type": "string",
                    "description": "从标题或正文逐字摘录不超过 60 字的原文；不改写、不翻译",
                },
                "reason": {"type": "string", "description": "一句中文理由，不超过 80 字"},
                "confidence": {"type": "number", "description": "0 到 1 的小数"},
            },
            "required": ["relevant", "is_quote", "stance", "origin",
                         "quote_value", "evidence", "reason", "confidence"],
            "additionalProperties": False,
        },
    },
}


class AIError(RuntimeError):
    def __init__(self, message, status=None, network=False):
        super().__init__(message)
        self.status = status
        self.network = network


@dataclass(frozen=True)
class Settings:
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    api_key: str = ""
    timeout: int = DEFAULT_TIMEOUT
    workers: int = DEFAULT_WORKERS
    limit: int = 0
    cache: Path | None = DEFAULT_CACHE
    use_cache: bool = True
    include_local: bool = False


def _int(value, default, low=1, high=10_000):
    try:
        if isinstance(value, bool):
            return default
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


def _flag(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _gateway_base():
    """Prefer a loopback ANTHROPIC_BASE_URL (the same magpie gateway), else the default port."""
    anthropic = (os.getenv("ANTHROPIC_BASE_URL") or "").strip().rstrip("/")
    if anthropic:
        try:
            host = (urlsplit(anthropic).hostname or "").lower()
        except ValueError:
            host = ""
        if host in ("127.0.0.1", "localhost", "::1"):
            return anthropic if anthropic.endswith("/v1") else anthropic + "/v1"
    return DEFAULT_BASE_URL


def resolve_settings(*, model=None, base_url=None, api_key=None, timeout=None,
                     workers=None, limit=None, cache=None, use_cache=None,
                     include_local=None, load_env=True) -> Settings:
    if load_env:
        try:
            load_dotenv()
        except OSError:
            pass
    qoder = (os.getenv("QODER_BASE_URL") or "").strip().rstrip("/")
    base = (base_url or os.getenv("ECHO_AI_BASE_URL") or "").strip().rstrip("/") or _gateway_base()
    key = api_key if api_key is not None else (os.getenv("ECHO_AI_API_KEY") or "").strip()
    if not key and qoder and base == qoder:
        key = (os.getenv("QODER_API_KEY") or "").strip()
    chosen = (model or os.getenv("ECHO_AI_MODEL") or "").strip()
    if not chosen:
        chosen = QODER_MODEL if qoder and base == qoder else DEFAULT_MODEL
    if cache is None:
        configured = (os.getenv("ECHO_AI_CACHE") or "").strip()
        cache = Path(configured) if configured else DEFAULT_CACHE
    if use_cache is None:
        use_cache = not _flag(os.getenv("ECHO_AI_NO_CACHE"))
    if include_local is None:
        include_local = _flag(os.getenv("ECHO_AI_INCLUDE_LOCAL"))
    return Settings(
        base_url=base,
        model=chosen,
        api_key=key,
        timeout=_int(timeout if timeout is not None else os.getenv("ECHO_AI_TIMEOUT"),
                    DEFAULT_TIMEOUT, 5, 1800),
        workers=_int(workers if workers is not None else os.getenv("ECHO_AI_WORKERS"),
                     DEFAULT_WORKERS, 1, 16),
        limit=_int(limit if limit is not None else os.getenv("ECHO_AI_LIMIT"), 0, 0, 500),
        cache=Path(cache) if cache else None,
        use_cache=bool(use_cache),
        include_local=bool(include_local),
    )


def _text(value, limit):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _quote_span(evidence, doc):
    """A verbatim slice of the model's evidence that really occurs in the title or text.

    Models rarely copy a quote cleanly: they wrap it in qualifiers ("标题为“…”，报道…"
    or "Reuters (2026-12-16): “EXCLUSIVE: …" with full-width quotes). A strict
    whole-string check would reject almost every quote, so we also accept the longest
    quoted piece, and otherwise the longest aligned run of at least 10 characters.
    Never quotes a URL: a link in a model's evidence is not a text excerpt.
    """
    source = (doc.get("title") or "") + "\n" + (doc.get("text") or "")
    if not evidence or not source or _LINK.search(evidence):
        return ""
    if quote_in_source(evidence, source):
        return _text(evidence, 200)
    flat = _text(_LINK.sub(" ", evidence), 240)
    pieces = [_text(piece, 200) for piece in re.split(r"[…“”\"：:（）()]|\s[-–—]\s", flat)]
    found = max((p for p in pieces if len(p) >= 8 and quote_in_source(p, source)),
                key=len, default="")
    if len(found) >= 12:
        return found
    longest = _best_quote(flat, source)
    return longest if len(longest) >= 12 and len(longest) > len(found) else found


def _best_quote(evidence, source):
    """Longest substring (at least 10 characters) of evidence that occurs in source."""
    if not evidence or not source:
        return ""
    lo, hi, best = 10, len(evidence), ""
    while lo <= hi:
        mid = (lo + hi) // 2
        found = ""
        for i in range(0, len(evidence) - mid + 1):
            candidate = evidence[i:i + mid]
            if quote_in_source(candidate, source):
                found = candidate
                break
        if found:
            best, lo = found, mid + 1
        else:
            hi = mid - 1
    return best


def apply_verdicts(documents, verdicts, *, model=None):
    """Map report document ids to AI draft label fields, or None to clear a previous AI label.

    ``documents`` are analysed report documents (each needs ``id``), ``verdicts`` is the
    ``ai_review`` layer from :func:`review`. ``kind`` is recomputed from the document and
    the verdict's origin (never the model's own word); a verdict whose origin only fell
    back to the publisher (``origin_named`` is false) is not first-hand. Only rows the
    program marks ``primary`` (first-hand: publisher is the origin the model named, or an
    official source), ``same_event``, not a quote, with a stance in support/counter/context
    and a non-empty origin are labelled ``kind: primary`` with that ``relation`` /
    ``origin`` and ``reviewed_by: "ai:<model>"``. Relays, comments and notices stay in the
    AI layer as display-only verdicts and are never counted as independent evidence.
    Human-reviewed rows (reviewed without an ``ai:`` label) are never labelled. Returns
    ``(labels, counts)``; ``labels[id] is None`` clears an earlier AI label that a re-run no
    longer supports. The caller decides which raw rows the labels are written to.
    """
    layer = verdicts.get("ai_review", verdicts) if isinstance(verdicts, dict) else {}
    if not isinstance(layer, dict):
        layer = {}
    by_id = {v.get("id"): v for v in (layer.get("documents") or [])
             if isinstance(v, dict) and isinstance(v.get("id"), int)}
    stamp = "ai:" + str(model or layer.get("model") or DEFAULT_MODEL)[:60]
    labels, applied, skipped, kept = {}, 0, 0, 0
    for doc in documents:
        if not isinstance(doc, dict) or "id" not in doc:
            continue
        did = doc["id"]
        old = doc.get("reviewed_by")
        previous_ai = isinstance(old, str) and old.startswith("ai:")
        if doc.get("reviewed") is True and not previous_ai:
            kept += 1
            continue
        verdict = by_id.get(did)
        if not verdict or verdict.get("failed"):
            # Not judged this time (skipped by limit or a failed call): keep any earlier label.
            skipped += 1
            continue
        eligible = bool(
            not verdict.get("is_quote")
            and verdict.get("relevant") == "same_event"
            and _kind(doc, verdict.get("origin"), verdict.get("origin_named", True)) == "primary"
            and verdict.get("stance") in _RELATION and verdict.get("origin")
        )
        if eligible:
            labels[did] = dict(kind="primary", reviewed=True, direct=False, quote=None,
                               relation=_RELATION[verdict["stance"]], origin=verdict["origin"],
                               reviewed_by=stamp)
            applied += 1
        elif previous_ai:
            labels[did] = None
            applied += 1
        else:
            skipped += 1
    return labels, dict(applied=applied, skipped=skipped, kept_human=kept)


def _publisher(doc):
    """The real publishing outlet: unwrap Bing click redirects, prefer the RSS source for Google News."""
    try:
        url = urlsplit(doc.get("url") or "")
        host = (url.hostname or "").lower().removeprefix("www.")
        if host.endswith("bing.com"):
            target = parse_qs(url.query).get("url", [""])[0]
            linked = (urlsplit(target).hostname or "").lower().removeprefix("www.") if target else ""
            host = linked or host
    except ValueError:
        host = ""
    source = _text(doc.get("source"), 80).lower().removeprefix("www.")
    if host == "news.google.com":
        if source and source not in _JUNK_ORIGINS and source not in _AGGREGATORS:
            return source
    if host == "news.ycombinator.com" and source and source not in _JUNK_ORIGINS:
        return source
    return host


def _compact_origin(value):
    text = re.sub(r"\s+", "", str(value or "").strip().lower().removeprefix("www."))
    for suffix in _TLD:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    return text[:60]


def _named_origin(value):
    """The origin short name the model itself gave, or "" when it is missing or a channel label."""
    raw = _text(value, 120)
    pieces = [_text(p, 80).strip(".,;:/-–—\"'“”")
              for p in re.split(r"[（(｜|·]|\s[-–—]\s|\s+/\s+|；|;|，|,", raw)]
    short = next((p for p in pieces if p and p.casefold() not in _JUNK_ORIGINS
                  and p.casefold() not in _AGGREGATORS and p not in ("英文", "中文")), "")
    return _compact_origin(short) if short else ""


def _origin(value, doc):
    """Return ``(origin, named)``; ``named`` is False when the origin fell back to the publisher."""
    named = _named_origin(value)
    publisher = _compact_origin(_publisher(doc) or _text(doc.get("source"), 60))
    if named in _VENUES and publisher and publisher != named:
        named = ""
    return named or publisher, bool(named)


def _outlet_forms(value):
    """Two comparable forms of an outlet name: compact letters, and letters without generic words."""
    text = str(value or "").strip().lower().removeprefix("www.")
    for suffix in _TLD:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    text = _OUTLET_ALIASES.get(text, text)
    compact = re.sub(r"[\W_]+", "", text)[:60]
    words = "".join(w for w in re.split(r"[\W_]+", text) if w and w not in _OUTLET_NOISE)[:60]
    return compact, words or compact


def _same_outlet(publisher, origin):
    """Publisher and origin are the same outlet: the item is first-hand, not a relay.

    ``finance.yahoo.com`` matches ``Yahoo Finance`` (same letters, different word order),
    ``thenationalnews`` matches ``thenational``, ``ebc`` matches ``EBC Financial Group`` and
    ``金十数据`` matches ``jin10``; ``reuters`` never matches ``ft``.
    """
    for a in _outlet_forms(publisher):
        for b in _outlet_forms(origin):
            if not a or not b:
                continue
            if a == b:
                return True
            if len(a) >= 8 and sorted(a) == sorted(b):
                return True
            short, long_ = sorted((a, b), key=len)
            if len(short) >= 4 and short in long_:
                return True
    return False


def _official(doc):
    """A government/official source, or a row a human already reviewed and marked as primary."""
    if doc.get("kind") == "primary" and doc.get("reviewed") is True:
        # A previous AI draft label (reviewed_by "ai:...") is not a human confirmation.
        if not str(doc.get("reviewed_by") or "").startswith("ai:"):
            return True
    review = doc.get("review") if isinstance(doc.get("review"), dict) else {}
    if review.get("tier") in _OFFICIAL_TIERS:
        return True
    try:
        host = (urlsplit(doc.get("url") or "").hostname or "").lower()
    except ValueError:
        host = ""
    return host.endswith(_OFFICIAL_SUFFIXES)


def _kind(doc, origin, named=True):
    """Decide what kind of material this is from program data, not from the model.

    A post or event comment is a comment; a platform notice is a notice; a row a human
    already reviewed as primary, an official/government source, or an item whose publisher
    is the origin the model itself named is first-hand (``primary``); anything else relays
    someone else's claim (``relay``) — including a verdict where the model named no usable
    origin and the origin merely fell back to the publisher. The model only says where the
    claim comes from (``origin``); whether the item is that origin's own material is
    computed here. An unreviewed row merely typed ``primary`` is not first-hand by itself.
    """
    kind = doc.get("kind")
    if kind == "post" or str(doc.get("source") or "").startswith("Polymarket · 事件评论"):
        return "comment"
    if kind == "notice":
        return "notice"
    if _official(doc):
        return "primary"
    if named and _same_outlet(_publisher(doc) or doc.get("source"), origin):
        return "primary"
    return "relay"


def _quote_value(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[%％]?\s*", value)
        if not match:
            return None
        value = match.group(1)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or not 0 <= number <= 100:
        return None
    return round(number, 2)


def _confidence(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return round(max(0.0, min(1.0, number)), 2)


def normalize_verdict(data, doc):
    """Coerce one raw model verdict into the stored record (never trust its types).

    ``kind`` is computed here from program data (the document's type, tier, host and the
    origin the model named), never taken from the model's own answer.
    """
    if not isinstance(data, dict):
        data = {}
    relevant = data.get("relevant") if data.get("relevant") in _RELEVANT else "unclear"
    is_quote = data.get("is_quote") is True or data.get("is_quote") == "true"
    stance = data.get("stance") if data.get("stance") in _STANCES else "unknown"
    orig = data.get("origin")
    origin, named = _origin(orig, doc)
    said = _text(data.get("evidence"), 200)
    span = _quote_span(said, doc)
    return dict(
        relevant=relevant,
        is_quote=is_quote,
        kind=_kind(doc, origin, named),
        stance=stance,
        origin=origin,
        origin_named=named,
        quote_value=_quote_value(data.get("quote_value")),
        evidence=span,
        evidence_said=said if said != span else "",
        evidence_verified=bool(span),
        reason=_text(data.get("reason"), 240),
        confidence=_confidence(data.get("confidence")),
    )


def _link_lines(doc):
    """Show the model the real publishing URL; collector redirects are not the publisher."""
    url = (doc.get("url") or "").strip()
    if not url:
        return "链接：（无）"
    lines = [f"链接：{url[:300]}"]
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
        if host.endswith("bing.com"):
            target = parse_qs(parts.query).get("url", [""])[0].strip()
            if target.startswith(("http://", "https://")):
                lines.append(f"发布链接：{target[:300]}（来源字段的 Bing News 是抓取渠道，不是发布方；发布方看这个链接的域名）")
        elif host == "news.google.com":
            lines.append("说明：这是 Google News 跳转链接；发布方看“来源”字段或标题末尾的媒体名")
    except ValueError:
        pass
    return "\n".join(lines)


def user_prompt(report, doc):
    review = doc.get("review") or {}
    stamp = datetime.fromtimestamp(doc["t"], UTC).strftime("%Y-%m-%d %H:%M UTC")
    text = (doc.get("text") or "").strip()
    label = doc.get("reviewed_by") or ""
    if doc.get("reviewed") and str(label).startswith("ai:"):
        checked = "是（AI 草稿标注，非人工核实）"
    else:
        checked = "是" if doc.get("reviewed") else "否"
    hints = [
        "疑似报价=" + ("是" if doc.get("candidate") else "否"),
        "疑似转引=" + ("是" if doc.get("relay_hint") else "否"),
        "近似命中=" + ("是" if doc.get("match") == "near" else "否"),
    ]
    if review.get("claim"):
        hints.append("人工摘录=" + str(review["claim"])[:120])
    return (
        f"合约问题：{report.get('title', '')}\n"
        f"所选方向：{report.get('outcome', 'Yes')}\n\n"
        f"材料 #{doc.get('id')}\n"
        f"来源：{doc.get('source', '')}｜类型：{doc.get('kind', '')}｜发布时间：{stamp}｜"
        f"已人工核实：{checked}\n"
        f"{_link_lines(doc)}\n"
        f"标题：{(doc.get('title') or '')[:300]}\n"
        f"正文/摘要：{text[:900] if text else '（无正文，只有标题）'}\n"
        f"程序提示（确定性规则，仅供参考，可以推翻）：{'；'.join(hints)}"
    )


def _parse_content(content):
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        start = text.find("{")
        if start < 0:
            return None
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def _usage(resp):
    raw = resp.get("usage") if isinstance(resp, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    return {k: raw[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            if isinstance(raw.get(k), int) and not isinstance(raw.get(k), bool)}


def _read_verdict(resp):
    if not isinstance(resp, dict):
        raise AIError("响应结构异常")
    try:
        message = resp["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise AIError("响应结构异常")
    if not isinstance(message, dict):
        raise AIError("响应结构异常")
    meta = dict(returned_model=str(resp.get("model") or ""), usage=_usage(resp))
    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        if not isinstance(function, dict) or function.get("name") != "submit_verdict":
            continue
        args = function.get("arguments")
        if isinstance(args, dict):
            data = args
        elif isinstance(args, str):
            data = _parse_content(args)
        else:
            data = None
        if data is None:
            raise AIError("工具参数不是 JSON 对象")
        return data, meta
    data = _parse_content(message.get("content") or "")
    if data is None:
        raise AIError("模型未调用工具，也未返回 JSON 对象")
    return data, meta


class Client:
    def __init__(self, cfg: Settings):
        self.cfg = cfg

    def _endpoint(self):
        base = (self.cfg.base_url or "").rstrip("/")
        return base if base.endswith("/chat/completions") else base + "/chat/completions"

    def _mask(self, text):
        key = self.cfg.api_key or ""
        return text.replace(key, "***") if key else text

    def _post(self, payload):
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "FinHot-Echo/1.0"}
        if self.cfg.api_key:
            headers["Authorization"] = "Bearer " + self.cfg.api_key
        try:
            request = urllib.request.Request(
                self._endpoint(),
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=self.cfg.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:  # noqa: BLE001 - body may be unreadable
                detail = ""
            raise AIError(self._mask(f"HTTP {exc.code}: {detail}".strip()), status=exc.code) from exc
        except Exception as exc:  # noqa: BLE001 - URLError, timeout, bad URL, socket errors
            raise AIError(self._mask(f"请求失败: {exc}"), network=True) from exc
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise AIError(self._mask("响应不是 JSON: " + raw[:160])) from exc

    def _payloads(self, user):
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
        base = {"model": self.cfg.model, "messages": messages,
                "temperature": 0, "max_tokens": 2400}
        tool = dict(base, tools=[TOOL], tool_choice={
            "type": "function", "function": {"name": "submit_verdict"}})
        plain = dict(base, messages=[
            {"role": "system", "content": SYSTEM.replace("只调用工具，不要输出其他文字。", _PLAIN_TAIL)},
            {"role": "user", "content": user},
        ], response_format={"type": "json_object"})
        return tool, plain

    def judge(self, doc, user):
        tool, plain = self._payloads(user)
        last = AIError("AI 判读失败")
        fallback = False
        for attempt in range(2):
            try:
                data, meta = _read_verdict(self._post(plain if fallback else tool))
                record = normalize_verdict(data, doc)
                record.update(id=doc["id"], cached=False, **meta)
                return record
            except AIError as exc:
                last = exc
                if not fallback and (exc.status in (400, 404, 422) or
                                     (exc.status is None and not exc.network)):
                    # Some OpenAI-compatible gateways reject forced tool calls, and a model may
                    # answer in prose instead of calling the tool: ask for JSON text once.
                    # Network failures keep the tool request and only retry below.
                    fallback = True
                    continue
                if exc.status is not None and exc.status not in (408, 409, 425, 429, 500, 502, 503, 504):
                    break
                if attempt == 0:
                    time.sleep(0.6)
        raise last


def _cache_key(cfg: Settings, user: str) -> str:
    raw = "\n".join((VERSION, PROMPT_VERSION, cfg.base_url, cfg.model, SYSTEM, user))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_cache(path):
    if not path:
        return {}
    try:
        content = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = content.get("entries") if isinstance(content, dict) else None
    return entries if isinstance(entries, dict) else {}


def _save_cache(path, entries):
    if not path or not entries:
        return
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "entries": entries}, ensure_ascii=False,
                                  indent=0, sort_keys=True), encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError:
        pass


def _group(eligible):
    grouped = {}
    for verdict in eligible:
        grouped.setdefault(verdict["origin"], []).append(verdict)
    groups = []
    for origin, items in sorted(grouped.items()):
        stances = sorted({v["stance"] for v in items})
        groups.append(dict(origin=origin, documents=sorted(v["id"] for v in items),
                           stance=stances[0] if len(stances) == 1 else "conflict",
                           stances=stances))
    counts = {key: sum(g["stance"] == key for g in groups)
              for key in ("support", "counter", "context", "conflict")}
    return groups, counts


def _summary(cfg, docs, selected, skipped, skipped_local, records, elapsed):
    by_id = {d["id"]: d for d in docs}
    results = {r["id"]: r for r in records}
    ordered = [results[d["id"]] for d in docs if d["id"] in results]
    judged = [r for r in ordered if not r.get("failed")]
    failed = [r for r in ordered if r.get("failed")]

    def is_primary(record):
        # Recompute from the document so the layer and --ai-apply always agree.
        doc = by_id.get(record["id"])
        if doc is None:
            return record.get("kind") == "primary"
        return _kind(doc, record.get("origin"), record.get("origin_named", True)) == "primary"

    quotes = [r for r in judged if r["is_quote"]]
    eligible = [r for r in judged if not r["is_quote"] and r["relevant"] == "same_event"
                and is_primary(r) and r["stance"] in _STANCE_SET and r["origin"]]
    groups, group_counts = _group(eligible)
    billed = [r for r in judged if not r.get("cached")]
    usage = {k: sum((r.get("usage") or {}).get(k, 0) for r in billed)
             for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
    counts = dict(
        documents=len(docs),
        selected=len(selected),
        judged=len(judged),
        failed=len(failed),
        skipped=len(skipped),
        skipped_local=len(skipped_local),
        cached=sum(bool(r.get("cached")) for r in judged),
        quotes=len(quotes),
        same_event=sum(r["relevant"] == "same_event" for r in judged),
        related=sum(r["relevant"] == "related" for r in judged),
        other=sum(r["relevant"] == "other" for r in judged),
        unclear=sum(r["relevant"] == "unclear" for r in judged),
        eligible=len(eligible),
        unclassified=len(judged) - len(eligible) - len(quotes),
        primary=sum(is_primary(r) for r in judged),
        evidence_verified=sum(bool(r.get("evidence_verified")) for r in judged),
        evidence_unverified=sum(not r.get("evidence_verified") for r in judged),
    )
    return dict(
        version=VERSION,
        model=cfg.model,
        returned_models=sorted({r["returned_model"] for r in judged if r.get("returned_model")}),
        base_url=cfg.base_url,
        prompt_version=PROMPT_VERSION,
        generated=datetime.now(UTC).isoformat(timespec="seconds"),
        elapsed_s=round(elapsed, 1),
        counts=counts,
        group_counts=group_counts,
        groups=groups,
        documents=ordered,
        skipped=sorted(skipped),
        skipped_local=sorted(skipped_local),
        usage=usage,
        caveat=CAVEAT,
    )


def review(report, *, model=None, base_url=None, api_key=None, timeout=None,
           workers=None, limit=None, cache=None, use_cache=None,
           include_local=None) -> dict:
    """Judge the report's documents with dfmodel and return the separate ai_review layer."""
    cfg = resolve_settings(model=model, base_url=base_url, api_key=api_key, timeout=timeout,
                           workers=workers, limit=limit, cache=cache, use_cache=use_cache,
                           include_local=include_local)
    docs = [d for d in (report.get("documents") or [])
            if isinstance(d, dict) and "id" in d and isinstance(d.get("t"), (int, float))
            and not isinstance(d.get("t"), bool)]
    by_id = {d["id"]: d for d in docs}
    started = time.monotonic()
    pending = [i for i in (report.get("review_order") or []) if i in by_id]
    seen = set(pending)
    order = pending + [d["id"] for d in docs if d["id"] not in seen]
    skipped_local = [] if cfg.include_local else [i for i in order if by_id[i].get("local")]
    local = set(skipped_local)
    allowed = [i for i in order if i not in local]
    selected = allowed if cfg.limit <= 0 else allowed[:cfg.limit]
    chosen = set(selected)
    skipped = [i for i in order if i not in chosen]
    if not selected:
        return _summary(cfg, docs, selected, skipped, skipped_local, [], time.monotonic() - started)
    cache_path = cfg.cache if cfg.use_cache else None
    entries = _load_cache(cache_path)
    added = {}
    lock = threading.Lock()
    client = Client(cfg)

    def work(doc_id):
        doc = by_id[doc_id]
        user = user_prompt(report, doc)
        key = _cache_key(cfg, user)
        hit = entries.get(key)
        if isinstance(hit, dict):
            record = dict(hit)
            record.update(id=doc_id, cached=True)
            return record
        try:
            record = client.judge(doc, user)
        except AIError as exc:
            return dict(id=doc_id, failed=True, error=str(exc)[:240])
        with lock:
            added[key] = {k: v for k, v in record.items() if k not in ("id", "cached")}
        return record

    with ThreadPoolExecutor(max_workers=max(1, min(cfg.workers, len(selected)))) as pool:
        records = list(pool.map(work, selected))
    if added:
        merged = dict(entries)
        merged.update(added)
        if len(merged) > MAX_CACHE_ENTRIES:
            merged = dict(list(merged.items())[-MAX_CACHE_ENTRIES:])
        _save_cache(cache_path, merged)
    judged = [r for r in records if not r.get("failed")]
    if not judged:
        first = next((r for r in records if r.get("failed")), {})
        raise OSError("AI 判读失败：" + str(first.get("error") or "未知错误"))
    return _summary(cfg, docs, selected, skipped, skipped_local, records,
                    time.monotonic() - started)
