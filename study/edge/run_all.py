"""Offline rebuild of derived reports and ledgers from distributed data slices."""

import subprocess, sys
from pathlib import Path

for name in (
    "cases_edge",
    "replay_edge",
    "wallets",
    "confirm",
    "dispute",
    "recheck",
    "summary",
):
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name(name + ".py"))], check=True
    )
