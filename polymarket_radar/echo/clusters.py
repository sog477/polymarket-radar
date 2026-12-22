"""Automatic same-event grouping of unreviewed material: a review aid, not evidence.

The manual ``independence-1`` inventory only counts human-reviewed primary origin
groups. This module adds a separate, clearly-labelled candidate layer for the
materials that are still ``uncertain``: strip explicit odds / prediction-market
references, set aside comments and near-topic hits, then group the rest by title
similarity (average linkage) so a person can start from clusters instead of
opening every search result one by one. Nothing here is counted as independent
support or counter-evidence, and no stance is inferred.
"""
from __future__ import annotations

import heapq
import re
import unicodedata
from urllib.parse import urlsplit

THRESHOLD = 0.30

_VERSION = "independence-clusters-1"

_WORD_STOP = set(
    "the a an and or of in on at to for from by with as is are was were be been being "
    "has have had does did do will would could should can may might not no but what why "
    "how when where who whom which than that this these those its it he she they his her "
    "their we our you your says say said after before over under about into latest new "
    "news update updates live watch here more up down out off amid ahead report reports "
    "reported according also".split()
)
_CJK_STOP = {
    "记者", "报道", "消息", "最新", "视频", "新闻", "独家", "快讯", "早报", "资讯", "来源",
    "编辑", "点击", "查看", "表示", "宣布", "进行", "一个", "这个", "我们", "他们", "已经",
    "可以", "没有", "什么", "如何", "为什么", "可能", "预计", "今日", "本周", "继续",
}

_MARKET = re.compile(
    r"poly\s*market|kalshi|predictit|metaculus|manifold|prediction[-\s]+markets?|"
    r"predictions?\s+(?:platform|site|website)|betting\s+(?:odds|market|exchange)|"
    r"bookmakers?|博彩|预测市场|预测平台|盘口|赔率",
    re.I,
)
_PLATFORM_URL = re.compile(r"polymarket\.com|kalshi\.com|predictit\.org|metaculus\.com|manifold\.markets", re.I)
_ODDS = re.compile(
    r"(?<![a-z])(?:odds?|probabilit(?:y|ies)|chances?|bettors?|wagers?|wagered|wagering|punters?)(?![a-z])|"
    r"概率|几率|胜率|押注|下注",
    re.I,
)
_NUM = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*(?:%|％|percent|per\s*cent|pp\b|个基点|基点)", re.I)
_BET = re.compile(
    r"\b(?:placed?|made|makes?|taking|takes?)\s+(?:a\s+)?(?:\$?[\d.,]+\s*[kKmM]?\s*(?:dollars?|usd)?\s*)?bet\b|"
    r"\bbet\s+(?:against|on|that)\b|\bbettors?\b|\bwagers?\b",
    re.I,
)
_QUESTION = re.compile(r"\bby\s*(?:\.{2,}|…)\s*\?|\bby\s*\?\s*$", re.I)
_AT_ODDS = re.compile(r"\bat\s+odds\b", re.I)

_OUTLETS = [
    ("Reuters/路透", re.compile(r"\breuters\b|路透", re.I)),
    ("AP/美联社", re.compile(r"\bassociated press\b|\bap news\b|美联社")),
    ("AFP/法新社", re.compile(r"\bafp\b|法新社", re.I)),
    ("Bloomberg/彭博", re.compile(r"\bbloomberg\b|彭博", re.I)),
    ("FT/金融时报", re.compile(r"(?i:financial times)|金融时报|(?<![A-Za-z])FT(?![A-Za-z])")),
    ("WSJ/华尔街日报", re.compile(r"wall street journal|华尔街日报|(?<![A-Za-z])WSJ(?![A-Za-z])", re.I)),
    ("NYT/纽约时报", re.compile(r"new york times|纽约时报", re.I)),
    ("CNBC", re.compile(r"(?<![A-Za-z])CNBC(?![A-Za-z])")),
    ("BBC", re.compile(r"(?<![A-Za-z])BBC(?![A-Za-z])")),
    ("CNN", re.compile(r"(?<![A-Za-z])CNN(?![A-Za-z])")),
    ("The Guardian/卫报", re.compile(r"the guardian|卫报", re.I)),
    ("新华社", re.compile(r"新华社|新华网|(?<![A-Za-z])xinhua(?![A-Za-z])", re.I)),
    ("央视/CCTV", re.compile(r"央视|(?<![A-Za-z])CCTV(?![A-Za-z])")),
    ("中新社", re.compile(r"中新社|中新网|中国新闻网")),
]

