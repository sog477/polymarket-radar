"""Deterministic tests for the forensic pipeline beyond the minimal radar.

Everything here runs offline: archived real snapshots in ``data/cases/`` act as
regression fixtures; pure helpers are exercised with small synthetic inputs.
"""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from pathlib import Path

from polymarket_radar import analysis, cases, funding, onchain, pnl, profile, uma
from polymarket_radar.detector import (
    DisputedConfig,
    detect_disputed_whales,
    find_disputed_candidates,
)
from polymarket_radar.models import OrderBook, PricePoint, TimelineEvent, Trade

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "data" / "cases"


def _load(case_id: str, name: str):
    return json.loads((CASES / case_id / f"{name}.json").read_text(encoding="utf-8"))


def _trade(ts, amount, price="0.05", wallet="0xabc", condition="0xmarket", token="yes",
           tx=None, title="Test", side="BUY", outcome="Yes", name=""):
    price = Decimal(price)
    return Trade(
        wallet=wallet, side=side, token_id=token, condition_id=condition,
        size=Decimal(amount) / price, price=price, timestamp=ts,
        transaction_hash=tx or f"0x{ts}", title=title, slug="test", outcome=outcome, name=name,
    )


def _topic(address: str) -> str:
    return "0x" + "0" * 24 + address.lower().removeprefix("0x")


def _transfer_log(token: str, frm: str, to: str, raw_amount: int, block: int = 100,
                  tx: str = "0xmint", log_index: int = 0) -> dict:
    return {
        "address": token,
        "topics": [onchain.TRANSFER_TOPIC, _topic(frm), _topic(to)],
        "data": hex(raw_amount),
        "blockNumber": hex(block),
        "transactionHash": tx,
        "logIndex": hex(log_index),
    }


# ---------------------------------------------------------------------------
# onchain decoding helpers
# ---------------------------------------------------------------------------


class OnchainHelperTests(unittest.TestCase):
    def test_proxy_kind_and_signer_extraction(self):
        signer = "3e0f9ada318fa8753a956a5074272e0279665953"
        # extract_signer reads the final 20 bytes of the runtime code (both case
        # wallets share this layout, cross-checked against the articles' signer EOA).
        padded = "0x363d3d373d3d363d" + "73" + "00" * 13 + signer
        self.assertEqual(onchain.proxy_kind(padded), "minimal_proxy")
        self.assertEqual(onchain.extract_signer(padded), "0x" + signer)
        self.assertEqual(onchain.proxy_kind("0x"), "eoa")
        self.assertEqual(onchain.proxy_kind(None), "eoa")
        self.assertEqual(onchain.proxy_kind("0x6080604052"), "contract")
        self.assertIsNone(onchain.extract_signer("0x6080604052"))
        self.assertIsNone(onchain.extract_signer("0x363d3d373d3d363d73" + "00" * 5))

    def test_label_maps_known_contracts(self):
        self.assertEqual(onchain.label(onchain.PUSD), "pUSD 合约")
        self.assertEqual(onchain.label(onchain.RELAY_SOLVER.upper()), "Relay 跨链求解器")
        self.assertEqual(onchain.label("0xabc"), "0xabc")
        self.assertEqual(onchain.label(None), "")

    def test_decode_transfer_reads_usdc_and_pusd_logs(self):
        wallet = "0x702f9be4acfd627eebb28b9bae80198a514d32e5"
        row = onchain.decode_transfer(_transfer_log(onchain.PUSD, onchain.ZERO_ADDRESS, wallet, 1234567,
                                                    block=98589661, tx="0xABC"))
        self.assertEqual(row["token"], "pUSD")
        self.assertEqual(row["from"], onchain.ZERO_ADDRESS)
        self.assertEqual(row["to"], wallet)
        self.assertEqual(row["amount"], "1.234567")
        self.assertEqual(row["tx_hash"], "0xabc")
        self.assertEqual(row["block_number"], 98589661)
        # Unknown logs are rejected rather than guessed.
        self.assertIsNone(onchain.decode_transfer({"topics": ["0x00"], "data": "0x0"}))
        self.assertIsNone(onchain.decode_transfer({**_transfer_log(onchain.PUSD, onchain.ZERO_ADDRESS, wallet, 1),
                                                   "address": "0x" + "1" * 40}))
        self.assertIsNone(onchain.decode_transfer({**_transfer_log(onchain.PUSD, onchain.ZERO_ADDRESS, wallet, 1),
                                                   "data": "not-hex"}))

    def test_normalize_tron_transfer_and_tronscan_tx(self):
        raw = {
            "transaction_id": "ABC",
            "block_timestamp": 1796591883000,
            "from": "TREnDyXHo4ZbhvEoWrVsKf51yv2awNXbxX",
            "to": "TXtEs6t2oUWQsNos7m68gbHdE9Q5n6x2oN",
            "value": "74816366800",
            "token_info": {"symbol": "USDT", "address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t", "decimals": 6},
        }
        row = onchain.normalize_tron_transfer(raw)
        self.assertEqual(row["txid"], "abc")
        self.assertEqual(row["timestamp"], 1796591883)
        self.assertEqual(row["amount"], "74816.3668")
        self.assertEqual(row["symbol"], "USDT")
        self.assertEqual(onchain.normalize_tron_transfer({"value": "oops", "block_timestamp": 1})["amount"], "0")

        tx = onchain.normalize_tronscan_tx({
            "hash": "ABC", "timestamp": 1796591883000, "ownerAddress": "TREnDy",
            "contractType": 31, "confirmed": True, "revert": False,
            "trc20TransferInfo": [{"from_address": "A", "to_address": "B", "amount_str": "1000000",
                                   "symbol": "USDT", "contract_address": "TR7", "decimals": 6}],
        })
        self.assertEqual(tx["txid"], "abc")
        self.assertEqual(tx["timestamp"], 1796591883)
        self.assertEqual(tx["owner"], "TREnDy")
        self.assertTrue(tx["confirmed"])
        self.assertFalse(tx["reverted"])
        self.assertEqual(tx["transfers"][0]["amount"], "1")
        single = onchain.normalize_tronscan_tx({
            "hash": "X", "timestamp": 0,
            "tokenTransferInfo": {"from_address": "A", "to_address": "B", "amount_str": "2500000",
                                  "symbol": "USDT", "contract_address": "TR7", "decimals": 6},
        })
        self.assertEqual(single["transfers"][0]["amount"], "2.5")

    def test_normalize_relay_status_accepts_all_envelopes(self):
        full = onchain.normalize_relay_status("0xabc", {"data": {
            "status": "success", "originChainId": 728126428, "destinationChainId": 137,
            "inTxHashes": ["0xAA"], "txHashes": ["0xBB"], "quoteCreatedAt": 1, "updatedAt": 2,
            "currencyIn": {"currency": {"symbol": "USDT"}},
            "currencyOut": {"currency": {"symbol": "USDC"}},
            "quoteDetails": {"recipient": "0xr"},
        }})
        self.assertEqual(full["status"], "success")
        self.assertEqual(full["origin_chain_id"], 728126428)
        self.assertEqual(full["in_tx_hashes"], ["0xaa"])
        self.assertEqual(full["tx_hashes"], ["0xbb"])
        self.assertEqual(full["recipient"], "0xr")
        self.assertEqual(full["currency_in"], "USDT")
        self.assertEqual(full["currency_out"], "USDC")
        self.assertEqual(onchain.normalize_relay_status("0xabc", {"requests": [{"status": "pending"}]})["status"], "pending")
        self.assertIsNone(onchain.normalize_relay_status("0xabc", None)["status"])
        self.assertIsNone(onchain.normalize_relay_status("0xabc", [{"status": "failure"}])["origin_chain_id"])


