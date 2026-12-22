"""Explicit, read-only public discovery. Links in imported documents are never fetched."""

import concurrent.futures
from datetime import datetime, UTC
import email.utils
import gzip
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
import urllib.request
from urllib.parse import urlencode, urlsplit
from ..models import Market
import xml.etree.ElementTree as ET
from ..client import PolymarketClient
from .engine import canonical, clock

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}")


def load(path):
    path = Path(path)
    with (gzip.open if path.suffix == ".gz" else open)(
        path, "rt", encoding="utf-8-sig"
    ) as stream:
        return json.load(stream)


def satoshi():
    result = load(HERE / "satoshi.json")
    result["trades"] = load(ROOT / "study/satoshi-fills.json.gz")
    return result


def simulation():
    start = clock("2026-12-01T07:00:00Z")
    cid = "demo"
    rows = []
    docs = []
    for minute in range(121):
        price = (
            0.12
            if minute < 35
            else (0.27 if minute < 46 else (0.34 if minute < 52 else 0.49))
        )
        for j in range(1 if minute < 46 else 3):
            rows.append(
                dict(
                    timestamp=start + minute * 60 + 20,
                    proxy_wallet="demo-" + str((minute + j * 9) % 31),
                    condition_id=cid,
                    outcome="Yes",
                    side="BUY",
                    transaction_hash=f"demo-{minute}-{j}",
                    price=round(price + (minute % 3 - 1) * 0.002, 3),
                    size=5000 if minute == 35 else 400,
                    token_id="1",
                )
            )
    for n, (minute, kind, source, title, text, ref, p) in enumerate(
        [
            (
                40,
                "post",
                "社交账号 A",
                "一条帖子引用 27% 的报价",
                "Polymarket 显示，这项收购在月底前完成的概率升至 27%。",
                [],
                27,
            ),
            (
                43,
                "news",
                "快讯 B",
                "快讯转引原帖",
                "链接指向社交账号 A，未提供收购文件。",
                [0],
                None,
            ),
            (
                45,
                "news",
                "资讯站 C",
                "资讯站再转载快讯",
                "文章援引快讯 B 的报道。",
                [1],
                None,
            ),
            (
                77,
                "news",
                "财经媒体 D",
                "报道再次引用 49% 的报价",
                "据 Polymarket，收购概率升至 49%。",
                [2],
                49,
            ),
        ]
    ):
        docs.append(
            dict(
                ts=start + 60 * minute,
                title=title,
                text=text,
                kind=kind,
                source=source,
                url=f"https://example.org/{n}",
                links=[docs[i]["url"] for i in ref],
                reviewed=True,
                quote=p,
                direct=p is not None,
            )
        )
    return dict(
        condition_id=cid,
        title="收购传闻如何绕了一圈？",
        outcome="Yes",
        synthetic=True,
        trades=rows,
        documents=docs,
        coverage="纯合成 • 四个虚构来源与模拟成交，用于检查检测规则。",
        note="移除所有依赖报价的报道后，样本里还有几条可以独立验证收购的材料？",
    )


def clean(text):
    return " ".join(html.unescape(re.sub("<[^>]+>", " ", str(text or ""))).split())


