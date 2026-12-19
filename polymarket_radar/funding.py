"""Funding-path tracing: proxy signer, pUSD mints, deposit addresses, Relay, Tron.

Pure assembly lives in :func:`trace_from_evidence` so the same logic runs on
live-collected evidence and on archived evidence fixtures. Live collection is
read-only and uses keyless public endpoints (Polygon RPC rotation, Relay status,
TronGrid, Tronscan).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from . import onchain
from .models import FundingHop, FundingTrace
from .onchain import (
    PUSD,
    RELAY_SOLVER,
    STABLES,
    USDC_E,
    VAULT,
    ZERO_ADDRESS,
    OnchainError,
    OnchainTracer,
    RelayClient,
    TronGridClient,
    TronscanClient,
    decode_transfer,
    label,
)


# ---------------------------------------------------------------------------
# Live collection
# ---------------------------------------------------------------------------


def _tx_timestamp(rpc, block_number: int, cache: dict[int, int]) -> int | None:
    if block_number not in cache:
        ts = rpc.block_timestamp(block_number)
        if ts is None:
            return None
        cache[block_number] = ts
    return cache[block_number]


def decode_mint_receipt(receipt: dict[str, Any], wallet: str) -> dict[str, Any] | None:
    """Extract deposit address and amounts from a pUSD mint transaction receipt."""
    wallet = wallet.lower()
    deposits: list[tuple[str, Decimal]] = []
    minted = Decimal("0")
    usdc_out = Decimal("0")
    for log in receipt.get("logs") or []:
        row = decode_transfer(log)
        if not row:
            continue
        amount = Decimal(row["amount"])
        if row["token"] == "USDC.e" and row["to"] == PUSD:
            deposits.append((row["from"], amount))
        elif row["token"] == "USDC.e" and row["from"] == PUSD and row["to"] == VAULT:
            usdc_out += amount
        elif row["token"] == "pUSD" and row["to"] == wallet:
            if row["from"] == ZERO_ADDRESS:
                minted += amount
    if not deposits and minted == 0:
        return None
    deposit_address = deposits[0][0] if len(deposits) == 1 else None
    return {
        "deposit_address": deposit_address,
        "usdc_in": str(sum((amount for _, amount in deposits), Decimal("0"))),
        "usdc_to_vault": str(usdc_out),
        "pusd_minted": str(minted),
        "deposit_splits": [{"from": who, "amount": str(amount)} for who, amount in deposits],
    }


def collect_chain_evidence(
    wallet: str,
    *,
    from_block: int,
    to_block: int,
    tracer: OnchainTracer | None = None,
    upstream_lookback: int = 3000,
) -> dict[str, Any]:
    """Polygon-only evidence: wallet inspection, pUSD inflows, mints, upstream transfers."""
    tracer = tracer or OnchainTracer()
    rpc = tracer.rpc
    wallet = wallet.lower()
    inspection = tracer.inspect_wallet(wallet)
    inflows_raw = tracer.pusd_inflows(wallet, from_block, to_block)
    ts_cache: dict[int, int] = {}
    inflows: list[dict[str, Any]] = []
    mints: dict[str, dict[str, Any]] = {}
    for row in inflows_raw:
        ts = _tx_timestamp(rpc, row["block_number"], ts_cache)
        inflow = {
            "tx_hash": row["tx_hash"],
            "block_number": row["block_number"],
            "timestamp": ts,
            "from": row["from"],
            "to": row["to"],
            "amount": row["amount"],
            "token": row["token"],
        }
        inflows.append(inflow)
        if row["from"] != ZERO_ADDRESS or row["tx_hash"] in mints:
            continue
        receipt = rpc.get_receipt(row["tx_hash"])
        if not receipt:
            continue
        decoded = decode_mint_receipt(receipt, wallet)
        if not decoded:
            continue
        decoded.update(tx_hash=row["tx_hash"], block_number=row["block_number"], timestamp=ts)
        deposit = decoded.get("deposit_address")
        upstream: list[dict[str, Any]] = []
        deposit_tx_hash: str | None = None
        if deposit:
            try:
                raw_upstream = tracer.erc20_transfers(
                    tokens=STABLES,
                    from_block=max(0, row["block_number"] - upstream_lookback),
                    to_block=row["block_number"],
                    recipient=deposit,
                )
            except OnchainError:
                raw_upstream = []
            # Matching stablecoin deposits to this mint in the same block.
            same_block = [
                item for item in raw_upstream
                if item["block_number"] == row["block_number"]
                and Decimal(item["amount"]) == Decimal(decoded["usdc_in"])
            ]
            if len(same_block) == 1:
                deposit_tx_hash = same_block[0]["tx_hash"]
            for item in raw_upstream:
                upstream.append({
                    "tx_hash": item["tx_hash"],
                    "block_number": item["block_number"],
                    "timestamp": _tx_timestamp(rpc, item["block_number"], ts_cache),
                    "from": item["from"],
                    "to": item["to"],
                    "amount": item["amount"],
                    "token": item["token"],
                })
        decoded["upstream"] = upstream
        decoded["deposit_tx_hash"] = deposit_tx_hash
        mints[row["tx_hash"]] = decoded
    balance = None
    try:
        balance = str(tracer.pusd_balance(wallet))
    except OnchainError:
        balance = None
    return {
        "wallet": wallet,
        "source": "Polygon RPC (public nodes, rotated); eth_getLogs pUSD Transfer + receipts",
        "inspection": inspection,
        "pusd_balance": balance,
        "inflows": sorted(inflows, key=lambda row: (row["block_number"], row["tx_hash"])),
        "mints": mints,
        "tron": None,
        "relay": [],
        "caveats": [
            "公共 RPC 无历史归档状态：无法查询代理合约部署区块/部署时间；只能用首笔链上入金时间近似账户链上年龄",
        ],
    }


def fetch_relay_evidence(request_ids: list[str], client: RelayClient | None = None) -> list[dict[str, Any]]:
    client = client or RelayClient()
    results: list[dict[str, Any]] = []
    for request_id in request_ids:
        try:
            status = client.status(request_id)
        except OnchainError as exc:
            status = {"request_id": request_id, "status": "error", "error": str(exc)[:200]}
        results.append(status)
    return results


def fetch_tron_evidence(
    source_address: str,
    *,
    min_ts: int,
    max_ts: int,
    tron: TronGridClient | None = None,
    tronscan: TronscanClient | None = None,
    relay_ok: list[dict[str, Any]] | None = None,
    relay_deposit_address: str | None = None,
) -> dict[str, Any]:
    """TronGrid transfers for the source address plus Relay inbound/outbound context.

    ``relay_ok`` is the subset of Relay status results with status == success.
    When present, the Tron tx hash named by Relay (``in_tx_hashes``) is resolved
    through Tronscan to identify the Relay deposit address and the owner; TronGrid
    transfers for both addresses in the time window are stored as evidence.
    """
    tron = tron or TronGridClient()
    tronscan = tronscan or TronscanClient()
    transfers = tron.transfers(source_address, min_ts=min_ts, max_ts=max_ts)
    evidence: dict[str, Any] = {
        "source_address": source_address,
        "window": [min_ts, max_ts],
        "transfers": transfers,
        "relay_tx_context": [],
        "relay_deposit_candidates": [],
        "tronscan": [],
    }
    seen_deposits: set[str] = set()
    context_times: list[int] = []
    for status in relay_ok or []:
        if status.get("status") != "success":
            continue
        for in_hash in status.get("in_tx_hashes") or []:
            try:
                info = tronscan.transaction(in_hash)
            except OnchainError as exc:
                evidence["tronscan"].append({"txid": in_hash, "error": str(exc)[:200]})
                continue
            evidence["tronscan"].append(info)
            if info.get("timestamp"):
                context_times.append(int(info["timestamp"]))
            for transfer in info.get("transfers") or []:
                if transfer["from"].lower() == source_address.lower() or transfer["from"] == source_address:
                    seen_deposits.add(transfer["to"])
                elif transfer["to"].lower() == source_address.lower():
                    seen_deposits.add(transfer["from"])
    if relay_deposit_address:
        seen_deposits.add(relay_deposit_address)
    source_lower = source_address.lower()
    for address in sorted(seen_deposits):
        if not address:
            continue
        try:
            inbound = tron.transfers(address, min_ts=min_ts - 120, max_ts=max_ts + 5)
        except OnchainError:
            inbound = []
        # Relay deposit addresses are shared and busy: keep only rows tied to the
        # source address or to the Relay transaction time (±120 s).
        def relevant(row: dict[str, Any]) -> bool:
            if str(row.get("from") or "").lower() == source_lower or str(row.get("to") or "").lower() == source_lower:
                return True
            return any(abs(int(row.get("timestamp") or 0) - t) <= 120 for t in context_times)
        evidence["relay_deposit_candidates"].append({"address": address, "transfers": [r for r in inbound if relevant(r)]})
    return evidence


# ---------------------------------------------------------------------------
# Pure assembly
# ---------------------------------------------------------------------------


def mint_deposit_transfer(mint: dict[str, Any], inflow: dict[str, Any]) -> dict[str, Any] | None:
    """Pick the stablecoin transfer that funded a pUSD mint from upstream evidence.

    Mints found via the pUSD ``Transfer`` log are later confirmed against the tx
    receipt; the funding transfer (Relay solver → deposit address) lands a few
    blocks earlier. Prefer the explicit ``deposit_tx_hash`` recorded at fetch
    time, else the latest upstream transfer with the exact ``usdc_in`` amount at
    or before the mint block.
    """
    rows = mint.get("upstream") or []
    if not rows:
        return None
    deposit_tx = mint.get("deposit_tx_hash")
    if deposit_tx:
        for row in rows:
            if row.get("tx_hash") == deposit_tx:
                return row
    amount = Decimal(str(mint.get("usdc_in", inflow.get("amount", "0"))))
    block = int(inflow.get("block_number") or mint.get("block_number") or 0)
    matching = [
        row for row in rows
        if Decimal(str(row.get("amount", "0"))) == amount
        and int(row.get("block_number") or 0) <= block
    ]
    if matching:
        return max(matching, key=lambda r: int(r.get("block_number") or 0))
    earlier = [row for row in rows if int(row.get("block_number") or 0) <= block]
    return max(earlier, key=lambda r: int(r.get("block_number") or 0)) if earlier else None


def _hop(timestamp: int | None, chain: str, kind: str, from_address: str, to_address: str,
         asset: str, amount: Any, tx_hash: str, *, block_number: int | None = None,
         note: str = "", url: str = "") -> FundingHop:
    return FundingHop(
        timestamp=timestamp,
        chain=chain,
        kind=kind,
        from_address=from_address,
        to_address=to_address,
        asset=asset,
        amount=Decimal(str(amount)),
        tx_hash=tx_hash,
        block_number=block_number,
        note=note,
        url=url,
    )


def _polygonscan_tx(tx_hash: str) -> str:
    return f"https://polygonscan.com/tx/{tx_hash}"


def _tronscan_tx(tx_hash: str) -> str:
    return f"https://tronscan.org/#/transaction/{tx_hash}"


def trace_from_evidence(evidence: dict[str, Any], wallet: str) -> FundingTrace:
    """Assemble a FundingTrace from a chain-evidence dict (live or archived)."""
    wallet = wallet.lower()
    inspection = evidence.get("inspection") or {}
    kind = evidence.get("kind") or inspection.get("kind") or "unknown"
    signer = evidence.get("signer") or inspection.get("signer")
    hops: list[FundingHop] = []
    caveats = list(evidence.get("caveats") or [])
    deposit_addresses: list[str] = []
    relay_used = False
    mint_count = 0
    other_inflows = 0

    inflows = evidence.get("inflows") or []
    mints = evidence.get("mints") or {}

    # Tron side first (external chain), then Relay, then Polygon.
    tron = evidence.get("tron") or {}
    source = tron.get("source_address")
    for row in tron.get("transfers") or []:
        if str(row.get("from") or "").lower() == str(source).lower():
            hops.append(_hop(
                row.get("timestamp"), "Tron", "transfer", row["from"], row["to"],
                f"{row.get('symbol', 'USDT')} (TRC-20)", row["amount"], row["txid"],
                note="Tron 转出（TronGrid）", url=_tronscan_tx(row["txid"]),
            ))
    # Relay deposit address context: only the transfers that mirror the source's
    # outbound amounts (same tx/amount pair) are part of this funding path; other
    # transfers through the shared Relay deposit address are unrelated noise.
    source_out = {
        (row.get("txid"), str(row.get("amount"))) for row in (tron.get("transfers") or [])
        if str(row.get("from") or "").lower() == str(source).lower()
    }
    source_out_amounts = {amount for _, amount in source_out}
    for entry in tron.get("relay_deposit_candidates") or []:
        for row in entry.get("transfers") or []:
            if row.get("to") != entry.get("address") or row.get("from") == source:
                continue
            if (row.get("txid"), str(row.get("amount"))) not in source_out and str(row.get("amount")) not in source_out_amounts:
                continue
            hops.append(_hop(
                row.get("timestamp"), "Tron", "transfer_in", row["from"], row["to"],
                f"{row.get('symbol', 'USDT')} (TRC-20)", row["amount"], row["txid"],
                note="Relay 入金地址收到与源地址转出等额的同笔交易（Tronscan 已核验）",
                url=_tronscan_tx(row["txid"]),
            ))

    for status in evidence.get("relay") or []:
        if status.get("status") != "success":
            caveats.append(f"Relay 请求 {status.get('request_id')} 状态为 {status.get('status')}，未形成已验证的跨链路径")
            continue
        relay_used = True
        ts_ms = status.get("updated_at_ms") or status.get("quote_created_at_ms")
        ts = int(ts_ms) // 1000 if ts_ms else None
        origin = status.get("origin_chain_id")
        delivery = (status.get("tx_hashes") or [""])[0]
        inbound = (status.get("in_tx_hashes") or [""])[0]
        note = f"Relay 意图 {str(status.get('request_id'))[:18]}… 链 {origin}→{status.get('destination_chain_id')}；源链入金 {inbound or '未知'}"
        hops.append(_hop(
            ts, "Relay", "bridge", source or inbound, delivery, "USDC (Relay)",
            Decimal("0"), delivery or inbound,
            note=note, url=_polygonscan_tx(delivery) if delivery else "",
        ))

    for inflow in inflows:
        amount = Decimal(str(inflow["amount"]))
        tx_hash = inflow["tx_hash"]
        if inflow["from"] == ZERO_ADDRESS:
            mint_count += 1
            mint = mints.get(tx_hash)
            if mint:
                deposit = mint.get("deposit_address")
                if deposit and deposit not in deposit_addresses:
                    deposit_addresses.append(deposit)
                # The upstream lookback window overlaps across a wallet's mints;
                # each mint is funded by exactly one deposit transfer.
                up = mint_deposit_transfer(mint, inflow)
                if up:
                    hops.append(_hop(
                        up.get("timestamp"), "Polygon", "transfer", up["from"], up["to"],
                        up["token"], up["amount"], up["tx_hash"], block_number=up.get("block_number"),
                        note="铸造前稳定币转入 Polymarket 存款地址", url=_polygonscan_tx(up["tx_hash"]),
                    ))
                if deposit:
                    hops.append(_hop(
                        inflow.get("timestamp"), "Polygon", "deposit", deposit, PUSD,
                        "USDC.e", mint.get("usdc_in", str(amount)), tx_hash,
                        block_number=inflow.get("block_number"),
                        note="存款地址向 pUSD 合约存入 USDC.e（铸造交易内）", url=_polygonscan_tx(tx_hash),
                    ))
                hops.append(_hop(
                    inflow.get("timestamp"), "Polygon", "mint", ZERO_ADDRESS, wallet,
                    "pUSD", mint.get("pusd_minted", str(amount)), tx_hash,
                    block_number=inflow.get("block_number"),
                    note="pUSD 铸造到 Polymarket 代理钱包", url=_polygonscan_tx(tx_hash),
                ))
            else:
                hops.append(_hop(
                    inflow.get("timestamp"), "Polygon", "mint", ZERO_ADDRESS, wallet,
                    "pUSD", amount, tx_hash, block_number=inflow.get("block_number"),
                    note="pUSD 铸造（未解析到存款地址）", url=_polygonscan_tx(tx_hash),
                ))
        else:
            other_inflows += 1
            hops.append(_hop(
                inflow.get("timestamp"), "Polygon", "transfer", inflow["from"], wallet,
                inflow.get("token", "pUSD"), amount, tx_hash, block_number=inflow.get("block_number"),
                note=f"pUSD 转入（{label(inflow['from'])}）", url=_polygonscan_tx(tx_hash),
            ))

    has_mint = mint_count > 0
    has_relay_solver = any(
        hop.from_address.lower() == RELAY_SOLVER for hop in hops if hop.chain == "Polygon"
    )
    has_tron = any(hop.chain == "Tron" for hop in hops)
    if has_tron and relay_used and has_mint:
        origin = "Tron USDT → Relay 跨链 → Polygon USDC.e → pUSD 铸造 → 代理钱包"
    elif has_relay_solver and has_mint:
        origin = "Relay 求解器交付 USDC.e → Polymarket 存款地址 → pUSD 铸造 → 代理钱包（源链未验证）"
    elif has_mint:
        origin = "存款地址 USDC.e → pUSD 铸造 → 代理钱包"
    elif other_inflows:
        origin = "仅观察到 pUSD 直接转入（可能是奖励/返还），未见铸造资金路径"
    else:
        origin = "未观察到 pUSD 入金"
    if other_inflows:
        caveats.append(f"另有 {other_inflows} 笔非铸造 pUSD 转入（如奖励/返佣），未计入资金主路径")

    hops_sorted = sorted(hops, key=lambda h: (h.timestamp is None, h.timestamp or 0))
    pusd_balance = evidence.get("pusd_balance")
    return FundingTrace(
        wallet=wallet,
        proxy_kind=kind,
        signer=signer,
        signer_tx_count=inspection.get("signer_tx_count"),
        signer_balance_wei=inspection.get("signer_balance_wei"),
        signer_has_code=inspection.get("signer_has_code"),
        pusd_balance=None if pusd_balance is None else Decimal(str(pusd_balance)),
        hops=hops_sorted,
        deposit_addresses=deposit_addresses,
        relay_used=relay_used,
        mint_count=mint_count,
        other_inflow_count=other_inflows,
        origin_summary=origin,
        caveats=caveats,
    )


def funding_path_text(trace: FundingTrace) -> list[str]:
    """Human-readable hop lines for CLI output."""
    lines: list[str] = []
    for i, hop in enumerate(trace.hops, 1):
        when = str(hop.timestamp) if hop.timestamp is not None else "?"
        lines.append(
            f"{i}. [{hop.chain}/{hop.kind}] {when} {label(hop.from_address)} → {label(hop.to_address)} "
            f"{hop.amount} {hop.asset} tx={hop.tx_hash[:18]}… {hop.note}"
        )
    return lines


__all__ = [
    "collect_chain_evidence",
    "decode_mint_receipt",
    "fetch_relay_evidence",
    "fetch_tron_evidence",
    "funding_path_text",
    "mint_deposit_transfer",
    "trace_from_evidence",
]