_METHOD = (
    "只用标题：归一化（去来源后缀/栏目前缀/来源名）、英文词去复数、汉字二元组、数字，"
    "Jaccard 相似度，平均连接层次聚类，阈值 0.30。"
)
_CAVEAT = (
    "自动候选同事件簇只是复核辅助：按标题字面相似度归并，不是相关性、立场或独立性判断，"
    "不计入上方人工口径。一个簇可能是同一报道的多次改写，核实后最多算 1 个来源组；"
    "不同簇也可能共享同一上游。仍须打开原文确认是否同一事件、同一期限、同一方向与立场。"
)


def _title(doc):
    t = unicodedata.normalize("NFKC", doc.get("title") or "")
    for sep in (" - ", " | ", "｜", "丨", "_"):
        if sep in t:
            head, tail = t.rsplit(sep, 1)
            if len(tail) <= 40 and len(head) >= 8:
                t = head
    src = (doc.get("source") or "").strip()
    if len(src) >= 3:
        t = re.sub(re.escape(src), " ", t, flags=re.I)
    t = re.sub(r"\[[^\]]{1,16}\]", " ", t)
    t = re.sub(r"^[^：:]{1,10}[：:]\s*", " ", t)
    return t


def _tokens(doc):
    t = _title(doc).lower()
    t = re.sub(r"(?<=\d),(?=\d)", "", t)
    words = set()
    for w in re.findall(r"[a-z][a-z0-9]{1,}", t):
        if len(w) < 2 or w in _WORD_STOP:
            continue
        if len(w) >= 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
            w = w[:-1]
        if w not in _WORD_STOP:
            words.add(w)
    grams = set()
    for run in re.sub(r"[^\u4e00-\u9fff]+", " ", t).split():
        for i in range(len(run) - 1):
            g = run[i:i + 2]
            if g not in _CJK_STOP:
                grams.add(g)
    return words | grams | set(re.findall(r"\d{2,}", t))


def _odds(doc):
    """Return (explicit reasons, wording reasons) for a document."""
    blob = (doc.get("title") or "") + " " + (doc.get("text") or "")
    explicit = []
    if doc.get("candidate"):
        explicit.append("已标疑似报价：预测市场/平台与百分数邻近")
    if _MARKET.search(blob) or _PLATFORM_URL.search(doc.get("url") or ""):
        explicit.append("提到预测市场或同类平台")
    if _BET.search(blob):
        explicit.append("下注/押注措辞")
    if _QUESTION.search(doc.get("title") or ""):
        explicit.append("预测题面式标题")
    if explicit:
        return list(dict.fromkeys(explicit)), []
    cleaned = _AT_ODDS.sub(" ", blob)
    if _ODDS.search(cleaned) and _NUM.search(cleaned):
        return [], ["出现赔率/概率词与百分数，需人工判断是市场报价还是机构预测概率"]
    return [], []


def _is_comment(doc):
    return doc.get("kind") == "post" or (doc.get("source") or "").startswith("Polymarket · 事件评论")


def _primary(doc):
    why = []
    tier = (doc.get("review") or {}).get("tier")
    if tier in ("T0", "T1"):
        why.append("官方/法定披露来源（" + tier + "）")
    host = urlsplit(doc.get("url") or "").hostname or ""
    host = host.lower()
    if host.endswith((".gov", ".gov.cn", ".mil")):
        why.append("政府域名 " + host)
    if doc.get("kind") == "primary":
        why.append("标注为原始材料")
    return why


def _outlets(text):
    return [name for name, rx in _OUTLETS if rx.search(text)]


def _own_outlet(doc):
    """Outlet names that are the document's own source (a masthead is not a relay clue)."""
    source = doc.get("source") or ""
    return {name for name, rx in _OUTLETS if rx.search(source)}