# ---------------------------------------------------------------------------
# funding
# ---------------------------------------------------------------------------


class FundingTests(unittest.TestCase):
    def test_decode_mint_receipt_single_and_split_deposits(self):
        deposit = "0x370975557c2432603de0066c49a00a53fd201483"
        wallet = "0x702f9be4acfd627eebb28b9bae80198a514d32e5"
        receipt = {"logs": [
            _transfer_log(onchain.USDC_E, deposit, onchain.PUSD, 998_315_214, log_index=0),
            _transfer_log(onchain.PUSD, onchain.ZERO_ADDRESS, wallet, 998_315_214, log_index=1),
            _transfer_log(onchain.USDC_E, onchain.PUSD, onchain.VAULT, 998_315_214, log_index=2),
        ]}
        decoded = funding.decode_mint_receipt(receipt, wallet)
        self.assertEqual(decoded["deposit_address"], deposit)
        self.assertEqual(decoded["usdc_in"], "998.315214")
        self.assertEqual(decoded["usdc_to_vault"], "998.315214")
        self.assertEqual(decoded["pusd_minted"], "998.315214")
        self.assertEqual(len(decoded["deposit_splits"]), 1)
        self.assertIsNone(funding.decode_mint_receipt({"logs": []}, wallet))

        split = {"logs": [
            _transfer_log(onchain.USDC_E, deposit, onchain.PUSD, 1_000_000),
            _transfer_log(onchain.USDC_E, "0x23795e8d100cb9f83a87ef6d4da3d2a92dc4be25", onchain.PUSD, 2_000_000),
            _transfer_log(onchain.PUSD, onchain.ZERO_ADDRESS, wallet, 3_000_000),
        ]}
        decoded_split = funding.decode_mint_receipt(split, wallet)
        self.assertIsNone(decoded_split["deposit_address"])
        self.assertEqual(decoded_split["usdc_in"], "3")
        self.assertEqual(decoded_split["pusd_minted"], "3")

    def test_mint_deposit_transfer_prefers_explicit_tx_then_matching_amount(self):
        archived = _load("uma", "chain")
        for mint in archived["mints"].values():
            inflow = {"block_number": mint["block_number"], "amount": mint["usdc_in"]}
            chosen = funding.mint_deposit_transfer(mint, inflow)
            self.assertIsNotNone(chosen)
            self.assertEqual(chosen["from"], onchain.RELAY_SOLVER)
            self.assertEqual(chosen["amount"], mint["usdc_in"])
            self.assertLessEqual(chosen["block_number"], mint["block_number"])
        self.assertIsNone(funding.mint_deposit_transfer({"upstream": []}, {"block_number": 1}))
        explicit = {"upstream": [{"tx_hash": "0xa", "block_number": 5, "amount": "1"},
                                 {"tx_hash": "0xb", "block_number": 3, "amount": "1"}],
                    "deposit_tx_hash": "0xb", "block_number": 6, "usdc_in": "1"}
        self.assertEqual(funding.mint_deposit_transfer(explicit, {"block_number": 6, "amount": "1"})["tx_hash"], "0xb")
        fallback = {"upstream": [{"tx_hash": "0xc", "block_number": 5, "amount": "3"},
                                 {"tx_hash": "0xd", "block_number": 7, "amount": "1"}],
                    "block_number": 6, "usdc_in": "2"}
        self.assertEqual(funding.mint_deposit_transfer(fallback, {"block_number": 6, "amount": "2"})["tx_hash"], "0xc")

    def test_trace_from_evidence_uma_reconstructs_tron_relay_polygon_path(self):
        chain = _load("uma", "chain")
        evidence = dict(chain)
        evidence["tron"] = _load("uma", "tron")
        evidence["relay"] = _load("uma", "relay")["results"]
        trace = funding.trace_from_evidence(evidence, chain["wallet"])
        self.assertTrue(trace.relay_used)
        self.assertEqual(trace.mint_count, 2)
        self.assertEqual(len(trace.hops), 9)
        self.assertEqual({h.chain for h in trace.hops}, {"Tron", "Polygon", "Relay"})
        kinds = [h.kind for h in trace.hops]
        self.assertEqual(kinds.count("mint"), 2)
        self.assertEqual(kinds.count("deposit"), 2)
        self.assertIn("bridge", kinds)
        tron_hop = trace.hops[0]
        self.assertEqual(tron_hop.chain, "Tron")
        self.assertEqual(tron_hop.amount, Decimal("1000.0"))
        self.assertEqual(tron_hop.from_address, cases.UMA_TRON_SOURCE)
        # hops are chronological
        self.assertEqual([h.timestamp for h in trace.hops], sorted(h.timestamp for h in trace.hops))
        self.assertIn("Tron", trace.origin_summary)
        self.assertIn("Relay", trace.origin_summary)
        self.assertIn("代理钱包", trace.origin_summary)
        self.assertEqual(trace.deposit_addresses, ["0x370975557c2432603de0066c49a00a53fd201483"])
        self.assertGreaterEqual(len(funding.funding_path_text(trace)), 9)

    def test_trace_from_evidence_nvidia_has_no_tron_source(self):
        chain = _load("nvidia", "chain")
        evidence = dict(chain)
        evidence["tron"] = None
        evidence["relay"] = []
        trace = funding.trace_from_evidence(evidence, chain["wallet"])
        self.assertFalse(trace.relay_used)
        self.assertEqual(trace.mint_count, 2)
        self.assertEqual(len(trace.hops), 10)
        self.assertEqual({h.chain for h in trace.hops}, {"Polygon"})
        self.assertEqual([h.kind for h in trace.hops].count("mint"), 2)
        self.assertEqual([h.kind for h in trace.hops].count("transfer"), 6)
        self.assertIn("源链未验证", trace.origin_summary)


