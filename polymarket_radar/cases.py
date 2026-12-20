"""Case definitions, archived real snapshots, and live refresh.

Two cases mirror the two blog posts:
  * nvidia — low-odds accumulation before the Trump post / NVIDIA press release.
  * uma    — fresh-wallet heavy contrarian buy in a UMA-disputed market near the
             Polymarket clarification.

Each case has a directory under ``data/cases/<case_id>/`` holding real public
snapshots (Data API v2, Gamma, CLOB book, Polygon RPC logs/receipts, Relay,
TronGrid/Tronscan, UMA subgraph, curated external timeline events). Offline
replay reads these files; ``--live`` re-fetches them and rewrites the snapshot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import onchain
from .client import PolymarketClient
from .detector import DisputedConfig, RadarConfig, detect_accumulation, detect_disputed_whales
from .funding import (
    collect_chain_evidence,
    fetch_relay_evidence,
    fetch_tron_evidence,
    mint_deposit_transfer,
    trace_from_evidence,
)
from .models import (
    Market,
    OrderBook,
    PricePoint,
    TimelineEvent,
    Trade,
)
from .onchain import OnchainTracer
from .states import States
from .report import CaseBundle, build_report
from .uma import fetch_price_request

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "data" / "cases"

NVIDIA_ARTICLE_URL = "https://deucalionn.vercel.app/polymarket-delit-initie-jensen-huang-nvidia/"
UMA_ARTICLE_URL = "https://deucalionn.vercel.app/polymarket-clarification-uma-russie-ue/"


def ts(y: int, m: int, d: int, hh: int = 0, mm: int = 0, ss: int = 0) -> int:
    """UTC epoch seconds for a calendar time (readable event definitions)."""
    return int(datetime(y, m, d, hh, mm, ss, tzinfo=UTC).timestamp())


@dataclass(frozen=True)
class CaseSpec:
    case_id: str
    title: str
    article_url: str
    wallet: str
    condition_id: str
    outcome: str
    kind: str  # "accumulation" | "disputed_whale"
    snapshot_dir: Path


NVIDIA = CaseSpec(
    case_id="nvidia",
    title="NVIDIA / Jensen Huang：低赔率集中买入（2026-11-23）",
    article_url=NVIDIA_ARTICLE_URL,
    wallet="0xdf8616e18da2ad636713f4bf4367794e810606bb",
    condition_id="0x27748e74503ff93d998d1e857980c43eca77c38efd61f642dd43d41a18525250",
    outcome="Yes",
    kind="accumulation",
    snapshot_dir=CASES_DIR / "nvidia",
)

UMA = CaseSpec(
    case_id="uma",
    title="UMA 争议市场：新钱包逆向重注（2026-12-06）",
    article_url=UMA_ARTICLE_URL,
    wallet="0x702f9be4acfd627eebb28b9bae80198a514d32e5",
    condition_id="0x575d41dd1659790a3d92bcd3c078d5d6a9f0f5d16c9a828e600cc85d1d08ea37",
    outcome="No",
    kind="disputed_whale",
    snapshot_dir=CASES_DIR / "uma",
)

CASE_SPECS: dict[str, CaseSpec] = {spec.case_id: spec for spec in (NVIDIA, UMA)}

# ---------------------------------------------------------------------------
# Curated external timeline events (not retrievable from public APIs)
# ---------------------------------------------------------------------------

NVIDIA_EVENTS: list[dict[str, Any]] = [
    {
        "timestamp": ts(2026, 11, 12, 12, 0, 0),
        "kind": "background",
        "title": "Jensen Huang 辞任 NVIDIA CEO（日期级）",
        "detail": "文章背景：黄仁勋于 2026-11-12 辞职；具体时刻未核实，仅作背景。",
        "source": "文章",
        "url": NVIDIA_ARTICLE_URL,
    },
    {
        "timestamp": ts(2026, 11, 23, 2, 54, 0),
        "kind": "announcement",
        "title": "Trump 在 Truth Social 发帖：Jensen Huang 回归 NVIDIA",
        "detail": "2026-11-22 21:54 EST = 2026-11-23 02:54 UTC；原帖直链未取得，来源为文章所附 Truth Social 来源页。",
        "source": "Truth Social（经文章来源页）",
        "url": NVIDIA_ARTICLE_URL + "sources/truth-social-trump-rehire-jensen/",
    },
    {
        "timestamp": ts(2026, 11, 23, 13, 30, 0),
        "kind": "press_release",
        "title": "NVIDIA 新闻稿：董事会一致同意即刻恢复黄仁勋 CEO 及董事职务",
        "detail": "2026-11-23 08:30 EST = 13:30 UTC，华尔街开盘前 1 小时。",
        "source": "NVIDIA Newsroom（经文章来源页）",
        "url": NVIDIA_ARTICLE_URL + "sources/nvidia-newsroom-reinstatement/",
    },
    {
        "timestamp": ts(2026, 11, 23, 14, 40, 0),
        "kind": "resolution",
        "title": "市场按 $1.00 结算（文章时间线）",
        "detail": "文章时间线图列 15:40 CET = 14:40 UTC；本系统另以链上赎回记录为准（见下方 onchain 事件）。",
        "source": "文章",
        "url": NVIDIA_ARTICLE_URL,
    },
]

NVIDIA_ARTICLE: dict[str, Any] = {
    "window_seconds": 7200,
    "thresholds": {"fresh_wallet_hours": 168},
    "prior_lookback_hours": 24,
    "theme_keywords": ["nvidia", "jensen huang", "h100", "b200", "b300", "ai bubble"],
    "liquidity_claim": {
        "absorbed_pct": 0.34,
        "source": NVIDIA_ARTICLE_URL,
        "note": "文章称吸收了约 34% 的卖单流动性；公开接口无当时订单簿，无法重算。",
    },
    "claims": [
        {"item": "主成交笔数", "article": "4 笔限价/市价单", "observed": "5 笔（含文章未列出的 0x3d047e14…，50.405169 份 @ 0.0650000003）", "status": "close"},
        {"item": "份额 / 成本", "article": "71,517.8 份 / 4,648.66 USDC @ 0.065", "observed": "71,568.22149 份 / 4,651.9344 USDC，VWAP≈0.065", "status": "close"},
        {"item": "钱包年龄", "article": "81 小时（另称 19/11 00:48 CET 部署，两者相差约 16h 自相矛盾）", "observed": "首笔链上入金 2026-11-19 00:15:10 UTC → 距信号 97.1h；首笔已观察成交 16:58:52 UTC → 80.3h", "status": "differs"},
        {"item": "主题集中", "article": "100% 单一主题（NVIDIA）", "observed": "按标题关键词统计全部已观察历史；截至信号的单一市场集中度见画像（并非 100%）", "status": "differs"},
        {"item": "签名 EOA", "article": "0 交易", "observed": "链上核验：0 交易、0 余额、无代码", "status": "match"},
        {"item": "流动性吸收", "article": "34% 卖单流动性", "observed": "公开接口无历史盘口，无法重算；仅做当前盘口模拟（市场已关闭）", "status": "unverified"},
        {"item": "Trump 帖时差", "article": "最后买入后 26 分钟（25 分 39 秒）", "observed": "02:28:20 → 02:54:00 = 25 分 40 秒", "status": "match"},
        {"item": "NVIDIA 新闻稿时差", "article": "+11 小时 02 分", "observed": "02:28:20 → 13:30:00 = 11 小时 01 分 40 秒", "status": "match"},
        {"item": "收益", "article": "+1,438%，兑付 71,518 USDC", "observed": "窗口 5 笔按 $1.00 结算 = +66,916.29 USDC（+1,438.6%）；全部 34 笔目标市场买入 110,558.32 份成本 6,621.45，于 11-23 16:01 UTC 赎回 110,558.32 pUSD → 已实现 +103,936.88", "status": "match"},
    ],
    "facts": {
        "article_claimed_age_hours": 81,
        "article_claimed_deployment": "2026-11-19 00:48 CET",
        "article_execution_window": "2026-11-23 02:19:11–03:28:20 CET（01:19:11–02:28:20 UTC）",
    },
    "sources": [
        {"name": "文章：Polymarket délit d'initié — Jensen Huang / NVIDIA", "url": NVIDIA_ARTICLE_URL},
        {"name": "文章来源页：Polygonscan 代理钱包", "url": NVIDIA_ARTICLE_URL + "sources/polygonscan-proxy-ljhggk/"},
        {"name": "文章来源页：成交交易", "url": NVIDIA_ARTICLE_URL + "sources/polygonscan-tx-accumulation/"},
        {"name": "文章来源页：Polymarket 市场", "url": NVIDIA_ARTICLE_URL + "sources/polymarket-marche-jensen-huang/"},
        {"name": "文章来源页：Truth Social 帖", "url": NVIDIA_ARTICLE_URL + "sources/truth-social-trump-rehire-jensen/"},
        {"name": "文章来源页：NVIDIA Newsroom", "url": NVIDIA_ARTICLE_URL + "sources/nvidia-newsroom-reinstatement/"},
    ],
    "platform_status": "市场已结算（closed），CLOB 订单簿不可用（HTTP 404）。",
    "notes": [
        "文章称算法在 2 天前完成，并在 Trump 发帖前不到 1 小时由告警触发热分析；未公开模型与阈值。",
    ],
}

UMA_EVENTS: list[dict[str, Any]] = [
    {
        "timestamp": ts(2026, 11, 20, 12, 0, 0),
        "kind": "background",
        "title": "导弹落入波兰，触发 UMA 争议裁决（日期级）",
        "detail": "文章背景：2026-11-20 俄罗斯导弹落入波兰，随后出现 YES 决议提案并进入 UMA 争议。",
        "source": "文章",
        "url": UMA_ARTICLE_URL,
    },
    {
        "timestamp": ts(2026, 12, 6, 20, 18, 0),
        "kind": "background",
        "title": "Polymarket 账户 Schwabdenis 创建（文章称 21:18 Paris）",
        "detail": "文章时间线称账户创建于 21:18（Paris）= 20:18 UTC；公共 RPC 无归档状态，未能独立核验部署时刻。",
        "source": "文章",
        "url": UMA_ARTICLE_URL,
    },
    {
        "timestamp": ts(2026, 12, 6, 20, 23, 0),
        "kind": "market_activity",
        "title": "老账户 0xbe48…683f 买入 26,000 USDC 的 NO @ 0.696（文章称 21:23 Paris）",
        "detail": "文章称该账户自 2026-05 起活跃、累计成交额超过 430,000 USDC；本系统在条件成交流水中可另行核验。",
        "source": "文章",
        "url": UMA_ARTICLE_URL,
    },
    {
        "timestamp": ts(2026, 12, 6, 20, 50, 0),
        "kind": "notice",
        "title": "Polymarket 市场页通知：23:00（Paris）可能有规则澄清并清空订单簿",
        "detail": "文章转述，未给出原文截图；Polymarket 公共 API 无法取回该通知。21:50 Paris = 20:50 UTC。",
        "source": "文章",
        "url": UMA_ARTICLE_URL,
    },
    {
        "timestamp": ts(2026, 12, 6, 22, 0, 0),
        "kind": "clarification",
        "title": "Polymarket 官方澄清：波兰方面的声明未构成“蓄意瞄准欧盟目标”的共识，排除 YES 情形",
        "detail": "23:00 Paris = 22:00 UTC；文章称澄清后 NO 从 71.4c 跳至 93.5c。",
        "source": "文章",
        "url": UMA_ARTICLE_URL,
    },
]

UMA_ARTICLE: dict[str, Any] = {
    "window_seconds": 7200,
    "thresholds": {"fresh_wallet_hours": 24},
    "prior_lookback_hours": 12,
    "theme_keywords": ["russia"],
    "background_suspicion": [
        {
            "code": "case_context_notice",
            "title": "文章主张：账户在公开通知前已被创建并完成首笔试探性入金",
            "detail": "文章称 21:18 创建账户、21:46 经 Relay 首存 998.32 USDC，早于 21:50 通知 4 分钟；本系统链上复核首存时间 20:46:28 UTC（早于 20:50 UTC 通知约 3.5 分钟），但账户创建时刻无法独立核验。",
        },
        {
            "code": "case_context_single_market",
            "title": "文章主张：全新账户在约 1 小时内投入 75,686 美元于单一争议市场",
            "detail": "文章把“新账户 + 大额 + 单一市场 + 澄清前 24 分钟”列为可疑组合；本系统重算的金额、集中度与时间线与之基本一致。",
        },
    ],
    "background_tempering": [
        {
            "code": "case_context_prior_buyer",
            "title": "文章自身给出的反证：老账户 0xbe48…683f 在 21:23 已买入 26,000 USDC 的 NO @ 0.696",
            "detail": "说明“NO 被低估”的观点在目标钱包入场前已被有历史记录的交易者用真金白银表达；本系统在条件流水中独立检索信号前 12 小时的大额同向买家（见 order_flow.prior_large_buyers_24h）。",
        },
        {
            "code": "case_context_public_rule",
            "title": "文章自身给出的反证：熟悉 UMA 争议机制的交易者可据公开通知推断 NO",
            "detail": "通知本身说明可能按严格规则澄清；在 UMA 投票已偏向 YES 时，澄清 YES 不成立会利好 NO。主要买单（71,864.62 USDC）发生在通知后 46 分钟，任何交易者都能按公开信息下单。",
        },
        {
            "code": "case_context_no_link",
            "title": "文章明确称未发现与 Polymarket 团队或 UMA 投票人的链上关联",
            "detail": "资金路径只显示 Tron USDT → Relay 跨链 → Polygon 存款 → pUSD 铸造，属于公开工具的组合，不构成身份关联。",
        },
    ],
    "contrarian_claim": "文章称 UMA 投票实时快照为 80.94% YES（11.94M UMA）对 19.06% Early（2.81M）；subgraph 最终计票 84.27% YES（15,350,330.4 / 18,214,720.14，325 人）",
    "liquidity_claim": {
        "absorbed_pct": 0.74,
        "source": UMA_ARTICLE_URL,
        "note": "文章称 22:36 的 71,864.62 USDC 买单吸收了约 74% 的卖单流动性（近四分之三）；公开接口无当时订单簿，仅能以当前盘口模拟与事后同向成交占比对照。",
    },
    "claims": [
        {"item": "总投入", "article": "75,686.16 USDC（992.66 + 2,828.88 + 71,864.62）", "observed": "75,686.16 USDC / 108,135 份 NO，VWAP 0.6999", "status": "match"},
        {"item": "首笔入金", "article": "21:46 Paris（20:46 UTC）998.32 USDC.e via Relay，早于 21:50 通知 4 分钟", "observed": "链上：2026-12-06 20:46:28 UTC pUSD 铸造 998.315214（区块 98589661，Relay 求解器交付 USDC.e）", "status": "match"},
        {"item": "大额入金", "article": "Tron 22:18:00 转 74,816.3 USDT → Relay 7 秒交付 74,689.48 USDC.e", "observed": "Tron tx bf794758… 时间戳 1796591883（21:18:03 UTC）；Polygon 交付 21:18:07 UTC；Relay 状态 success（originChainId 728126428 → 137）", "status": "match"},
        {"item": "主买单", "article": "22:36 买入 71,864.62 USDC @ 0.70，吸收约 74% 卖单流动性", "observed": "21:36:16 UTC 成交 102,663.75 份 @ 0.7000 = 71,864.625 USDC（tx 0xd017a619…）", "status": "match"},
        {"item": "账户年龄", "article": "21:18 创建、21:46 首存（约 1 小时新号）", "observed": "首笔链上入金 20:46:28 UTC → 首笔买入 21:04:29 仅 18 分钟；首笔已观察成交距主买单 31.8 分钟", "status": "match"},
        {"item": "UMA 投票", "article": "80.94% YES / 19.06% Early（11.94M / 2.81M）实时快照", "observed": "subgraph 最终计票 84.27% YES（15,350,330.4，299 人）/ 15.73% Early（2,864,389.7，26 人），18,214,720.14 revealed；实时快照不在公开 API 中", "status": "differs"},
        {"item": "澄清时点", "article": "23:00 Paris（22:00 UTC）澄清，23:01 NO 71.4c→93.5c，latent ≈ +25,000（+33%）", "observed": "5 分钟价格桶：22:00 0.8415、22:05 0.9225；按 108,135 份 @0.9225 = 99,754.54，浮盈 +24,068.38（+31.8%）", "status": "close"},
        {"item": "持仓状态（文章写作时）", "article": "尚未卖出，浮盈未兑现", "observed": "文章之后：2026-12-07 04:24:50 UTC 起 15 笔卖出，全部 108,134.08 份，所得约 97,759 USDC，已实现 +22,074（API realized_pnl）", "status": "outdated"},
        {"item": "后续动向", "article": "文章称将观察后续行为", "observed": "2026-12-18 买入 “Will Russia announce a new forced mobilization…” NO 57,294.99 份，成本 49,905.31 USDC，当前价 0.85", "status": "new"},
    ],
    "facts": {
        "article_local_times": "Paris = UTC+1（文章称 21:50 通知 = 20:50 UTC；22:18 转账 = 21:18 UTC）",
        "article_claimed_creation": "2026-12-06 21:18 Paris = 20:18 UTC",
        "article_latent_gain": "约 +25,000 USDC（+33%）",
    },
    "sources": [
        {"name": "文章：Polymarket clarification UMA — Russie / UE", "url": UMA_ARTICLE_URL},
        {"name": "Polymarket 事件页", "url": "https://polymarket.com/event/russia-military-action-against-eu-country-byptptpt"},
        {"name": "UMA 投票页", "url": "https://vote.uma.xyz/?vote=YES_OR_NO_QUERY-1796406832-0x490d0b284c601db56379dd985e1befe4b296d39cd8a441983d9a83f148c66765"},
        {"name": "Relay 交易页", "url": "https://relay.link/transaction/0x1796591878c58d51dd5e31d5e5b7807a17ada7a2310617a238715e74d9b8bf87"},
        {"name": "Tronscan 源地址", "url": "https://tronscan.org/#/address/TREnDyXHo4ZbhvEoWrVsKf51yv2awNXbxX"},
        {"name": "Tronscan 转账", "url": "https://tronscan.org/#/transaction/bf794758751c9eb4d8ab9d11813b81d1e068bd2464a292f2e7fa670a95816b62"},
        {"name": "Polygonscan 代理钱包", "url": "https://polygonscan.com/address/0x702f9be4aCFd627EeBB28B9BAE80198A514D32e5"},
        {"name": "Polygonscan 主买单", "url": "https://polygonscan.com/tx/0xd017a61964f34e5f2545b6e1e37f990e85003fe7e8f6cdde20afe6873ce9b1e6"},
    ],
    "platform_status": "市场仍开放且处于 disputed 状态（Gamma uma_resolution_status=disputed），现价 NO≈0.9475；UMA 裁决已于 2026-12-07 00:00:23 UTC 公布（YES 胜出），但 Gamma 尚未 closed。",
    "notes": [
        "文章称该告警来自此前识别 Jensen Huang 案例的同一算法，但未公开阈值、模型或查询逻辑。",
        "文章称 no on-chain link to a Polymarket team member or UMA voter（未发现与 Polymarket 团队或 UMA 投票人的链上关联）。",
    ],
}

# Evidence sources for live refresh ------------------------------------------------

UMA_RELAY_REQUEST_IDS = [
    "0x1796591878c58d51dd5e31d5e5b7807a17ada7a2310617a238715e74d9b8bf87",
]
UMA_TRON_SOURCE = "TREnDyXHo4ZbhvEoWrVsKf51yv2awNXbxX"
UMA_UMA_REQUEST_ID = "YES_OR_NO_QUERY-1796406832-0x490d0b284c601db56379dd985e1befe4b296d39cd8a441983d9a83f148c66765"
UMA_FUNDING_BLOCK_START = 98560000
UMA_FUNDING_BLOCK_END = 98605000
UMA_PRONOUN_WINDOW = (ts(2026, 12, 6, 18, 0, 0), ts(2026, 12, 7, 4, 0, 0))

NVIDIA_FUNDING_BLOCK_START = 97550000
NVIDIA_FUNDING_BLOCK_END = 97794188
NVIDIA_PRICE_RANGE = (ts(2026, 11, 21, 0, 0, 0), ts(2026, 11, 24, 0, 0, 0))
UMA_PRICE_RANGE = (ts(2026, 12, 6, 12, 0, 0), ts(2026, 12, 8, 12, 0, 0))
UMA_CONTEXT_WINDOW = (ts(2026, 12, 6, 18, 0, 0), ts(2026, 12, 7, 6, 0, 0))
NVIDIA_CONTEXT_WINDOW = (ts(2026, 11, 21, 0, 0, 0), ts(2026, 11, 24, 12, 0, 0))


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_trades_file(path: Path) -> tuple[list[Trade], dict[str, Any]]:
    payload = _read_json(path)
    return [Trade.from_api(row) for row in payload["data"]], payload.get("meta", {})


def _events_from_dicts(rows: list[dict[str, Any]]) -> list[TimelineEvent]:
    return [
        TimelineEvent(
            timestamp=int(row["timestamp"]),
            kind=str(row.get("kind") or "external"),
            title=str(row.get("title") or ""),
            detail=str(row.get("detail") or ""),
            source=str(row.get("source") or ""),
            url=str(row.get("url") or ""),
        )
        for row in rows
    ]


def _prices_from_payload(payload: dict[str, Any]) -> list[PricePoint]:
    return [
        PricePoint(
            timestamp=int(row["timestamp"]),
            price=Decimal(str(row["price"])),
            resolution_seconds=int(row.get("resolution_seconds") or 300),
        )
        for row in payload.get("data", [])
    ]


def _mark_events(chain: dict[str, Any], activity: list[dict[str, Any]]) -> list[TimelineEvent]:
    """Turn chain inflows/mints and redemptions into timeline events."""
    events: list[TimelineEvent] = []
    for inflow in chain.get("inflows") or []:
        if inflow.get("timestamp") is None:
            continue
        amount = Decimal(str(inflow.get("amount") or "0"))
        if inflow.get("from") == onchain.ZERO_ADDRESS:
            mint = (chain.get("mints") or {}).get(inflow["tx_hash"]) or {}
            deposit = mint.get("deposit_address")
            upstream = mint_deposit_transfer(mint, inflow) or {}
            source = onchain.label(upstream.get("from")) if upstream.get("from") else "未知来源"
            events.append(TimelineEvent(
                timestamp=int(inflow["timestamp"]),
                kind="onchain",
                title=f"pUSD 铸造入金 {amount:,.2f}（来源：{source}）",
                detail=(
                    f"存款地址 {deposit or '未知'}；区块 {inflow.get('block_number')}；tx {inflow['tx_hash']}"
                    + (f"；上游 {upstream.get('token')} {upstream.get('amount')} 来自 {upstream.get('from')}" if upstream else "")
                ),
                source="Polygon RPC eth_getLogs (pUSD Transfer) + receipt",
                url=f"https://polygonscan.com/tx/{inflow['tx_hash']}",
            ))
        else:
            events.append(TimelineEvent(
                timestamp=int(inflow["timestamp"]),
                kind="onchain",
                title=f"pUSD 转入 {amount:,.2f}（{onchain.label(inflow.get('from'))}）",
                detail=f"区块 {inflow.get('block_number')}；tx {inflow['tx_hash']}",
                source="Polygon RPC eth_getLogs (pUSD Transfer)",
                url=f"https://polygonscan.com/tx/{inflow['tx_hash']}",
            ))
    for row in activity or []:
        if str(row.get("type") or "").upper() == "REDEEM" and row.get("timestamp"):
            events.append(TimelineEvent(
                timestamp=int(row["timestamp"]),
                kind="onchain",
                title=f"赎回 {Decimal(str(row.get('size') or 0)):,.6f} 份 → {Decimal(str(row.get('usdc_size') or 0)):,.2f} USDC",
                detail=f"{row.get('title', '')}；tx {row.get('transaction_hash', '')}",
                source="Polymarket Data API v2 /activity (REDEEM)",
                url=f"https://polygonscan.com/tx/{row.get('transaction_hash', '')}",
            ))
    return events


# ---------------------------------------------------------------------------
# Offline bundle from archived snapshots
# ---------------------------------------------------------------------------


def load_snapshot(spec: CaseSpec) -> dict[str, Any]:
    directory = spec.snapshot_dir
    if not directory.exists():
        raise FileNotFoundError(
            f"缺少案例快照目录 {directory}；先运行 python -m polymarket_radar case {spec.case_id} --live 抓取"
        )
    names = ["case", "wallet_trades", "context_trades", "prices", "activity", "positions",
             "value", "book", "chain", "tron", "relay", "votes"]
    loaded: dict[str, Any] = {}
    for name in names:
        path = directory / f"{name}.json"
        loaded[name] = _read_json(path) if path.exists() else None
    loaded["case"] = loaded["case"] or {}
    return loaded


def bundle_from_snapshot(spec: CaseSpec) -> CaseBundle:
    snap = load_snapshot(spec)
    case_meta = snap["case"]
    article = dict(case_meta.get("article") or _article_default(spec))
    article.setdefault("article_url", spec.article_url)
    market = Market.from_dict(case_meta["market"])
    wallet_trades, wallet_meta = read_trades_file(spec.snapshot_dir / "wallet_trades.json")
    context_payload = snap["context_trades"] or {"data": [], "meta": {}}
    context_trades = [Trade.from_api(row) for row in context_payload.get("data", [])]
    prices = _prices_from_payload(snap["prices"] or {})
    activity = (snap["activity"] or {}).get("data")
    positions = (snap["positions"] or {}).get("data")
    value_payload = snap["value"] or {}
    value = Decimal(str(value_payload["value"])) if value_payload.get("value") is not None else None
    book_payload = snap.get("book")
    book = OrderBook.from_clob(book_payload) if book_payload and "error" not in book_payload and book_payload.get("asks") is not None else None
    chain = snap["chain"] or {}
    tron = snap["tron"]
    relay = (snap["relay"] or {}).get("results") if isinstance(snap["relay"], dict) else None
    evidence = dict(chain)
    evidence["tron"] = tron
    evidence["relay"] = relay or []
    funding = trace_from_evidence(evidence, spec.wallet)

    events = _events_from_dicts(case_meta.get("events") or _events_default(spec))
    onchain_events = _mark_events(chain, activity or [])
    votes = snap.get("votes")
    if votes:
        for key in ("price_request", "related_requests"):
            item = votes.get(key)
            if isinstance(item, dict) and item.get("request_time"):
                resolved_yes = item.get("yes_won")
                events.append(TimelineEvent(
                    timestamp=int(item["request_time"]),
                    kind="oracle_request",
                    title=f"UMA 价格请求提出：{item.get('id', '')[:48]}…",
                    detail="争议裁决投票开始（subgraph request time）",
                    source="UMA Voting v2 subgraph",
                    url="https://vote.uma.xyz/?vote=" + str(item.get("id")),
                ))
                if item.get("resolution_timestamp"):
                    onchain_events.append(TimelineEvent(
                        timestamp=int(item["resolution_timestamp"]),
                        kind="resolution",
                        title=f"UMA 最终裁决公布：{'YES' if resolved_yes else 'NO'} 胜出（{item.get('yes_pct'):.2f}% YES，{item.get('voters')} 人）",
                        detail=f"revealed {item.get('total_votes_revealed'):,.2f} / committed {item.get('total_tokens_committed'):,.2f}；last reveal {item.get('last_reveal_time')}",
                        source="UMA Voting v2 subgraph (Goldsky) 最终计票",
                        url="https://vote.uma.xyz/?vote=" + str(item.get("id")),
                    ))

    request = (votes or {}).get("price_request") or {}
    transitions = [dict(condition_id=market.condition_id, timestamp=request[field], kind=kind)
                   for field, kind in (("request_time", "disputed"), ("resolution_timestamp", "resolved"))
                   if request.get(field)]
    alert = _detect_alert(spec, wallet_trades, wallet_meta.get("complete", True), article, States(transitions))
    marks = _marks(spec, alert, article)
    bundle = CaseBundle(
        case_id=spec.case_id,
        title=spec.title,
        market=market,
        wallet=spec.wallet,
        wallet_trades=wallet_trades,
        context_trades=context_trades,
        prices=prices,
        events=events,
        onchain_events=onchain_events,
        alert=alert,
        activity=activity,
        positions=positions,
        position_value=value,
        book=book,
        funding=funding,
        chain=evidence,
        article=article,
        history_complete=bool(wallet_meta.get("complete", True)),
        context_complete=bool(context_payload.get("meta", {}).get("complete", False)),
        marks=marks,
    )
    return bundle


def _article_default(spec: CaseSpec) -> dict[str, Any]:
    if spec.case_id == "nvidia":
        return dict(NVIDIA_ARTICLE, events=NVIDIA_EVENTS, article_url=spec.article_url)
    if spec.case_id == "uma":
        return dict(UMA_ARTICLE, events=UMA_EVENTS, article_url=spec.article_url)
    return {}


def _events_default(spec: CaseSpec) -> list[dict[str, Any]]:
    return NVIDIA_EVENTS if spec.case_id == "nvidia" else UMA_EVENTS


def _detect_alert(spec: CaseSpec, wallet_trades: list[Trade], history_complete: bool,
                  article: dict[str, Any], states: States):
    if not history_complete:
        return None
    if spec.kind == "accumulation":
        alerts = detect_accumulation(wallet_trades, RadarConfig())
    else:
        notice = next(
            (int(e["timestamp"]) for e in _events_default(spec) if e.get("kind") == "notice"),
            None,
        )
        alerts = detect_disputed_whales(
            wallet_trades,
            DisputedConfig(),
            history_complete=True,
            states=states,
            anchor_at=notice,
        )
    for alert in alerts:
        if alert.condition_id == spec.condition_id and alert.token_id == _outcome_token(spec, alert):
            return alert
    for alert in alerts:
        if alert.condition_id == spec.condition_id:
            return alert
    return None


def _outcome_token(spec: CaseSpec, alert) -> str:
    return alert.token_id


def _marks(spec: CaseSpec, alert, article: dict[str, Any]) -> list[dict[str, Any]]:
    shares = alert.shares if alert is not None else None
    if spec.case_id == "nvidia":
        if shares is None:
            return []
        cost = str(alert.vwap) if alert is not None else "0.065"
        return [
            {"label": "Trump 帖后 30 分钟（2026-11-23 03:30 UTC）", "timestamp": ts(2026, 11, 23, 3, 30), "shares": shares, "avg_cost": cost},
            {"label": "NVIDIA 新闻稿发布时（2026-11-23 13:30 UTC）", "timestamp": ts(2026, 11, 23, 13, 30), "shares": shares, "avg_cost": cost},
            {"label": "结算前（2026-11-23 14:25 UTC）", "timestamp": ts(2026, 11, 23, 14, 25), "shares": shares, "avg_cost": cost},
        ]
    if spec.case_id == "uma":
        cost = str(alert.vwap) if alert is not None else "0.6999228834331622"
        shares = alert.shares if alert is not None else Decimal("108135")
        return [
            {"label": "澄清前（2026-12-06 21:55 UTC）", "timestamp": ts(2026, 12, 6, 21, 55), "shares": shares, "avg_cost": cost},
            {"label": "澄清后 22:05 UTC（5 分钟桶）", "timestamp": ts(2026, 12, 6, 22, 5), "shares": shares, "avg_cost": cost},
            {"label": "卖出前（2026-12-07 04:20 UTC）", "timestamp": ts(2026, 12, 7, 4, 20), "shares": shares, "avg_cost": cost},
        ]
    return []


def case_report(spec: CaseSpec):
    bundle = bundle_from_snapshot(spec)
    return build_report(bundle)


# ---------------------------------------------------------------------------
# Live refresh: fetch everything, then archive the snapshot
# ---------------------------------------------------------------------------


def refresh_snapshot(
    spec: CaseSpec,
    *,
    client: PolymarketClient | None = None,
    tracer: OnchainTracer | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    client = client or PolymarketClient(timeout=45, pause=0.05)
    tracer = tracer or OnchainTracer()
    directory = spec.snapshot_dir
    directory.mkdir(parents=True, exist_ok=True)
    article = _article_default(spec)
    log = (lambda msg: print(msg)) if verbose else (lambda msg: None)

    log(f"[{spec.case_id}] Gamma 市场元数据…")
    market = client.market_by_condition(spec.condition_id)
    token_id = market.token_for(spec.outcome) or (market.token_ids[0] if market.token_ids else "")

    log(f"[{spec.case_id}] 钱包完整成交…")
    wallet_batch = client.trades(wallet=spec.wallet)
    _write_json(directory / "wallet_trades.json", {
        "data": [t.to_row() for t in wallet_batch.trades],
        "meta": {
            "source": f"Polymarket Data API v2 GET /trades?user={spec.wallet}&start=1&taker_only=false&filter_type=CASH&filter_amount=0.01&limit=1000",
            "wallet": spec.wallet,
            "pages": wallet_batch.pages,
            "complete": wallet_batch.complete,
            "rows": len(wallet_batch.trades),
            "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    })

    log(f"[{spec.case_id}] 条件成交流水（用于市场侧对比）…")
    win_start, win_end = UMA_CONTEXT_WINDOW if spec.case_id == "uma" else NVIDIA_CONTEXT_WINDOW
    context_rows, pages, complete = _fetch_condition_trades_between(
        client, spec.condition_id, win_start, win_end, max_pages=60
    )
    _write_json(directory / "context_trades.json", {
        "data": [t.to_row() for t in context_rows],
        "meta": {
            "source": f"Polymarket Data API v2 GET /trades?condition={spec.condition_id}&taker_only=false&filter_type=CASH&filter_amount=0.01&limit=1000",
            "rows": len(context_rows),
            "pages": pages,
            "complete": complete,
            "window": [win_start, win_end],
            "oldest_timestamp": context_rows[0].timestamp if context_rows else None,
            "newest_timestamp": context_rows[-1].timestamp if context_rows else None,
            "note": "API 按时间倒序返回且忽略 start/end；从最新逐页翻到窗口起点，只保留 [window] 内成交；complete 表示已翻到窗口起点之前（窗口内无遗漏）",
            "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    })

    log(f"[{spec.case_id}] 价格历史（5 分钟桶）…")
    start, end = UMA_PRICE_RANGE if spec.case_id == "uma" else NVIDIA_PRICE_RANGE
    points = client.prices_history(token_id, start=start, end=end, bucket_seconds=300)
    _write_json(directory / "prices.json", {
        "data": [{"timestamp": p.timestamp, "price": float(p.price), "resolution_seconds": p.resolution_seconds} for p in points],
        "meta": {
            "source": f"Polymarket Data API v2 GET /prices-history?token_id={token_id}&start={start}&end={end}&bucket_seconds=300",
            "token_id": token_id,
            "rows": len(points),
            "bucket_seconds": 300,
            "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        },
    })

    log(f"[{spec.case_id}] 活动、持仓、余额…")
    activity_rows, _ = client.activity(spec.wallet)
    _write_json(directory / "activity.json", {"data": activity_rows, "meta": {"source": f"Polymarket Data API v2 GET /activity?user={spec.wallet}", "rows": len(activity_rows)}})
    position_rows, _ = client.positions(spec.wallet)
    _write_json(directory / "positions.json", {"data": position_rows, "meta": {"source": f"Polymarket Data API v2 GET /positions?user={spec.wallet}", "rows": len(position_rows)}})
    try:
        value = client.value(spec.wallet)
        _write_json(directory / "value.json", {"value": float(value), "meta": {"source": f"Polymarket Data API v2 GET /value?user={spec.wallet}"}})
    except Exception as exc:  # noqa: BLE001 - optional enrichment
        _write_json(directory / "value.json", {"value": None, "error": str(exc)[:200]})
    book_payload = None
    try:
        book = client.book(token_id)
        bids = [{"price": str(p), "size": str(s)} for p, s in book.bids]
        asks = [{"price": str(p), "size": str(s)} for p, s in book.asks]
        book_payload = {
            "asset_id": token_id, "timestamp": str(book.timestamp_ms), "bids": bids, "asks": asks,
            "last_trade_price": None if book.last_trade_price is None else str(book.last_trade_price),
            "tick_size": None if book.tick_size is None else str(book.tick_size),
            "meta": {"source": f"Polymarket CLOB GET /book?token_id={token_id}", "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")},
        }
    except Exception as exc:  # noqa: BLE001 - closed markets have no book
        book_payload = {"error": str(exc)[:200], "meta": {"source": f"Polymarket CLOB GET /book?token_id={token_id}"}}
    _write_json(directory / "book.json", book_payload)

    log(f"[{spec.case_id}] Polygon 链上证据（RPC 日志 + 回执）…")
    if spec.case_id == "uma":
        block_start, block_end = UMA_FUNDING_BLOCK_START, UMA_FUNDING_BLOCK_END
    else:
        block_start, block_end = NVIDIA_FUNDING_BLOCK_START, NVIDIA_FUNDING_BLOCK_END
    chain = collect_chain_evidence(spec.wallet, from_block=block_start, to_block=block_end, tracer=tracer)
    _write_json(directory / "chain.json", chain)

    tron_evidence = None
    relay_payload: dict[str, Any] | None = None
    votes_payload: dict[str, Any] | None = None
    if spec.case_id == "uma":
        log(f"[{spec.case_id}] Relay 状态…")
        relay_results = fetch_relay_evidence(UMA_RELAY_REQUEST_IDS)
        relay_payload = {"results": relay_results, "meta": {"source": "Relay GET /intents/status/v3?requestId="}}
        _write_json(directory / "relay.json", relay_payload)
        ok = [r for r in relay_results if r.get("status") == "success"]
        log(f"[{spec.case_id}] TronGrid / Tronscan…")
        min_ts, max_ts = UMA_PRONOUN_WINDOW
        tron_evidence = fetch_tron_evidence(
            UMA_TRON_SOURCE,
            min_ts=min_ts,
            max_ts=max_ts,
            relay_ok=ok,
        )
        tron_evidence["meta"] = {"source": "TronGrid /v1/accounts/{addr}/transactions/trc20 + Tronscan transaction-info", "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
        _write_json(directory / "tron.json", tron_evidence)
        log(f"[{spec.case_id}] UMA 投票子图…")
        request = fetch_price_request(UMA_UMA_REQUEST_ID)
        votes_payload = {"price_request": request, "meta": {"source": "UMA Voting v2 subgraph (Goldsky) final tally"}}
        _write_json(directory / "votes.json", votes_payload)

    case_meta = {
        "case_id": spec.case_id,
        "title": spec.title,
        "market": market.to_dict(),
        "events": _events_default(spec),
        "article": {k: v for k, v in article.items() if k != "events"},
        "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    _write_json(directory / "case.json", case_meta)
    log(f"[{spec.case_id}] 快照已写入 {directory}")
    return {"spec": spec, "market": market, "token_id": token_id, "chain": chain,
            "tron": tron_evidence, "relay": relay_payload, "votes": votes_payload}


def _fetch_condition_trades_between(client: PolymarketClient, condition: str, start_ts: int,
                                    end_ts: int, *, max_pages: int) -> tuple[list[Trade], int, bool]:
    """Fetch condition trades inside ``[start_ts, end_ts]``.

    The Data API ignores start/end for condition queries and returns rows
    newest-first, so we page from the newest row down to ``start_ts`` and keep
    only rows inside the window. ``complete`` is True when the window's lower
    bound was reached (no row inside the window was skipped).
    """
    import time
    import urllib.parse

    params = {
        "taker_only": "false",
        "filter_type": "CASH",
        "filter_amount": "0.01",
        "limit": "1000",
        "condition": condition,
    }
    base = f"{client.data_api}/trades?{urllib.parse.urlencode(params)}"
    url = base
    found: dict[str, Trade] = {}
    pages = 0
    complete = False
    for _ in range(max_pages):
        payload = client._get(url)
        rows = payload.get("data")
        if not isinstance(rows, list):
            break
        pages += 1
        oldest = None
        for row in rows:
            ts_row = int(row["timestamp"])
            oldest = ts_row if oldest is None else min(oldest, ts_row)
            if start_ts <= ts_row <= end_ts:
                trade = Trade.from_api(row)
                found[trade.key] = trade
        pagination = payload.get("pagination") or {}
        cursor = pagination.get("next_cursor")
        if oldest is not None and oldest < start_ts:
            complete = True
        if not pagination.get("has_more") or not cursor or not rows:
            complete = complete or (oldest is not None)
            break
        if complete:
            break
        url = base + "&cursor=" + urllib.parse.quote(str(cursor), safe="")
        if client.pause:
            time.sleep(client.pause)
    trades = sorted(found.values(), key=lambda t: (t.timestamp, t.transaction_hash, t.key))
    return trades, pages, complete


def print_refresh_summary(result: dict[str, Any]) -> None:
    spec: CaseSpec = result["spec"]
    print(f"[{spec.case_id}] 市场: {result['market'].question}")
    print(f"[{spec.case_id}] token: {result['token_id']}")
    chain = result["chain"]
    print(f"[{spec.case_id}] 链上入金 {len(chain.get('inflows') or [])} 笔，铸造 {len(chain.get('mints') or {})} 笔，签名 EOA: {(chain.get('inspection') or {}).get('signer')}")
    if result.get("votes"):
        pr = result["votes"]["price_request"]
        print(f"[{spec.case_id}] UMA 最终计票: YES {pr['yes_pct']:.2f}% / {pr['voters']} 人 / resolved={pr['is_resolved']}")
    if result.get("tron"):
        print(f"[{spec.case_id}] Tron 转账 {len(result['tron'].get('transfers') or [])} 条；Relay 存款候选 {len(result['tron'].get('relay_deposit_candidates') or [])} 个")
    if result.get("relay"):
        for r in result["relay"]["results"]:
            print(f"[{spec.case_id}] Relay {str(r.get('request_id'))[:18]}… status={r.get('status')} in={r.get('in_tx_hashes')} out={r.get('tx_hashes')}")
