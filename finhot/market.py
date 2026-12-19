"""行情与股票目录适配器。

- StaticMarketProvider：演示/回测用，直接读取 JSON 快照。
- AkShareMarketProvider：实盘采集，所有外部调用都允许部分失败，缺字段会在
  snapshot.warnings 中说明，评分层自动降级，不把缺失值当成 0。
"""

from __future__ import annotations

import json
import math
from datetime import timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .models import Event, MarketSnapshot
from .timeutil import now_cst


class StaticMarketProvider:
    def __init__(self, markets: dict[str, dict[str, Any] | MarketSnapshot]):
        self.markets: dict[str, MarketSnapshot] = {}
        for key, value in (markets or {}).items():
            snapshot = value if isinstance(value, MarketSnapshot) else MarketSnapshot.from_dict(value)
            code = str(key).zfill(6)
            snapshot.entity_code = snapshot.entity_code or code
            self.markets[code] = snapshot

    def get_snapshot(self, event: Event) -> MarketSnapshot | None:
        return self.markets.get(event.primary_code)


def _text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if value != value:  # NaN
            return ""
    except Exception:  # noqa: BLE001
        pass
    text = str(value).strip()
    return "" if text.lower() in {"nan", "nat", "none", "<na>"} else text


def _first_text(*values: Any) -> str:
    for value in values:
        text = _text(value)
        if text:
            return text
    return ""


def load_stock_names(cache_dir: Path | None = None, max_age_hours: int = 24) -> dict[str, str]:
    """返回 code -> name。优先用本地缓存，缓存过期再请求 AkShare。"""
    cache_path = (cache_dir or DATA_DIR) / "stock_names.json"
    cached: dict[str, str] = {}
    fresh = False
    if cache_path.exists():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            cached = {str(k).zfill(6): str(v) for k, v in payload.get("names", {}).items()}
            fetched_at = payload.get("fetched_at")
            if fetched_at:
                from .timeutil import parse_dt

                fresh = (now_cst() - parse_dt(fetched_at)).total_seconds() < max_age_hours * 3600
        except (OSError, ValueError, KeyError):
            cached = {}

    if cached and fresh:
        return cached

    try:
        import akshare as ak  # type: ignore

        df = ak.stock_info_a_code_name()
        names: dict[str, str] = {}
        for _, row in df.iterrows():
            code = _first_text(row.get("code"), row.get("代码"))
            name = _first_text(row.get("name"), row.get("名称"))
            if code and name:
                names[code.zfill(6)] = name
        if names:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"fetched_at": now_cst().isoformat(), "names": names}, ensure_ascii=False),
                encoding="utf-8",
            )
            return names
    except Exception:  # noqa: BLE001 - 没有 AkShare 时允许用空目录继续
        pass
    return cached


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        if isinstance(value, float) and math.isnan(value):
            return None
        text = str(value).strip().replace(",", "").replace("%", "")
        if text in {"", "-", "--", "nan", "None"}:
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def _row_value(row: Any, names: list[str]) -> Any:
    for name in names:
        try:
            if name in row:
                value = row[name]
                if _to_float(value) is not None or isinstance(value, str):
                    return value
        except Exception:  # noqa: BLE001
            continue
    return None


