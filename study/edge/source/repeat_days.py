from acquire import book
from pathlib import Path
import shutil

shutil.copyfile("../wallet_trades.csv", "wallet_trades.csv")
for dt in ("2026-08-08", "2026-08-09"):
    book(dt)
