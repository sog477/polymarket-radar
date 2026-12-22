"""行情与股票目录适配器。

- StaticMarketProvider：演示/回测用，直接读取 JSON 快照。
- AkShareMarketProvider：实盘采集，所有外部调用都允许部分失败，缺字段会在
  snapshot.warnings 中说明，评分层自动降级，不把缺失值当成 0。
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .models import Event, MarketSnapshot
from .timeutil import now_cst

# 融资余额 5 日变化：最新有效交易日余额相对 5 个交易日前余额的变化，
# 因此需要最近 6 个有数据的交易日（最新日 + 之前 5 个交易日）。
_MARGIN_LOOKBACK_SESSIONS = 5
_MARGIN_REQUIRED_SESSIONS = _MARGIN_LOOKBACK_SESSIONS + 1
_MARGIN_MAX_LOOKBACK_DAYS = 20
_MARGIN_APIS = {
    "sse": "stock_margin_detail_sse",
    "szse": "stock_margin_detail_szse",
    "bse": "stock_margin_detail_bse",
}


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


def _norm_code(value: Any) -> str:
    """把 '600519' / 'SH600519' / 519.0 等统一成 6 位数字代码。"""
    text = _text(value)
    if not text:
        return ""
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return ""
    return digits[-6:].zfill(6)


def _cell(row: Any, column: str | None) -> Any:
    """兼容 pandas Series / dict 两种行对象取值。"""
    if column is None:
        return None
    try:
        return row[column]
    except Exception:  # noqa: BLE001
        try:
            return row.get(column)
        except Exception:  # noqa: BLE001
            return None


def _margin_exchange(code: str) -> str:
    """按证券代码判断融资融券明细所属交易所。"""
    code = (code or "").strip()
    if code.startswith("6"):
        return "sse"
    if code.startswith(("0", "3")):
        return "szse"
    if code.startswith(("4", "8", "92")):
        return "bse"
    return ""


def _parse_trade_date(text: Any) -> "date | None":
    digits = "".join(ch for ch in _text(text) if ch.isdigit())[:8]
    if len(digits) != 8:
        return None
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


class AkShareMarketProvider:
    def __init__(self, trade_date: str | None = None, with_sector: bool = True):
        self.trade_date = trade_date or now_cst().strftime("%Y%m%d")
        self.with_sector = with_sector
        self.cache: dict[str, MarketSnapshot] = {}
        self._sector_cache: dict[str, float] = {}
        self._sector_rows: Any = None
        self._hot_table: dict[str, int] | None = None
        self._hot_error: str = ""
        self._lhb_table: dict[str, float] | None = None
        self._lhb_error: str = ""
        self._comment_table: dict[str, tuple[float | None, float | None]] | None = None
        self._comment_error: str = ""
        self._margin_daily: dict[tuple[str, str], dict[str, float]] = {}
        self._margin_sessions_cache: dict[str, list[str]] = {}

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
        self._enrich_margin(snapshot)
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

    def _hot_lookup(self) -> tuple[dict[str, int] | None, str]:
        """人气榜整表只请求一次；它只覆盖前 100 名，未进榜的股票不写默认值。"""
        if self._hot_table is not None or self._hot_error:
            return self._hot_table, self._hot_error
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_hot_rank_em()
            if df is None or df.empty:
                self._hot_error = "empty"
                return None, self._hot_error
            code_col = _find_column(df, ["代码", "股票代码"])
            rank_col = _find_column(df, ["当前排名", "排名"])
            if not code_col or not rank_col:
                self._hot_error = "missing_columns"
                return None, self._hot_error
            table: dict[str, int] = {}
            for _, row in df.iterrows():
                code = _norm_code(_cell(row, code_col))
                value = _to_float(_cell(row, rank_col))
                if code and value is not None and 1 <= value <= 100:
                    table[code] = int(value)
            self._hot_table = table
            return table, ""
        except Exception as exc:  # noqa: BLE001
            self._hot_error = type(exc).__name__
            return None, self._hot_error

    def _enrich_hot_rank(self, snapshot: MarketSnapshot) -> None:
        table, error = self._hot_lookup()
        if table is None:
            if error == "empty":
                self._warn(snapshot, "未取到人气榜")
            elif error and error != "missing_columns":
                self._warn(snapshot, f"人气榜失败: {error}")
            return
        rank = table.get(snapshot.entity_code)
        if rank is not None:
            snapshot.hot_rank = rank

    def _comment_lookup(self) -> tuple[dict[str, tuple[float | None, float | None]] | None, str]:
        """千股千评整表只请求一次（5000+ 行、约 7 秒），按代码索引。"""
        if self._comment_table is not None or self._comment_error:
            return self._comment_table, self._comment_error
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_comment_em()
            if df is None or df.empty:
                self._comment_error = "empty"
                return None, self._comment_error
            code_col = _find_column(df, ["代码", "股票代码"])
            if not code_col:
                self._comment_error = "missing_code_column"
                return None, self._comment_error
            table: dict[str, tuple[float | None, float | None]] = {}
            for _, row in df.iterrows():
                code = _norm_code(_cell(row, code_col))
                if not code:
                    continue
                participation = _to_float(_row_value(row, ["机构参与度", "机构参与度(%)"]))
                attention = _to_float(_row_value(row, ["关注指数", "市场关注度", "关注度"]))
                table[code] = (participation, attention)
            self._comment_table = table
            return table, ""
        except Exception as exc:  # noqa: BLE001
            self._comment_error = type(exc).__name__
            return None, self._comment_error

    def _enrich_comment(self, snapshot: MarketSnapshot) -> None:
        # 注意：stock_comment_em 的「目前排名」是全市场综合排名（常为数千名），
        # 与 stock_hot_rank_em 的 1–100 人气榜不是同一口径，不能写进 hot_rank。
        table, error = self._comment_lookup()
        if table is None:
            if error and error != "empty":
                self._warn(snapshot, f"千股千评失败: {error}")
            return
        item = table.get(snapshot.entity_code)
        if not item:
            return
        participation, attention = item
        if participation is not None:
            snapshot.institution_participation = participation / 100.0 if abs(participation) > 1 else participation
        if attention is not None:
            snapshot.attention_index = attention

    def _enrich_limit_up(self, snapshot: MarketSnapshot) -> None:
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_zt_pool_em(date=self.trade_date)
            if df is None or df.empty:
                return
            code_col = _find_column(df, ["代码", "股票代码"])
            if code_col is None:
                return
            hit = None
            for _, row in df.iterrows():
                if _norm_code(_cell(row, code_col)) == snapshot.entity_code:
                    hit = row
                    break
            if hit is not None:
                snapshot.limit_up = True
                streak = _to_float(_row_value(hit, ["连板数", "连板"]))
                if streak is not None:
                    snapshot.limit_up_streak = int(streak)
                else:
                    # 涨停统计形如 "3天2板" 的 "3/2"（days/连板数），取斜杠后的连板数。
                    text = str(_row_value(hit, ["涨停统计", "连板数"]) or "")
                    tail = text.rsplit("/", 1)[-1]
                    digits = "".join(ch for ch in tail if ch.isdigit())
                    snapshot.limit_up_streak = int(digits) if digits else 1
            else:
                snapshot.limit_up = False
                snapshot.limit_up_streak = 0
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"涨停池失败: {type(exc).__name__}")

    def _lhb_lookup(self) -> tuple[dict[str, float] | None, str]:
        """龙虎榜机构买卖统计整表只请求一次；未上榜股票不在表里，不给默认 0。"""
        if self._lhb_table is not None or self._lhb_error:
            return self._lhb_table, self._lhb_error
        try:
            import akshare as ak  # type: ignore

            if not hasattr(ak, "stock_lhb_jgmmtj_em"):
                self._lhb_error = "missing_api"
                return None, self._lhb_error
            end = now_cst()
            start = end - timedelta(days=10)
            df = ak.stock_lhb_jgmmtj_em(
                start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d")
            )
            if df is None or df.empty:
                self._lhb_table = {}
                return self._lhb_table, ""
            code_col = _find_column(df, ["代码", "股票代码"])
            net_col = _find_column(df, ["机构买入净额", "机构净买额", "净买额"])
            amount_col = _find_column(df, ["市场总成交额", "成交额"])
            if not code_col or net_col is None:
                self._lhb_error = "missing_columns"
                return None, self._lhb_error
            # 同一股票同一天可能有多条上榜原因，且同一条统计会被重复列出（如 002197 同一天同金额两条）；
            # 按 (代码, 上榜日期, 净买额, 成交额) 去重后再按股票求净买额/成交额之和。
            date_col = _find_column(df, ["上榜日期", "日期"])
            seen: set[tuple[str, ...]] = set()
            totals: dict[str, tuple[float, float]] = {}
            for _, row in df.iterrows():
                code = _norm_code(_cell(row, code_col))
                if not code:
                    continue
                net = _to_float(_cell(row, net_col))
                if net is None:
                    continue
                amount = _to_float(_cell(row, amount_col)) if amount_col else None
                key = (
                    code,
                    _text(_cell(row, date_col)) if date_col else "",
                    f"{net:.2f}",
                    _text(_cell(row, amount_col)) if amount_col else "",
                )
                if key in seen:
                    continue
                seen.add(key)
                prev_net, prev_amount = totals.get(code, (0.0, 0.0))
                totals[code] = (prev_net + net, prev_amount + (amount if amount and amount > 0 else 0.0))
            table: dict[str, float] = {}
            for code, (net_sum, amount_sum) in totals.items():
                if amount_sum > 0:
                    # 净买额合计 / 成交额合计：多日上榜时按成交额加权，而不是把每日比值直接相加。
                    table[code] = net_sum / amount_sum
            self._lhb_table = table
            return table, ""
        except Exception as exc:  # noqa: BLE001
            self._lhb_error = type(exc).__name__
            return None, self._lhb_error

    def _enrich_lhb(self, snapshot: MarketSnapshot) -> None:
        table, error = self._lhb_lookup()
        if table is None:
            if error and error not in {"missing_api", "missing_columns"}:
                self._warn(snapshot, f"龙虎榜失败: {error}")
            return
        # 未上榜（或上榜但净买/成交额无法计算）保持 None：
        # 不能把“没上龙虎榜”写成 0.0，否则会造出“机构净买 +0.0%”的假行为证据。
        ratio = table.get(snapshot.entity_code)
        if ratio is not None:
            snapshot.lhb_institution_net_ratio = ratio

    def _fetch_margin_table(self, exchange: str, date_text: str) -> dict[str, float]:
        """取某交易所某日的两融明细，返回 代码 -> 融资余额；按 (交易所, 日期) 缓存。"""
        key = (exchange, date_text)
        if key in self._margin_daily:
            return self._margin_daily[key]
        table: dict[str, float] = {}
        try:
            import akshare as ak  # type: ignore

            api_name = _MARGIN_APIS.get(exchange)
            fn = getattr(ak, api_name, None) if api_name else None
            if fn is None:
                self._margin_daily[key] = table
                return table
            df = fn(date=date_text)
            if df is None or df.empty:
                self._margin_daily[key] = table
                return table
            code_col = _find_column(df, ["标的证券代码", "证券代码"])
            bal_col = _find_column(df, ["融资余额"])
            if not code_col or not bal_col:
                self._margin_daily[key] = table
                return table
            for _, row in df.iterrows():
                code = _norm_code(_cell(row, code_col))
                balance = _to_float(_cell(row, bal_col))
                if code and balance is not None:
                    table[code] = balance
        except Exception:  # noqa: BLE001 - 空日期/接口异常由调用方按“该日无数据”处理
            table = {}
        self._margin_daily[key] = table
        return table

    def _margin_sessions(self, exchange: str, anchor: date) -> list[str]:
        """从锚定日起倒序找出最近 6 个有数据的交易日（跳过周末，逐日探测）。"""
        if exchange in self._margin_sessions_cache:
            return self._margin_sessions_cache[exchange]
        dates: list[str] = []
        for offset in range(_MARGIN_MAX_LOOKBACK_DAYS):
            day = anchor - timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            day_text = day.strftime("%Y%m%d")
            table = self._fetch_margin_table(exchange, day_text)
            if table:
                dates.append(day_text)
                if len(dates) >= _MARGIN_REQUIRED_SESSIONS:
                    break
        self._margin_sessions_cache[exchange] = dates
        return dates

    def _enrich_margin(self, snapshot: MarketSnapshot) -> None:
        """融资余额 5 日变化：最近有效交易日余额 / 5 个交易日前余额 - 1。

        数据源按交易所区分（沪市 stock_margin_detail_sse、深市 stock_margin_detail_szse、
        北交所 stock_margin_detail_bse）。仅在两端余额都取到时写入，取不到保持 None。
        """
        code = snapshot.entity_code
        exchange = _margin_exchange(code)
        if not exchange:
            return
        try:
            anchor = _parse_trade_date(self.trade_date) or now_cst().date()
            sessions = self._margin_sessions(exchange, anchor)
            if len(sessions) < _MARGIN_REQUIRED_SESSIONS:
                if not sessions:
                    self._warn(snapshot, "未取到融资余额明细")
                else:
                    self._warn(snapshot, f"融资余额历史不足（仅 {len(sessions)} 个交易日）")
                return
            newest = self._margin_daily.get((exchange, sessions[0]), {})
            oldest = self._margin_daily.get((exchange, sessions[-1]), {})
            end = newest.get(code)
            start = oldest.get(code)
            if end is None or start is None or start <= 0:
                # 该股票不是两融标的，或期间停牌/缺数据：不伪造 0。
                return
            snapshot.margin_change_5d = end / start - 1.0
        except Exception as exc:  # noqa: BLE001
            self._warn(snapshot, f"融资余额失败: {type(exc).__name__}")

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
