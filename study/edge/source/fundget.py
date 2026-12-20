from acquire import *


def risk():
    url = "https://huggingface.co/datasets/Qaisss/polymarket_wallet_risk_fact/resolve/main/polymarket_wallet_risk_fact.csv"
    with u.urlopen(url, timeout=120) as r:
        open("risk.csv", "wb").write(r.read())


def block(start):
    n = spec["chunk_bytes"]
    name = "part" + str(start)
    download(name, spec["source"] + "users.parquet", start, n)
    assert (
        hashlib.sha256(open(name, "rb").read()).hexdigest()
        == spec["chunks"][str(start)]
    )
    with open("users.parquet", "r+b") as f:
        f.seek(start)
        f.write(open(name, "rb").read())
    os.remove(name)


hi = db.sql(
    """select max(coalesce(dictionary_page_offset,data_page_offset)+total_compressed_size) from parquet_metadata('users.parquet') where row_group_id in (select row_group_id from parquet_metadata('users.parquet') where path_in_schema='timestamp' and stats_min_value::bigint<1725926400)"""
).fetchall()[0][0]
print(hi, flush=True)
with cf.ThreadPoolExecutor(3) as ex:
    job = ex.submit(risk)
    list(ex.map(block, range(0, hi, spec["chunk_bytes"])))
    job.result()
