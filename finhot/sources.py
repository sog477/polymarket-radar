"""财经信源适配器（AkShare）。

V1 覆盖：财联社电报、东财全球快讯、同花顺快讯、新浪财经快讯、巨潮公告、新闻联播。
每一个来源独立容错；抓取失败不会中断整条流水线。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .models import Document
from .taxonomy import infer_group
from .timeutil import iso, now_cst, parse_dt

FINANCE_KEYWORDS = [
    "股票", "A股", "港股", "美股", "上市公司", "公告", "业绩", "财报", "营收", "净利润",
    "合同", "订单", "中标", "并购", "重组", "收购", "减持", "增持", "回购", "解禁",
    "分红", "融资", "定增", "可转债", "IPO", "政策", "监管", "证监会", "交易所",
    "央行", "国常会", "发改委", "工信部", "财政部", "利率", "降息", "降准", "汇率",
    "板块", "涨停", "跌停", "成交额", "资金", "龙虎榜", "半导体", "芯片", "机器人",
    "光模块", "算力", "新能源", "光伏", "储能", "医药", "创新药", "军工", "有色",
    "稀土", "汽车", "消费", "地产", "房地产", "宏观", "CPI", "PPI", "GDP", "社融",
    "美联储", "英伟达", "特斯拉", "苹果", "台积电", "产业", "产能", "价格",
]


def prefilter(text: str, tier: str = "") -> bool:
    """宽召回：T0/T1 全收；其余来源至少命中一个财经关键词。"""
    if tier in {"T0", "T1"}:
        return True
    lowered = (text or "").lower()
    return any(keyword.lower() in lowered for keyword in FINANCE_KEYWORDS)


def _s(value: Any) -> str:
    if value is None:
        return ""
    try:
        if value != value:  # NaN
            return ""
    except Exception:  # noqa: BLE001
        pass
    text = str(value).strip()
    return "" if text.lower() in {"nan", "nat", "none", "<na>"} else text


def _first(*values: Any) -> str:
    for value in values:
        text = _s(value)
        if text:
            return text
    return ""


def _combine_dt(date_value: Any, time_value: Any) -> str:
    date_text = _s(date_value)
    time_text = _s(time_value)
    # AkShare 1.20.x 的 news_cctv 返回 8 位日期（如 20261218），先规范化成带连字符的日期，
    # 否则 "20261218 19:00:00" 不会被 parse_dt 识别而静默回退到当前时间。
    if re.fullmatch(r"\d{8}", date_text):
        date_text = f"{date_text[:4]}-{date_text[4:6]}-{date_text[6:]}"
    if re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", time_text):
        candidate = time_text
    elif date_text and time_text:
        candidate = f"{date_text} {time_text}"
    elif time_text:
        candidate = f"{now_cst().date().isoformat()} {time_text}"
    elif date_text:
        candidate = date_text
    else:
        candidate = now_cst().isoformat()
    try:
        return iso(parse_dt(candidate))
    except Exception:  # noqa: BLE001
        return iso(now_cst())


def _title_from_content(content: str, limit: int = 38) -> str:
    text = re.sub(r"\s+", " ", (content or "").strip())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _make_doc(
    source: str,
    tier: str,
    group: str,
    title: str,
    content: str,
    published_at: str,
    url: str = "",
) -> Document:
    return Document(
        id="",
        source=source,
        tier=tier,
        group=group,
        title=title or _title_from_content(content),
        content=content or title,
        url=url,
        published_at=published_at,
        fetched_at=iso(now_cst()),
    )


def _iter_rows(df: Any) -> Iterable[Any]:
    if df is None:
        return []
    try:
        return (row for _, row in df.iterrows())
    except Exception:  # noqa: BLE001
        return []


def _fetch_cls(limit: int) -> list[Document]:
    import akshare as ak  # type: ignore

    df = ak.stock_info_global_cls(symbol="全部")
    docs: list[Document] = []
    for row in _iter_rows(df):
        title = _s(row.get("标题"))
        content = _s(row.get("内容"))
        published = _combine_dt(row.get("发布日期"), row.get("发布时间"))
        if not prefilter(title + " " + content, "T1.5"):
            continue
        docs.append(_make_doc("财联社", "T1.5", "media", title, content, published))
        if len(docs) >= limit:
            break
    return docs


def _fetch_em(limit: int) -> list[Document]:
    import akshare as ak  # type: ignore

    df = ak.stock_info_global_em()
    docs: list[Document] = []
    for row in _iter_rows(df):
        title = _s(row.get("标题"))
        content = _first(row.get("摘要"), row.get("内容"))
        published = _combine_dt(None, _first(row.get("发布时间"), row.get("时间")))
        url = _first(row.get("链接"), row.get("网址"))
        if not prefilter(title + " " + content, "T1.5"):
            continue
        docs.append(_make_doc("东方财富快讯", "T1.5", "media", title, content, published, url))
        if len(docs) >= limit:
            break
    return docs


def _fetch_ths(limit: int) -> list[Document]:
    import akshare as ak  # type: ignore

    if not hasattr(ak, "stock_info_global_ths"):
        return []
    df = ak.stock_info_global_ths()
    docs: list[Document] = []
    for row in _iter_rows(df):
        title = _s(row.get("标题"))
        content = _s(row.get("内容"))
        published = _combine_dt(None, _first(row.get("发布时间"), row.get("时间")))
        url = _first(row.get("链接"), row.get("网址"))
        if not prefilter(title + " " + content, "T1.5"):
            continue
        docs.append(_make_doc("同花顺快讯", "T1.5", "media", title, content, published, url))
        if len(docs) >= limit:
            break
    return docs


def _fetch_sina(limit: int) -> list[Document]:
    import akshare as ak  # type: ignore

    if not hasattr(ak, "stock_info_global_sina"):
        return []
    df = ak.stock_info_global_sina()
    docs: list[Document] = []
    for row in _iter_rows(df):
        content = _s(row.get("内容"))
        published = _combine_dt(None, row.get("时间"))
        if not prefilter(content, "T1.5"):
            continue
        docs.append(_make_doc("新浪财经快讯", "T1.5", "media", _title_from_content(content), content, published))
        if len(docs) >= limit:
            break
    return docs


def _clean_notice_title(name: str, title: str) -> str:
    """去掉公告标题里与外部实体前缀重复的公司名。"""
    title = title or ""
    if not name:
        return title
    title = re.sub(rf"^{re.escape(name)}\s*[:：]\s*", "", title)
    return re.sub(
        rf"^{re.escape(name)}(?:集团)?(?:股份)?(?:有限)?(?:责任)?公司\s*[:：]?\s*",
        "",
        title,
    )


def _fetch_notices(limit: int, date: str) -> list[Document]:
    import akshare as ak  # type: ignore

    if not hasattr(ak, "stock_notice_report"):
        return []
    df = ak.stock_notice_report(symbol="全部", date=date)
    docs: list[Document] = []
    for row in _iter_rows(df):
        code = _first(row.get("代码"), row.get("股票代码"))
        code = code.zfill(6) if code else ""
        name = _first(row.get("名称"), row.get("股票名称"))
        notice_title = _first(row.get("公告标题"), row.get("标题"))
        notice_type = _s(row.get("公告类型"))
        entity = f"{name}({code})" if name and code else (name or code)
        notice_title = _clean_notice_title(name, notice_title)
        title = f"{entity} {notice_title}".strip()
        content = " ".join(x for x in [title, notice_type] if x)
        published = _combine_dt(_first(row.get("公告日期"), row.get("日期")), None)
        url = _first(row.get("网址"), row.get("链接"))
        docs.append(_make_doc("巨潮资讯", "T0", "company", title, content, published, url))
        if len(docs) >= limit:
            break
    return docs


def _fetch_cctv(limit: int, date: str) -> list[Document]:
    import akshare as ak  # type: ignore

    if not hasattr(ak, "news_cctv"):
        return []
    df = ak.news_cctv(date=date)
    docs: list[Document] = []
    for row in _iter_rows(df):
        # AkShare 1.20.x 的列是 date/title/content；旧版/文档示例曾用中文列名，两者都兼容。
        title = _first(row.get("标题"), row.get("title"))
        content = _first(row.get("内容"), row.get("content"))
        if not (title or content):
            continue
        published = _combine_dt(_first(row.get("日期"), row.get("date"), date), "19:00:00")
        if not prefilter(title + " " + content, "T1"):
            continue
        # 只有正文没有标题时用正文开头兜底，避免生成“新闻联播：”这样的空标题。
        docs.append(
            _make_doc(
                "新闻联播",
                "T1",
                "state",
                f"新闻联播：{title or _title_from_content(content)}",
                content,
                published,
            )
        )
        if len(docs) >= limit:
            break
    return docs


_FETCHERS = {
    "cls": _fetch_cls,
    "em": _fetch_em,
    "ths": _fetch_ths,
    "sina": _fetch_sina,
    "cctv": _fetch_cctv,
}


def fetch_documents(
    sources: list[str] | None = None,
    limit: int = 80,
    date: str | None = None,
) -> tuple[list[Document], list[str]]:
    """抓取多个来源。返回 (documents, errors)。"""
    try:
        import akshare  # type: ignore  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "未安装 akshare。演示模式不需要它；实盘采集请先执行：\n"
            "  python -m pip install -e \".[live]\""
        ) from exc

    date = date or now_cst().strftime("%Y%m%d")
    selected = sources or ["cls", "em", "ths", "sina", "notice", "cctv"]
    per_source = max(10, limit // max(1, len(selected)))
    docs: list[Document] = []
    errors: list[str] = []

    for name in selected:
        try:
            if name == "notice":
                batch = _fetch_notices(per_source, date)
            elif name == "cctv":
                batch = _fetch_cctv(per_source, date)
            else:
                fetcher = _FETCHERS.get(name)
                if not fetcher:
                    errors.append(f"未知来源: {name}")
                    continue
                batch = fetcher(per_source)
            docs.extend(batch)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {exc}")

    unique: dict[str, Document] = {}
    for doc in docs:
        unique.setdefault(doc.content_hash, doc)
    ordered = sorted(unique.values(), key=lambda d: parse_dt(d.published_at), reverse=True)[:limit]
    return ordered, errors
