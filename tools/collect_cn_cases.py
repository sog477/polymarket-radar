"""Collect real Chinese-topic search cases for EchoMarket (public, read-only).

Each case runs the same path a user gets in the local workbench:
  topics.search(query) -> pick a contract -> collect.live(slug) -> sources.enrich -> analyze/annotate.

Writes to reports/echomarket/cn-cases/ and reports/echomarket/cn-cases.json plus the
combined offline page reports/echomarket/EchoMarket.html (and the other archive pages).
Each snapshot stores the topic metadata (including the candidate prices / daily changes /
24h volumes seen at search time) under data["topic"]; cn-cases.json is built from that
snapshot, not from a fresh search.
Re-running with --skip-existing makes no network calls: trades, web sources and the
candidate list come from the saved snapshot, and the report is recomputed offline with
the current rules. Snapshots captured before data["topic"] existed are refreshed through
topics.search once (Gamma only) so their candidate details are recorded.
--refresh-materials keeps the saved trades and capture-time topic metadata, clears the
saved documents/channels, and only re-runs sources.enrich for fresh web sources.
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime
import gzip
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from polymarket_radar.echo import app, collect, sources, topics  # noqa: E402
from polymarket_radar.echo.review import annotate  # noqa: E402

OUT = ROOT / "reports/echomarket/cn-cases"
PUBLIC = ROOT / "reports/echomarket"

# (key, Chinese query, chosen contract slug or None for the first candidate, the user question
#  this case answers, and whether the case is expected to show a limit rather than a hit)
CASES = [
    dict(key="nvidia-china", query="英伟达 恢复 中国 AI 芯片 出货", slug=None,
         scenario="关心 AI 芯片与中美科技博弈的用户：想查英伟达是否恢复对华 AI 芯片出货。"),
    dict(key="fed-january", query="美联储 1月 利率 决议", slug=None,
         scenario="关心美联储决议的用户：想知道 2027 年 1 月美联储会不会加息。"),
    dict(key="china-gdp-q4", query="中国 GDP 四季度", slug=None,
         scenario="关心国内经济的用户：想查 2026 年四季度中国 GDP 增速落在哪个区间。"),
    dict(key="gold-4000", query="黄金 4000 美元", slug=None,
         scenario="关心金价的用户：输入“黄金 4000 美元”，想找 12 月金价是否触及 4000 的合约。"),
    dict(key="openai-default", query="OpenAI 违约 AI 债务", slug=None,
         scenario="关心 AI 泡沫与债务的用户：想查 OpenAI 或 AI 公司违约、债务风险的合约。"),
    dict(key="ukraine-ceasefire", query="俄乌 停火", slug=None,
         scenario="关心地缘冲突的用户：想查俄乌年底前是否停火。"),
    dict(key="us-shutdown", query="美国政府 停摆", slug=None,
         scenario="关心美国政治的用户：想查美国政府停摆相关合约，并观察“停摆”一词的字面误伤。"),
]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load_snapshot(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def find_choice(found, slug):
    if slug is None:
        if not found["candidates"]:
            return None
        return found["candidates"][0]["selected"]
    for candidate in found["candidates"]:
        if candidate["selected"]["slug"] == slug:
            return candidate["selected"]
    return None


def collect_case(case, *, skip_existing=False, refresh_materials=False, wait=0.8):
    folder = OUT / case["key"]
    folder.mkdir(parents=True, exist_ok=True)
    snap_path = folder / "snapshot.json.gz"
    report_path = folder / "report.json"
    if refresh_materials and snap_path.exists():
        # Keep the capture-time trades and topic metadata; only the web sources are re-fetched.
        data = load_snapshot(snap_path)
        data["documents"] = []
        data["channels"] = []
        sources.enrich(data, data.get("query") or case["query"], cutoff=None)
        time.sleep(wait)
        result = annotate(app.analyze(data))
        snap_path.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False, allow_nan=False).encode(),
                                            mtime=0))
        report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                               encoding="utf-8", newline="\n")
        (folder / "index.html").write_text(app.page([result]), encoding="utf-8", newline="\n")
        return dict(case=case, topic=data["topic"], data=data, result=result, reused=False, refreshed=True)
    if skip_existing and snap_path.exists():
        data = load_snapshot(snap_path)
        if topics.has_topic(data):
            # Offline recompute: no network call. The report and page keep the capture-time
            # candidate details stored in the snapshot, re-screened with the current rules.
            result = annotate(app.analyze(data))
            report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                   encoding="utf-8", newline="\n")
            (folder / "index.html").write_text(app.page([result]), encoding="utf-8", newline="\n")
            return dict(case=case, topic=data["topic"], data=data, result=result, reused=True)
        # Older snapshots only stored candidate slugs: fetch the candidate list once (Gamma only)
        # to record the details, keep the saved trades, and persist the enriched snapshot.
        found = topics.search(case["query"])
        pick = find_choice(found, case.get("slug"))
        if pick is None:
            raise SystemExit(f"{case['key']}: no candidate for {case['query']!r}")
        data["topic"] = topics.topic_meta(found, pick["slug"])
        result = annotate(app.analyze(data))
        snap_path.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False, allow_nan=False).encode(), mtime=0))
        report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                               encoding="utf-8", newline="\n")
        (folder / "index.html").write_text(app.page([result]), encoding="utf-8", newline="\n")
        return dict(case=case, topic=data["topic"], data=data, result=result, reused=True)
    found = topics.search(case["query"])
    pick = find_choice(found, case.get("slug"))
    if pick is None:
        raise SystemExit(f"{case['key']}: no candidate for {case['query']!r}")
    data = collect.live(pick["slug"], pick["outcomes"][0], 3)
    data["topic"] = topics.topic_meta(found, pick["slug"])
    data["query"] = case["query"]
    sources.enrich(data, case["query"], cutoff=None)
    time.sleep(wait)
    result = annotate(app.analyze(data))
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    snap_path.write_bytes(gzip.compress(raw, mtime=0))
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                           encoding="utf-8", newline="\n")
    (folder / "index.html").write_text(app.page([result]), encoding="utf-8", newline="\n")
    return dict(case=case, topic=data["topic"], data=data, result=result, reused=False)


def summarize(entry):
    case, topic, result = entry["case"], entry["topic"], entry["result"]
    folder = OUT / case["key"]
    docs = result["documents"]
    by = {}
    for d in docs:
        kind = d.get("kind", "?")
        by[kind] = by.get(kind, 0) + 1
    channels = [dict(name=c.get("name"), total=c.get("total"), window=c.get("window"),
                     kept=c.get("kept"), truncated=c.get("truncated", 0),
                     dropped=c.get("dropped"), required=c.get("required"),
                     screened=c.get("screened"), examples=[e.get("title", "")[:110] for e in (c.get("examples") or [])],
                     error=c.get("error"))
                for c in result.get("channels", [])]
    chosen = topic.get("selected") or {}
    return dict(
        key=case["key"], input=case["query"], scenario=case["scenario"],
        query=topic["query"], translation=topic["translation"], keywords=topic["keywords"],
        unmapped=topic["unmapped"], observed_events=topic["observed_events"],
        candidates_total=topic["candidates_total"], candidates=[dict(
            event_slug=c["event_slug"], title=c["title"], screening=c["screening"],
            chosen=bool(c["selected"]["slug"] == chosen.get("slug")),
            slug=c["selected"]["slug"], question=c["selected"]["question"], outcomes=c["selected"]["outcomes"],
            price=c["selected"]["price"], change_pp=c["selected"]["change_pp"],
            volume_24h=c["selected"]["volume_24h"], score=c["selected"]["score"],
            matched=c["selected"]["matched"]) for c in topic["candidates"]],
        removed=topic["removed"], near_misses=topic.get("near_misses", []),
        selected=dict(slug=chosen.get("slug"), question=chosen.get("question"), outcomes=chosen.get("outcomes"),
                      price=chosen.get("price"), change_pp=chosen.get("change_pp"),
                      volume_24h=chosen.get("volume_24h"), url=chosen.get("url"), score=chosen.get("score"),
                      matched=chosen.get("matched")),
        collected=result.get("collected"), cutoff=result.get("cutoff"),
        title=result.get("title"), condition_id=result.get("condition_id"), outcome=result.get("outcome"),
        status=result.get("status"), counts=result.get("counts"), coverage=result.get("coverage"),
        independence=dict(counts=(result.get("independence") or {}).get("counts"),
                          document_counts=(result.get("independence") or {}).get("document_counts"),
                          candidates=((result.get("independence") or {}).get("candidates") or {}).get("counts")),
        documents_by_kind=by, channels=channels,
        documents=[dict(id=d["id"], kind=d["kind"], source=d["source"], title=d["title"],
                        url=d["url"], t=d["t"], reviewed=d["reviewed"],
                        candidate=d.get("candidate"), relay_hint=d.get("relay_hint"),
                        match=d.get("match"),
                        flags=(d.get("review") or {}).get("flags", []))
                   for d in docs],
        snapshot_sha256=sha((folder / "snapshot.json.gz").read_bytes()),
        report_sha256=sha((folder / "report.json").read_bytes()),
        files=dict(snapshot=f"cn-cases/{case['key']}/snapshot.json.gz",
                   report=f"cn-cases/{case['key']}/report.json",
                   page=f"cn-cases/{case['key']}/index.html"),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-existing", action="store_true",
                        help="reuse snapshots already under reports/echomarket/cn-cases/")
    parser.add_argument("--refresh-materials", action="store_true",
                        help="keep saved trades/topic, re-fetch only web sources and recompute")
    parser.add_argument("--only", action="append", default=[],
                        help="collect only this case key (repeatable)")
    args = parser.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    entries = []
    for case in CASES:
        if args.only and case["key"] not in args.only:
            continue
        try:
            entry = collect_case(case, skip_existing=args.skip_existing,
                                 refresh_materials=args.refresh_materials)
        except Exception as exc:  # leave a trace, keep going with the other cases
            print(f"!! {case['key']}: {type(exc).__name__}: {exc}", flush=True)
            continue
        entries.append(entry)
        r = entry["result"]
        print(f"OK {case['key']}: {r['status']} docs={len(r['documents'])} "
              f"channels={len(r['channels'])} collected={r.get('collected')} reused={entry['reused']} "
              f"refreshed={bool(entry.get('refreshed'))}", flush=True)
    summary_path = PUBLIC / "cn-cases.json"
    old = {}
    if summary_path.exists():
        try:
            old = {x["key"]: x for x in json.loads(summary_path.read_text(encoding="utf-8")).get("cases", [])}
        except (ValueError, KeyError):
            old = {}
    new = {}
    for entry in entries:
        new[entry["case"]["key"]] = summarize(entry)
    merged = dict(old)
    merged.update(new)
    ordered = [merged[c["key"]] for c in CASES if c["key"] in merged]
    payload = dict(version="echo-cn-cases-1",
                   generated_utc=datetime.now(UTC).isoformat(timespec="seconds"),
                   note="实时公开检索快照，所有材料均未人工核实；候选与保留数量不是准确率或相关性结论。",
                   count=len(ordered), cases=ordered)
    summary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                            encoding="utf-8", newline="\n")
    # Refresh the combined page and archive pages only when this run has every case.
    if len(new) == len(CASES) and len(ordered) == len(CASES):
        # The online-only topic history is seeded from the saved capture-time metadata; the
        # offline combined page renders each case's topic path from report["topic"].
        reports = [entry["result"] for entry in entries if entry["case"]["key"] in new]
        history = [entry["topic"] for entry in entries if entry["case"]["key"] in new]
        # Existing archive reports first (archived Satoshi + synthetic demo), then the real
        # Chinese-topic cases in the order they were searched.
        archived = app.annotate(app.analyze(collect.satoshi()))
        demo = app.annotate(app.analyze(collect.simulation()))
        page_reports = [archived, demo] + reports
        (PUBLIC / "EchoMarket.html").write_text(app.page(page_reports, None, history), encoding="utf-8",
                                               newline="\n")
        folder = PUBLIC / "evidence"
        for name in ("satoshi", "live-satoshi", "lutnick"):
            # Evidence-test reports are frozen at their capture-time rules; render report.json as is.
            rr = json.loads((folder / (name + ".report.json")).read_text(encoding="utf-8"))
            (folder / (name + ".index.html")).write_text(app.page([rr]), encoding="utf-8", newline="\n")
        print(f"wrote {PUBLIC / 'EchoMarket.html'} ({len(page_reports)} reports, {len(history)} topics)", flush=True)
    else:
        print(f"kept {PUBLIC / 'EchoMarket.html'} unchanged: {len(ordered)}/{len(CASES)} cases present", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
