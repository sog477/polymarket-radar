import duckdb as db, os, json, concurrent.futures as cf, time, urllib.request as u, hashlib, datetime as dt

spec = json.load(open("../../validation/source.json"))
tree = json.load(open("jtree"))
days = [
    "2026-" + d for d in ("02-26", "03-30", "04-22", "05-20", "06-24", "07-22", "08-05")
]


def download(k, url, start, length):
    if os.path.exists(k) and os.path.getsize(k) == length:
        return
    for i in range(3):
        try:
            s = time.time()
            with (
                u.urlopen(
                    u.Request(
                        url,
                        headers={"Range": f"bytes={start}-{start + length - 1}"}
                        if start != None
                        else {},
                    ),
                    timeout=150,
                ) as r,
                open(k + ".tmp", "wb") as f,
            ):
                if start != None:
                    assert r.status == 206 and r.headers["Content-Range"].startswith(
                        "bytes " + str(start) + "-"
                    )
                h = hashlib.sha256()
                while chunk := r.read(1024 * 1024):
                    h.update(chunk)
                    f.write(chunk)
            assert os.path.getsize(k + ".tmp") == length
            os.replace(k + ".tmp", k)
            print(k, length, h.hexdigest(), round(time.time() - s, 1), flush=True)
            return
        except Exception as e:
            print(k, repr(e), flush=True)
            time.sleep(3)
    raise ValueError(k)


def users(day):
    t = int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.UTC).timestamp())
    lo, hi = (
        db.connect()
        .execute(
            f"""select min(coalesce(dictionary_page_offset,data_page_offset)),max(coalesce(dictionary_page_offset,data_page_offset)+total_compressed_size) from parquet_metadata('users.parquet') where row_group_id in (select row_group_id from parquet_metadata('users.parquet') where path_in_schema='timestamp' and stats_max_value::bigint>={t - 3600} and stats_min_value::bigint<{t + 86400})"""
        )
        .fetchone()
    )
    print(day, lo, hi, flush=True)
    for start in range(lo, hi, 90000000):
        n = min(90000000, hi - start)
        name = f"part{start}"
        download(name, spec["source"] + "users.parquet", start, n)
        with open("users.parquet", "r+b") as f:
            f.seek(start)
            f.write(open(name, "rb").read())
        os.remove(name)
    open(day + ".ok", "w").write(str(lo) + " " + str(hi))


def book(day):
    row = next(
        f for f in tree if f["path"] == f"orderbook_1min/date={day}/data_0.parquet"
    )
    url = (
        "https://huggingface.co/datasets/Joseph3222/polymarket-orderbook/resolve/main/"
        + row["path"]
    )
    download(day + ".parquet", url, None, row["size"])


if __name__ == "__main__":
    with cf.ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(func, d) for d in days for func in (users, book)]
        for j in jobs:
            j.result()