# ---------------------------------------------------------------------------
# disputed-whale detector
# ---------------------------------------------------------------------------


class DisputedDetectorTests(unittest.TestCase):
    def setUp(self):
        from polymarket_radar.states import States
        self.states = States(dict(condition_id=cid, timestamp=ts, kind="disputed")
                             for cid, ts in (("0xmarket", 1), ("c", 1), (cases.UMA.condition_id, 1796406832)))

    def test_uma_snapshot_triggers_exactly_the_three_fills(self):
        spec = cases.UMA
        bundle = cases.bundle_from_snapshot(spec)
        alerts = detect_disputed_whales(bundle.wallet_trades, DisputedConfig(), states=self.states, history_complete=True, disputed=True)
        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert.kind, "disputed_whale")
        self.assertEqual(alert.score, 100)
        self.assertEqual(alert.trade_count, 3)
        self.assertEqual(alert.shares, Decimal("108135.00"))
        self.assertEqual(alert.notional, Decimal("75686.16100004500"))
        self.assertEqual(str(alert.vwap)[:6], "0.6999")
        self.assertEqual(alert.as_of, 1796592976)
        self.assertEqual(alert.window_start_at, 1796591069)
        self.assertEqual(alert.first_alert_at, 1796592976)
        self.assertEqual(alert.concentration, Decimal("1"))
        self.assertAlmostEqual(float(alert.observed_age_hours), 0.52972, places=4)
        self.assertEqual(len(alert.transaction_hashes), 3)
        self.assertIn("0xd017a61964f34e5f2545b6e1e37f990e85003fe7e8f6cdde20afe6873ce9b1e6", alert.transaction_hashes)
        self.assertTrue(any("争议" in r for r in alert.reasons))
        self.assertTrue(any("不代表内幕交易" in c for c in alert.caveats))

    def test_disputed_context_points_matter(self):
        rows = [_trade(1000 + i, 6000, "0.70", wallet="0xnew", token="t", condition="c") for i in range(3)]
        rows = [_trade(1, 10, "0.70", wallet="0xnew", token="t", condition="c")] + rows
        flagged = detect_disputed_whales(rows, DisputedConfig(), states=self.states, disputed=True)
        plain = detect_disputed_whales(rows, DisputedConfig(), states=self.states, disputed=False)
        # amount 7 + price 8 + burst 8 + context 16 + concentration 20 + age 28 = 87
        self.assertEqual([a.score for a in flagged], [87])
        # Without the disputed context the same fills lose exactly 16 points: 71.
        self.assertEqual([a.score for a in plain], [71])

    def test_unknown_history_cannot_reach_threshold(self):
        rows = [_trade(1000 + i, 3000, "0.70", wallet="0xnew", token="t") for i in range(3)]
        # observable ceiling 52 < min_score 60
        self.assertEqual(detect_disputed_whales(rows, DisputedConfig(), states=self.states, history_complete=False), [])
        self.assertEqual(len(detect_disputed_whales(rows, DisputedConfig(), states=self.states, history_complete=True)), 1)

    def test_price_band_and_concentration_gate(self):
        cheap = [_trade(1000, 6000, "0.20", wallet="0xa", token="t")]
        self.assertEqual(detect_disputed_whales(cheap, DisputedConfig(), states=self.states), [])
        expensive = [_trade(1000, 6000, "0.985", wallet="0xa", token="t")]
        self.assertEqual(detect_disputed_whales(expensive, DisputedConfig(), states=self.states), [])
        # The wallet already sold 9,000 on another market: the 6,000 buy still
        # clears the score gate (66) but only 40% of its turnover is in this
        # market, so the concentration gate drops it.
        spread = [_trade(1, 9000, "0.9", wallet="0xa", token="other-token", condition="other", side="SELL")]
        spread += [_trade(1000, 6000, "0.70", wallet="0xa", token="t")]
        self.assertEqual(detect_disputed_whales(spread, DisputedConfig(), states=self.states), [])

    def test_sells_are_ignored_and_anchor_never_changes_score(self):
        rows = [
            _trade(500, 9000, "0.70", wallet="0xa", token="t", side="SELL"),
            _trade(1000, 6000, "0.70", wallet="0xa", token="t"),
        ]
        without = detect_disputed_whales(rows, DisputedConfig(), states=self.states)[0]
        with_anchor = detect_disputed_whales(rows, DisputedConfig(), states=self.states, anchor_at=1200)[0]
        self.assertEqual(with_anchor.score, without.score)
        self.assertEqual(with_anchor.trade_count, 1)
        self.assertTrue(any("锚点" in r for r in with_anchor.reasons))

    def test_find_candidates_screens_without_history_gates(self):
        context = cases.bundle_from_snapshot(cases.UMA).context_trades
        candidates = find_disputed_candidates(context, DisputedConfig(), states=self.states)
        self.assertGreaterEqual(len(candidates), 20)
        self.assertEqual(candidates[0].wallet, cases.UMA.wallet)
        self.assertEqual(candidates[0].notional, Decimal("75686.16100004500"))
        self.assertTrue(all(c.notional >= Decimal("5000") for c in candidates))
        self.assertTrue(all(Decimal("0.30") <= c.vwap <= Decimal("0.97") for c in candidates))
        # Unconcentrated context traders never appear as final alerts on a full pass.
        alert_wallets = {a.wallet for a in detect_disputed_whales(context, DisputedConfig(), states=self.states)}
        self.assertIn(cases.UMA.wallet, alert_wallets)
        self.assertLess(len(alert_wallets), len(candidates))


