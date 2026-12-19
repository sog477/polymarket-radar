"""UMA voting data (Goldsky public subgraph) for disputed-resolution context.

The subgraph only exposes the final tally of a voting round ("revealedVotes.time"
equals the request time), so vote tallies over time cannot be reconstructed from
it; live snapshots (such as an article's "80.94% YES") are recorded as external
facts instead.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from decimal import Decimal
from typing import Any

SUBGRAPH_URL = (
    "https://api.goldsky.com/api/public/project_clus2fndawbcc01w31192938i"
    "/subgraphs/mainnet-voting-v2/0.1.1/gn"
)

PRICE_REQUEST_QUERY = """
query PriceRequest($id: String!) {
  priceRequest(id: $id) {
    id
    time
    ancillaryData
    isResolved
    price
    resolutionTimestamp
    latestRound {
      roundId
      lastRevealTime
      votersAmount
      totalVotesRevealed
      totalTokensCommitted
      groups { id price totalVoteAmount votersAmount won }
    }
  }
}
"""


class UmaError(RuntimeError):
    pass


def _post(url: str, query: str, variables: dict[str, Any], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "polymarket-radar/0.2"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise UmaError(f"UMA subgraph request failed: {exc}") from exc


def _is_yes_price(price: str) -> bool:
    return str(price) == "1000000000000000000"


def _is_no_price(price: str) -> bool:
    return str(price) in {"0", "-0"}


def normalize_price_request(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not raw:
        return None
    round_ = raw.get("latestRound") or {}
    revealed = Decimal(str(round_.get("totalVotesRevealed") or "0"))
    committed = Decimal(str(round_.get("totalTokensCommitted") or "0"))
    groups_raw = round_.get("groups") or []
    groups: list[dict[str, Any]] = []
    for group in groups_raw:
        amount = Decimal(str(group.get("totalVoteAmount") or "0"))
        price = str(group.get("price"))
        if _is_yes_price(price):
            label = "YES"
        elif _is_no_price(price):
            label = "NO"
        elif price.startswith("-"):
            # UMA "too early"/custom negative price, named "Early request" in the UMA UI.
            label = "Early request / 负价选项"
        else:
            label = f"price={price[:24]}"
        groups.append({
            "label": label,
            "price": price,
            "vote_amount": float(amount),
            "vote_pct": float(amount / revealed * 100) if revealed else None,
            "voters": int(group.get("votersAmount") or 0),
            "won": bool(group.get("won")),
        })
    groups.sort(key=lambda g: g["vote_amount"], reverse=True)
    yes = next((g for g in groups if g["label"] == "YES"), None)
    return {
        "id": raw.get("id"),
        "request_time": int(raw["time"]) if raw.get("time") is not None else None,
        "is_resolved": bool(raw.get("isResolved")),
        "resolved_price": str(raw.get("price")),
        "resolution_timestamp": int(raw["resolutionTimestamp"]) if raw.get("resolutionTimestamp") else None,
        "round_id": round_.get("roundId"),
        "last_reveal_time": int(round_["lastRevealTime"]) if round_.get("lastRevealTime") else None,
        "voters": int(round_.get("votersAmount") or 0),
        "total_votes_revealed": float(revealed),
        "total_tokens_committed": float(committed),
        "committed_not_revealed": float(committed - revealed),
        "yes_pct": yes["vote_pct"] if yes else None,
        "yes_won": bool(yes["won"]) if yes else None,
        "groups": groups,
        "ancillary_data": raw.get("ancillaryData"),
    }


def fetch_price_request(
    request_id: str,
    *,
    url: str = SUBGRAPH_URL,
    timeout: float = 30.0,
) -> dict[str, Any]:
    payload = _post(url, PRICE_REQUEST_QUERY, {"id": request_id}, timeout)
    if payload.get("errors"):
        raise UmaError(f"UMA subgraph error: {payload['errors'][0].get('message')}")
    normalized = normalize_price_request((payload.get("data") or {}).get("priceRequest"))
    if normalized is None:
        raise UmaError(f"UMA price request not found: {request_id}")
    normalized["source"] = "UMA Voting v2 subgraph (Goldsky), final round tally"
    return normalized


def request_id_from_vote_url(url: str) -> str:
    marker = "vote="
    if marker not in url:
        raise ValueError("not a UMA vote URL")
    return url.split(marker, 1)[1].split("&", 1)[0]
