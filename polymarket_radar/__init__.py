"""Polymarket Radar: public-data anomaly detection and forensic reports.

Read-only by design: it finds wallets whose public fills look like informed
trading, profiles them, traces their funding, and writes a two-sided report.
It never places orders and never asserts insider trading.
"""

from .detector import (
    DisputedConfig,
    RadarConfig,
    detect_accumulation,
    detect_disputed_whales,
    find_candidates,
    find_disputed_candidates,
)
from .models import Alert, ForensicReport, Market, OrderBook, TimelineEvent, Trade, WalletProfile

__all__ = [
    "Alert",
    "DisputedConfig",
    "ForensicReport",
    "Market",
    "OrderBook",
    "RadarConfig",
    "TimelineEvent",
    "Trade",
    "WalletProfile",
    "detect_accumulation",
    "detect_disputed_whales",
    "find_candidates",
    "find_disputed_candidates",
]
__version__ = "0.2.0"
