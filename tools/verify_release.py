"""Validate the distributed study files and run both test suites offline."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EDGE = Path("study/edge")
NR = EDGE / "NR27"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(root):
    for manifest in (EDGE / "checksums.txt", NR / "checksums.txt", NR / "locked.sha256"):
        lines = (root / manifest).read_text(encoding="utf8").splitlines()
        if not lines:
            raise SystemExit(f"Empty manifest: {manifest}")
        for line in lines:
            expected, name = line.split("  ", 1)
            path = root / manifest.parent / name
            if not path.is_file() or digest(path) != expected:
                raise SystemExit(f"Missing or changed: {path}")
        print(f"OK  {manifest} ({len(lines)})", flush=True)


def run(folder, *args):
    print("+", *args, flush=True)
    subprocess.run([sys.executable, "-B", "-X", "utf8", *args], cwd=folder, check=True)


def check_copy(full):
    # Work on a fresh copy so archived evidence is never overwritten.
    with tempfile.TemporaryDirectory(prefix="radar-") as tmp:
        tree = Path(tmp) / "polymarket-radar"
        for name in ("study", "data/cases", "polymarket_radar", "finhot", "tests", "examples", "tools"):
            shutil.copytree(ROOT / name, tree / name, ignore=shutil.ignore_patterns(
                "__pycache__", "*.parquet", "*.tmp", "cache", "part[0-9]*"))
        shutil.copyfile(ROOT / "data/nvidia_wallet_trades.json", tree / "data/nvidia_wallet_trades.json")
        run(tree, "-m", "unittest", "discover", "-s", "tests")
        run(tree / NR, "test_nr.py")
        if not full:
            return
        for name in ("run", "run_depth", "export_depth", "validation/evaluate",
                     "validation/robustness", "validation/prior", "validation/topics",
                     "edge/run_all"):
            run(tree, "study/" + name + ".py")
        run(tree, "-m", "polymarket_radar", "echo", "--case", "satoshi", "--out", "echo-test")
        if digest(tree / "echo-test/report.json") != digest(ROOT / "reports/echomarket/report.json"):
            raise SystemExit("EchoMarket archive mismatch")
        for name in ("previous.py", "replay.py", "check.py"):
            run(tree / NR, name)
        # Compare to the original manifests, even if a script rewrites one.
        for path in (ROOT / "study").rglob("*"):
            if path.is_file() and path.suffix in {".csv", ".json", ".txt", ".sha256"}:
                rel = path.relative_to(ROOT)
                if not (tree / rel).is_file() or digest(path) != digest(tree / rel):
                    raise SystemExit(f"Replay mismatch: {rel}")
        verify(tree)
        print("Offline replay matches the archived reports and ledgers.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="store_true", help="rebuild reports in a temporary copy")
    args = parser.parse_args()
    verify(ROOT)
    check_copy(args.replay)
