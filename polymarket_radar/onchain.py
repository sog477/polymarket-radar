"""Read-only on-chain data access: Polygon JSON-RPC (rotating public nodes), Relay and Tron.

Only public, keyless endpoints are used. Every helper is read-only: no signing, no
transactions. Money amounts are decoded to str (Decimal string) at this boundary so
the results stay JSON-serialisable.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Any

RPC_URLS = (
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon.drpc.org",
    "https://1rpc.io/matic",
)
RELAY_API = "https://api.relay.link"
TRONGRID_API = "https://api.trongrid.io"
TRONSCAN_API = "https://apilist.tronscanapi.com"

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_ADDRESS = "0x" + "0" * 40

# Polygon contracts observed in both cases (all ERC-20 / USDC variants use 6 decimals).
PUSD = "0xc011a7e12a19f7b1f670d46f03b03f3342e82dfb"
USDC_E = "0x2791bca1f2de4661ed88a30c99a7a9449aa84174"
USDC = "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359"
USDT = "0xc2132d05d31c914a87c6611c10748aeb04b58e8f"
EXCHANGE = "0xe111180000d2663c0091e4f400237545b87b996b"
VAULT = "0xc417fd8e9661c0d2120b64a04bb3278c17e99db1"
RELAY_SOLVER = "0xf70da97812cb96acdf810712aa562db8dfa3dbef"

TOKENS: dict[str, tuple[str, int]] = {
    PUSD: ("pUSD", 6),
    USDC_E: ("USDC.e", 6),
    USDC: ("USDC", 6),
    USDT: ("USDT", 6),
}
STABLES = (USDC_E, USDC, USDT)

LABELS: dict[str, str] = {
    ZERO_ADDRESS: "零地址（铸造）",
    PUSD: "pUSD 合约",
    EXCHANGE: "Polymarket 交易所合约",
    VAULT: "Polymarket 抵押金库",
    RELAY_SOLVER: "Relay 跨链求解器",
    USDC_E: "USDC.e 合约",
    USDC: "USDC 合约",
    USDT: "USDT 合约",
}


def label(address: str | None) -> str:
    if not address:
        return ""
    lowered = address.lower()
    return LABELS.get(lowered, address)


class OnchainError(RuntimeError):
    pass


def _topic_address(topic: str) -> str:
    return "0x" + topic[-40:].lower()


def _address_topic(address: str) -> str:
    return "0x" + "0" * 24 + address.lower().removeprefix("0x")


def proxy_kind(code_hex: str | None) -> str:
    code = (code_hex or "").lower().removeprefix("0x")
    if not code:
        return "eoa"
    if code.startswith("363d3d373d3d363d"):
        return "minimal_proxy"
    return "contract"


def extract_signer(code_hex: str | None) -> str | None:
    """Signer EOA embedded in a Polymarket minimal proxy runtime bytecode.

    Both case wallets share this layout: EIP-1167-style runtime starting with
    ``363d3d373d3d363d`` followed by a 32-byte word and the signer address as the
    final 20 bytes. This is a bytecode heuristic, cross-checked in both cases
    against the addresses the source articles name as the signer EOA.
    """
    if proxy_kind(code_hex) != "minimal_proxy":
        return None
    code = (code_hex or "").lower().removeprefix("0x")
    if len(code) < 84:
        return None
    candidate = "0x" + code[-40:]
    if set(candidate[2:]) == {"0"}:
        return None
    return candidate


def decode_transfer(log: dict[str, Any]) -> dict[str, Any] | None:
    topics = log.get("topics") or []
    if len(topics) < 3 or str(topics[0]).lower() != TRANSFER_TOPIC:
        return None
    token = str(log.get("address") or "").lower()
    meta = TOKENS.get(token)
    if not meta:
        return None
    try:
        raw = int(str(log.get("data") or "0x0"), 16)
        block_number = int(str(log["blockNumber"]), 16)
    except (TypeError, ValueError):
        return None
    return {
        "token": meta[0],
        "token_address": token,
        "from": _topic_address(str(topics[1])),
        "to": _topic_address(str(topics[2])),
        "amount": str(Decimal(raw) / (Decimal(10) ** meta[1])),
        "tx_hash": str(log.get("transactionHash") or "").lower(),
        "block_number": block_number,
        "log_index": int(str(log.get("logIndex") or "0x0"), 16),
    }


class PolygonRPC:
    """JSON-RPC over a rotated list of public Polygon endpoints."""

    def __init__(
        self,
        urls: tuple[str, ...] | list[str] = RPC_URLS,
        *,
        timeout: float = 30.0,
        retries: int = 1,
        pause: float = 0.2,
    ):
        if not urls:
            raise ValueError("at least one RPC url is required")
        self.urls = list(urls)
        self.timeout = timeout
        self.retries = retries
        self.pause = pause
        self._next = 0

    def _post(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "polymarket-radar/0.2"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def call(self, method: str, params: list[Any]) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            for offset in range(len(self.urls)):
                index = (self._next + offset) % len(self.urls)
                url = self.urls[index]
                try:
                    payload = self._post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                    if "error" in payload:
                        raise OnchainError(str(payload["error"])[:300])
                    self._next = index  # stick with the endpoint that last worked
                    return payload.get("result")
                except OnchainError as exc:
                    last_error = exc
                except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
                    last_error = exc
            if attempt < self.retries:
                time.sleep(self.pause * 2**attempt)
        raise OnchainError(f"Polygon RPC {method} failed on all endpoints: {last_error}")

    def block_number(self) -> int:
        return int(self.call("eth_blockNumber", []), 16)

    def code(self, address: str) -> str:
        return str(self.call("eth_getCode", [address, "latest"]) or "0x")

    def balance(self, address: str) -> int:
        return int(self.call("eth_getBalance", [address, "latest"]), 16)

    def tx_count(self, address: str) -> int:
        return int(self.call("eth_getTransactionCount", [address, "latest"]), 16)

    def get_logs(
        self,
        *,
        address: str | list[str] | None,
        from_block: int,
        to_block: int,
        topics: list[Any] | None = None,
        chunk: int = 5000,
    ) -> list[dict[str, Any]]:
        """eth_getLogs over ``[from_block, to_block]`` with adaptive chunking.

        Public endpoints disagree on the maximum block range (publicnode accepts
        10,000, drpc/1rpc less), so a range the rotated endpoint refuses is halved
        and retried instead of failing the whole scan.
        """
        if from_block > to_block:
            return []
        logs: list[dict[str, Any]] = []
        size = max(1, int(chunk))
        start = from_block
        while start <= to_block:
            end = min(start + size - 1, to_block)
            flt: dict[str, Any] = {"fromBlock": hex(start), "toBlock": hex(end)}
            if address:
                flt["address"] = address
            if topics:
                flt["topics"] = topics
            try:
                part = self.call("eth_getLogs", [flt]) or []
            except OnchainError:
                if size <= 500:
                    raise
                size = max(500, size // 2)
                continue
            logs.extend(part)
            start = end + 1
        return logs

    def get_transaction(self, tx_hash: str) -> dict[str, Any] | None:
        return self.call("eth_getTransactionByHash", [tx_hash])

    def get_receipt(self, tx_hash: str) -> dict[str, Any] | None:
        return self.call("eth_getTransactionReceipt", [tx_hash])

    def get_block(self, block_number: int) -> dict[str, Any] | None:
        return self.call("eth_getBlockByNumber", [hex(block_number), False])

    def block_timestamp(self, block_number: int) -> int | None:
        block = self.get_block(block_number)
        if not block or "timestamp" not in block:
            return None
        return int(block["timestamp"], 16)


class RelayClient:
    """Relay (cross-chain intents) status lookup. Keyless public endpoint."""

    def __init__(self, base: str = RELAY_API, *, timeout: float = 20.0):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def status(self, request_id: str) -> dict[str, Any]:
        url = f"{self.base}/intents/status/v3?{urllib.parse.urlencode({'requestId': request_id})}"
        request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "polymarket-radar/0.2"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise OnchainError(f"Relay status failed for {request_id}: {exc}") from exc
        return normalize_relay_status(request_id, payload)


def normalize_relay_status(request_id: str, payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        payload = payload["data"]
    elif isinstance(payload, dict) and isinstance(payload.get("requests"), list) and payload["requests"]:
        payload = payload["requests"][0]
    elif isinstance(payload, list) and payload:
        payload = payload[0]
    if not isinstance(payload, dict):
        payload = {}
    quote = payload.get("quoteDetails") if isinstance(payload.get("quoteDetails"), dict) else {}
    result = {
        "request_id": request_id,
        "status": payload.get("status"),
        "origin_chain_id": payload.get("originChainId"),
        "destination_chain_id": payload.get("destinationChainId"),
        "in_tx_hashes": [str(x).lower() for x in (payload.get("inTxHashes") or [])],
        "tx_hashes": [str(x).lower() for x in (payload.get("txHashes") or [])],
        "quote_created_at_ms": payload.get("quoteCreatedAt"),
        "updated_at_ms": payload.get("updatedAt"),
        "recipient": payload.get("recipient") or payload.get("txHashesRecipient") or quote.get("recipient"),
        "currency_in": (payload.get("currencyIn") or {}).get("currency", {}).get("symbol")
        if isinstance(payload.get("currencyIn"), dict) else None,
        "currency_out": (payload.get("currencyOut") or {}).get("currency", {}).get("symbol")
        if isinstance(payload.get("currencyOut"), dict) else None,
    }
    return result


class TronGridClient:
    """TronGrid TRC-20 account transfers (public, keyless with rate limits)."""

    def __init__(self, base: str = TRONGRID_API, *, timeout: float = 25.0, retries: int = 3, pause: float = 1.5):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.pause = pause

    def _get(self, url: str, what: str) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "polymarket-radar/0.2"})
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.load(response)
                if not isinstance(payload, dict):
                    raise OnchainError(f"Unexpected TronGrid response for {what}")
                return payload
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code != 429 and exc.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_error = exc
            if attempt < self.retries:
                time.sleep(self.pause * (attempt + 1))
        raise OnchainError(f"TronGrid {what} failed: {last_error}")

    def transfers(
        self,
        address: str,
        *,
        min_ts: int | None = None,
        max_ts: int | None = None,
        limit: int = 200,
        max_pages: int = 4,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": str(limit), "only_to": "false", "only_from": "false"}
        if min_ts is not None:
            params["min_timestamp"] = str(int(min_ts) * 1000)
        if max_ts is not None:
            params["max_timestamp"] = str(int(max_ts) * 1000)
        rows: list[dict[str, Any]] = []
        fingerprint: str | None = None
        for _ in range(max_pages):
            query = dict(params)
            if fingerprint:
                query["fingerprint"] = fingerprint
            url = f"{self.base}/v1/accounts/{address}/transactions/trc20?{urllib.parse.urlencode(query)}"
            payload = self._get(url, f"transfers for {address}")
            if not isinstance(payload.get("data"), list):
                raise OnchainError(f"Unexpected TronGrid response for {address}")
            rows.extend(payload["data"])
            fingerprint = (payload.get("meta") or {}).get("fingerprint")
            if not fingerprint or len(payload["data"]) < limit:
                break
            if self.pause:
                time.sleep(self.pause)
        return [normalize_tron_transfer(row) for row in rows]


def normalize_tron_transfer(row: dict[str, Any]) -> dict[str, Any]:
    info = row.get("token_info") if isinstance(row.get("token_info"), dict) else {}
    decimals = int(info.get("decimals") or 6)
    raw = row.get("value")
    try:
        amount = str(Decimal(str(raw)) / (Decimal(10) ** decimals))
    except Exception:  # noqa: BLE001 - malformed upstream row
        amount = "0"
    return {
        "txid": str(row.get("transaction_id") or "").lower(),
        "timestamp": int(row.get("block_timestamp") or 0) // 1000,
        "from": str(row.get("from") or ""),
        "to": str(row.get("to") or ""),
        "amount": amount,
        "symbol": str(info.get("symbol") or ""),
        "token_address": str(info.get("address") or ""),
        "decimals": decimals,
    }


class TronscanClient:
    """Tronscan transaction-info: resolves a Tron tx hash to owner and TRC-20 transfers."""

    def __init__(self, base: str = TRONSCAN_API, *, timeout: float = 25.0):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def transaction(self, tx_hash: str) -> dict[str, Any]:
        url = f"{self.base}/api/transaction-info?{urllib.parse.urlencode({'hash': tx_hash})}"
        request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "polymarket-radar/0.2"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise OnchainError(f"Tronscan lookup failed for {tx_hash}: {exc}") from exc
        if not isinstance(payload, dict) or not payload.get("hash"):
            raise OnchainError(f"Tronscan has no transaction {tx_hash}")
        return normalize_tronscan_tx(payload)


def normalize_tronscan_tx(payload: dict[str, Any]) -> dict[str, Any]:
    transfers: list[dict[str, Any]] = []
    raw_list = payload.get("trc20TransferInfo")
    if not isinstance(raw_list, list):
        single = payload.get("tokenTransferInfo")
        raw_list = [single] if isinstance(single, dict) else []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        decimals = int(item.get("decimals") or 6)
        try:
            amount = str(Decimal(str(item.get("amount_str") or "0")) / (Decimal(10) ** decimals))
        except Exception:  # noqa: BLE001
            amount = "0"
        transfers.append(
            {
                "from": str(item.get("from_address") or ""),
                "to": str(item.get("to_address") or ""),
                "amount": amount,
                "symbol": str(item.get("symbol") or ""),
                "token_address": str(item.get("contract_address") or ""),
            }
        )
    return {
        "txid": str(payload.get("hash") or "").lower(),
        "timestamp": int(payload.get("timestamp") or 0) // 1000,
        "owner": str(payload.get("ownerAddress") or ""),
        "contract_type": payload.get("contractType"),
        "confirmed": bool(payload.get("confirmed")),
        "reverted": bool(payload.get("revert")),
        "transfers": transfers,
    }


class OnchainTracer:
    """High-level read-only queries used by the funding tracer and case builders."""

    def __init__(self, rpc: PolygonRPC | None = None, *, pause: float = 0.0):
        self.rpc = rpc or PolygonRPC()
        self.pause = pause
        self._ts_cache: dict[int, int] = {}

    def block_timestamp(self, block_number: int) -> int | None:
        if block_number not in self._ts_cache:
            ts = self.rpc.block_timestamp(block_number)
            if ts is None:
                return None
            self._ts_cache[block_number] = ts
        return self._ts_cache[block_number]

    def inspect_wallet(self, wallet: str) -> dict[str, Any]:
        wallet = wallet.lower()
        code = self.rpc.code(wallet)
        kind = proxy_kind(code)
        signer = extract_signer(code)
        result: dict[str, Any] = {
            "wallet": wallet,
            "code_len": len(code.removeprefix("0x")) // 2,
            "kind": kind,
            "signer": signer,
            "signer_tx_count": None,
            "signer_balance_wei": None,
            "signer_has_code": None,
            "pusd_balance": None,
        }
        if signer:
            result["signer_tx_count"] = self.rpc.tx_count(signer)
            result["signer_balance_wei"] = self.rpc.balance(signer)
            result["signer_has_code"] = bool(self.rpc.code(signer).removeprefix("0x"))
        return result

    def erc20_transfers(
        self,
        *,
        tokens: tuple[str, ...] | list[str],
        from_block: int,
        to_block: int,
        sender: str | None = None,
        recipient: str | None = None,
        chunk: int = 5000,
    ) -> list[dict[str, Any]]:
        topics: list[Any] = [TRANSFER_TOPIC]
        if sender:
            topics.append(_address_topic(sender))
        elif recipient:
            topics.append(None)
        if recipient:
            topics.append(_address_topic(recipient))
        logs = self.rpc.get_logs(
            address=list(tokens), from_block=from_block, to_block=to_block, topics=topics, chunk=chunk
        )
        decoded = [row for row in (decode_transfer(log) for log in logs) if row]
        decoded.sort(key=lambda row: (row["block_number"], row["log_index"]))
        return decoded

    def pusd_inflows(self, wallet: str, from_block: int, to_block: int) -> list[dict[str, Any]]:
        return self.erc20_transfers(tokens=(PUSD,), from_block=from_block, to_block=to_block, recipient=wallet)

    def pusd_outflows(self, wallet: str, from_block: int, to_block: int) -> list[dict[str, Any]]:
        return self.erc20_transfers(tokens=(PUSD,), from_block=from_block, to_block=to_block, sender=wallet)

    def pusd_balance(self, wallet: str) -> Decimal:
        data = "0x70a08231" + "0" * 24 + wallet.lower().removeprefix("0x")
        raw = self.rpc.call("eth_call", [{"to": PUSD, "data": data}, "latest"]) or "0x0"
        return Decimal(int(raw, 16)) / Decimal(10**6)

    def stablecoin_transfers_for(self, address: str, from_block: int, to_block: int) -> list[dict[str, Any]]:
        """All USDC.e/USDC/USDT transfers where ``address`` is sender or recipient."""
        incoming = self.erc20_transfers(
            tokens=STABLES, from_block=from_block, to_block=to_block, recipient=address
        )
        outgoing = self.erc20_transfers(
            tokens=STABLES, from_block=from_block, to_block=to_block, sender=address
        )
        seen: dict[tuple[str, int], dict[str, Any]] = {}
        for row in incoming + outgoing:
            seen[(row["tx_hash"], row["log_index"])] = row
        return sorted(seen.values(), key=lambda row: (row["block_number"], row["log_index"]))