class Anchors(HTMLParser):
    """Collect candidate outbound links, without following them."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag != "a" or len(self.urls) >= 50:
            return
        url = dict(attrs).get("href")
        try:
            canonical(url)
        except ValueError:
            return
        if url not in self.urls:
            self.urls.append(url)


def feed(body, source, offset=None):
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("不支持含 DTD 的订阅")
    root = ET.fromstring(body)
    for x in root.iter():
        x.tag = x.tag.split("}")[-1]
    if root.tag not in ("rss", "feed", "RDF"):
        raise ValueError("非 RSS 或 Atom 文档")
    for item in (root.findall(".//item") + root.findall(".//entry"))[:60]:
        link = item.find("link")
        if link is None:
            continue
        url = (link.get("href") or link.text or "").strip()
        date = (
            item.findtext("pubDate")
            or item.findtext("published")
            or item.findtext("date")
        )
        title = clean(item.findtext("title"))
        if not date or not title:
            continue
        try:
            canonical(url)
            try:
                if offset and re.fullmatch(r'\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d', date):
                    date += offset
                t = clock(date)
            except ValueError:
                parsed = email.utils.parsedate_to_datetime(date)
                if not parsed.tzinfo:
                    continue
                t = clock(int(parsed.timestamp()))
        except (TypeError, ValueError, OverflowError):
            continue
        text = item.findtext("description") or item.findtext("summary") or ""
        anchors = Anchors()
        anchors.feed(text[:50000])
        yield dict(
            links=[x for x in anchors.urls if canonical(x) != canonical(url)],
            kind="news",
            ts=t,
            title=title[:300],
            text=clean(text)[:400],
            url=url,
            source=(item.findtext("source") or source)[:100],
            reviewed=False,
        )


RETRY_CODES = (429, 500, 502, 503, 504)


def fetch(channel, query):
    # English-side channels reuse the same feeds; "Google News · 英文" keeps its own label.
    service = channel.split(" · ")[0]
    if service == "Google News":
        # Chinese queries need a zh-CN edition; en-US returns zero results for them.
        zh = bool(re.search(r'[\u4e00-\u9fff]', query))
        url = "https://news.google.com/rss/search?" + urlencode(
            dict(q=query, hl="zh-CN", gl="CN", ceid="CN:zh-Hans") if zh
            else dict(q=query, hl="en-US", gl="US", ceid="US:en")
        )
    elif service == "Bing News":
        url = "https://www.bing.com/news/search?" + urlencode(
            dict(q=query, format="rss")
        )
    else:
        url = "https://hn.algolia.com/api/v1/search_by_date?" + urlencode(
            dict(query=query, hitsPerPage=40)
        )
    req = urllib.request.Request(
        url, headers={"User-Agent": "PolymarketRadar-Echo/1.0"}
    )
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read(2_000_001)
            break
        except HTTPError as exc:
            # Rate limits and transient gateway errors are retried; 403/404 are not.
            if exc.code not in RETRY_CODES or attempt == 3:
                raise
        except URLError:
            if attempt == 3:
                raise
        time.sleep(4 * 2 ** attempt)
    if len(raw) > 2_000_000:
        raise ValueError("返回过大")
    if service != "Hacker News":
        return list(feed(raw, channel))
    out = []
    for h in json.loads(raw)["hits"]:
        title = clean(h.get("title") or h.get("story_title") or h.get("comment_text"))
        if not title:
            continue
        links = []
        link = h.get("url") or h.get("story_url")
        if link:
            try:
                canonical(link)
                links.append(link)
            except ValueError:
                pass
        out.append(
            dict(
                ts=clock(h["created_at_i"]),
                source=channel,
                kind="post",
                title=title[:240],
                text=clean(h.get("comment_text") or h.get("story_text"))[:450],
                url="https://news.ycombinator.com/item?id=" + str(int(h["objectID"])),
                links=links,
                reviewed=False,
            )
        )
    return out


def discover(data, query):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 160:
        raise ValueError("请输入 1 到 160 字的检索词")
    stamps = [int(r["timestamp"]) for r in data["trades"]]
    if not stamps:
        raise ValueError("没有成交")
    lo, hi = min(stamps) - 86400, max(stamps) + 86400
    channels = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        tasks = {
            n: pool.submit(fetch, n, query)
            for n in ("Google News", "Bing News", "Hacker News")
        }
        for name, task in tasks.items():
            try:
                docs = task.result()
                keep = [d for d in docs if lo <= d["ts"] <= hi]
                channels.append(dict(name=name, total=len(docs), kept=len(keep)))
                data.setdefault("documents", []).extend(keep)
            except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
                channels.append(dict(name=name, error=str(exc)[:180]))
    data["channels"] = channels
    data["query"] = query
    data["collected"] = datetime.now(UTC).isoformat()
    return data


class ChooseMarket(ValueError):
    def __init__(self, rows):
        self.choices = [dict(slug=m.slug, title=m.question, outcomes=m.outcomes) for m in rows]
        super().__init__('请选择具体合约与方向：' + '；'.join(
            m.slug + ' (' + '/'.join(m.outcomes) + ')' for m in rows[:12]))


def resolve(value, client):
    if not isinstance(value, str):
        raise ValueError('请输入 Polymarket 链接或子市场 slug')
    value = value.strip()
    if SLUG.fullmatch(value):
        kind, slug, child = 'market', value, None
    else:
        url = urlsplit(value)
        parts = url.path.strip('/').split('/')
        if parts and re.fullmatch(r'[a-z]{2}(-[a-zA-Z]{2})?', parts[0]):
            parts.pop(0)
        if (url.scheme != 'https' or url.netloc.lower() not in ('polymarket.com', 'www.polymarket.com')
                or len(parts) not in (2, 3) or parts[0] not in ('event', 'market')
                or (len(parts) == 3 and parts[0] != 'event') or not all(SLUG.fullmatch(x) for x in parts)):
            raise ValueError('仅支持 Polymarket 的 HTTPS 事件、市场链接或子市场 slug')
        kind, slug, *more = parts
        child = more[0] if more else None
    if kind == 'event':
        event = client.event_by_slug(slug)
        if event.get('slug') != slug:
            raise ValueError('事件标识未匹配')
        options = [Market.from_gamma(x) for x in event.get('markets', []) if x.get('conditionId')
                   and SLUG.fullmatch(x.get('slug') or '') and (not child or child == x['slug'])]
        if not options:
            raise ValueError('该事件下没有匹配的子市场')
        if len(options) > 1:
            raise ChooseMarket(options)
        return options[0], event
    market = client.market_by_slug(slug)
    if not market.condition_id or market.slug != slug:
        raise ValueError('市场标识未匹配')
    event = {}
    if SLUG.fullmatch(market.event_slug):
        from ..client import DataSourceError
        try:
            candidate = client.event_by_slug(market.event_slug)
            if candidate.get('slug') == market.event_slug:
                event = candidate
        except DataSourceError:
            pass  # optional comment metadata is not required to load trades
    return market, event


def live(slug, outcome='Yes', pages=3):
    if not 1 <= pages <= 50:
        raise ValueError('请输入 1 至 50 的页数')
    client = PolymarketClient(timeout=12, retries=1)
    m, event = resolve(slug, client)
    if m.outcomes and outcome.casefold() not in {s.casefold() for s in m.outcomes}:
        raise ChooseMarket([m])
    batch = client.trades(condition=m.condition_id, max_pages=pages)
    return dict(
        title=m.question,
        condition_id=m.condition_id,
        slug=m.slug, event_id=event.get('id'), event_slug=event.get('slug', ''),
        outcome=outcome,
        documents=[],
        trades=[t.to_row() for t in batch.trades],
        coverage=f"Data API v2 • {batch.pages} 页 • "
        + ("已翻至接口末页" if batch.complete else "分页截断")
        + "。新闻与帖子来自有限的公开索引，需人工检查市场、引用和时间。",
    )
