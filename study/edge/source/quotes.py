from acquire import *

os.makedirs("q", exist_ok=True)


def quote(r):
    url = (
        "https://huggingface.co/datasets/DineshKumar8399/polymarket-orderbook-dataset/resolve/main/"
        + r["path"]
    )
    name = r["path"].split("=")[1][:10] + ".parquet" if "/" in r["path"] else r["path"]
    download("q/" + name, url, None, r["size"])


with cf.ThreadPoolExecutor(5) as p:
    list(
        p.map(
            quote,
            [r for r in json.load(open("dtree")) if r["path"].endswith(".parquet")],
        )
    )