# ---------------------------------------------------------------------------
# analysis helpers
# ---------------------------------------------------------------------------


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            _trade(100, 100, wallet="0xa", name="Alice"),
            _trade(200, 300, wallet="0xb"),
            _trade(300, 50, wallet="0xa", side="SELL"),
            _trade(400, 200, wallet="0xa", token="no", condition="0xother", title="Other"),
        ]

    def test_side_flow_filters_token_window_and_wallet(self):
        flow = analysis.side_flow(self.rows, "yes", 0, 1000, exclude_wallet="0xb")
        self.assertEqual(flow["buys"]["fills"], 1)
        self.assertEqual(flow["buys"]["notional"], 100.0)
        self.assertEqual(flow["buys"]["wallets"], 1)
        self.assertEqual(flow["buys"]["vwap"], 0.05)
        self.assertEqual(flow["sells"]["fills"], 1)
        self.assertEqual(flow["sells"]["notional"], 50.0)
        self.assertEqual(flow["top_buy_wallets"][0]["name"], "Alice")
        empty = analysis.side_flow([], "yes", 0, 10)
        self.assertEqual(empty["buys"]["fills"], 0)
        self.assertIsNone(empty["buys"]["vwap"])
        self.assertEqual(empty["top_buy_wallets"], [])

    def test_flow_buckets_split_wallet_and_other_traders(self):
        buckets = analysis.flow_buckets(self.rows, self.rows, start=0, end=600, bucket_seconds=300, wallet="0xa")
        self.assertEqual(len(buckets), 2)
        first, second = buckets
        self.assertEqual((first["buy"]["fills"], first["sell"]["fills"]), (2, 0))
        self.assertEqual((first["wallet_buy"]["fills"], first["wallet_sell"]["fills"]), (1, 0))
        self.assertEqual((second["buy"]["fills"], second["sell"]["fills"]), (1, 1))
        self.assertEqual(second["wallet_sell"]["fills"], 1)
        self.assertEqual(first["start_utc"], "1970-01-01T00:00:00Z")
        self.assertEqual(second["end"], 600)
        # Without a wallet no wallet_* keys exist.
        plain = analysis.flow_buckets(self.rows, self.rows, start=0, end=600, bucket_seconds=600)
        self.assertNotIn("wallet_buy", plain[0])

    def test_price_moves_ranks_step_changes_and_price_at_is_stepwise(self):
        prices = [PricePoint(0, Decimal("0.05")), PricePoint(60, Decimal("0.07")),
                  PricePoint(120, Decimal("0.065")), PricePoint(180, Decimal("0.20"))]
        moves = analysis.price_moves(prices, 0, 200)
        self.assertEqual(len(moves), 2)
        self.assertEqual(moves[0]["to_timestamp"], 180)
        self.assertEqual(moves[0]["abs_change"], 0.135)
        self.assertEqual(moves[1]["to_timestamp"], 60)
        self.assertEqual(len(analysis.price_moves(prices, 0, 200, min_abs_change=Decimal("0.1"))), 1)
        self.assertEqual(analysis.price_at(prices, 100).timestamp, 60)
        self.assertIsNone(analysis.price_at(prices, -1))
        series = analysis.price_series(prices, 60, 180)
        self.assertEqual([p["timestamp"] for p in series], [60, 120, 180])
        self.assertEqual(series[0]["timestamp_utc"], "1970-01-01T00:01:00Z")

    def test_liquidity_absorption_reports_simulation_and_honest_gaps(self):
        book = OrderBook(token_id="t", timestamp_ms=1,
                         bids=[(Decimal("0.40"), Decimal("10"))],
                         asks=[(Decimal("0.50"), Decimal("100")), (Decimal("0.60"), Decimal("100"))])
        context = [
            _trade(150, 50, wallet="0xother", token="T", outcome="No"),
            _trade(250, 20, wallet="0xw", token="T", outcome="No"),            # excluded target
            _trade(250, 30, wallet="0xother3", token="T", outcome="No", side="SELL"),
            _trade(99_999, 99, wallet="0xother", token="T"),                    # other token
        ]
        res = analysis.liquidity_absorption(
            book=book, signal_spend=Decimal("80"), outcome="No",
            article_claims={"absorbed_pct": 0.74, "source": "blog"},
            context_trades=context, signal_at=100, signal_shares=Decimal("100"),
            exclude_wallet="0xw", token_id="T",
        )
        sweep = res["simulated"]["sweep"]
        self.assertEqual(sweep["filled_shares"], 150.0)
        self.assertEqual(sweep["levels_used"], 2)
        self.assertAlmostEqual(sweep["consumed_pct_of_asks"], 0.7272727, places=5)
        self.assertEqual(res["article_claimed_pct"], 0.74)
        self.assertEqual(res["article_claim_source"], "blog")
        self.assertEqual(res["subsequent_flow"]["buys"]["fills"], 1)
        self.assertEqual(res["subsequent_flow"]["buys"]["notional"], 50.0)
        self.assertEqual(res["subsequent_flow"]["sells"]["fills"], 1)
        # share of observed buys = 100 / (100 + 1000 shares bought by other)
        self.assertAlmostEqual(res["target_share_of_observed_buys_pct"], 100 / 1100 * 100, places=6)
        self.assertTrue(any("没有历史订单簿" in c for c in res["caveats"]))
        bare = analysis.liquidity_absorption(book=None, signal_spend=Decimal("1"), outcome="Yes")
        self.assertIsNone(bare["simulated"])
        self.assertIsNone(bare["subsequent_flow"])

    def test_order_book_sweep_and_limit_price(self):
        book = OrderBook.from_clob(_load("uma", "book"))
        sweep = book.buy_absorption(Decimal("75686.161000045"))
        self.assertEqual(sweep["levels_used"], 26)
        self.assertEqual(sweep["eligible_levels"], 55)
        self.assertAlmostEqual(sweep["filled_shares"], 78450.21472, places=4)
        self.assertAlmostEqual(sweep["vwap"], 0.96476678, places=6)
        self.assertAlmostEqual(sweep["total_ask_usdc"], 1400335.06168, places=4)
        self.assertAlmostEqual(sweep["consumed_pct_of_asks"], 0.0540486, places=6)
        self.assertEqual(sweep["best_bid"], 0.942)
        self.assertEqual(sweep["best_ask"], 0.944)
        summary = book.summary()
        self.assertEqual(summary["bid_levels"], 92)
        self.assertEqual(summary["ask_levels"], 55)
        self.assertAlmostEqual(summary["spread"], 0.002, places=6)
        limited = book.buy_absorption(Decimal("1000000"), Decimal("0.946"))
        self.assertEqual(limited["eligible_levels"], 2)
        self.assertAlmostEqual(limited["unfilled_usdc"], 1000000 - limited["cost_usdc"], places=4)
        self.assertGreater(limited["unfilled_usdc"], 0)
        none = book.buy_absorption(Decimal("10"), Decimal("0.5"))
        self.assertEqual(none["filled_shares"], 0.0)
        self.assertEqual(none["unfilled_usdc"], 10.0)
        self.assertIsNone(none["vwap"])
        self.assertIsNone(none["consumed_pct_of_asks"])

    def test_build_timeline_merges_and_orders_sources(self):
        events = [TimelineEvent(timestamp=100, kind="external", title="外", detail="", source="s")]
        extra = [TimelineEvent(timestamp=100, kind="onchain", title="链", detail="", source="s")]
        points = [PricePoint(50, Decimal("0.1")), PricePoint(120, Decimal("0.3")), PricePoint(130, Decimal("0.31"))]
        merged = analysis.build_timeline(events=events, wallet_trades=[_trade(100, 10, tx="0xaa")],
                                         price_points=points, extra=extra, price_token="yes")
        kinds = [e.kind for e in merged]
        self.assertEqual(kinds.count("external"), 1)
        self.assertEqual(kinds.count("onchain"), 1)
        self.assertEqual(kinds.count("wallet_fill"), 1)
        self.assertEqual(kinds.count("price_move"), 1)  # 0.10 → 0.30 is >= 0.05; 0.30 → 0.31 is not
        self.assertEqual([e.timestamp for e in merged], sorted(e.timestamp for e in merged))
        # same-timestamp tie break: external before onchain before wallet_fill
        at_100 = [e.kind for e in merged if e.timestamp == 100]
        self.assertEqual(at_100, ["external", "onchain", "wallet_fill"])
        self.assertEqual(analysis.gap_seconds(200, 50), 150)


