"""核心数据对象。所有对象都能安全序列化为 JSON。"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Document:
    id: str
    source: str
    title: str
    content: str
    published_at: str
    tier: str = "UNKNOWN"
    group: str = ""
    url: str = ""
    fetched_at: str = ""
    content_hash: str = ""
    event_id: str | None = None
    analysis: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.content_hash:
            raw = f"{self.source}|{self.title}|{self.content[:500]}".encode("utf-8")
            self.content_hash = hashlib.sha256(raw).hexdigest()
        if not self.id:
            self.id = "doc_" + self.content_hash[:12]
        if not self.group:
            from .taxonomy import infer_group

            self.group = infer_group(self.source)

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.content}"


@dataclass
class DocAnalysis:
    is_event: bool
    event_type: str = "其他"
    event_type_confidence: float = 0.4
    title: str = ""
    summary: str = ""
    theme: str = ""
    entities: list[dict[str, str]] = field(default_factory=list)
    facts: list[dict[str, str]] = field(default_factory=list)
    direction: float = 0.0
    magnitude: float = 0.3
    surprise: float = 0.3
    credibility: float = 0.5
    stage_hint: str = "unknown"
    speaker_group: str = "unknown"
    stance: float | None = None
    intensity: float = 0.0
    stance_quote: str = ""
    stance_note: str = ""
    unknowns: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: float = 0.5
    analyzer: str = "heuristic"

    @property
    def primary_entity(self) -> dict[str, str]:
        if self.entities:
            return self.entities[0]
        return {}

    @property
    def primary_code(self) -> str:
        return str(self.primary_entity.get("code") or "")

    @property
    def primary_name(self) -> str:
        return str(self.primary_entity.get("name") or "")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocAnalysis":
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        clean = {k: v for k, v in (data or {}).items() if k in allowed}
        clean.setdefault("is_event", False)
        return cls(**clean)


@dataclass
class Event:
    id: str
    event_type: str
    title: str
    summary: str
    theme: str
    primary_name: str
    primary_code: str
    direction: float
    magnitude: float
    surprise: float
    credibility: float
    first_published_at: str
    last_published_at: str
    doc_count: int
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MarketSnapshot:
    entity_code: str = ""
    entity_name: str = ""
    trade_date: str = ""
    pct_chg: float | None = None
    turnover_pct: float | None = None
    turnover_percentile: float | None = None
    volume_ratio: float | None = None
    limit_up: bool | None = None
    limit_up_streak: int | None = None
    sector_up_ratio: float | None = None
    hot_rank: int | None = None
    hot_rank_change: int | None = None
    retail_net_ratio: float | None = None
    institution_net_ratio: float | None = None
    lhb_institution_net_ratio: float | None = None
    margin_change_5d: float | None = None
    institution_participation: float | None = None
    attention_index: float | None = None
    prior_attention: float | None = None
    source: str = "demo"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MarketSnapshot":
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in allowed})

    @property
    def has_market_data(self) -> bool:
        """是否有可用于关注度/行情确认的真实行情字段。

        “未涨停”（limit_up=False）单独出现不算：它只是“没有被涨停确认”的
        0 值观察；龙虎榜机构净买为 0（未上榜，或上榜但机构净买为 0）也不单独算。
        融资余额（margin_change_5d）只是机构态度代理，不进入关注度，也不算行情确认。
        """
        if self.limit_up is True:
            return True
        if self.lhb_institution_net_ratio is not None and abs(self.lhb_institution_net_ratio) > 0.001:
            return True
        return any(
            v is not None
            for v in (
                self.pct_chg,
                self.turnover_pct,
                self.turnover_percentile,
                self.volume_ratio,
                self.sector_up_ratio,
                self.hot_rank,
                self.retail_net_ratio,
                self.institution_net_ratio,
            )
        )


@dataclass
class Evidence:
    group: str
    kind: str  # text | behavior
    stance: float | None
    intensity: float
    weight: float
    source: str
    quote: str = ""
    published_at: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GroupScore:
    group: str
    stance: float
    intensity: float
    confidence: float
    evidence_count: int
    source_count: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EventScore:
    event_id: str
    computed_at: str
    attention: float
    groups: dict[str, GroupScore]
    dispersion: float | None
    emotion_heat: float | None
    mood: float | None
    stage: str
    stage_reason: str
    confidence: float
    alerts: list[dict[str, str]]
    detail: dict[str, Any]
    rank_score: float

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["groups"] = {k: v.to_dict() for k, v in self.groups.items()}
        return data


@dataclass
class EventBundle:
    """报告层使用的完整事件视图。"""

    event: Event
    score: EventScore
    evidence: list[Evidence] = field(default_factory=list)
    market: MarketSnapshot | None = None
    documents: list[Document] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event.to_dict(),
            "score": self.score.to_dict(),
            "evidence": [e.to_dict() for e in self.evidence],
            "market": self.market.to_dict() if self.market else None,
            "documents": [
                {
                    "id": d.id,
                    "source": d.source,
                    "tier": d.tier,
                    "group": d.group,
                    "title": d.title,
                    "url": d.url,
                    "published_at": d.published_at,
                }
                for d in self.documents
            ],
        }
