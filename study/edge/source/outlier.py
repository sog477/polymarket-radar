from acquire import *

day = "2026-07-10"
book(day)
print(
    db.sql("""select asset_id,minute_ts,bids_json,asks_json from '2026-07-10.parquet'
where condition_id='0x5a3b7dc545321b040bb6d2b0b65ae73b14cdfbbbf9f834988cf2df2878fe2bb9'
and minute_ts between 1783686600 and 1783688400
order by minute_ts""")
    .fetchall()
    .__str__()[:1000]
)
db.execute("""copy (select asset_id,minute_ts,bids_json,asks_json from '2026-07-10.parquet'
where condition_id='0x5a3b7dc545321b040bb6d2b0b65ae73b14cdfbbbf9f834988cf2df2878fe2bb9'
and minute_ts between 1783686600 and 1783690800
order by minute_ts,asset_id) to 'outlier.json.gz' (format json, array true,compression gzip)""")
