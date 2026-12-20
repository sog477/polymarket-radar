from acquire import *

a, b = 1783641600, 1789351200
lo, hi = db.sql(
    f"""select min(coalesce(dictionary_page_offset,data_page_offset)),max(coalesce(dictionary_page_offset,data_page_offset)+total_compressed_size) from parquet_metadata('users.parquet') where row_group_id in (select row_group_id from parquet_metadata('users.parquet') where path_in_schema='timestamp' and stats_max_value::bigint>={a} and stats_min_value::bigint<{b})"""
).fetchall()[0]
print(lo, hi, flush=True)


def piece(start):
    n = min(90000000, hi - start)
    name = f"uma{start}"
    if os.path.exists(name + ".done"):
        return
    download(name, spec["source"] + "users.parquet", start, n)
    with open("users.parquet", "r+b") as f:
        f.seek(start)
        f.write(open(name, "rb").read())
    os.remove(name)
    open(name + ".done", "w").close()


while not all(os.path.exists(d + ".ok") for d in days[-2:]):
    time.sleep(3)
with cf.ThreadPoolExecutor(4) as p:
    list(p.map(piece, range(lo, hi, 90000000)))