# ---------------------------------------------------------------------------
# profile & pnl
# ---------------------------------------------------------------------------


class ProfilePnlTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            _trade(100, 100, wallet="0xa", name="Alice"),
            _trade(200, 300, wallet="0xb"),
            _trade(300, 50, wallet="0xa", side="SELL"),
            _trade(400, 200, wallet="0xa", token="no", condition="0xother", title="Other"),
        ]

    def test_activity_counts_and_redemption_rows(self):
        counts = profile.activity_counts([{"type": "TRADE"}, {"type": "trade"}, {"type": "REDEEM"}, {"kind": "x"}])
        self.assertEqual(counts, {"REDEEM": 1, "TRADE": 2, "UNKNOWN": 1})
        self.assertEqual(profile.activity_counts(None), {})
        reds = profile.redemption_rows([
            {"type": "REDEEM", "condition_id": "0xA", "size": 3},
            {"type": "REDEEM", "condition_id": "0xb"},
            {"type": "TRADE", "condition_id": "0xa"},
        ], "0xa")
        self.assertEqual(len(reds), 1)
        self.assertEqual(reds[0]["size"], 3)

    def test_turnover_respects_cutoff(self):
        full = profile.wallet_turnover(self.rows, "0xa")
        self.assertEqual(full["trade_count"], 3)
        self.assertEqual(full["total_turnover"], Decimal("350"))
        self.assertEqual(full["market_count"], 2)
        self.assertEqual(full["first_trade_at"], 100)
        cutoff = profile.wallet_turnover(self.rows, "0xa", until=300)
        self.assertEqual(cutoff["trade_count"], 2)
        self.assertEqual(cutoff["total_turnover"], Decimal("150"))
        self.assertEqual(cutoff["market_count"], 1)

    def test_profile_wallet_uses_only_observed_evidence(self):
        chain = {"inflows": [{"timestamp": 50}],
                 "inspection": {"kind": "minimal_proxy", "signer": "0xs", "signer_tx_count": 0,
                                "signer_has_code": False}}
        positions = [{"condition_id": "0xmarket", "current_size": 5, "current_value": 1},
                     {"condition_id": "0xother", "current_value": 2, "realized_pnl": 3}]
        prof = profile.profile_wallet(self.rows, "0xa", "0xmarket", signal_at=500, history_complete=True,
                                      chain=chain, positions=positions)
        self.assertEqual(prof.name, "Alice")
        self.assertEqual(prof.proxy_kind, "minimal_proxy")
        self.assertEqual(prof.signer, "0xs")
        self.assertEqual(prof.first_funding_at, 50)
        self.assertEqual(prof.first_trade_at, 100)
        self.assertAlmostEqual(float(prof.observed_age_hours), 400 / 3600, places=6)
        self.assertAlmostEqual(float(prof.funding_age_hours), 450 / 3600, places=6)
        self.assertEqual(prof.target_turnover, Decimal("150.0"))
        self.assertAlmostEqual(float(prof.target_concentration), 150 / 350, places=6)
        self.assertEqual(prof.position_value, Decimal("3.0"))
        self.assertEqual(prof.target_position_size, Decimal("5"))
        self.assertEqual(prof.realized_pnl, Decimal("3"))
        # Partial history: age and concentration are unknown, not guessed.
        partial = profile.profile_wallet(self.rows, "0xa", "0xmarket", signal_at=500, history_complete=False)
        self.assertIsNone(partial.observed_age_hours)
        self.assertIsNone(partial.target_concentration)
        self.assertIsNone(partial.funding_age_hours)
        self.assertIsNone(partial.first_funding_at)

    def test_market_breakdown_sorted_with_share(self):
        rows = profile.market_breakdown(self.rows, "0xa")
        self.assertEqual([r["condition_id"] for r in rows], ["0xother", "0xmarket"])
        self.assertAlmostEqual(rows[0]["share"], 200 / 350, places=6)
        self.assertEqual(rows[1]["fills"], 2)
        cut = profile.market_breakdown(self.rows, "0xa", until=300)
        self.assertEqual(len(cut), 1)
        self.assertEqual(cut[0]["share"], 1.0)

    def test_compute_pnl_realized_latent_and_redemptions(self):
        trades = [
            _trade(100, 100, "0.05", wallet="0xa", condition="0xc", token="t", tx="0x1"),
            _trade(200, 100, "0.05", wallet="0xa", condition="0xc", token="t", tx="0x2"),
            _trade(300, 60, "0.50", wallet="0xa", condition="0xc", token="t", tx="0x3", side="SELL"),
        ]
        activity = [
            {"type": "REDEEM", "condition_id": "0xc", "token_id": "t", "size": "100", "usdc_size": "100", "timestamp": 900},
            {"type": "TRADE", "condition_id": "0xc", "token_id": "t", "size": "1", "usdc_size": "1", "timestamp": 10},
        ]
        prices = [PricePoint(0, Decimal("0.05")), PricePoint(400, Decimal("0.12")), PricePoint(800, Decimal("0.90"))]
        marks = [{"label": "mid", "timestamp": 450, "shares": "2000", "avg_cost": "0.05"}]
        result = pnl.compute_pnl(trades=trades, wallet="0xa", condition_id="0xc", token_id="t",
                                 activity=activity, positions=None, prices=prices, marks=marks)
        self.assertEqual(result["buy_fills"], 2)
        self.assertAlmostEqual(result["buy_shares"], 4000.0)
        self.assertAlmostEqual(result["buy_cost_usdc"], 200.0)
        self.assertAlmostEqual(result["avg_cost"], 0.05)
        self.assertEqual(result["sell_fills"], 1)
        self.assertAlmostEqual(result["sell_shares"], 120.0)
        self.assertAlmostEqual(result["sell_proceeds_usdc"], 60.0)
        self.assertEqual(result["redeemed_shares"], 100.0)
        self.assertEqual(result["remaining_shares"], 4000 - 120 - 100)
        # realized = 60 + 100 − 120*0.05 − 100*0.05
        self.assertAlmostEqual(result["realized_pnl_usdc"], 160 - 11, places=6)
        self.assertIsNone(result["mark_price"])
        self.assertIsNone(result["api_position"])
        self.assertEqual(len(result["latent_marks"]), 1)
        mark = result["latent_marks"][0]
        self.assertEqual(mark["price"], 0.12)
        self.assertEqual(mark["price_timestamp"], 400)  # last point at or before 450
        self.assertAlmostEqual(mark["pnl_usdc"], 2000 * 0.12 - 2000 * 0.05, places=6)
        self.assertAlmostEqual(mark["pnl_pct"], 140.0, places=6)
        # with positions, mark price + unrealized appear
        positions = [{"condition_id": "0xc", "token_id": "t", "current_size": 3780, "current_price": 0.20,
                      "current_value": 756, "realized_pnl": 5}]
        with_pos = pnl.compute_pnl(trades=trades, wallet="0xa", condition_id="0xc", token_id="t",
                                   activity=activity, positions=positions, prices=prices, marks=[])
        self.assertEqual(with_pos["mark_price"], 0.2)
        self.assertAlmostEqual(with_pos["unrealized_pnl_usdc"], 3780 * 0.20 - 3780 * 0.05, places=6)
        self.assertEqual(with_pos["api_position"]["realized_pnl"], 5)

    def test_pnl_price_at_is_last_point_at_or_before(self):
        prices = [PricePoint(10, Decimal("0.1")), PricePoint(20, Decimal("0.2"))]
        self.assertEqual(pnl.price_at(prices, 15).timestamp, 10)
        self.assertIsNone(pnl.price_at(prices, 5))


