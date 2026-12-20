"""Optional: re-create raw research cohorts from pinned archive bytes in a NEW folder."""

import gzip
import hashlib
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = json.loads((HERE / "source.json").read_text())


def fetch(filename, start, length, want, out):
    for retry in range(4):
        try:
            req = urllib.request.Request(SPEC["source"] + filename)
            if length:
                req.add_header("Range", f"bytes={start}-{start + length - 1}")
            with urllib.request.urlopen(req, timeout=180) as r:
                if length and r.status != 206:
                    raise ValueError("a byte-range response is required")
                h = hashlib.sha256()
                out.seek(start)
                while piece := r.read(2**20):
                    out.write(piece)
                    h.update(piece)
                if h.hexdigest() != want:
                    raise ValueError("archive digest mismatch")
            return
        except OSError:
            if retry == 3:
                raise
            time.sleep(3**retry)


def download():
    with open("markets.parquet", "xb") as f:
        fetch("markets.parquet", 0, None, SPEC["markets"], f)
    with open("users.parquet", "xb") as f:
        # Sparse file: only the required row groups plus the file footer are populated.
        f.truncate(SPEC["users_bytes"])
        n = 16777216
        fetch("users.parquet", SPEC["users_bytes"] - n, n, SPEC["suffix"], f)
        for offset, sha in SPEC["chunks"].items():
            fetch("users.parquet", int(offset), SPEC["chunk_bytes"], sha, f)
            print("checked", offset, flush=True)


def run(*args):
    subprocess.run([sys.executable, str(Path("code") / args[0]), *args[1:]], check=True)


def compare(name):
    def rows(path):
        with gzip.open(path, "rt", encoding="utf8") as f:
            return json.load(f)

    if rows(Path("code") / name) != rows(HERE / name):
        raise ValueError("slice mismatch: " + name)
    print("verified", name)


if __name__ == "__main__":
    import duckdb

    if duckdb.__version__ != "2.0.1":
        raise ValueError("use DuckDB 2.0.1 for stable hash ordering")
    if Path("code").exists() or Path("work").exists():
        raise ValueError("use a new working directory")
    Path("code").mkdir()
    for path in [*HERE.glob("*.py"), HERE / "protocol.json"]:
        shutil.copy2(path, "code")
    download()
    run("screen.py")
    run("cohort.py")
    run("labels.py", "train")
    compare("train.json.gz")
    # Use the exact training gzip for its digest; gzip includes non-data header metadata.
    shutil.copy2(HERE / "train.json.gz", "code")
    shutil.copy2(HERE / "locked.json", "code")
    run("labels.py", "blind")
    compare("blind.json.gz")
    for cmd in ["select", "train", "blind"]:
        run("strong.py", cmd)
    for part in ["train", "blind"]:
        compare("strong/" + part + ".json.gz")
    run("extension.py", "build")
    for part in ["60", "80"]:
        run("extension.py", part)
        compare("extension" + part + "/blind.json.gz")
    run("topics.py", "--from-archive")
    compare("topics.json.gz")
