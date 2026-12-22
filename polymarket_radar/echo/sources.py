"""Public, bounded discovery. Local FinHot SQLite is opt-in and CLI-only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
import http.client
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import urlencode
import urllib.request
import xml.etree.ElementTree as ET

from finhot.timeutil import parse_dt
from .collect import HERE, SLUG, clean, feed, fetch, load
from .engine import canonical, clock, select

FINHOT = load(HERE / 'finhot_sources.json')['sources']
CACHE = {}
LOCK = threading.Lock()
STOPWORDS = set('will if a an the what does in is by be at to for on before after of with any or this and as out '
                'into more could from not than get have has can their are its was first last next new up down '
                'how which during between from more than end day month year above below hit reach price '
                'yes no market polymarket move december january february march april may june july august '
                'september october november'.split())
# A broad word can be true of almost every story in a feed. Matching only these
# is not treated as a focused hit when the query also contains specific words.
GENERIC = set('中国 中美 我国 全球 国际 经济 市场 财经 金融 消息 新闻 最新 报告 数据 预测 分析 '
              '今年 明年 今天 时间 结果 政策 政府 公司 行业 问题 风险 影响 增长 下降 上涨 下跌 价格 '
              '走势 美元 人工智能 ai china chinese global world economy economic '
              'market markets news report reports data forecast analysis today year years policy government '
              'company companies industry risk risks growth price prices dollar dollars'.split())
GROUPS = [
    ('bitcoin', 'btc', '比特币'), ('satoshi', '中本聪'), ('nvidia', '英伟达'),
    ('trump', '特朗普', '川普'), ('fed', 'federal reserve', 'fomc', '美联储', '联储'),
    ('china', '中国', '中美', '我国'), ('us', 'u.s.', 'u.s', 'united states', '美国'),
    ('tesla', '特斯拉'), ('ethereum', 'eth', '以太坊'),
    ('openai', 'chatgpt', '奥特曼'), ('apple', '苹果'), ('taiwan', '台湾'),
    ('gold', 'xauusd', '黄金', '金价'), ('gdp', '国内生产总值', 'gross domestic product'),
    ('chip', 'chips', 'semiconductor', 'semiconductors', '芯片', '半导体', '晶片'),
    ('inflation', '通胀', '通货膨胀'), ('recession', '衰退'),
    ('tariff', 'tariffs', '关税'), ('default', 'defaults', '违约'), ('debt', 'debts', '债务'),
    ('ipo', '首次公开募股'), ('rate hike', 'rate hikes', '加息'),
    ('rate cut', 'rate cuts', '降息'), ('interest rate', 'interest rates', '利率'),
    ('ceasefire', '停火', 'ceasefires', 'cease fire', 'cease fires', 'truce', 'truces', '休战', '停战'), ('oil', 'crude', '原油', '石油', '油价'),
    ('huawei', '华为'), ('deepseek', '深度求索'), ('ukraine', '乌克兰', '俄乌'),
    ('russia', '俄罗斯'), ('venezuela', '委内瑞拉'), ('iran', '伊朗'),
    ('israel', '以色列'), ('bank of japan', '日本央行', 'boj'),
    ('google', '谷歌'), ('microsoft', '微软'), ('jensen huang', '黄仁勋'),
    ('powell', '鲍威尔'), ('election', '选举'),
    ('shutdown', '政府停摆', '美国政府', '停摆', 'government shutdown'),
    ('trade', '贸易'), ('market cap', '市值'),
    ('stock', 'stocks', '美股', '股市'), ('yield', '收益率', '美债'),
    ('ai', 'artificial intelligence', '人工智能'),
    ('resume', 'resumes', 'resumed', '恢复', '重启'),
    ('shipment', 'shipments', '出货', '发货', '交付'),
    ('suspend', 'suspends', 'suspended', '暂停', '停供'),
    ('export', 'exports', '出口'), ('approve', 'approves', 'approved', '批准'),
    ('decision', 'decisions', '决定', '决议'), ('meeting', 'meetings', '会议', '议息'),
    ('bubble', 'bubbles', '泡沫'), ('price', 'prices', '价格', '报价'),
    ('dollar', 'dollars', '美元'), ('quarter', 'quarters', '季度'),
    ('q1', '一季度'), ('q2', '二季度'), ('q3', '三季度'), ('q4', '四季度', 'fourth quarter', '4季度'),
    ('january', '1月'), ('february', '2月'), ('march', '3月'), ('april', '4月'),
    ('may', '5月'), ('june', '6月'), ('july', '7月'), ('august', '8月'),
    ('september', '9月'), ('october', '10月'), ('november', '11月'), ('december', '12月'),
]
ALIASES = {g[0]: list(g[1:]) for g in GROUPS}
_ALIAS_INDEX = {alias.casefold(): group for group in GROUPS for alias in group}
_ZH_ALIASES = sorted({a for group in GROUPS for a in group if not a.isascii()},
                     key=len, reverse=True)
_ZH_EN = {'暂停': 'suspend', '停供': 'suspend', '批准': 'approve', '出售': 'sell',
          '达成': 'deal', '协议': 'deal', '声明': 'statement', '发布': 'release'}
_MONTHS = ('january february march april may june july august september october november december').split()


def _split_cjk(run):
    """Split unspaced Chinese queries using known topic aliases; keep unknown text."""
    out, rest = [], ''
    while run:
        match = next((a for a in _ZH_ALIASES if run.startswith(a)), None)
        if match is None:
            rest += run[0]
            run = run[1:]
            continue
        if rest:
            out.append(rest)
            rest = ''
        out.append(match)
        run = run[len(match):]
    if rest:
        out.append(rest)
    return out


def terms(text):
    words = []
    for token in re.findall(r'[a-zA-Z][a-zA-Z0-9]{1,}|[\u4e00-\u9fff]{2,}', text):
        words.extend(token.split() if token.isascii() else _split_cjk(token))
    return list(dict.fromkeys(w for w in words
                              if len(w) > 1 and w.lower() not in STOPWORDS))[:8]


def _has_alias(body, words, alias, raw=''):
    alias = str(alias).casefold()
    if alias == 'us':
        # "US" as a country must be uppercase in the original text; lowercase "us" is a pronoun.
        return re.search(r'(?<![A-Za-z0-9])US(?![A-Za-z0-9])', raw) is not None
    if not alias.isascii():
        return alias in body
    if ' ' in alias:
        # Phrase aliases accept a space or a hyphen ("fourth quarter" / "fourth-quarter").
        return re.search(r'(?<![a-z0-9])' + re.escape(alias).replace(r'\ ', r'[\s-]+') + r'(?![a-z0-9])', body) is not None
    if not alias.isalnum():
        return re.search(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])', body) is not None
    return alias in words


def query_match(doc, keywords):
    """Transparent lexical screen: focused, broad (generic word only) or none.

    This is a noise-reduction heuristic, not a relevance or truth judgement.
    Paraphrases can be missed, so channel totals retain the pre-filter counts.
    """
    raw = doc['title'] + ' ' + doc.get('text', '')
    body = raw.casefold()
    body = re.sub(r'(?<=\d),(?=\d)', '', body)  # $4,000 == 4000
    words = set(re.findall('[a-z0-9]+', body))
    matched = []
    for key in keywords:
        group = _ALIAS_INDEX.get(key.casefold())
        alternatives = group if group is not None else (key,)
        if any(_has_alias(body, words, alias, raw) for alias in alternatives):
            matched.append(key)
    specific_query = [k for k in keywords if not _weak(k) and not _month(k)]
    specific = [k for k in matched if not _weak(k) and not _month(k)]
    focused = bool(specific) if specific_query else bool(matched)
    level = 'focused' if focused else ('broad' if matched else 'none')
    groups = list(dict.fromkeys(
        _ALIAS_INDEX.get(k.casefold(), (k.casefold(),))[0] for k in matched))
    specific_groups = list(dict.fromkeys(
        _ALIAS_INDEX.get(k.casefold(), (k.casefold(),))[0] for k in specific))
    months = [k for k in matched if _month(k)]
    return dict(level=level, matched=matched, specific=specific, focused=focused,
                groups=groups, specific_groups=specific_groups, months=months)


def _weak(key):
    return key.casefold() in GENERIC or re.fullmatch(r'\d+(?:\.\d+)?', key) is not None


def _month(key):
    """A month name alone (e.g. '1月' or 'january') marks a time, not the subject of a story."""
    return key.casefold() in _MONTHS or re.fullmatch(r'\d{1,2}\s*月', key) is not None


def query_groups(keywords, *, specific_only=True):
    """Alias-group names present in the query itself (not in a document)."""
    out = []
    for key in keywords:
        if specific_only and (_weak(key) or _month(key)):
            continue
        group = _ALIAS_INDEX.get(key.casefold(), (key.casefold(),))[0]
        if group not in out:
            out.append(group)
    return out


def min_groups(keywords):
    """How many distinct subject groups one story should match to count as on-topic.

    One subject word is enough for a single-topic query. Two subjects need both;
    three or four need two; five or more need three. A transparent heuristic.
    """
    groups = query_groups(keywords)
    if len(groups) <= 1:
        return len(groups)
    return min(len(groups), max(2, (len(groups) + 1) // 2))


def relevant(doc, keywords):
    return query_match(doc, keywords)['focused']


def query_keywords(text):
    """Words plus 2+ digit numbers and months, so '4000' or '1月' is not silently ignored."""
    words = terms(text)
    extra = re.findall(r'\d{1,2}\s*月|(?<![\d.])\d{2,}(?:\.\d+)?', text)
    numbers = ['%d月' % int(x[:-1]) if x.endswith('月') else x for x in extra]
    return list(dict.fromkeys(words + [x for x in numbers if x not in words]))[:12]


def english_query(text):
    """Deterministic glossary translation for public market search; no LLM involved."""
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 160:
        raise ValueError('请输入 1 到 160 字的主题词')
    mapping, out, seen = [], [], set()

    def add(zh, en):
        en = str(en).strip()
        if not en:
            return
        if en.casefold() not in seen:
            seen.add(en.casefold())
            out.append(en)
        if [zh, en] not in mapping:
            mapping.append([zh, en])

    for num in re.findall(r'(\d{1,2})\s*月', text)[:4]:
        if 1 <= int(num) <= 12:
            add(num + ' 月', _MONTHS[int(num) - 1])
    rest = re.sub(r'\d{1,2}\s*月', ' ', text)
    for token in terms(rest):
        key = token.casefold()
        group = _ALIAS_INDEX.get(key)
        if group is not None:
            add(token, group[0])
        elif key in _ZH_EN:
            add(token, _ZH_EN[key])
        elif token.isascii():
            add(token, key)
    for num in re.findall(r'(?<![\d.])\d{2,}(?:\.\d+)?', rest)[:4]:
        add(num, num)
    translated = ' '.join(out)[:160].strip()
    return dict(translated=translated or text.strip(), mapping=mapping)


def get(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'PolymarketRadar-Echo/1.1'})
    with urllib.request.urlopen(req, timeout=9) as stream:
        limit = 6_000_000 if url == 'https://www.stats.gov.cn/sj/zxfb/rss.xml' else 2_000_000
        raw = stream.read(limit+1)
    if len(raw) > limit:
        raise ValueError('响应超出大小限制')
    return raw


def financial_rows(src, raw):
    cfg = src['config']
    if src['kind'] == 'rss':
        yield from feed(raw, src['name'], cfg.get('publishedAtUtcOffset'))
        return
    rows = json.loads(raw)
    if cfg.get('itemsPath'):
        for key in cfg['itemsPath'].split('.'):
            rows = rows[key]
    if not isinstance(rows, list):
        raise ValueError('未找到新闻数组')
    for item in rows[:60]:
        if not isinstance(item, dict):
            continue
        try:
            title = next((clean(item.get(k)) for k in cfg['titlePaths'] if item.get(k)), '')
            text = next((clean(item.get(k)) for k in cfg.get('summaryPaths', []) if item.get(k)), '')
            stamp = item[cfg['publishedAtPath']]
            if cfg.get('publishedAtUnit') == 'epoch_s':
                ts = clock(int(stamp))
                precision = 'second'
            else:
                if not re.search(r'\d{1,2}:\d\d', str(stamp)):
                    continue  # date only: do not invent a publication time
                ts = clock(int(parse_dt(stamp).timestamp()))
                precision = 'second' if re.search(r':\d\d:\d\d', stamp) else 'minute'
            url = re.sub(r'\{(?:raw:)?(\w+)\}', lambda m: str(item[m[1]]), cfg['urlTemplate'])
            canonical(url)
            if not title or (cfg.get('allowUrlPrefixes') and not url.startswith(tuple(cfg['allowUrlPrefixes']))):
                continue
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
        yield dict(ts=ts, precision=precision, title=title[:300], text=text[:450], url=url,
                   source=src['name'], reviewed=False, kind='news')


def financial(src):
    key = src['id']
    with LOCK:
        cached = CACHE.get(key)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
    cfg = src['config']
    rows = list(financial_rows(src, get(cfg.get('feedUrl') or cfg['url'])))
    if not rows:
        raise ValueError('订阅中无可解析的带时间条目')
    with LOCK:
        CACHE[key] = time.monotonic() + 60*src['interval_minutes'], rows
    return rows


def comments(event, slug):
    if not re.fullmatch(r'[0-9]{1,20}', str(event)) or not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise ValueError('缺少事件编号')
    query = urlencode(dict(parent_entity_type='Event', parent_entity_id=event,
                            limit=100, ascending='false', order='createdAt'))
    rows = json.loads(get('https://gamma-api.polymarket.com/comments?' + query))
    if not isinstance(rows, list):
        raise ValueError('事件评论格式不符')
    out = []
    for row in rows[:100]:
        if str(row.get('parentEntityID')) != str(event) or row.get('parentEntityType') != 'Event':
            continue
        body = clean(row.get('body'))
        if not body or not str(row.get('id')).isdigit():
            continue
        url = 'https://polymarket.com/event/' + slug + '?comment=' + str(row['id'])
        links = []
        if str(row.get('parentCommentID')).isdigit():
            links.append(url.split('?')[0] + '?comment=' + str(row['parentCommentID']))
        # Record visible references only. Never follow a URL found in a comment.
        for target in re.findall(r'https?://[^\s<>"，。]+', body[:900], re.I):
            target = target.rstrip('.,;!?）)')
            try:
                canonical(target)
            except ValueError:
                continue
            if target not in links and len(links) < 20:
                links.append(target)
        out.append(dict(title=body[:100], text=body[:900], ts=clock(row['createdAt']), links=links,
                        kind='post', source='Polymarket · 事件评论 #' + str(row['id']), url=url, reviewed=False))
    return out


def reddit(query):
    url = 'https://www.reddit.com/search.json?' + urlencode(dict(q=query, sort='new', limit=40))
    rows = json.loads(get(url))['data']['children']
    out = []
    for row in rows:
        post = row['data']
        if not str(post.get('permalink', '')).startswith('/r/') or not post.get('title'):
            continue
        target = post.get('url_overridden_by_dest')
        out.append(dict(title=clean(post['title'])[:300], text=clean(post.get('selftext'))[:900],
                        ts=clock(int(post['created_utc'])), kind='post', source='Reddit · ' + post['subreddit'],
                        url='https://www.reddit.com' + post['permalink'], reviewed=False,
                        links=[target] if target and target.startswith('https://') else []))
    return out


def local(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        query = ('SELECT source, title, content, url, published_at FROM documents '
                 "WHERE url <> '' ORDER BY published_at DESC LIMIT 5000")
        rows = []
        for name, title, text, url, stamp in db.execute(query):
            try:
                if not re.search(r'\d{1,2}:\d\d', str(stamp)):
                    continue
                ts = clock(int(parse_dt(stamp).timestamp()))
                canonical(url)
            except (ValueError, TypeError, OverflowError):
                continue
            if title and title.strip():
                rows.append(dict(source=name, title=title[:300], text=(text or '')[:1200], url=url,
                                 precision='second' if re.search(r':\d\d:\d\d', stamp) else 'minute',
                                 ts=ts, kind='news', reviewed=False, local=True))
        return rows
    finally:
        db.close()


def _dated(query, lo, hi):
    """Restrict a Google News query to the trade window; drop the suffix if it would exceed 160 chars."""
    suffix = ' after:%s before:%s' % (
        datetime.fromtimestamp(lo, UTC).strftime('%Y-%m-%d'),
        datetime.fromtimestamp(hi, UTC).strftime('%Y-%m-%d'))
    return query + suffix if len(query) + len(suffix) <= 160 else query


def enrich(data, query=None, *, online=True, db=None, cutoff=None):
    """Only query fixed services. An archive cannot supply service endpoints or a DB path."""
    if query is not None and (not isinstance(query, str) or len(query) > 160):
        raise ValueError('检索词最多 160 字')
    keywords = query_keywords(query or data['title'])
    query = (query or ' '.join(keywords[:5]) or data['title'][:100]).strip()
    limit = clock(cutoff) if cutoff else None
    trades, _ = select(data['trades'], data['condition_id'], data.get('outcome', 'Yes'), limit)
    lo, hi = trades[0].timestamp-86400, min(trades[-1].timestamp+86400, limit or 4102444799)
    # A multi-subject query needs several subjects in the same story, otherwise
    # "美联储 1月 利率 决议" keeps every item mentioning January or "决议".
    required = min_groups(keywords)
    nums = [k for k in keywords if re.fullmatch(r'\d+(?:\.\d+)?', k)]
    # Qualifiers (generic words, months) do not count as subject groups, but a near
    # miss that also names one is much more likely to be about the same topic.
    quals = [k for k in keywords if (_weak(k) or _month(k)) and k not in nums]
    jobs = []
    if online:
        if data.get('event_id'):
            jobs.append(('Polymarket · 事件评论', comments, (data['event_id'], data['event_slug'])))
        jobs.append(('Google News', fetch, ('Google News', _dated(query, lo, hi))))
        jobs.extend((name, fetch, (name, query)) for name in ('Bing News', 'Hacker News'))
        jobs.append(('Reddit', reddit, (query,)))
        jobs.extend(('FinHOT · '+s['name'], financial, (s,)) for s in FINHOT)
        # Chinese topics are also searched with the deterministic glossary translation;
        # English-language stories rarely repeat the Chinese subject words. A query that is
        # already English needs no second pass.
        plan = english_query(query)['translated']
        if (re.search(r'[\u4e00-\u9fff]', query) and re.search(r'[a-z]', plan, re.I)
                and plan.casefold() != ' '.join(query.split()).casefold()):
            jobs.append(('Google News · 英文', fetch, ('Google News · 英文', _dated(plan, lo, hi))))
            jobs.append(('Bing News · 英文', fetch, ('Bing News · 英文', plan)))
    if db:
        jobs.insert(0, ('FinHot · 本地只读', local, (db,)))
    documents = data.setdefault('documents', [])
    if not isinstance(documents, list):
        raise ValueError('来源需为数组')
    channels = data.setdefault('channels', [])
    with ThreadPoolExecutor(max_workers=8) as pool:
        tasks = [(name, pool.submit(fn, *args)) for name, fn, args in jobs]
        for name, task in tasks:
            try:
                docs = task.result()
                window = 0
                screened = dict(focused=0, near=0, broad=0, none=0, off_topic=0, missing_number=0)
                keep, examples = [], []
                for doc in docs:
                    if not lo <= doc['ts'] <= hi:
                        continue
                    window += 1
                    screen = query_match(doc, keywords)
                    if not screen['focused']:
                        screened[screen['level']] += 1
                        if len(examples) < 3:
                            examples.append(dict(
                                title=doc['title'][:110],
                                reason='只含泛词 ' + '/'.join(screen['matched'][:3])
                                if screen['level'] == 'broad' else '未命中主题词'))
                        continue
                    missing = [k for k in nums if k not in query_match(doc, nums)['matched']]
                    if missing:
                        screened['missing_number'] += 1
                        if len(examples) < 3:
                            examples.append(dict(title=doc['title'][:110],
                                                 reason='未出现数字 ' + '/'.join(missing)))
                        continue
                    groups = screen['specific_groups']
                    hits = len(groups) + (1 if groups and screen['months'] else 0)
                    # A story with one subject group too few is kept as a near match only
                    # when it also contains a qualifier (month or broad word) from the query.
                    near = (required >= 2 and hits == required - 1
                            and (not quals or any(q in screen['matched'] for q in quals)))
                    if hits < required and not near:
                        screened['off_topic'] += 1
                        if len(examples) < 3:
                            examples.append(dict(
                                title=doc['title'][:110],
                                reason='只命中 %s（%d/%d 个主题词）' % (
                                    '/'.join(screen['specific'][:3]) or '时间词', hits, required)))
                        continue
                    screened['near' if near else 'focused'] += 1
                    try:
                        canonical(doc['url'])
                        for link in doc.get('links', []):
                            canonical(link)
                    except ValueError:
                        continue
                    if near:
                        doc = dict(doc, match='near')
                    # More matched subject groups first; newest first on ties.
                    rank = hits + (2 if hits >= required + 1 else 0)
                    keep.append((rank, doc['ts'], len(keep), doc))
                keep.sort(key=lambda x: (-x[0], -x[1], x[2]))
                rows = [x[3] for x in keep]
                n = max(0, min(500-len(documents), len(rows)))
                documents.extend(rows[:n])
                channels.append(dict(
                    name=name, total=len(docs), window=window, kept=n,
                    truncated=len(rows)-n, screened=screened, required=required,
                    dropped=window-screened['focused']-screened['near'], examples=examples))
            except (OSError, sqlite3.Error, http.client.HTTPException, TypeError, ValueError, AttributeError,
                    OverflowError, KeyError, IndexError, ET.ParseError) as exc:
                channels.append(dict(name=name, error=str(exc)[:150]))
    data.update(query=query, collected=datetime.now(UTC).isoformat())
    return data