# ---------------------------------------------------------------------------
# UMA normalization
# ---------------------------------------------------------------------------


class UmaTests(unittest.TestCase):
    RAW = {
        "id": "YES_OR_NO_QUERY-1796406832-0xabc",
        "time": 1796406832,
        "isResolved": True,
        "price": "1000000000000000000",
        "resolutionTimestamp": 1796601623,
        "latestRound": {
            "roundId": "10396",
            "lastRevealTime": 1796600423,
            "votersAmount": 325,
            "totalVotesRevealed": "18214720.14",
            "totalTokensCommitted": "18296005.45",
            "groups": [
                {"price": "1000000000000000000", "totalVoteAmount": "15350330.4", "votersAmount": 299, "won": True},
                {"price": "0", "totalVoteAmount": "2864389.7", "votersAmount": 26, "won": False},
                {"price": "-57896044618658097711785492504343953926634992332820282019728792003956564819968",
                 "totalVoteAmount": "10", "votersAmount": 1, "won": False},
            ],
        },
    }

    def test_normalize_price_request_labels_groups(self):
        norm = uma.normalize_price_request(self.RAW)
        self.assertEqual(norm["request_time"], 1796406832)
        self.assertTrue(norm["is_resolved"])
        self.assertEqual(norm["resolution_timestamp"], 1796601623)
        self.assertEqual(norm["round_id"], "10396")
        self.assertEqual(norm["last_reveal_time"], 1796600423)
        self.assertEqual(norm["voters"], 325)
        self.assertAlmostEqual(norm["total_votes_revealed"], 18214720.14)
        self.assertAlmostEqual(norm["committed_not_revealed"], 81285.31, places=4)
        self.assertAlmostEqual(norm["yes_pct"], 15350330.4 / 18214720.14 * 100, places=6)
        self.assertTrue(norm["yes_won"])
        self.assertEqual([g["label"] for g in norm["groups"]], ["YES", "NO", "Early request / 负价选项"])
        self.assertEqual(norm["groups"][0]["voters"], 299)
        self.assertTrue(norm["groups"][0]["won"])
        self.assertIsNone(uma.normalize_price_request(None))
        self.assertIsNone(uma.normalize_price_request({}))

    def test_archived_votes_snapshot_is_the_uma_case_tally(self):
        votes = _load("uma", "votes")["price_request"]
        self.assertEqual(votes["id"], cases.UMA_UMA_REQUEST_ID)
        self.assertEqual(votes["request_time"], 1796406832)
        self.assertEqual(votes["resolution_timestamp"], 1796601623)
        self.assertAlmostEqual(votes["yes_pct"], 84.27431379235253, places=6)
        self.assertEqual(votes["groups"][0]["label"], "YES")
        self.assertEqual(votes["groups"][0]["voters"], 299)
        self.assertEqual(votes["groups"][1]["voters"], 26)
        self.assertAlmostEqual(votes["groups"][1]["vote_pct"], 15.725686207647463, places=6)
        self.assertAlmostEqual(votes["total_tokens_committed"] - votes["total_votes_revealed"],
                               votes["committed_not_revealed"], places=3)

    def test_request_id_from_vote_url(self):
        self.assertEqual(uma.request_id_from_vote_url("https://vote.uma.xyz/?vote=YES_OR_NO_QUERY-1-0xabc&x=1"),
                         "YES_OR_NO_QUERY-1-0xabc")
        with self.assertRaises(ValueError):
            uma.request_id_from_vote_url("https://vote.uma.xyz/")