def _group(pool, threshold):
    """Average-linkage agglomerative clustering on Jaccard similarity of title tokens.

    Uses a max-heap with Lance-Williams style updates so the greedy "merge the
    most similar pair of clusters" order is exact (no single-link chaining)."""
    n = len(pool)
    if n < 2:
        return [[i] for i in range(n)]
    tokens = [_tokens(d) for d in pool]
    sims, heap = {}, []
    for i in range(n):
        ti = tokens[i]
        if not ti:
            continue
        for j in range(i + 1, n):
            tj = tokens[j]
            inter = len(ti & tj)
            if not inter:
                continue
            s = inter / len(ti | tj)
            sims[(i, j)] = s
            heapq.heappush(heap, (-s, i, j))
    members = {i: [i] for i in range(n)}
    size = {i: 1 for i in range(n)}
    while heap:
        neg, a, b = heapq.heappop(heap)
        if a not in members or b not in members:
            continue
        s = -neg
        current = sims.get((a, b))
        if current is None or abs(current - s) > 1e-9:
            continue  # stale entry for a pair whose cluster changed
        if s < threshold:
            break
        # Keep the smaller root (a < b by construction) so results are deterministic.
        sa, sb = size[a], size[b]
        for c in [c for c in members if c not in (a, b)]:
            ka = (a, c) if a < c else (c, a)
            kb = (b, c) if b < c else (c, b)
            va = sims.pop(ka, 0.0)
            vb = sims.pop(kb, 0.0)
            nv = (sa * va + sb * vb) / (sa + sb)
            if nv > 0:
                k = (a, c) if a < c else (c, a)
                sims[k] = nv
                heapq.heappush(heap, (-nv, k[0], k[1]))
        sims.pop((a, b), None)
        members[a] = members[a] + members[b]
        size[a] = sa + sb
        del members[b]
        del size[b]
    return list(members.values())


def candidates(documents, states):
    """Group unreviewed materials into same-event candidate clusters (never counted)."""
    uncertain = [d for d, state in zip(documents, states) if state == "uncertain"]
    excluded, pool = [], []
    for d in uncertain:
        if _is_comment(d):
            excluded.append(dict(id=d["id"], kind="comment", reasons=["事件评论或帖子，不参与自动归并"]))
            continue
        if d.get("match") == "near":
            excluded.append(dict(id=d["id"], kind="near", reasons=["近似命中：未满足主题词条件，先确认是否同一话题"]))
            continue
        explicit, wording = _odds(d)
        if explicit:
            excluded.append(dict(id=d["id"], kind="odds", reasons=explicit))
        elif wording:
            excluded.append(dict(id=d["id"], kind="wording", reasons=wording))
        else:
            pool.append(d)
    clusters = _group(pool, THRESHOLD)
    groups, singletons = [], []
    for member in clusters:
        if len(member) < 2:
            singletons.extend(pool[i]["id"] for i in member)
            continue
        docs = sorted((pool[i] for i in member), key=lambda d: (d.get("t") or 0, d["id"]))
        sources = sorted({d.get("source") or "" for d in docs})
        primary = []
        for d in docs:
            why = _primary(d)
            if why:
                primary.append(dict(id=d["id"], why="；".join(why)))
        cited = {}
        for d in docs:
            text = (d.get("title") or "") + " " + (d.get("text") or "")
            own = _own_outlet(d)
            for name in _outlets(text):
                if name not in own:
                    cited.setdefault(name, []).append(d["id"])
        upstream = []
        for name, ids in sorted(cited.items(), key=lambda x: (-len(x[1]), x[0])):
            origin = [d["id"] for d in docs if name in _own_outlet(d)]
            upstream.append(dict(name=name, documents=ids, in_group=origin))
        groups.append(dict(
            rank=0, size=len(docs), documents=[d["id"] for d in docs],
            sources=sources, source_count=len(sources),
            first=docs[0]["id"], first_t=docs[0].get("t"), last_t=docs[-1].get("t"),
            primary=primary, upstream=upstream,
        ))
    groups.sort(key=lambda g: (-g["size"], g["first_t"] or 0, min(g["documents"])))
    for rank, g in enumerate(groups, 1):
        g["rank"] = rank
    kinds = [x["kind"] for x in excluded]
    by_id = {d["id"]: d for d in pool}
    counts = dict(
        uncertain=len(uncertain),
        comments=kinds.count("comment"),
        near=kinds.count("near"),
        odds=kinds.count("odds"),
        wording=kinds.count("wording"),
        pooled=len(pool),
        groups=len(groups),
        grouped=sum(g["size"] for g in groups),
        singletons=len(singletons),
        with_primary=sum(1 for g in groups if g["primary"]),
        with_upstream=sum(1 for g in groups if g["upstream"]),
    )
    return dict(
        version=_VERSION, threshold=THRESHOLD, method=_METHOD, counts=counts,
        groups=groups,
        singletons=sorted(singletons, key=lambda i: (by_id[i].get("t") or 0, i)),
        excluded=excluded, caveat=_CAVEAT,
    )
