"""Local, deterministic source graph and one-outcome event study. All clocks are UTC."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import math
import re
from urllib.parse import urlsplit, parse_qsl, urlencode

from ..models import Trade

WINDOW = 1800
LARGE = 1000
PERCENT = re.compile(r"(?<![\d.])(?:100(?:\.0+)?|\d{1,2}(?:\.\d+)?)\s*[%％]")
MARKET = re.compile(r"poly\s*market|prediction[-\s]+markets?|预测市场", re.I)
LINK = re.compile(r'https?://[^\s<>"，。]+', re.I)
SOURCES = ("news", "post", "primary", "notice")


def clock(value):
    if isinstance(value, int) and not isinstance(value, bool):
        t = value
    elif isinstance(value, str):
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not d.tzinfo:
            raise ValueError("时间需含时区，例如 2026-12-06T01:30:00Z")
        t = int(d.timestamp())
    else:
        raise ValueError("时间需要 UTC 秒或带时区的 ISO 日期")
    if not 0 < t < 4102444800:
        raise ValueError("时间超出范围，请使用秒而非毫秒")
    return t


def canonical(url):
    """Strip trackers, never drop a query that identifies a different article."""
    if (
        not isinstance(url, str)
        or len(url) > 4096
        or re.search(r"[\s\\\x00-\x1f]", url)
    ):
        raise ValueError("无效来源网址")
    u = urlsplit(url)
    if u.scheme not in ("https", "http") or not u.hostname or u.username or u.password:
        raise ValueError("来源仅接受 http(s) 链接")
    host = u.hostname.lower().removeprefix("www.")
    if host in ("twitter.com", "mobile.twitter.com"):
        host = "x.com"
    q = sorted(
        (k, v)
        for k, v in parse_qsl(u.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")
    )
    port = (
        ":" + str(u.port)
        if u.port and u.port != (443 if u.scheme == "https" else 80)
        else ""
    )
    return host + port + u.path.rstrip("/") + ("?" + urlencode(q) if q else "")


def documents(rows, cutoff):
    if not isinstance(rows, list) or len(rows) > 500:
        raise ValueError("documents 需为不超过 500 条的数组")
    index = {}
    docs = []
    repeated = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("来源记录应为对象")
        t = clock(row.get("ts"))
        if row.get("precision", "second") not in ("second", "minute"):
            raise ValueError("precision 只接受 second 或 minute")
        if row.get("precision") == "minute":
            t -= t % 60
        if cutoff and t + (59 if row.get("precision") == "minute" else 0) > cutoff:
            continue
        kind = row.get("kind", "news")
        if kind not in SOURCES:
            raise ValueError("未知来源类型")
        url = row.get("url", "")
        key = canonical(url)
        links = row.get("links", [])
        if not isinstance(links, list) or len(links) > 60:
            raise ValueError("links 应为最多 60 条链接")
        title = str(row.get("title") or "").strip()[:300]
        if not title:
            raise ValueError("来源缺少标题")
        text = str(row.get("text") or "")[:2000]
        body = title + " " + text
        refs = {canonical(x) for x in links}
        for link in LINK.findall(body):
            try:
                refs.add(canonical(link.rstrip(".,)")))
            except ValueError:
                pass
        odds = list(PERCENT.finditer(body))
        match = any(
            abs(m.start() - n.start()) <= 90
            for m in MARKET.finditer(body)
            for n in odds
        )
        quote = row.get("quote", None)
        if quote is not None and (
            type(quote) not in (int, float) or not 0 <= quote <= 100
        ):
            raise ValueError("quote 为对应方向 0 到 100 的百分数")
        reviewed = row.get("reviewed") is True
        relation = row.get("relation", "unknown")
        if relation not in ("support", "counter", "context", "unknown"):
            raise ValueError("relation 只接受 support/counter/context/unknown")
        if relation != "unknown" and (not reviewed or kind != "primary"):
            raise ValueError("只有人工核实的原始来源才能指定证据方向")
        if reviewed and row.get("direct") is not None and type(row["direct"]) != bool:
            raise ValueError("direct 应为布尔值")
        direct = (
            reviewed
            and kind in ("news", "post")
            and (quote is not None or row.get("direct", False))
        )
        if (
            reviewed
            and quote is not None
            and (kind not in ("news", "post") or row.get("direct") is False)
        ):
            raise ValueError("仅可为直接引用的报道或帖子标注 quote")
        group = str(row.get("origin") or "").strip()[:200]
        if kind == "primary" and reviewed and not group:
            raise ValueError("原始证据需标注可复核的 origin 同源组")
        d = dict(
            t=t,
            kind=kind,
            title=title,
            url=url,
            source=str(row.get("source") or urlsplit(url).hostname)[:100],
            text=text,
            reviewed=reviewed,
            direct=direct,
            quote=quote if reviewed else None,
            candidate=bool(match and not direct and row.get("direct") is not False),
            percentages=[float(m.group()[:-1].strip()) for m in odds[:10]],
            relation=relation,
            origin=group,
            refs=sorted(refs),
            key=key,
            minute=row.get("precision") == "minute",
            links=links,
        )
        if row.get("match") == "near":
            # New optional field: only present on near matches, so older reports stay byte-identical.
            d["match"] = "near"
        if row.get("local") is True:
            # Optional: loaded from the local FinHot DB; the AI pre-read skips it unless opted in.
            d["local"] = True
        if isinstance(row.get("reviewed_by"), str) and row["reviewed_by"].strip():
            # Optional: who produced the label, e.g. "ai:auto/dfmodel"; absent on human-reviewed rows.
            d["reviewed_by"] = row["reviewed_by"].strip()[:80]
        docs.append(d)
    # Prefer reviewed entries at the same URL. Never inherit an earlier timestamp from a feed.
    for d in sorted(docs, key=lambda x: (not x["reviewed"], x["t"])):
        if d["key"] in index:
            repeated += 1
        else:
            index[d["key"]] = d
    docs = sorted(index.values(), key=lambda x: (x["t"], x["key"]))
    by_title = {}
    for i, d in enumerate(docs):
        d["id"] = i
        d["end"] = d["t"] + (59 if d["minute"] else 0)
    for i, d in enumerate(docs):
        d["parents"] = []
        d["unresolved"] = 0
        d["ambiguous_time"] = 0
        for ref in d.pop("refs"):
            p = index.get(ref)
            if p is None:
                d["unresolved"] += 1
            elif p["end"] < d["t"]:
                d["parents"].append(p["id"])
            else:
                d["ambiguous_time"] += 1
        # Unreviewed pages and title matches are never bridges in a verified chain.
        roots = {i} if d["direct"] else set()
        if d["reviewed"] and d["kind"] in ("post", "news"):
            for j in d["parents"]:
                roots.update(docs[j]["roots"])
        d["roots"] = sorted(roots)
        possible = {i} if d["candidate"] else set()
        if d["kind"] in ("post", "news"):
            for j in d["parents"]:
                possible.update(docs[j]["possible"])
                possible.update(docs[j]["roots"])
        d["possible"] = sorted(possible - roots)
        d["relay_hint"] = bool(d["possible"] and not roots and not d["candidate"])
        d["indirect"] = bool(roots and not d["direct"])
        sig = re.sub(r"[\W_]+", "", d["title"].casefold())
        d["similar"] = by_title.get(sig)
        if len(sig) >= 10:
            by_title.setdefault(sig, i)
    return docs, repeated


def select(rows, condition, outcome, cutoff):
    result = []
    seen = set()
    count = Counter()
    token = None
    for item in rows:
        if not isinstance(item, (dict, Trade)):
            raise ValueError("成交需要 Data API v2 格式")
        r = item if isinstance(item, Trade) else Trade.from_api(item)
        if cutoff and r.timestamp > cutoff:
            continue
        count["observed"] += 1
        if (
            r.condition_id.lower() != condition.lower()
            or r.outcome.casefold() != outcome.casefold()
        ):
            count["other"] += 1
            continue
        clock(r.timestamp)
        if (
            not r.wallet
            or not r.transaction_hash
            or not r.token_id
            or r.side not in ("BUY", "SELL")
            or not r.price.is_finite()
            or not r.size.is_finite()
            or not 0 < r.price <= 1
            or not 0 < r.size <= 10**15
        ):
            raise ValueError("成交缺少标识、交易方向或有效价格和数量")
        if token and token != r.token_id:
            raise ValueError("一个方向匹配多个 token，请检查输入")
        token = r.token_id
        key = (
            r.timestamp,
            r.transaction_hash,
            r.wallet,
            r.token_id,
            r.side,
            r.price,
            r.size,
        )
        if key in seen:
            count["duplicate"] += 1
            continue
        seen.add(key)
        result.append(r)
    if not result:
        raise ValueError("所选市场和方向在截止时间前没有可用成交")
    return sorted(
        result, key=lambda r: (r.timestamp, r.transaction_hash, r.wallet)
    ), dict(count)


def aggregate(rows, first_seen):
    buys = defaultdict(Decimal)
    volume = Decimal(0)
    qty = Decimal(0)
    sold = Decimal(0)
    for r in rows:
        volume += r.notional
        qty += r.size
        if r.side == "BUY":
            buys[r.wallet] += r.notional
        else:
            sold += r.notional
    lead = sorted(buys.items(), key=lambda x: (-x[1], x[0]))[:5]
    return dict(
        n=len(rows),
        buy=round(float(sum(buys.values())), 2),
        sell=round(float(sold), 2),
        buyers=len(buys),
        fresh=sum(first_seen[w] >= rows[0].timestamp for w in buys) if rows else 0,
        vwap=round(float(volume / qty) * 100, 4) if qty else None,
        leaders=[dict(wallet=w, amount=round(float(a), 2)) for w, a in lead],
    )


def candles(rows):
    # Adapt to long histories without interpolating across gaps.
    step = max(
        60, math.ceil((rows[-1].timestamp - rows[0].timestamp) / (220 * 60)) * 60
    )
    groups = defaultdict(list)
    for r in rows:
        groups[r.timestamp // step].append(r)
    points = []
    for k, g in groups.items():
        q = sum(x.size for x in g)
        points.append(
            [
                k * step,
                round(100 * float(sum(x.notional for x in g) / q), 3),
                round(float(sum(x.notional for x in g if x.side == "BUY")), 2),
            ]
        )
    return step, points


def analyze(data, cutoff=None):
    if not isinstance(data, dict):
        raise ValueError("案卷需为 JSON 对象")
    cutoff = clock(cutoff) if cutoff is not None else None
    cid = str(data["condition_id"])
    outcome = str(data.get("outcome", "Yes"))
    if not isinstance(data.get("trades"), list) or not isinstance(
        data.get("channels", []), list
    ):
        raise ValueError("成交和渠道信息需要数组")
    docs, repeated = documents(data.get("documents", []), cutoff)
    rows, counts = select(data["trades"], cid, outcome, cutoff)
    ts = [r.timestamp for r in rows]
    a, b = ts[0], ts[-1]
    seen = {}
    bundles = defaultdict(Decimal)
    for r in rows:
        seen.setdefault(r.wallet, r.timestamp)
        if r.side == "BUY":
            bundles[(r.timestamp, r.transaction_hash, r.wallet)] += r.notional
    big = [
        dict(t=t, tx=h, wallet=w, amount=round(float(v), 2))
        for (t, h, w), v in bundles.items()
        if v >= LARGE
    ]
    big.sort(key=lambda x: (x["t"], -x["amount"], x["tx"]))

    def between(left, right):
        return rows[bisect_left(ts, left) : bisect_left(ts, right)]

    loops = []
    citations = [d for d in docs if d["direct"]]
    for d in docs:
        t, end = d["t"], d["end"]
        prior = between(t - WINDOW, t)
        after = between(end + 1, end + 1 + WINDOW)
        d["before"] = pre = aggregate(prior, seen)
        d["after"] = post = aggregate(after, seen)
        d["ties"] = bisect_right(ts, end) - bisect_left(ts, t)
        d["bounded"] = bool(a <= t - WINDOW and b >= end + WINDOW and prior and after)
        d["delta"] = round(post["vwap"] - pre["vwap"], 3) if prior and after else None
        d["ratio"] = round(post["buy"] / pre["buy"], 3) if pre["buy"] else None
        d["large"] = next((x for x in big if t - WINDOW <= x["t"] < t), None)
        if not d["direct"] or d["quote"] is None:
            continue
        # A price increase must be observed before the initial quote, not inferred from its size.
        early = aggregate(between(t - WINDOW, t - 300), seen)["vwap"]
        late = aggregate(between(t - 300, t), seen)["vwap"]
        d["lead_move"] = (
            round(late - early, 3) if early is not None and late is not None else None
        )
        d["checks"] = {
            "窗口两侧均有数据": d["bounded"],
            "前窗大额买入": bool(d["large"]),
            "报价前均价上升至少 5 个百分点": d["lead_move"] is not None
            and d["lead_move"] >= 5,
            "现时报价与成交均价相符": late is not None and abs(d["quote"] - late) <= 5,
            "后窗买入额至少为前窗 1.5 倍": pre["buy"] > 0
            and post["buy"] >= 1.5 * pre["buy"],
            "后窗均价上升至少 5 个百分点": d["delta"] is not None and d["delta"] >= 5,
        }
        relays = [
            x
            for x in docs
            if d["id"] in x["roots"] and x["t"] > end and x["end"] < end + WINDOW
        ]
        d["checks"]["后窗内存在明确转引"] = bool(relays)
        # A jump fully preceding the relay cannot substantiate a feedback sequence.
        post_relay = False
        if relays:
            span = end + WINDOW - relays[0]["end"]
            residual = aggregate(between(relays[0]["end"] + 1, end + WINDOW + 1), seen)
            matched = aggregate(between(t - span, t), seen)
            post_relay = bool(
                span >= 300
                and matched["buy"] > 0
                and residual["buy"] >= matched["buy"] * 1.5
                and residual["vwap"] >= matched["vwap"] + 5
            )
        d["checks"]["首次转引后仍有至少五分钟的同等强度变化"] = post_relay
        d["checks"]["后续来源再次引用更高报价"] = False
        for nxt in citations:
            if (
                not end + WINDOW < nxt["t"] <= end + WINDOW * 3
                or nxt["quote"] is None
                or nxt["quote"] < d["quote"] + 5
            ):
                continue
            recent = aggregate(between(nxt["t"] - 300, nxt["t"]), seen)["vwap"]
            if recent is None or abs(nxt["quote"] - recent) > 5:
                continue
            d["checks"]["后续来源再次引用更高报价"] = True
            if not all(d["checks"].values()):
                break
            alternatives = [
                x["id"]
                for x in docs
                if x["reviewed"]
                and x["kind"] in ("primary", "notice")
                and x["t"] <= nxt["end"]
            ]
            loops.append(
                dict(
                    first=d["id"],
                    relay=relays[0]["id"],
                    last=nxt["id"],
                    alternatives=alternatives,
                )
            )
            break
    counts.update(
        kept=len(rows),
        posts=sum(x["kind"] == "post" for x in docs),
        news=sum(x["kind"] == "news" for x in docs),
        repeated=repeated,
        direct=len(citations),
        indirect=sum(x["indirect"] for x in docs),
        candidates=sum(x["candidate"] or x["relay_hint"] for x in docs),
        large=len(big),
    )
    near = sum(x.get("match") == "near" for x in docs)
    if near:
        counts["near"] = near
    for direction in ("support", "counter", "context"):
        counts[direction] = len(
            {x["origin"] for x in docs if x["relation"] == direction}
        )
    steps, series = candles(rows)
    first = {
        k: next((d["id"] for d in docs if d["kind"] == k and d["direct"]), None)
        for k in ("post", "news")
    }
    status = (
        ("mixed" if all(l["alternatives"] for l in loops) else "trace")
        if loops
        else ("partial" if citations else "insufficient")
    )
    return dict(
        version="echo-1",
        title=str(data["title"]),
        slug=str(data.get("slug", "")),
        condition_id=cid,
        outcome=outcome,
        synthetic=data.get("synthetic") is True,
        note=str(data.get("note", "")),
        cutoff=cutoff,
        start=a,
        end=b,
        counts=counts,
        first=first,
        documents=docs,
        large=big[:50],
        loops=loops,
        status=status,
        step=steps,
        series=series,
        last=aggregate(between(b, b + 1), seen)["vwap"],
        window=WINDOW,
        threshold=LARGE,
        coverage=str(data.get("coverage", "未确认成交是否完整")),
        channels=data.get("channels", []),
        query=str(data.get("query", "")),
        collected=str(data.get("collected", "")),
        **({"topic": data["topic"]} if isinstance(data.get("topic"), dict) else {}),
    )
