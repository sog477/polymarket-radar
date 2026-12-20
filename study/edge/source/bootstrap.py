"""Create a sparse local source file from a pinned revision, in a fresh cache only."""

from acquire import *
from pathlib import Path
import shutil

assert not Path("users.parquet").exists()
shutil.copyfile("../protocol.json", "protocol.json")
n = 2**24
download("footer", spec["source"] + "users.parquet", spec["users_bytes"] - n, n)
assert hashlib.sha256(Path("footer").read_bytes()).hexdigest() == spec["suffix"]
with open("users.parquet", "xb") as f:
    f.seek(spec["users_bytes"] - n)
    f.write(Path("footer").read_bytes())
download("markets.parquet", spec["source"] + "markets.parquet", None, 840278409)
with open("markets.parquet", "rb") as f:
    assert hashlib.file_digest(f, "sha256").hexdigest() == spec["markets"]