# ---------------------------------------------------------------------------
# full case reports (archived snapshots → forensic report)
# ---------------------------------------------------------------------------


class CaseReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nvidia = cases.case_report(cases.NVIDIA).to_dict()
        cls.uma = cases.case_report(cases.UMA).to_dict()

    def test_nvidia_report_reproduces_verified_numbers(self):
        rep = self.nvidia
        self.assertEqual(rep["case_id"], "nvidia")
        alert = rep["alert"]
        self.assertEqual(alert["kind"], "accumulation")
        self.assertEqual(alert["score"], 71)
        self.assertEqual(alert["trade_count"], 5)
        self.assertAlmostEqual(alert["shares"], 71568.22149, places=5)
        self.assertAlmostEqual(alert["notional"], 4651.9344, places=3)
        self.assertAlmostEqual(alert["vwap"], 0.065, places=6)
        self.assertEqual(alert["first_alert_at"], 1795398871)
        self.assertEqual(alert["as_of"], 1795400900)
        self.assertEqual(len(alert["transaction_hashes"]), 5)
        pnl_ = rep["pnl"]
        self.assertAlmostEqual(pnl_["realized_pnl_usdc"], 103936.877, places=2)
        self.assertAlmostEqual(pnl_["redeemed_shares"], 110558.323208, places=4)
        self.assertEqual(len(pnl_["latent_marks"]), 3)
        self.assertAlmostEqual(pnl_["latent_marks"][0]["pnl_usdc"], 894.60, places=1)
        self.assertAlmostEqual(pnl_["latent_marks"][-1]["pnl_usdc"], 65162.87, places=1)
        self.assertIsNone(pnl_["api_position"])
        profile_ = rep["profile"]
        self.assertEqual(profile_["proxy_kind"], "minimal_proxy")
        self.assertEqual(profile_["signer"], "0x3e0f9ada318fa8753a956a5074272e0279665953")
        self.assertEqual(profile_["signer_tx_count"], 0)
        self.assertAlmostEqual(profile_["observed_age_hours"], 81.49, places=1)
        self.assertAlmostEqual(profile_["funding_age_hours"], 98.22, places=1)
        self.assertEqual(rep["funding"]["mint_count"], 2)
        self.assertEqual(len(rep["funding"]["hops"]), 10)
        self.assertEqual(rep["meta"]["activity_counts"], {"MAKER_REBATE": 2, "REDEEM": 3, "REWARD": 12, "TRADE": 91, "YIELD": 23})
        self.assertEqual(len(rep["meta"]["market_breakdown"]), 9)
        self.assertAlmostEqual(rep["meta"]["market_breakdown"][0]["share"], 0.472, places=2)
        self.assertEqual(len(rep["meta"]["price_series"]), 206)
        self.assertEqual(len(rep["meta"]["price_moves"]), 0)
        self.assertEqual(len(rep["meta"]["window_fills"]), 5)
        self.assertEqual([p["price"] for p in rep["meta"]["post_event_prices"]], [0.0675, 0.105, 0.991])
        self.assertEqual(rep["meta"]["leading_event"]["kind"], "announcement")
        self.assertEqual(rep["meta"]["leading_event"]["seconds_after_last_buy"], 1540)
        self.assertEqual(len(rep["timeline"]), 48)
        susp = {e["code"] for e in rep["suspicion"]}
        temp = {e["code"] for e in rep["tempering"]}
        self.assertTrue({"fresh_wallet", "low_odds_contrarian", "burst_size", "single_market_concentration",
                         "monotheme", "probe_then_fund", "timing_tight", "signer_zero_tx"} <= susp)
        self.assertTrue({"prior_small_buys", "market_already_priced", "funding_not_identity", "not_proof"} <= temp)
        self.assertFalse(rep["meta"]["book_available"])
        self.assertEqual(rep["liquidity"]["article_claimed_pct"], 0.34)
        self.assertIsNone(rep["liquidity"]["simulated"])
        self.assertEqual(rep["liquidity"]["subsequent_flow"]["buys"]["fills"], 27)
        self.assertAlmostEqual(rep["liquidity"]["target_share_of_observed_buys_pct"], 62.52, places=1)
        statuses = [c["status"] for c in rep["meta"]["article_claims"]]
        self.assertEqual(len(statuses), 9)
        self.assertIn("unverified", statuses)
        self.assertIn("differs", statuses)

    def test_uma_report_reproduces_verified_numbers(self):
        rep = self.uma
        self.assertEqual(rep["case_id"], "uma")
        alert = rep["alert"]
        self.assertEqual(alert["kind"], "disputed_whale")
        self.assertEqual(alert["score"], 100)
        self.assertEqual(alert["trade_count"], 3)
        self.assertAlmostEqual(alert["shares"], 108135.0, places=4)
        self.assertAlmostEqual(alert["notional"], 75686.161, places=3)
        self.assertAlmostEqual(alert["vwap"], 0.699923, places=6)
        self.assertEqual(alert["as_of"], 1796592976)
        self.assertEqual(alert["window_start_at"], 1796591069)
        self.assertEqual(alert["first_alert_at"], 1796592976)
        self.assertEqual(alert["concentration"], 1.0)
        self.assertAlmostEqual(alert["observed_age_hours"], 0.5297, places=3)
        self.assertAlmostEqual(rep["profile"]["funding_age_hours"], 0.83, places=2)
        self.assertEqual(rep["profile"]["proxy_kind"], "minimal_proxy")
        self.assertEqual(rep["profile"]["signer"], "0x1863fb1d1242d49002ec493fa777a6a85f7020d2")
        self.assertAlmostEqual(rep["profile"]["pusd_balance"], 1.736499, places=6)
        self.assertAlmostEqual(rep["pnl"]["realized_pnl_usdc"], 22073.92, places=2)
        self.assertEqual(len(rep["pnl"]["latent_marks"]), 3)
        self.assertAlmostEqual(rep["pnl"]["latent_marks"][0]["pnl_usdc"], 1414.09, places=1)
        self.assertAlmostEqual(rep["pnl"]["latent_marks"][0]["pnl_pct"], 1.87, places=1)
        self.assertAlmostEqual(rep["pnl"]["latent_marks"][1]["pnl_usdc"], 24068.38, places=1)
        self.assertAlmostEqual(rep["pnl"]["latent_marks"][1]["pnl_pct"], 31.80, places=1)
        self.assertAlmostEqual(rep["pnl"]["latent_marks"][2]["pnl_usdc"], 23689.90, places=1)
        self.assertIsInstance(rep["pnl"]["api_position"], dict)
        funding_ = rep["funding"]
        self.assertEqual(len(funding_["hops"]), 9)
        self.assertEqual({h["chain"] for h in funding_["hops"]}, {"Tron", "Polygon", "Relay"})
        self.assertTrue(funding_["relay_used"])
        self.assertEqual(funding_["mint_count"], 2)
        self.assertIn("Tron", funding_["origin_summary"])
        liquidity = rep["liquidity"]
        sweep = liquidity["simulated"]["sweep"]
        self.assertEqual(liquidity["article_claimed_pct"], 0.74)
        self.assertAlmostEqual(sweep["filled_shares"], 78450.21472, places=3)
        self.assertAlmostEqual(sweep["consumed_pct_of_asks"], 0.05405, places=4)
        self.assertAlmostEqual(sweep["total_ask_usdc"], 1400335.06168, places=3)
        self.assertEqual(liquidity["simulated"]["book_summary"]["best_bid"], 0.942)
        self.assertEqual(liquidity["subsequent_flow"]["buys"]["fills"], 498)
        self.assertEqual(liquidity["subsequent_flow"]["buys"]["wallets"], 120)
        self.assertAlmostEqual(liquidity["target_share_of_observed_buys_pct"], 46.51, places=1)
        meta = rep["meta"]
        self.assertEqual(len(meta["price_series"]), 199)
        self.assertEqual(len(meta["price_moves"]), 8)
        self.assertEqual(len(meta["window_fills"]), 3)
        self.assertEqual(meta["activity_counts"], {"TRADE": 55})
        self.assertEqual(len(meta["market_breakdown"]), 2)
        self.assertAlmostEqual(meta["market_breakdown"][0]["share"], 0.7921, places=3)
        self.assertEqual([p["price"] for p in meta["post_event_prices"]], [0.6625, 0.542, 0.8415])
        self.assertEqual(meta["leading_event"]["kind"], "clarification")
        self.assertEqual(meta["leading_event"]["seconds_after_last_buy"], 1424)
        self.assertTrue(meta["book_available"])
        pre = meta["pre_notice_funding"]
        self.assertEqual(len(pre), 1)
        self.assertEqual(pre[0]["seconds_before"], 212)
        self.assertEqual(pre[0]["first_funding_at"], 1796589988)
        self.assertEqual(pre[0]["event_at"], 1796590200)
        self.assertEqual(len(rep["timeline"]), 34)
        susp = {e["code"] for e in rep["suspicion"]}
        temp = {e["code"] for e in rep["tempering"]}
        self.assertEqual(len(rep["suspicion"]), 13)
        self.assertEqual(len(rep["tempering"]), 11)
        self.assertTrue({"fresh_wallet", "contradicts_oracle_vote", "burst_size", "single_market_concentration",
                         "pre_notice_funding", "cross_chain_tron_relay", "case_context_notice"} <= susp)
        self.assertTrue({"prior_same_side_buyers", "not_low_odds", "post_notice_actions",
                         "same_minute_buyers", "post_signal_sellers", "case_context_no_link"} <= temp)
        claim_statuses = {c["item"]: c["status"] for c in meta["article_claims"]}
        self.assertEqual(claim_statuses["总投入"], "match")
        self.assertEqual(claim_statuses["UMA 投票"], "differs")
        self.assertEqual(claim_statuses["持仓状态（文章写作时）"], "outdated")
        self.assertEqual(claim_statuses["后续动向"], "new")

    def test_both_reports_are_two_sided_and_disclaimed(self):
        for rep in (self.nvidia, self.uma):
            self.assertGreaterEqual(len(rep["suspicion"]), 4)
            self.assertGreaterEqual(len(rep["tempering"]), 4)
            self.assertTrue(all(e["code"] and e["title"] for e in rep["suspicion"] + rep["tempering"]))
            self.assertGreaterEqual(len(rep["limitations"]), 4)
            self.assertTrue(any("不构成" in x for x in rep["limitations"]))
            self.assertGreaterEqual(len(rep["sources"]), 10)
            self.assertTrue(all(s.get("name") and s.get("url") for s in rep["sources"]))
            self.assertEqual(len(rep["meta"]["price_marks"]), 4)
            self.assertTrue(rep["meta"]["history_complete"])
            self.assertTrue(rep["meta"]["context_complete"])
            # alert payload carries UTC labels used by the UI
            for key in ("as_of_utc", "first_alert_at_utc", "window_start_at_utc", "market_url", "wallet_url"):
                self.assertTrue(rep["alert"][key])

    def test_case_specs_cover_both_articles(self):
        self.assertEqual(list(cases.CASE_SPECS), ["nvidia", "uma"])
        self.assertEqual(cases.NVIDIA.kind, "accumulation")
        self.assertEqual(cases.UMA.kind, "disputed_whale")
        self.assertTrue(cases.NVIDIA.article_url.startswith("https://deucalionn.vercel.app/"))
        self.assertTrue(cases.UMA.article_url.startswith("https://deucalionn.vercel.app/"))
        # Snapshots are archived real data: both have full wallet history and context trades.
        for spec in cases.CASE_SPECS.values():
            snap = cases.load_snapshot(spec)
            self.assertGreater(len(snap["wallet_trades"]["data"]), 50)
            self.assertGreater(len(snap["context_trades"]["data"]), 1000)


if __name__ == "__main__":
    unittest.main()