class AkShareMarketProvider:
    def __init__(self, trade_date: str | None = None, with_sector: bool = True):
        self.trade_date = trade_date or now_cst().strftime("%Y%m%d")
        self.with_sector = with_sector
        self.cache: dict[str, MarketSnapshot] = {}
        self._sector_cache: dict[str, float] = {}
        self._sector_rows: Any = None

    def get_snapshot(self, event: Event) -> MarketSnapshot | None:
        code = event.primary_code
        if not code:
            return None
        if code in self.cache:
            return self.cache[code]
        snapshot = MarketSnapshot(
            entity_code=code,
            entity_name=event.primary_name,
            trade_date=self.trade_date,
            source="akshare",
        )
        self._enrich_hist(snapshot)
        self._enrich_flow(snapshot)
        self._enrich_hot_rank(snapshot)
        self._enrich_comment(snapshot)
        self._enrich_limit_up(snapshot)
        self._enrich_lhb(snapshot)
        if self.with_sector:
            self._enrich_sector(snapshot)
        self.cache[code] = snapshot
        return snapshot

    # ------------------------------------------------------------------
    # 每个字段独立容错
    # ------------------------------------------------------------------

    def _warn(self, snapshot: MarketSnapshot, message: str) -> None:
        if len(snapshot.warnings) < 8 and message not in snapshot.warnings:
            snapshot.warnings.append(message)

    def _enrich_hist(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            end = now_cst()
            start = end - timedelta(days=180)
            df = ak.stock_zh_a_hist(
                symbol=snapshot.entity_code,
                period="daily",
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
                adjust="",
            )
            if df is None or df.empty:
                self._warn(snapshot, "未取到日线行情")
                return
            last = df.iloc[-1]
            snapshot.pct_chg = _to_float(_row_value(last, ["涨跌幅", "涨跌幅(%)"]))
            snapshot.turnover_pct = _to_float(_row_value(last, ["换手率", "换手率(%)"]))

            amounts = [
                v
                for v in (_to_float(x) for x in df[_find_column(df, ["成交额"])].tolist())
                if v is not None
            ] if _find_column(df, ["成交额"]) else []
            if amounts:
                last_amount = amounts[-1]
                window = amounts[-60:]
                snapshot.turnover_percentile = sum(1 for x in window if x <= last_amount) / len(window)

            volumes = [
                v
                for v in (_to_float(x) for x in df[_find_column(df, ["成交量"])].tolist())
                if v is not None
            ] if _find_column(df, ["成交量"]) else []
            if len(volumes) >= 7:
                baseline = sum(volumes[-6:-1]) / 5.0
                if baseline > 0:
                    snapshot.volume_ratio = volumes[-1] / baseline
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"日线行情失败: {type(exc).__name__}")

    def _enrich_flow(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            code = snapshot.entity_code
            market = "sh" if code.startswith(("6", "9")) else "bj" if code.startswith(("4", "8")) else "sz"
            df = ak.stock_individual_fund_flow(stock=code, market=market)
            if df is None or df.empty:
                self._warn(snapshot, "未取到个股资金流")
                return
            last = df.iloc[-1]
            small = _to_float(_row_value(last, ["小单净流入-净占比", "小单净流入净占比", "小单净占比"]))
            super_large = _to_float(_row_value(last, ["超大单净流入-净占比", "超大单净流入净占比", "超大单净占比"]))
            large = _to_float(_row_value(last, ["大单净流入-净占比", "大单净流入净占比", "大单净占比"]))
            if small is not None:
                snapshot.retail_net_ratio = small / 100.0 if abs(small) > 1 else small
            if super_large is not None or large is not None:
                value = (super_large or 0.0) + (large or 0.0)
                snapshot.institution_net_ratio = value / 100.0 if abs(value) > 1 else value
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"资金流失败: {type(exc).__name__}")

    def _enrich_hot_rank(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_hot_rank_em()
            if df is None or df.empty:
                self._warn(snapshot, "未取到人气榜")
                return
            code_col = _find_column(df, ["代码", "股票代码"])
            rank_col = _find_column(df, ["当前排名", "排名"])
            if not code_col or not rank_col:
                return
            for _, row in df.iterrows():
                if str(row[code_col])[-6:].zfill(6) == snapshot.entity_code:
                    snapshot.hot_rank = int(float(row[rank_col]))
                    break
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"人气榜失败: {type(exc).__name__}")

    def _enrich_comment(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_comment_em()
            if df is None or df.empty:
                return
            code_col = _find_column(df, ["代码", "股票代码"])
            if not code_col:
                return
            mask = df[code_col].astype(str).str[-6:].str.zfill(6) == snapshot.entity_code
            if not mask.any():
                return
            row = df[mask].iloc[0]
            participation = _to_float(_row_value(row, ["机构参与度", "机构参与度(%)"]))
            attention = _to_float(_row_value(row, ["关注指数", "市场关注度", "关注度"]))
            if participation is not None:
                snapshot.institution_participation = participation / 100.0 if abs(participation) > 1 else participation
            if attention is not None:
                snapshot.attention_index = attention
            rank = _to_float(_row_value(row, ["目前排名", "排名"]))
            if rank is not None and snapshot.hot_rank is None:
                snapshot.hot_rank = int(rank)
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"千股千评失败: {type(exc).__name__}")

    def _enrich_limit_up(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_zt_pool_em(date=self.trade_date)
            if df is None or df.empty:
                return
            code_col = _find_column(df, ["代码", "股票代码"])
            if code_col is None:
                return
            mask = df[code_col].astype(str).str[-6:].str.zfill(6) == snapshot.entity_code
            if mask.any():
                row = df[mask].iloc[0]
                snapshot.limit_up = True
                streak = _to_float(_row_value(row, ["连板数", "连板"]))
                if streak is not None:
                    snapshot.limit_up_streak = int(streak)
                else:
                    text = str(_row_value(row, ["涨停统计", "连板数"]) or "")
                    digits = "".join(ch for ch in text if ch.isdigit())
                    snapshot.limit_up_streak = int(digits[0]) if digits else 1
            else:
                snapshot.limit_up = False
                snapshot.limit_up_streak = 0
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"涨停池失败: {type(exc).__name__}")

    def _enrich_lhb(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            if not hasattr(ak, "stock_lhb_jgmmtj_em"):
                return
            end = now_cst()
            start = end - timedelta(days=10)
            df = ak.stock_lhb_jgmmtj_em(
                start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d")
            )
            if df is None or df.empty:
                return
            code_col = _find_column(df, ["代码", "股票代码"])
            if not code_col:
                return
            sub = df[df[code_col].astype(str).str[-6:].str.zfill(6) == snapshot.entity_code]
            if sub.empty:
                snapshot.lhb_institution_net_ratio = 0.0
                return
            net_col = _find_column(sub, ["机构买入净额", "机构净买额", "净买额"])
            amount_col = _find_column(sub, ["市场总成交额", "成交额"])
            if net_col is None:
                return
            net = sum(v for v in (_to_float(x) for x in sub[net_col].tolist()) if v is not None)
            amount = None
            if amount_col:
                amount = max((v for v in (_to_float(x) for x in sub[amount_col].tolist()) if v is not None), default=None)
            if amount and amount > 0:
                snapshot.lhb_institution_net_ratio = net / amount
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"龙虎榜失败: {type(exc).__name__}")

    def _enrich_sector(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            industry = self._industry_of(ak, snapshot.entity_code)
            if not industry:
                return
            if industry in self._sector_cache:
                snapshot.sector_up_ratio = self._sector_cache[industry]
                return
            df = ak.stock_board_industry_cons_em(symbol=industry)
            pct_col = _find_column(df, ["涨跌幅", "涨跌幅(%)"]) if df is not None and not df.empty else None
            if not pct_col:
                return
            values = [_to_float(x) for x in df[pct_col].tolist()]
            values = [v for v in values if v is not None]
            if not values:
                return
            ratio = sum(1 for v in values if v > 0) / len(values)
            self._sector_cache[industry] = ratio
            snapshot.sector_up_ratio = ratio
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"行业联动失败: {type(exc).__name__}")

    def _industry_of(self, ak, code: str) -> str:
        try:
            df = ak.stock_individual_info_em(symbol=code)
            if df is None or df.empty:
                return ""
            item_col = _find_column(df, ["item", "项目"])
            value_col = _find_column(df, ["value", "值"])
            if not item_col or not value_col:
                return ""
            for _, row in df.iterrows():
                if str(row[item_col]).strip() in {"行业", "所属行业"}:
                    return str(row[value_col]).strip()
        except Exception:  # noqa: BLE001
            return ""
        return ""


def _find_column(df: Any, names: list[str]) -> str | None:
    if df is None:
        return None
    try:
        columns = [str(c) for c in df.columns]
    except Exception:  # noqa: BLE001
        return None
    for name in names:
        for column in columns:
            if name == column or name in column:
                return column
    return None
