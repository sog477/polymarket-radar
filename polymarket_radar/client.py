"""Public Polymarket clients (Data API v2, Gamma, CLOB); no key and no trading."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .models import Market, OrderBook, PricePoint, Trade

DATA_API = "https://data-api.polymarket.com/v2"
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"


class DataSourceError(RuntimeError):
    pass


@dataclass(slots=True)
class TradeBatch:
    trades: list[Trade]
    pages: int
    complete: bool


class PolymarketClient:
    def __init__(
        self,
        timeout: float = 30.0,
        retries: int = 3,
        pause: float = 0.05,
        data_api: str = DATA_API,
        gamma_api: str = GAMMA_API,
        clob_api: str = CLOB_API,
    ):
        self.timeout = timeout
        self.retries = retries
        self.pause = pause
        self.data_api = data_api.rstrip("/")
        self.gamma_api = gamma_api.rstrip("/")
        self.clob_api = clob_api.rstrip("/")

    def _get(self, url: str, *, what: str = "Polymarket") -> Any:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(
                url,
                headers={"Accept": "application/json", "User-Agent": "polymarket-radar/0.2"},
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                body = exc.read().decode(errors="replace")[:500]
                last_error = DataSourceError(f"HTTP {exc.code}: {body}")
                # 403 is occasionally a transient edge response; other 4xx are caller errors.
                if exc.code not in {403, 429, 500, 502, 503, 504}:
                    break
                retry_after = exc.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else 0.5 * 2**attempt
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                delay = 0.5 * 2**attempt
            if attempt < self.retries:
                time.sleep(delay)
        raise DataSourceError(f"{what} request failed: {url}\n{last_error}") from last_error

    # ------------------------------------------------------------------ Data API v2
    def trades(
        self,
        *,
        wallet: str | None = None,
        condition: str | None = None,
        max_pages: int = 100,
        page_size: int = 1000,
    ) -> TradeBatch:
        if max_pages < 1 or not 1 <= page_size <= 1000:
            raise ValueError("max_pages must be >= 1 and page_size must be 1..1000")
        params: dict[str, Any] = {
            "taker_only": "false",  # The four NVIDIA accumulation fills require maker rows.
            "filter_type": "CASH",
            "filter_amount": "0.01",
            "limit": str(page_size),
        }
        if wallet:
            params.update(user=wallet, start="1")  # Full history for age/concentration.
        if condition:
            params["condition"] = condition
        base = f"{self.data_api}/trades?{urllib.parse.urlencode(params)}"
        url = base
        found: dict[str, Trade] = {}
        seen_cursors: set[str] = set()
        pages = 0
        complete = False
        for _ in range(max_pages):
            payload = self._get(url)
            rows = payload.get("data")
            if not isinstance(rows, list):
                raise DataSourceError("Unexpected Data API response: data is not a list")
            pages += 1
            for row in rows:
                trade = Trade.from_api(row)
                found[trade.key] = trade
            pagination = payload.get("pagination") or {}
            cursor = pagination.get("next_cursor")
            if pagination.get("has_more") is False:
                complete = True
                break
            if not rows or not cursor or str(cursor) in seen_cursors:
                break  # Missing or cyclic cursor must not certify complete history.
            seen_cursors.add(str(cursor))
            url = base + "&cursor=" + urllib.parse.quote(str(cursor), safe="")
            if self.pause:
                time.sleep(self.pause)
        trades = sorted(found.values(), key=lambda t: (t.timestamp, t.transaction_hash, t.key))
        return TradeBatch(trades=trades, pages=pages, complete=complete)

    def _paged_data(self, base: str, *, max_pages: int, page_size: int, what: str) -> tuple[list[dict[str, Any]], bool]:
        url = f"{base}&limit={page_size}"
        rows: list[dict[str, Any]] = []
        complete = False
        for _ in range(max_pages):
            payload = self._get(url)
            chunk = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(chunk, list):
                raise DataSourceError(f"Unexpected {what} response: data is not a list")
            rows.extend(chunk)
            pagination = payload.get("pagination") or {}
            cursor = pagination.get("next_cursor")
            if not pagination.get("has_more") or not chunk:
                complete = True
                break
            if cursor:
                url = f"{base}&limit={page_size}&cursor={urllib.parse.quote(str(cursor), safe='')}"
            else:
                offset = int(pagination.get("offset") or len(rows))
                url = f"{base}&limit={page_size}&offset={offset}"
            if self.pause:
                time.sleep(self.pause)
        return rows, complete

    def activity(self, wallet: str, *, max_pages: int = 10, page_size: int = 1000) -> tuple[list[dict[str, Any]], bool]:
        """All activity rows (TRADE / REDEEM / YIELD / REWARD / MAKER_REBATE)."""
        base = f"{self.data_api}/activity?{urllib.parse.urlencode({'user': wallet})}"
        return self._paged_data(base, max_pages=max_pages, page_size=page_size, what="activity")

    def positions(self, wallet: str, *, max_pages: int = 10, page_size: int = 500) -> tuple[list[dict[str, Any]], bool]:
        base = f"{self.data_api}/positions?{urllib.parse.urlencode({'user': wallet})}"
        return self._paged_data(base, max_pages=max_pages, page_size=page_size, what="positions")

    def value(self, wallet: str) -> Decimal:
        payload = self._get(f"{self.data_api}/value?{urllib.parse.urlencode({'user': wallet})}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or "value" not in data:
            raise DataSourceError(f"Unexpected value response for {wallet}")
        return Decimal(str(data["value"]))

    def prices_history(
        self,
        token_id: str,
        *,
        start: int | None = None,
        end: int | None = None,
        interval: str | None = None,
        bucket_seconds: int = 300,
        max_pages: int = 20,
    ) -> list[PricePoint]:
        """Data API v2 price history. CLOB /prices-history is retired (HTTP 410).

        Note: ``interval=1m`` means one MONTH in this API, not one minute.
        """
        if start is None and end is None and interval is None:
            raise ValueError("prices_history needs start/end or interval")
        params: dict[str, Any] = {"token_id": token_id, "bucket_seconds": str(bucket_seconds)}
        if start is not None:
            params["start"] = str(int(start))
        if end is not None:
            params["end"] = str(int(end))
        if interval is not None:
            params["interval"] = interval
        base = f"{self.data_api}/prices-history?{urllib.parse.urlencode(params)}"
        url = base
        points: dict[int, PricePoint] = {}
        for _ in range(max_pages):
            payload = self._get(url)
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise DataSourceError("Unexpected prices-history response: data is not a list")
            for row in rows:
                ts = int(row["timestamp"])
                points[ts] = PricePoint(
                    timestamp=ts,
                    price=Decimal(str(row["price"])),
                    resolution_seconds=int(row.get("resolution_seconds") or bucket_seconds),
                )
            pagination = payload.get("pagination") or {}
            cursor = pagination.get("next_cursor")
            if not pagination.get("has_more") or not cursor or not rows:
                break
            url = base + "&cursor=" + urllib.parse.quote(str(cursor), safe="")
            if self.pause:
                time.sleep(self.pause)
        return [points[ts] for ts in sorted(points)]

    # ------------------------------------------------------------------ Gamma
    def market_by_condition(self, condition_id: str) -> Market:
        # Resolved markets (e.g. the NVIDIA market) are only returned with closed=true.
        for params in ({"condition_ids": condition_id}, {"condition_ids": condition_id, "closed": "true"}):
            payload = self._get(f"{self.gamma_api}/markets?{urllib.parse.urlencode(params)}")
            if not isinstance(payload, list) or not payload:
                continue
            exact = next(
                (m for m in payload if str(m.get("conditionId") or "").lower() == condition_id.lower()),
                None,
            )
            if exact:
                return Market.from_gamma(exact)
        raise DataSourceError(f"Market not found: {condition_id}")

    def market_by_slug(self, slug: str) -> Market:
        # The open UMA market needs no closed filter; the resolved NVIDIA market does.
        last_error: Exception | None = None
        for params in ({"slug": slug}, {"slug": slug, "closed": "true"}):
            try:
                payload = self._get(f"{self.gamma_api}/markets?{urllib.parse.urlencode(params)}")
            except DataSourceError as exc:
                last_error = exc
                continue
            if isinstance(payload, list):
                exact = next((m for m in payload if m.get("slug") == slug and m.get("conditionId")), None)
                if exact:
                    return Market.from_gamma(exact)
        raise DataSourceError(f"Market not found: {slug} ({last_error or 'empty response'})")

    def market_condition(self, slug: str) -> str:
        # closed=true is necessary for old/resolved markets such as NVIDIA.
        url = f"{self.gamma_api}/markets?{urllib.parse.urlencode({'slug': slug, 'closed': 'true'})}"
        payload = self._get(url)
        if not isinstance(payload, list) or not payload:
            raise DataSourceError(f"Market not found: {slug}")
        exact = next((m for m in payload if m.get("slug") == slug), None)
        if not exact or not exact.get("conditionId"):
            raise DataSourceError(f"Market has no condition ID: {slug}")
        return str(exact["conditionId"]).lower()

    def event_by_slug(self, slug: str) -> dict[str, Any]:
        payload = self._get(f"{self.gamma_api}/events?{urllib.parse.urlencode({'slug': slug})}")
        if not isinstance(payload, list) or not payload:
            raise DataSourceError(f"Event not found: {slug}")
        return payload[0]

    def disputed_markets(self, *, max_pages: int = 4, page_size: int = 50) -> list[Market]:
        """Open markets whose UMA resolution is disputed (the UMA-case hunting ground)."""
        rows: list[dict[str, Any]] = []
        offset = 0
        for _ in range(max_pages):
            params = {
                "closed": "false",
                "uma_resolution_status": "disputed",
                "limit": str(page_size),
                "offset": str(offset),
            }
            payload = self._get(f"{self.gamma_api}/markets?{urllib.parse.urlencode(params)}")
            if not isinstance(payload, list):
                raise DataSourceError("Unexpected disputed-markets response")
            rows.extend(payload)
            if len(payload) < page_size:
                break
            offset += page_size
            if self.pause:
                time.sleep(self.pause)
        seen: dict[str, Market] = {}
        for row in rows:
            market = Market.from_gamma(row)
            if market.condition_id and (market.uma_status or "").lower() == "disputed":
                seen[market.condition_id] = market
        return list(seen.values())

    # ------------------------------------------------------------------ CLOB
    def book(self, token_id: str) -> OrderBook:
        payload = self._get(f"{self.clob_api}/book?{urllib.parse.urlencode({'token_id': token_id})}", what="CLOB")
        if not isinstance(payload, dict) or "bids" not in payload or "asks" not in payload:
            raise DataSourceError(f"Unexpected order book response for {token_id}")
        return OrderBook.from_clob(payload)

    def midpoint(self, token_id: str) -> Decimal:
        payload = self._get(f"{self.clob_api}/midpoint?{urllib.parse.urlencode({'token_id': token_id})}", what="CLOB")
        if not isinstance(payload, dict) or "mid" not in payload:
            raise DataSourceError(f"Unexpected midpoint response for {token_id}")
        return Decimal(str(payload["mid"]))
