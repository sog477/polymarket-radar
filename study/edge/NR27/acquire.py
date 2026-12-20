import json, hashlib, urllib.request as u, shutil, time, concurrent.futures as cf
from pathlib import Path


def digest(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def get(pair):
    d, meta = pair
    dest = Path("data", d + ".parquet")
    url = (
        "https://huggingface.co/datasets/Joseph3222/polymarket-orderbook/resolve/main/"
        + meta["path"]
    )
    if dest.exists() and digest(dest) == meta["lfs"]["oid"]:
        return
    tmp = dest.with_suffix(".tmp")
    for retry in range(3):
        try:
            with u.urlopen(url, timeout=180) as f, tmp.open("wb") as out:
                shutil.copyfileobj(f, out, 2**20)
            if digest(tmp) != meta["lfs"]["oid"]:
                raise ValueError("source hash changed")
            tmp.replace(dest)
            print(d, dest.stat().st_size, flush=True)
            return
        except OSError as ex:
            print(d, ex, flush=True)
            time.sleep(3)
    raise OSError(d)


if __name__ == "__main__":
    Path("data").mkdir(exist_ok=True)
    with cf.ThreadPoolExecutor(4) as pool:
        list(pool.map(get, json.load(open("objects.json")).items()))
