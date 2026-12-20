"""Server-side HTML for the local workbench.

No external assets, no CDN, no JS framework: one inline stylesheet, a few
lines of vanilla JS for the timeline filter / scan button, and an inline SVG
price chart. Everything shown comes from the SQLite store (reports + alerts),
so the pages work offline against archived snapshots.
"""

from __future__ import annotations

import html
import math
import re
from typing import Any

from . import render
from .render import (
    KIND_LABELS,
    claim_label,
    event_line,
    fmt_num,
    fmt_pct,
    fmt_utc,
    headline,
    short_hash,
)

CASE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")

CSS = """
:root{
  --bg:#f3f1ec; --panel:#fffdf9; --ink:#1b1e23; --muted:#666c75; --line:#e3ded3;
  --navy:#16263d; --navy-2:#22395a; --amber:#c98a12; --red:#b42318; --red-bg:#fdecea;
  --green:#0e6b4a; --green-bg:#e7f4ee; --blue:#1f5fa8; --blue-bg:#e8f0fb;
  --mono:ui-monospace,"Cascadia Code","SFMono-Regular",Consolas,monospace;
  --sans:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.62 var(--sans);}
a{color:var(--blue);text-decoration:none}
a:hover{text-decoration:underline}
code,.mono{font-family:var(--mono);font-size:12.5px}
.topbar{background:linear-gradient(180deg,#16263d,#1c304d);color:#eef3f8;padding:0 28px;display:flex;align-items:center;gap:26px;height:58px;position:sticky;top:0;z-index:20;box-shadow:0 2px 10px rgba(10,20,35,.25)}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:16px;letter-spacing:.02em;color:#fff}
.brand .logo{width:26px;height:26px;border-radius:7px;background:radial-gradient(circle at 35% 35%,#ffd66b,#c98a12 70%);display:inline-flex;align-items:center;justify-content:center;color:#16263d;font-weight:800;font-size:14px}
.topbar nav{display:flex;gap:6px;flex:1}
.topbar nav a{color:#c9d6e8;padding:8px 12px;border-radius:8px;font-size:13.5px}
.topbar nav a:hover{background:rgba(255,255,255,.09);text-decoration:none;color:#fff}
.topbar nav a.active{background:rgba(255,255,255,.15);color:#fff;font-weight:600}
.topbar .meta{font-size:12px;color:#9fb2cb;font-family:var(--mono)}
.wrap{max-width:1240px;margin:0 auto;padding:24px 28px 70px}
.banner{background:#fff8e6;border:1px solid #f0d9a0;border-left:5px solid var(--amber);border-radius:10px;padding:12px 16px;margin:0 0 18px;font-size:13.5px;color:#4d3b0c}
.banner strong{color:#3a2c08}
.banner.info{background:#eef4fb;border-color:#c9dbf1;border-left-color:var(--blue);color:#1d3a5c}
.banner.warn{background:var(--red-bg);border-color:#f3c4bf;border-left-color:var(--red);color:#6b160f}
.hero{display:flex;gap:18px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;margin-bottom:16px}
.hero h1{margin:0 0 6px;font-size:25px;line-height:1.3;letter-spacing:-.01em}
.hero .sub{color:var(--muted);font-size:13px}
.hero .sub a{font-weight:600}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.chip{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid transparent;white-space:nowrap}
.chip.neutral{background:#ece9e1;color:#454a52;border-color:#ddd8cc}
.chip.navy{background:#e3eaf4;color:#1c3557;border-color:#c8d6e8}
.chip.amber{background:#fdf1d7;color:#7a5205;border-color:#efd59a}
.chip.red{background:var(--red-bg);color:var(--red);border-color:#f3c4bf}
.chip.green{background:var(--green-bg);color:var(--green);border-color:#bfe0d0}
.chip.blue{background:var(--blue-bg);color:var(--blue);border-color:#c5d8ef}
.chip.lg{font-size:13px;padding:5px 12px}
.score{display:inline-flex;flex-direction:column;align-items:center;justify-content:center;min-width:86px;padding:10px 14px;border-radius:14px;color:#fff;background:var(--navy);box-shadow:inset 0 0 0 1px rgba(255,255,255,.12)}
.score .num{font-size:30px;font-weight:800;line-height:1.05;font-family:var(--mono)}
.score .den{font-size:11px;opacity:.75}
.score .lbl{font-size:11px;opacity:.85;margin-top:2px}
.score.high{background:linear-gradient(160deg,#a42a1c,#7a1810)}
.score.mid{background:linear-gradient(160deg,#b87a0e,#8a5704)}
.score.low{background:linear-gradient(160deg,#3c5675,#263b55)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin-bottom:18px;box-shadow:0 1px 2px rgba(20,25,35,.04)}
.card > h2,.card > .card-head h2{margin:0;font-size:16.5px;letter-spacing:.01em}
.card > .card-head{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin-bottom:12px;flex-wrap:wrap}
.card .hint{color:var(--muted);font-size:12.5px}
.section-num{color:var(--amber);font-family:var(--mono);font-weight:700;margin-right:6px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(172px,1fr));gap:12px;margin-bottom:18px}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:13px 15px}
.tile .k{font-size:12px;color:var(--muted);margin-bottom:3px}
.tile .v{font-size:20px;font-weight:750;font-family:var(--mono);letter-spacing:-.01em}
.tile .v.small{font-size:15px}
.tile .s{font-size:11.5px;color:var(--muted);margin-top:2px}
.tile.good .v{color:var(--green)}
.tile.bad .v{color:var(--red)}
.tile.warn .v{color:#8a5704}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}
@media(max-width:980px){.grid2,.grid3{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;font-size:11.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:650;padding:7px 9px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:7px 9px;border-bottom:1px solid #eee9df;vertical-align:top}
tr:last-child td{border-bottom:none}
td.num,th.num{text-align:right;font-family:var(--mono);white-space:nowrap}
.table-wrap{overflow-x:auto}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;font-size:13px}
.kv dt{color:var(--muted)}
.kv dd{margin:0;word-break:break-word}
.muted{color:var(--muted)}
.small{font-size:12.5px}
.nowrap{white-space:nowrap}
.break{word-break:break-all}
ul.clean{margin:6px 0 0;padding-left:18px}
ul.clean li{margin:3px 0}
.evidence{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:980px){.evidence{grid-template-columns:1fr}}
.side{border-radius:13px;border:1px solid var(--line);background:var(--panel);overflow:hidden}
.side .side-head{padding:12px 16px;font-weight:700;display:flex;justify-content:space-between;align-items:center;font-size:14.5px}
.side.suspicion .side-head{background:#fbeeec;color:#7c1d14;border-bottom:1px solid #f3c4bf}
.side.tempering .side-head{background:#e9f4ee;color:#0b5239;border-bottom:1px solid #bfe0d0}
.side ol{margin:0;padding:6px 16px 12px 34px}
.side ol li{padding:8px 0;border-bottom:1px dashed #eadfd2}
.side ol li:last-child{border-bottom:none}
.side .ev-title{font-weight:650;font-size:13.5px}
.side .ev-detail{color:#3c424b;font-size:12.8px;margin-top:2px}
.ev-code{font-family:var(--mono);font-size:11px;color:var(--muted);background:#f1eee6;border-radius:5px;padding:1px 6px;margin-left:6px;white-space:nowrap}
.tl{list-style:none;margin:0;padding:0}
.tl li{display:grid;grid-template-columns:150px 96px 1fr;gap:10px;padding:7px 4px;border-bottom:1px solid #eee9df;font-size:13px;align-items:start}
.tl li:last-child{border-bottom:none}
.tl .t{font-family:var(--mono);font-size:12px;color:var(--muted);white-space:nowrap;padding-top:1px}
.tl .d{color:#4a5058;font-size:12.5px;margin-top:1px}
.tl li.hidden{display:none}
.filters{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;align-items:center}
.btn{border:1px solid var(--line);background:#fff;border-radius:8px;padding:5px 11px;font-size:12.5px;cursor:pointer;color:#343a42;font-family:var(--sans)}
.btn:hover{background:#f5f2ea}
.btn.active{background:var(--navy);color:#fff;border-color:var(--navy)}
.btn.primary{background:var(--amber);border-color:var(--amber);color:#2b1f02;font-weight:650}
.btn.primary:hover{background:#b97e0d}
.btn:disabled{opacity:.55;cursor:default}
.funding{display:flex;flex-direction:column;gap:0}
.hop{display:grid;grid-template-columns:38px 1fr;gap:12px;position:relative;padding-bottom:14px}
.hop:before{content:"";position:absolute;left:17px;top:30px;bottom:-2px;width:2px;background:#e2dccf}
.hop:last-child:before{display:none}
.hop .dot{width:36px;height:36px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-family:var(--mono);font-weight:700;font-size:13px;color:#fff;background:var(--navy-2);z-index:1;box-shadow:0 0 0 3px var(--panel)}
.hop.tron .dot{background:#b4232a}
.hop.relay .dot{background:#6741d9}
.hop.polygon .dot{background:#3568a8}
.hop.mint .dot{background:#0e6b4a}
.hop .box{background:#fbf9f4;border:1px solid var(--line);border-radius:10px;padding:9px 12px;font-size:12.8px}
.hop .box .line1{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-weight:600}
.hop .box .line2{color:var(--muted);margin-top:2px;font-family:var(--mono);font-size:11.5px;word-break:break-all}
.hop .box .line3{color:#3f454d;margin-top:3px}
.chartbox{background:#fbfaf6;border:1px solid var(--line);border-radius:12px;padding:8px 6px 2px}
.chartbox svg{width:100%;height:auto;display:block}
.legend{display:flex;gap:14px;flex-wrap:wrap;padding:6px 12px 8px;font-size:12px;color:var(--muted)}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;vertical-align:-1px}
.bar-track{background:#f0ece3;border-radius:4px;height:8px;min-width:70px;overflow:hidden}
.bar{height:8px;border-radius:4px;background:var(--blue)}
.bar.sell{background:#c98a12}
.bar.mine{background:var(--red)}
.bars{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.case-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:18px;margin-bottom:18px}
.case-card{display:flex;flex-direction:column;gap:10px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px 20px;box-shadow:0 1px 2px rgba(20,25,35,.04);color:inherit}
.case-card:hover{border-color:#c9bfa9;text-decoration:none;box-shadow:0 4px 14px rgba(20,25,35,.08)}
.case-card h3{margin:0;font-size:16px;line-height:1.35}
.case-card .row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.case-card .nums{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:2px}
.case-card .nums div{background:#f7f4ee;border-radius:9px;padding:7px 9px}
.case-card .nums .k{font-size:11px;color:var(--muted)}
.case-card .nums .v{font-family:var(--mono);font-weight:700;font-size:13.5px}
.case-card .go{font-weight:650;font-size:13px;color:var(--blue)}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
.toolbar select,.toolbar input{font:inherit;font-size:13px;padding:5px 8px;border:1px solid var(--line);border-radius:8px;background:#fff}
.status-dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#9aa1ab;margin-right:6px}
.status-dot.ok{background:#1f9d6b}
.status-dot.fail{background:#d0453a}
.status-dot.run{background:#d99a16}
.foot{color:var(--muted);font-size:12px;text-align:center;margin-top:30px}
.empty{padding:22px;text-align:center;color:var(--muted);border:1px dashed var(--line);border-radius:12px;background:#faf8f3}
.claims-status{font-weight:650;white-space:nowrap}
.st-match{color:var(--green)} .st-close{color:#2d7a57} .st-differs{color:var(--red)}
.st-unverified{color:#8a5704} .st-outdated{color:#68707a} .st-new{color:var(--blue)} .st-info{color:var(--muted)}
.banner-row{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0 0}
.filters .count{font-size:12px;color:var(--muted);margin-left:auto}
"""

JS = """
(function(){
  var buttons = document.querySelectorAll('[data-tl-filter]');
  var items = document.querySelectorAll('.tl li[data-kind]');
  buttons.forEach(function(btn){
    btn.addEventListener('click', function(){
      buttons.forEach(function(b){ b.classList.remove('active'); });
      btn.classList.add('active');
      var kind = btn.getAttribute('data-tl-filter');
      items.forEach(function(li){
        li.classList.toggle('hidden', kind !== 'all' && li.getAttribute('data-kind') !== kind);
      });
    });
  });
  async function investigate(button, body) {
    var label = button.textContent;
    button.disabled = true;
    button.textContent = '正在读取公开数据…';
    try {
      var response = await fetch('/api/investigate', {
        method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)
      });
      var data = await response.json();
      if (!response.ok) throw new Error(data.error);
      window.location.assign('/case/' + encodeURIComponent(data.case_id));
    } catch (err) {
      button.disabled = false;
      button.textContent = label;
      window.alert(err.message);
    }
  }
  var form = document.getElementById('investigate-form');
  if (form) form.addEventListener('submit', function(e) {
    e.preventDefault();
    investigate(form.querySelector('button'), {
      wallet:form.elements.wallet.value.trim(), condition:form.elements.condition.value.trim()
    });
  });
  document.querySelectorAll('[data-investigate]').forEach(function(button) {
    button.addEventListener('click',function(){ investigate(button,{alert_id:button.dataset.investigate}); });
  });
  var scanBtn = document.getElementById('scan-btn');
  if (scanBtn) {
    scanBtn.addEventListener('click', function(){
      var kindSel = document.getElementById('scan-kind');
      var body = kindSel && kindSel.value ? {kinds:[kindSel.value]} : {};
      scanBtn.disabled = true; scanBtn.textContent = '扫描中…';
      fetch('/api/scan', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)})
        .then(function(r){ return r.json().then(function(d){ return {ok:r.ok, d:d}; }); })
        .then(function(res){
          if (!res.d.started) { scanBtn.textContent = '已有扫描在运行'; return; }
          var started = Date.now();
          var timer = setInterval(function(){
            fetch('/api/scans').then(function(r){ return r.json(); }).then(function(d){
              if (!d.scan_running || Date.now() - started > 180000) {
                clearInterval(timer); window.location.reload();
              }
            }).catch(function(){});
          }, 2500);
        })
        .catch(function(){ scanBtn.disabled = false; scanBtn.textContent = '触发扫描'; });
    });
  }
})();
"""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def safe_url(url: Any) -> str:
    text = str(url or "").strip()
    low = text.lower()
    if low.startswith("https://") or low.startswith("http://"):
        return esc(text)
    # Site-relative paths only: "//host/x" would be a protocol-relative external link.
    if text.startswith("/") and not text.startswith("//"):
        return esc(text)
    return "#"


def link(url: Any, text: str, *, mono: bool = False, cls: str = "") -> str:
    href = safe_url(url)
    if href == "#":
        return esc(text)
    klass = (cls + (" mono" if mono else "")).strip()
    return f'<a class="{esc(klass)}" href="{href}" target="_blank" rel="noopener noreferrer">{esc(text)}</a>'


def score_class(score: Any) -> str:
    try:
        value = int(score)
    except (TypeError, ValueError):
        return "low"
    if value >= 80:
        return "high"
    if value >= 60:
        return "mid"
    return "low"


def score_badge(score: Any, *, label: str = "信号评分") -> str:
    shown = "—" if score is None else str(int(score))
    return (
        f'<div class="score {score_class(score)}"><span class="num">{esc(shown)}</span>'
        f'<span class="den">/ 100</span><span class="lbl">{esc(label)}</span></div>'
    )


def chip(text: str, tone: str = "neutral", *, lg: bool = False) -> str:
    return f'<span class="chip {tone}{" lg" if lg else ""}">{esc(text)}</span>'


def kind_tone(kind: str | None) -> str:
    return "amber" if kind == "accumulation" else "blue"


def status_tone(status: str | None) -> str:
    return {"ok": "green", "failed": "red", "running": "amber"}.get(str(status or ""), "neutral")


def shell(title: str, body: str, *, active: str = "dashboard", right_meta: str = "") -> str:
    nav = [
        ("dashboard", "/", "总览"),
        ("cases", "/#cases", "案卷"),
        ("alerts", "/alerts", "告警"),
        ("scans", "/#scans", "扫描记录"),
        ("api", "/api/health", "JSON API"),
    ]
    links = "".join(
        f'<a class="{"active" if key == active else ""}" href="{href}">{label}</a>'
        for key, href, label in nav
    )
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{esc(title)} · Polymarket Radar 工作台</title>"
        f"<style>{CSS}</style></head><body>"
        f'<header class="topbar"><div class="brand"><span class="logo">R</span>Polymarket Radar 取证工作台</div>'
        f"<nav>{links}</nav><div class=\"meta\">{right_meta}</div></header>"
        f'<main class="wrap">{body}</main>'
        f'<div class="foot">本地只读工作台 · 公开数据上的规则异常与时间相关性，不构成内幕交易认定或投资建议</div>'
        f"<script>{JS}</script></body></html>"
    )


def _table(headers: list[tuple[str, bool]], rows: list[list[str]]) -> str:
    head = "".join(f'<th class="{"num" if num else ""}">{esc(label)}</th>' for label, num in headers)
    if not rows:
        return '<div class="empty">暂无数据</div>'
    body = "".join(
        "<tr>" + "".join(f'<td class="{"num" if headers[i][1] else ""}">{cell}</td>' for i, cell in enumerate(row)) + "</tr>"
        for row in rows
    )
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _kv(rows: list[tuple[str, str]]) -> str:
    return '<dl class="kv">' + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"


# ---------------------------------------------------------------------------
# Report blocks
# ---------------------------------------------------------------------------


def hero_block(report: dict[str, Any]) -> str:
    alert = report.get("alert")
    market = report.get("market") or {}
    meta = report.get("meta") or {}
    chips = []
    if alert:
        chips.append(chip(f"{KIND_LABELS.get(alert.get('kind'), alert.get('kind'))}", kind_tone(alert.get("kind")), lg=True))
        chips.append(chip(f"alert_id {alert.get('alert_id')}", "neutral"))
    chips.append(chip("钱包历史完整" if meta.get("history_complete") else "钱包历史不完整",
                      "green" if meta.get("history_complete") else "red"))
    chips.append(chip("市场流水完整" if meta.get("context_complete") else "市场流水不完整",
                      "green" if meta.get("context_complete") else "amber"))
    if market.get("uma_status"):
        chips.append(chip(f"UMA: {market.get('uma_status')}", "navy"))
    article_url = meta.get("article_url")
    article_link = link(article_url, "原文博客 ↗") if article_url else ""
    market_link = link(f"https://polymarket.com/market/{market.get('slug')}", "Polymarket 市场页 ↗") if market.get("slug") else ""
    score_html = score_badge(alert.get("score") if alert else None, label="规则评分")
    hero = (
        '<section class="hero"><div style="flex:1;min-width:320px">'
        f'<h1>{esc(report.get("title") or report.get("case_id"))}</h1>'
        f'<div class="sub">案例 <code>{esc(report.get("case_id"))}</code> · 生成于 {esc(report.get("generated_at"))}'
        f' · {article_link} {market_link}</div>'
        f'<div class="chips">{"".join(chips)}</div></div>{score_html}</section>'
    )
    return hero


def conclusion_block(report: dict[str, Any]) -> str:
    alert = report.get("alert")
    suspicion = report.get("suspicion") or []
    tempering = report.get("tempering") or []
    meta = report.get("meta") or {}
    rows = [
        ("支持怀疑的迹象", f"{len(suspicion)} 条（见下方“正反证据”）"),
        ("削弱 / 可公开解释的因素", f"{len(tempering)} 条（见下方“正反证据”）"),
        ("关键时差", esc((meta.get("leading_event") or {}).get("title", "—"))
         + (f"（最后一笔买入{esc((meta['leading_event']).get('text_after_last_buy'))}）" if meta.get("leading_event") else "")),
        ("历史局限", "无历史订单簿、无归档状态；外部主张与本系统重算值分栏展示"),
    ]
    return (
        '<div class="banner"><strong>一句话结论：</strong>' + esc(headline(report))
        + "<br>规则信号 ≠ 内幕证据。下面把“像信息优势的迹象”和“可由公开信息解释、削弱指控的因素”并列展示，结论由读者自行判断。</div>"
        + (f'<div class="card"><div class="card-head"><h2>速览</h2></div>{_kv(rows)}</div>' if alert else "")
    )


def tiles_block(report: dict[str, Any]) -> str:
    alert = report.get("alert")
    profile = report.get("profile") or {}
    pnl = report.get("pnl") or {}
    funding = report.get("funding") or {}
    market = report.get("market") or {}
    tiles: list[str] = []

    def tile(k: str, v: str, s: str = "", tone: str = "", small: bool = False) -> str:
        return (f'<div class="tile {tone}"><div class="k">{esc(k)}</div>'
                f'<div class="v{" small" if small else ""}">{v}</div><div class="s">{esc(s)}</div></div>')

    if alert:
        tiles.append(tile("窗口买入", f"{fmt_num(alert.get('notional'))} <span class='small muted'>USDC</span>",
                          f"{alert.get('trade_count')} 笔 · {fmt_num(alert.get('shares'), 1)} 份"))
        tiles.append(tile("VWAP / 隐含概率", fmt_num(alert.get("vwap"), 4),
                          f"≈ {fmt_pct(alert.get('vwap'))} 胜负概率"))
        tiles.append(tile("市场集中度", fmt_pct(alert.get("concentration")),
                          f"已观察成交 {fmt_num(profile.get('total_turnover'))} USDC"))
    realized = pnl.get("realized_pnl_usdc")
    realized_tone = "good" if (realized or 0) > 0 else ("bad" if realized not in (None, 0) else "")
    tiles.append(tile("已实现盈亏（本市场）", f"{fmt_num(realized)} <span class='small muted'>USDC</span>",
                      f"剩余 {fmt_num(pnl.get('remaining_shares'), 4)} 份", realized_tone))
    marks = pnl.get("latent_marks") or []
    if marks:
        last = marks[-1]
        tiles.append(tile("峰值浮动（盯市）", f"{fmt_num(last.get('pnl_usdc'))} <span class='small muted'>USDC</span>",
                          f"{fmt_num(last.get('pnl_pct'))}% · 价 {fmt_num(last.get('price'), 4)}",
                          "good" if (last.get("pnl_usdc") or 0) > 0 else "bad"))
    if funding:
        tiles.append(tile("资金路径", f"{len(funding.get('hops') or [])} 跳",
                          f"铸造 {funding.get('mint_count')} 次 · Relay={'是' if funding.get('relay_used') else '否'}",
                          small=True))
    age = profile.get("funding_age_hours")
    if age is None:
        age = profile.get("observed_age_hours")
    tiles.append(tile("入金年龄（距信号）", f"{fmt_num(age)} <span class='small muted'>小时</span>",
                      f"首笔成交 {fmt_utc(profile.get('first_trade_at'))[5:16]}"))
    tiles.append(tile("市场", f"{'已关闭' if market.get('closed') else '开放'}",
                      f"成交量 {fmt_num(market.get('volume'), 0)}", small=True))
    return '<div class="tiles">' + "".join(tiles) + "</div>"


def market_block(report: dict[str, Any]) -> str:
    market = report.get("market") or {}
    meta = report.get("meta") or {}
    outcomes = market.get("outcomes") or []
    prices = market.get("outcome_prices") or []
    outcome_html = " ".join(
        chip(f"{name} {fmt_num(price, 4)}", "navy") for name, price in zip(outcomes, prices)
    ) or "—"
    kv = _kv([
        ("问题", esc(market.get("question"))),
        ("结果价格", outcome_html),
        ("condition", f'<code class="break">{esc(market.get("condition_id"))}</code>'),
        ("slug", f'<code>{esc(market.get("slug"))}</code>'),
        ("状态", f"closed={esc(market.get('closed'))} · UMA={esc(market.get('uma_status') or '—')}"),
        ("交易量 / 流动性", f"{fmt_num(market.get('volume'))} / {fmt_num(market.get('liquidity'))} USDC"),
        ("结束时间", esc(market.get("end_date") or "—")),
        ("创建时间", esc(market.get("created_at") or "—")),
        ("resolvedBy", f'<code>{esc(market.get("resolved_by") or "—")}</code>'),
    ])
    extra = ""
    if meta.get("platform_status"):
        extra += f'<div class="banner info" style="margin:12px 0 0">{esc(meta["platform_status"])}</div>'
    return (
        '<section class="card" id="market"><div class="card-head"><h2><span class="section-num">01</span>市场</h2>'
        f'<span class="hint">来源：Gamma API（已归档快照）</span></div>{kv}{extra}</section>'
    )


def alert_block(report: dict[str, Any]) -> str:
    alert = report.get("alert")
    meta = report.get("meta") or {}
    if not alert:
        return ('<section class="card" id="alert"><div class="card-head"><h2><span class="section-num">02</span>告警</h2></div>'
                '<div class="empty">未触发最终阈值：观察证据不足以形成规则告警，但这不等于没有异常。</div></section>')
    reasons = "".join(f"<li>{esc(r)}</li>" for r in alert.get("reasons") or [])
    caveats = "".join(f"<li>{esc(c)}</li>" for c in alert.get("caveats") or [])
    fills = meta.get("window_fills") or []
    rows = [
        [
            f'<span class="mono">{esc(row["timestamp_utc"])}</span>',
            esc(row["side"]), f"{fmt_num(row['shares'], 4)}", f"{fmt_num(row['price'], 4)}",
            f"{fmt_num(row['notional'])}",
            link(f"https://polygonscan.com/tx/{row['tx_hash']}", short_hash(row["tx_hash"], 10, 6), mono=True),
        ]
        for row in fills
    ]
    fills_table = _table(
        [("时间 (UTC)", False), ("方向", False), ("份额", True), ("价格", True), ("USDC", True), ("交易", False)],
        rows,
    )
    kv = _kv([
        ("alert_id", f'<code>{esc(alert.get("alert_id"))}</code>'),
        ("类型", chip(KIND_LABELS.get(alert.get("kind"), alert.get("kind")), kind_tone(alert.get("kind")))),
        ("钱包", f'{esc(alert.get("wallet_name") or "(无名)")} <code class="break">{esc(alert.get("wallet"))}</code>'),
        ("信号窗口", f'<span class="mono">{esc(alert.get("window_start_at_utc"))} → {esc(alert.get("as_of_utc"))}</span>'),
        ("首次达到阈值", f'<span class="mono">{esc(alert.get("first_alert_at_utc"))}</span>'),
        ("首笔观察成交", f'<span class="mono">{esc(alert.get("first_seen_at_utc"))}</span>'),
        ("成交", f"{alert.get('trade_count')} 笔 · {fmt_num(alert.get('shares'), 4)} 份 · "
                 f"{fmt_num(alert.get('notional'))} USDC · VWAP {fmt_num(alert.get('vwap'), 6)}"),
        ("集中度 / 已观察年龄", f"{fmt_pct(alert.get('concentration'))} · {fmt_num(alert.get('observed_age_hours'))} 小时"),
    ])
    return (
        '<section class="card" id="alert"><div class="card-head"><h2><span class="section-num">02</span>告警（检测器输出）</h2>'
        f'<span class="hint">规则评分是启发式排序分，不是概率、不是置信度</span></div>{kv}'
        '<div class="grid2" style="margin-top:12px">'
        f'<div><div class="small muted" style="font-weight:650;color:#7c1d14">打分依据</div><ul class="clean">{reasons}</ul></div>'
        f'<div><div class="small muted" style="font-weight:650">检测器自带限制</div><ul class="clean">{caveats}</ul></div>'
        f'</div><div style="margin-top:14px"><div class="small muted" style="font-weight:650;margin-bottom:4px">信号窗口成交明细</div>{fills_table}</div>'
        "</section>"
    )


def profile_block(report: dict[str, Any]) -> str:
    profile = report.get("profile") or {}
    meta = report.get("meta") or {}
    signer = profile.get("signer")
    kv = _kv([
        ("名称", esc(profile.get("name") or "(无名)")),
        ("代理钱包", link(f"https://polygonscan.com/address/{profile.get('wallet')}", profile.get("wallet") or "—", mono=True)),
        ("代理类型", f'<code>{esc(profile.get("proxy_kind"))}</code>'),
        ("签名 EOA", (link(f"https://polygonscan.com/address/{signer}", signer, mono=True) if signer else "—")
                    + f' <span class="muted small">交易数 {esc(profile.get("signer_tx_count"))} · 余额 {esc(profile.get("signer_balance_wei"))} wei · 有代码={esc(profile.get("signer_has_code"))}</span>'),
        ("首笔已观察成交", f'<span class="mono">{esc(fmt_utc(profile.get("first_trade_at")))}</span>'),
        ("首笔链上入金", f'<span class="mono">{esc(fmt_utc(profile.get("first_funding_at")))}</span>'),
        ("已观察年龄（成交）", f"{fmt_num(profile.get('observed_age_hours'))} 小时"),
        ("入金年龄（距信号）", f"{fmt_num(profile.get('funding_age_hours'))} 小时"),
        ("已观察成交额", f"{fmt_num(profile.get('total_turnover'))} USDC"),
        ("本市场成交额 / 占比", f"{fmt_num(profile.get('target_turnover'))} USDC · {fmt_pct(profile.get('target_concentration'))}"),
        ("市场数 / 成交笔数", f"{esc(profile.get('market_count'))} / {esc(profile.get('trade_count'))}"),
        ("pUSD 余额", f"{fmt_num(profile.get('pusd_balance'), 4)}"),
        ("当前持仓市值", f"{fmt_num(profile.get('position_value'))} USDC"),
        ("本市场剩余持仓", f"{fmt_num(profile.get('target_position_size'), 4)} 份 · {fmt_num(profile.get('target_position_value'))} USDC"),
        ("API realized_pnl", f"{fmt_num(profile.get('realized_pnl'))} USDC"),
    ])
    counts = meta.get("activity_counts") or {}
    counts_html = " ".join(f"{chip(f'{k} {v}', 'neutral')}" for k, v in counts.items()) or "—"
    breakdown = meta.get("market_breakdown") or []
    rows = [
        [esc(str(r.get("title") or "")[:90]), f"{fmt_num(r.get('fills'), 0)}", f"{fmt_num(r.get('shares'), 2)}",
         f"{fmt_num(r.get('notional'))}", fmt_pct(r.get("share"))]
        for r in breakdown[:8]
    ]
    breakdown_table = _table(
        [("市场", False), ("笔数", True), ("份额", True), ("成交额 USDC", True), ("占比", True)], rows
    )
    return (
        '<section class="card" id="profile"><div class="card-head"><h2><span class="section-num">03</span>钱包画像</h2>'
        '<span class="hint">只使用截至信号时点可观察到的成交与链上证据</span></div>'
        f'{kv}<div style="margin-top:10px"><span class="small muted">activity 行统计：</span>{counts_html}</div>'
        f'<div style="margin-top:14px" class="small muted">参与市场（按全部已观察成交额）：</div>{breakdown_table}</section>'
    )


def funding_block(report: dict[str, Any]) -> str:
    funding = report.get("funding")
    if not funding:
        return ('<section class="card" id="funding"><div class="card-head"><h2><span class="section-num">04</span>资金路径</h2></div>'
                '<div class="empty">无链上资金证据。</div></section>')
    hops = funding.get("hops") or []
    items = []
    for i, hop in enumerate(hops, 1):
        chain = str(hop.get("chain") or "").lower()
        kind = str(hop.get("kind") or "")
        cls = "tron" if chain == "tron" else ("relay" if chain == "relay" else ("mint" if kind == "mint" else "polygon"))
        when = hop.get("timestamp_utc") or "时间未知"
        hop_chip = chip(f"{hop.get('chain')} · {render.HOP_KIND_LABELS.get(kind, kind)}", "neutral")
        items.append(
            f'<div class="hop {cls}"><div class="dot">{i}</div><div class="box">'
            f'<div class="line1"><span>{esc(when)}</span>'
            f'{hop_chip}'
            f'<span>{fmt_num(hop.get("amount"), 6)} {esc(hop.get("asset"))}</span></div>'
            f'<div class="line2">{esc(short_hash(hop.get("from_address"), 12, 6))} → {esc(short_hash(hop.get("to_address"), 12, 6))} · tx '
            f'{link(hop.get("url"), short_hash(hop.get("tx_hash"), 14, 8))}</div>'
            f'<div class="line3">{esc(hop.get("note"))}</div></div></div>'
        )
    caveats = "".join(f"<li>{esc(c)}</li>" for c in funding.get("caveats") or [])
    return (
        '<section class="card" id="funding"><div class="card-head"><h2><span class="section-num">04</span>资金路径</h2>'
        f'<span class="hint">铸造 {funding.get("mint_count")} 次 · 非铸造转入 {funding.get("other_inflow_count")} 笔 · '
        f'Relay={"是" if funding.get("relay_used") else "否"}</span></div>'
        f'<div class="banner info" style="margin:0 0 14px"><strong>资金主路径：</strong>{esc(funding.get("origin_summary"))}</div>'
        f'<div class="funding">{"".join(items)}</div>'
        + (f'<ul class="clean small muted" style="margin-top:8px">{caveats}</ul>' if caveats else "")
        + "</section>"
    )


def pnl_block(report: dict[str, Any]) -> str:
    pnl = report.get("pnl") or {}
    tiles = (
        '<div class="tiles" style="margin-bottom:14px">'
        f'<div class="tile"><div class="k">买入</div><div class="v small">{fmt_num(pnl.get("buy_shares"), 4)} 份</div>'
        f'<div class="s">{pnl.get("buy_fills")} 笔 · {fmt_num(pnl.get("buy_cost_usdc"))} USDC · 均价 {fmt_num(pnl.get("avg_cost"), 6)}</div></div>'
        f'<div class="tile"><div class="k">卖出</div><div class="v small">{fmt_num(pnl.get("sell_shares"), 4)} 份</div>'
        f'<div class="s">{pnl.get("sell_fills")} 笔 · 所得 {fmt_num(pnl.get("sell_proceeds_usdc"))} USDC · VWAP {fmt_num(pnl.get("sell_vwap"), 4)}</div></div>'
        f'<div class="tile"><div class="k">赎回</div><div class="v small">{fmt_num(pnl.get("redeemed_shares"), 4)} 份</div>'
        f'<div class="s">{fmt_num(pnl.get("redeemed_value_usdc"))} USDC · {esc(fmt_utc(pnl.get("redeemed_at")))}</div></div>'
        f'<div class="tile {"good" if (pnl.get("realized_pnl_usdc") or 0) > 0 else "bad"}"><div class="k">已实现盈亏</div>'
        f'<div class="v">{fmt_num(pnl.get("realized_pnl_usdc"))} <span class="small muted">USDC</span></div>'
        f'<div class="s">卖出所得 + 赎回 − 对应成本</div></div>'
        f'<div class="tile"><div class="k">剩余 / 未实现</div><div class="v small">{fmt_num(pnl.get("remaining_shares"), 4)} 份</div>'
        f'<div class="s">标记价 {fmt_num(pnl.get("mark_price"), 4)} · 未实现 {fmt_num(pnl.get("unrealized_pnl_usdc"))} USDC</div></div>'
        "</div>"
    )
    marks = pnl.get("latent_marks") or []
    rows = [
        [esc(m.get("label")), f"{fmt_num(m.get('price'), 4)}", f"{fmt_num(m.get('shares'), 2)}",
         f"{fmt_num(m.get('value_usdc'))}", f"{fmt_num(m.get('pnl_usdc'))}",
         f'<span class="{"st-match" if (m.get("pnl_usdc") or 0) >= 0 else "st-differs"}">{fmt_num(m.get("pnl_pct"))}%</span>',
         f'<span class="mono small">{esc(fmt_utc(m.get("price_timestamp")))}</span>']
        for m in marks
    ]
    marks_table = _table(
        [("时点", False), ("价格", True), ("份额", True), ("市值 USDC", True), ("浮动 USDC", True), ("幅度", True), ("价格时间", False)],
        rows,
    )
    api = pnl.get("api_position")
    api_line = ""
    if api:
        api_line = (
            '<div class="banner info" style="margin-top:12px"><strong>API 持仓口径（/positions）：</strong>'
            f'current_size={esc(api.get("current_size"))} · current_price={esc(api.get("current_price"))} · '
            f'current_value={esc(api.get("current_value"))} · realized_pnl={esc(api.get("realized_pnl"))} · '
            f'unrealized_pnl={esc(api.get("unrealized_pnl"))}</div>'
        )
    notes = "".join(f"<li>{esc(n)}</li>" for n in pnl.get("notes") or [])
    return (
        '<section class="card" id="pnl"><div class="card-head"><h2><span class="section-num">05</span>盈亏：已实现 vs 浮动</h2>'
        '<span class="hint">浮动盈亏按 5 分钟价格历史盯市，是“浮盈”而非落袋</span></div>'
        f'{tiles}<div class="small muted" style="font-weight:650;margin-bottom:4px">浮动盈亏时点（全部信号份额）</div>{marks_table}'
        f'{api_line}<ul class="clean small muted" style="margin-top:10px">{notes}</ul></section>'
    )


def _mini_flow(flow: dict[str, Any] | None) -> str:
    if not flow:
        return '<span class="muted">—</span>'
    buys, sells = flow.get("buys") or {}, flow.get("sells") or {}
    return (
        f'<div class="small">买 <strong>{buys.get("fills", 0)}</strong> 笔 / {buys.get("wallets", 0)} 人 / '
        f'<span class="mono">{fmt_num(buys.get("notional"))}</span> USDC '
        f'<span class="muted">@{fmt_num(buys.get("vwap"), 4)}</span></div>'
        f'<div class="small muted">卖 {sells.get("fills", 0)} 笔 / {sells.get("wallets", 0)} 人 / '
        f'<span class="mono">{fmt_num(sells.get("notional"))}</span> USDC '
        f'@{fmt_num(sells.get("vwap"), 4)}</div>'
    )


def flow_block(report: dict[str, Any]) -> str:
    flow = report.get("order_flow") or {}
    liq = report.get("liquidity") or {}
    signal = flow.get("signal_window") or {}
    rows = [
        ["信号窗口（目标钱包）",
         f'<div class="small">{signal.get("fills", 0)} 笔 / {fmt_num(signal.get("shares"), 2)} 份 / '
         f'<span class="mono">{fmt_num(signal.get("notional"))}</span> USDC @ {fmt_num(signal.get("vwap"), 4)}</div>'
         f'<span class="small muted">这 {signal.get("fills", 0)} 笔被拆开看：见 02 告警的成交明细</span>'],
        ["信号前 1 小时（其他钱包）", _mini_flow(flow.get("pre_signal_hour"))],
        ["信号窗口内（其他钱包）", _mini_flow(flow.get("during_signal_window"))],
        ["信号后 1 小时（其他钱包）", _mini_flow(flow.get("post_signal_hour"))],
        ["信号最后一分钟（其他钱包）", _mini_flow(flow.get("same_minute"))],
    ]
    flow_table = (
        '<div class="table-wrap"><table><thead><tr><th>观察窗口</th><th>买入 / 卖出</th></tr></thead><tbody>'
        + "".join(f"<tr><td class='nowrap'>{esc(a)}</td><td>{b}</td></tr>" for a, b in rows)
        + "</tbody></table></div>"
    )
    # Liquidity absorption: claim vs simulated vs subsequent flow
    liq_parts: list[str] = []
    if liq.get("article_claimed_pct") is not None:
        liq_parts.append(
            '<div class="banner" style="margin:0 0 10px"><strong>原文主张：</strong>'
            f'吸收了约 <strong>{fmt_pct(liq.get("article_claimed_pct"))}</strong> 的卖单流动性。'
            f'<br><span class="small">{esc(liq.get("article_claim_note") or "")}</span>'
            + (f' <span class="small">{link(liq.get("article_claim_source"), "来源 ↗")}</span>' if liq.get("article_claim_source") else "")
            + "</div>"
        )
    sim = liq.get("simulated")
    if sim:
        sw, bs = sim.get("sweep") or {}, sim.get("book_summary") or {}
        liq_parts.append(
            '<div class="banner info" style="margin:0 0 10px"><strong>当前盘口模拟扫单（不是当时盘口）：</strong>'
            f'按 {fmt_num(sw.get("spend_usdc"))} USDC 从最优卖价向上吃单 → 得 {fmt_num(sw.get("filled_shares"))} 份，'
            f'VWAP {fmt_num(sw.get("vwap"), 4)}，吃穿 {sw.get("levels_used")}/{sw.get("eligible_levels")} 档，'
            f'占当前卖盘 {fmt_pct(sw.get("consumed_pct_of_asks"))}；当前 best bid {fmt_num(bs.get("best_bid"), 3)} / '
            f'best ask {fmt_num(bs.get("best_ask"), 3)}，卖盘合计 {fmt_num(bs.get("ask_usdc"))} USDC。'
            '<span class="small">（盘口为抓取快照时刻，市场状态已与信号时不同）</span></div>'
        )
    else:
        liq_parts.append('<div class="banner" style="margin:0 0 10px"><strong>当前盘口模拟：</strong>不可用（市场已关闭或无挂单簿），历史吸收比例无法重算。</div>')
    sub = liq.get("subsequent_flow")
    if sub:
        b, s = sub.get("buys") or {}, sub.get("sells") or {}
        liq_parts.append(
            '<div class="banner info" style="margin:0 0 10px"><strong>事后同向成交（旁证，不是盘口吸收替代品）：</strong>'
            f'信号结束后 1 小时内，其他钱包在相同结果上买入 {b.get("fills")} 笔 / {b.get("wallets")} 个钱包 / '
            f'{fmt_num(b.get("notional"))} USDC（VWAP {fmt_num(b.get("vwap"), 4)}），卖出 {s.get("fills")} 笔 / '
            f'{s.get("wallets")} 个钱包 / {fmt_num(s.get("notional"))} USDC。'
            + (f' 目标钱包占“自身买入 + 随后 1 小时同向买入”份额的 '
               f'<strong>{fmt_num(liq.get("target_share_of_observed_buys_pct"), 1)}%</strong>。'
               if liq.get("target_share_of_observed_buys_pct") is not None else "")
            + "</div>"
        )
    caveats = "".join(f"<li>{esc(c)}</li>" for c in liq.get("caveats") or [])
    # Hourly buckets with CSS bars
    buckets = flow.get("hourly_buckets") or []
    bucket_html = ""
    if buckets:
        max_val = max(
            [1.0] + [float((bc.get("buy") or {}).get("notional") or 0) for bc in buckets]
            + [float((bc.get("sell") or {}).get("notional") or 0) for bc in buckets]
            + [float((bc.get("wallet_buy") or {}).get("notional") or 0) for bc in buckets]
        )
        rows_b = []
        for bc in buckets:
            buy, sell = bc.get("buy") or {}, bc.get("sell") or {}
            mine_b, mine_s = bc.get("wallet_buy") or {}, bc.get("wallet_sell") or {}
            def bar(value: Any, cls: str = "") -> str:
                pct = max(0.0, min(100.0, float(value or 0) / max_val * 100))
                return f'<div class="bar-track"><div class="bar {cls}" style="width:{pct:.1f}%"></div></div>'
            highlight = " style='background:#fff7e0'" if (mine_b.get("fills") or mine_s.get("fills")) else ""
            rows_b.append(
                f"<tr{highlight}><td class='mono nowrap'>{esc(bc.get('start_utc', '')[5:16])}</td>"
                f"<td>{bar(buy.get('notional'))}<span class='small mono'>{fmt_num(buy.get('notional'))}</span></td>"
                f"<td>{bar(sell.get('notional'), 'sell')}<span class='small mono'>{fmt_num(sell.get('notional'))}</span></td>"
                f"<td>{bar(mine_b.get('notional'), 'mine')}<span class='small mono'>{fmt_num(mine_b.get('notional'))}</span></td>"
                f"<td>{bar(mine_s.get('notional'), 'mine')}<span class='small mono'>{fmt_num(mine_s.get('notional'))}</span></td></tr>"
            )
        bucket_html = (
            '<div class="small muted" style="font-weight:650;margin:14px 0 4px">每小时成交额（USDC）· 高亮行 = 目标钱包有成交</div>'
            '<div class="table-wrap"><table><thead><tr><th>UTC 小时</th><th>其他钱包买入</th><th>其他钱包卖出</th>'
            '<th>目标钱包买入</th><th>目标钱包卖出</th></tr></thead><tbody>' + "".join(rows_b) + "</tbody></table></div>"
        )
    # Top prior buyers
    prior = flow.get("prior_large_buyers_24h") or []
    prior_html = ""
    if prior:
        rows_p = [
            [esc((r.get("name") if r.get("name") and not r.get("name", "").lower().startswith("0x") else "(无名)")),
             f'<code>{esc(short_hash(r.get("wallet"), 10, 6))}</code>', f"{fmt_num(r.get('fills'), 0)}",
             f"{fmt_num(r.get('shares'), 2)}", f"{fmt_num(r.get('notional'))}", f"{fmt_num(r.get('vwap'), 4)}",
             f"<span class='mono small'>{esc(fmt_utc(r.get('first_at')))}</span>"]
            for r in prior
        ]
        prior_html = (
            '<div class="small muted" style="font-weight:650;margin:14px 0 4px">信号前已入场的大额同向买家（条件成交流水，剔除目标钱包）</div>'
            + _table([("钱包", False), ("地址", False), ("笔数", True), ("份额", True), ("USDC", True), ("VWAP", True), ("首次买入", False)], rows_p)
        )
    top_before = flow.get("top_buy_wallets_before_signal") or []
    top_html = ""
    if top_before:
        rows_t = [
            [esc((r.get("name") if r.get("name") and not r.get("name", "").lower().startswith("0x") else "(无名)")),
             f'<code>{esc(short_hash(r.get("wallet"), 10, 6))}</code>', f"{fmt_num(r.get('shares'), 2)}",
             f"{fmt_num(r.get('notional'))}", f"{fmt_num(r.get('price'), 4)}",
             f"<span class='mono small'>{esc(fmt_utc(r.get('timestamp')))}</span>"]
            for r in top_before[:5]
        ]
        top_html = (
            '<div class="small muted" style="font-weight:650;margin:14px 0 4px">信号前 3 小时单笔最大买单（其他钱包）</div>'
            + _table([("钱包", False), ("地址", False), ("份额", True), ("USDC", True), ("价格", True), ("时间", False)], rows_t)
        )
    return (
        '<section class="card" id="flow"><div class="card-head"><h2><span class="section-num">06</span>订单流与流动性吸收</h2>'
        '<span class="hint">市场侧数据来自条件成交流水（同一市场、同一结果、剔除目标钱包）</span></div>'
        f'{flow_table}<div style="margin-top:12px">{liq_parts}</div>'
        f'<ul class="clean small muted">{caveats}</ul>{bucket_html}{prior_html}{top_html}</section>'
    )


def chart_svg(report: dict[str, Any]) -> str:
    meta = report.get("meta") or {}
    series = meta.get("price_series") or []
    if len(series) < 2:
        return '<div class="empty">无价格序列（未抓到价格历史）。</div>'
    W, H = 1060.0, 318.0
    L, R, T, B = 54.0, 18.0, 20.0, 34.0
    t0, t1 = float(series[0]["timestamp"]), float(series[-1]["timestamp"])
    if t1 <= t0:
        t1 = t0 + 1
    prices = [float(p["price"]) for p in series]
    lo = max(0.0, math.floor((min(prices) - 0.03) * 20) / 20)
    hi = min(1.0, math.ceil((max(prices) + 0.03) * 20) / 20)
    if hi - lo < 0.08:
        hi = min(1.0, lo + 0.08)

    def x(ts: float) -> float:
        return L + (ts - t0) / (t1 - t0) * (W - L - R)

    def y(price: float) -> float:
        return T + (hi - price) / (hi - lo) * (H - T - B)

    parts: list[str] = [
        f'<svg viewBox="0 0 {W:.0f} {H:.0f}" role="img" aria-label="价格历史与事件时点图" xmlns="http://www.w3.org/2000/svg">'
        f'<rect x="0" y="0" width="{W:.0f}" height="{H:.0f}" fill="#fbfaf6"/>'
    ]
    # horizontal grid + y labels
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        yy = y(v)
        parts.append(f'<line x1="{L}" y1="{yy:.1f}" x2="{W - R}" y2="{yy:.1f}" stroke="#e8e2d6" stroke-width="1"/>')
        parts.append(f'<text x="{L - 8}" y="{yy + 4:.1f}" text-anchor="end" font-size="11" fill="#6b6f76" font-family="ui-monospace,Consolas,monospace">{v:.3f}</text>')
    # x ticks
    for i in range(7):
        ts = t0 + (t1 - t0) * i / 6
        xx = x(ts)
        label = _utc_short(ts)
        parts.append(f'<line x1="{xx:.1f}" y1="{T}" x2="{xx:.1f}" y2="{H - B}" stroke="#f0ebe0" stroke-width="1"/>')
        parts.append(f'<text x="{xx:.1f}" y="{H - 12:.1f}" text-anchor="middle" font-size="11" fill="#6b6f76" font-family="ui-monospace,Consolas,monospace">{label}</text>')
    # signal window shading
    window = meta.get("signal_window")
    window_label_x = None
    if window and window[0] is not None and window[1] is not None:
        ws, we = max(t0, float(window[0])), min(t1, float(window[1]))
        if we > ws:
            x1, x2 = x(ws), x(we)
            parts.append(f'<rect x="{x1:.1f}" y="{T}" width="{max(2.0, x2 - x1):.1f}" height="{H - T - B}" fill="#f2b705" opacity="0.20"/>')
            parts.append(f'<line x1="{x1:.1f}" y1="{T}" x2="{x1:.1f}" y2="{H - B}" stroke="#c98a12" stroke-width="1" stroke-dasharray="4 3"/>')
            parts.append(f'<line x1="{x2:.1f}" y1="{T}" x2="{x2:.1f}" y2="{H - B}" stroke="#c98a12" stroke-width="1" stroke-dasharray="4 3"/>')
            label = "信号窗口"
            window_label_x = x1 + 4
            parts.append(f'<text x="{window_label_x:.1f}" y="{T + 14:.1f}" font-size="11.5" fill="#7a5205" font-weight="700">{label}</text>')
    # price line + area
    pts = " ".join(f"{x(float(p['timestamp'])):.1f},{y(float(p['price'])):.1f}" for p in series)
    area = (f"{x(float(series[0]['timestamp'])):.1f},{y(lo):.1f} " + pts
            + f" {x(float(series[-1]['timestamp'])):.1f},{y(lo):.1f}")
    parts.append(f'<polygon points="{area}" fill="#1f5fa8" opacity="0.07"/>')
    parts.append(f'<polyline points="{pts}" fill="none" stroke="#1f3a5f" stroke-width="2.1" stroke-linejoin="round" stroke-linecap="round"/>')
    # event markers (post_event_prices + leading external events in range)
    kind_colors = {
        "announcement": "#b42318", "press_release": "#b42318", "resolution": "#0e6b4a",
        "clarification": "#0e6b4a", "notice": "#c98a12", "market_activity": "#6741d9",
        "oracle_request": "#6b6f76", "official_statement": "#b42318",
    }
    markers: list[tuple[float, str, str]] = []
    for row in meta.get("post_event_prices") or []:
        ts = float(row.get("timestamp") or 0)
        price = float(row.get("price") or 0)
        if t0 <= ts <= t1:
            markers.append((ts, price, str(row.get("kind") or "")))
    for ev in report.get("timeline") or []:
        k = str(ev.get("kind") or "")
        if k in {"announcement", "press_release", "clarification", "official_statement", "resolution"}:
            ts = float(ev.get("timestamp") or 0)
            if t0 <= ts <= t1 and all(abs(ts - m[0]) > 60 for m in markers):
                pt = _price_near(series, ts)
                if pt is not None:
                    markers.append((ts, pt, k))
    markers.sort(key=lambda m: m[0])
    used_labels: list[float] = []
    for ts, price, kind in markers:
        xx, yy = x(ts), y(price)
        color = kind_colors.get(kind, "#b42318")
        parts.append(f'<line x1="{xx:.1f}" y1="{T}" x2="{xx:.1f}" y2="{H - B}" stroke="{color}" stroke-width="1" opacity="0.45" stroke-dasharray="2 3"/>')
        parts.append(f'<circle cx="{xx:.1f}" cy="{yy:.1f}" r="4.6" fill="{color}" stroke="#fff" stroke-width="1.6"/>')
        label = f"{event_line(kind)[:6]} {price:.3f}"
        anchor = "start" if all(abs(xx - u) > 78 for u in used_labels) else "end"
        dy = -9 if len(used_labels) % 2 == 0 else 16
        tx = xx + (5 if anchor == "start" else -5)
        ty = max(T + 12, min(H - B - 4, yy + dy))
        if window_label_x is not None and ty < T + 24 and abs(tx - window_label_x) < 150:
            ty = min(H - B - 4, yy + (16 if dy < 0 else -9))
        parts.append(f'<text x="{tx:.1f}" y="{ty:.1f}" text-anchor="{anchor}" font-size="11" font-weight="650" fill="{color}">{label}</text>')
        used_labels.append(xx)
    # last price label
    last = series[-1]
    parts.append(f'<circle cx="{x(float(last["timestamp"])):.1f}" cy="{y(float(last["price"])):.1f}" r="3.4" fill="#1f3a5f"/>')
    parts.append("</svg>")
    legend = (
        '<div class="legend"><span><i style="background:#1f3a5f"></i>价格（5 分钟桶）</span>'
        '<span><i style="background:#f2b705"></i>信号窗口</span>'
        '<span><i style="background:#b42318"></i>公告 / 新闻稿</span>'
        '<span><i style="background:#c98a12"></i>通知</span>'
        '<span><i style="background:#0e6b4a"></i>澄清 / 结算</span>'
        '<span><i style="background:#6741d9"></i>市场活动</span>'
        f'<span class="muted">共 {len(series)} 个价格点 · 提示：将鼠标悬停在折线附近可对照下方时点表</span></div>'
    )
    return f'<div class="chartbox">{"" .join(parts)}{legend}</div>'


def _utc_short(ts: float) -> str:
    from datetime import UTC, datetime
    return datetime.fromtimestamp(ts, UTC).strftime("%m-%d %H:%M")


def _price_near(series: list[dict[str, Any]], ts: float) -> float | None:
    best = None
    for point in series:
        if float(point["timestamp"]) <= ts:
            best = float(point["price"])
        else:
            break
    if best is None:
        best = float(series[0]["price"])
    return best


def price_block(report: dict[str, Any]) -> str:
    meta = report.get("meta") or {}
    marks = meta.get("price_marks") or []
    rows = [
        [esc(m.get("label")), f"{fmt_num(m.get('price'), 4)}", f'<span class="mono small">{esc(m.get("at_utc"))}</span>',
         f'<span class="mono small">{esc(fmt_utc(m.get("price_timestamp")))}</span>']
        for m in marks
    ]
    marks_table = _table([("时点", False), ("价格", True), ("信号相对时间", False), ("取值价格桶", False)], rows)
    post_rows = [
        [chip(event_line(r.get("kind")), "navy"), f'<span class="mono small">{esc(r.get("timestamp_utc"))}</span>',
         f"{fmt_num(r.get('price'), 4)}"]
        for r in meta.get("post_event_prices") or []
    ]
    post_table = _table([("事件", False), ("时间", False), ("当时价格", True)], post_rows)
    moves = meta.get("price_moves") or []
    move_rows = [
        [f'<span class="mono small">{esc(m.get("from_utc"))}</span>', f'<span class="mono small">{esc(m.get("to_utc"))}</span>',
         f"{fmt_num(m.get('from_price'), 4)} → {fmt_num(m.get('to_price'), 4)}",
         f'<span class="{"st-match" if (m.get("abs_change") or 0) > 0 else "st-differs"}">{fmt_num(m.get("pct_change"))}%</span>']
        for m in moves[:8]
    ]
    moves_table = _table([("从", False), ("到", False), ("变化", True), ("幅度", True)], move_rows) if move_rows else '<div class="empty">窗口内没有 ≥0.02 的单步价格跳变</div>'
    return (
        '<section class="card" id="price"><div class="card-head"><h2><span class="section-num">07</span>价格与事件时点</h2>'
        '<span class="hint">价格来自 Data API v2 /prices-history（5 分钟桶）</span></div>'
        f'{chart_svg(report)}'
        f'<div class="grid2" style="margin-top:14px"><div><div class="small muted" style="font-weight:650;margin-bottom:4px">信号前后价格</div>{marks_table}</div>'
        f'<div><div class="small muted" style="font-weight:650;margin-bottom:4px">公开事件时点价格</div>{post_table}</div></div>'
        f'<div class="small muted" style="font-weight:650;margin:14px 0 4px">窗口内较大的单步跳变（≥0.02）</div>{moves_table}</section>'
    )


def timing_block(report: dict[str, Any]) -> str:
    meta = report.get("meta") or {}
    gaps = meta.get("event_gaps") or []
    rows = []
    for g in gaps:
        after = g.get("seconds_after_last_buy")
        tone = "green" if (after is not None and 0 < after <= 3600) else ("neutral" if after is None or after <= 0 else "amber")
        rows.append([
            f'<span class="mono small">{esc(g.get("timestamp_utc"))}</span>',
            chip(event_line(g.get("kind")), "navy"),
            f'<strong>{esc(g.get("text_after_last_buy") or "—")}</strong>',
            esc(g.get("title")),
        ])
    gaps_table = _table([("事件时间 (UTC)", False), ("类型", False), ("相对最后一笔买入", False), ("事件", False)], rows)
    leading = meta.get("leading_event")
    lead_line = ""
    if leading:
        lead_line = (
            '<div class="banner warn" style="margin:0 0 12px"><strong>最近的前瞻事件：</strong>'
            f'{esc(leading.get("title"))}（{esc(leading.get("timestamp_utc"))}），'
            f'在最后一笔买入 <strong>{esc(leading.get("text_after_last_buy"))}</strong> 出现'
            f'（{leading.get("seconds_after_last_buy")} 秒）。仅作时间相关性记录，未进入检测器打分。</div>'
        )
    pre = meta.get("pre_notice_funding") or []
    pre_html = "".join(
        f'<div class="banner" style="margin:0 0 10px"><strong>公开通知前已入金：</strong>'
        f'首笔链上入金 {esc(fmt_utc(p.get("first_funding_at")))} 早于通知「{esc(p.get("event"))}」'
        f'（{esc(fmt_utc(p.get("event_at")))}）{p.get("seconds_before")} 秒（约 {p.get("seconds_before", 0) / 60:.1f} 分钟）。</div>'
        for p in pre
    )
    return (
        '<section class="card" id="timing"><div class="card-head"><h2><span class="section-num">08</span>事件时差</h2>'
        '<span class="hint">外部事件为带来源的人工整理标签（非 Polymarket 公共 API 可追溯数据）</span></div>'
        f'{lead_line}{pre_html}{gaps_table}</section>'
    )


def timeline_block(report: dict[str, Any]) -> str:
    timeline = report.get("timeline") or []
    kinds: dict[str, int] = {}
    for ev in timeline:
        kinds[ev.get("kind") or "other"] = kinds.get(ev.get("kind") or "other", 0) + 1
    buttons = [f'<button class="btn active" data-tl-filter="all">全部 {len(timeline)}</button>']
    for kind, count in sorted(kinds.items(), key=lambda kv: -kv[1]):
        buttons.append(f'<button class="btn" data-tl-filter="{esc(kind)}">{esc(event_line(kind))} {count}</button>')
    items = []
    for ev in timeline:
        detail = ev.get("detail") or ""
        detail_html = f'<div class="d">{esc(detail)}</div>' if detail and ev.get("kind") not in {"wallet_fill", "price_move"} else ""
        source = ev.get("source") or ""
        url = ev.get("url")
        src_html = ""
        if url:
            src_html = f' · {link(url, "来源 ↗", cls="small")}'
        elif source:
            src_html = f' · <span class="muted small">{esc(source)}</span>'
        items.append(
            f'<li data-kind="{esc(ev.get("kind"))}"><div class="t">{esc(ev.get("timestamp_utc"))}</div>'
            f'<div>{chip(event_line(ev.get("kind")), _tl_tone(ev.get("kind")))}</div>'
            f'<div><div>{esc(ev.get("title"))}</div>{detail_html}'
            f'<div class="small muted">{esc(source)}{src_html}</div></div></li>'
        )
    return (
        '<section class="card" id="timeline"><div class="card-head"><h2><span class="section-num">09</span>时间线</h2>'
        f'<span class="hint">{len(timeline)} 条：外部事件 + 钱包成交 + 链上事件 + 价格跳变</span></div>'
        f'<div class="filters">{"".join(buttons)}</div><ul class="tl">{"".join(items)}</ul></section>'
    )


def _tl_tone(kind: Any) -> str:
    return {
        "announcement": "red", "press_release": "red", "official_statement": "red",
        "clarification": "green", "resolution": "green", "notice": "amber",
        "onchain": "navy", "oracle_request": "blue", "wallet_fill": "neutral",
        "price_move": "neutral", "background": "neutral", "market_activity": "blue",
    }.get(str(kind or ""), "neutral")


def evidence_block(report: dict[str, Any]) -> str:
    def side(kind: str, title: str, items: list[dict[str, Any]]) -> str:
        lis = "".join(
            f'<li><div class="ev-title">{esc(item.get("title"))}<span class="ev-code">{esc(item.get("code"))}</span></div>'
            f'<div class="ev-detail">{esc(item.get("detail"))}</div></li>'
            for item in items
        ) or '<li class="muted">无</li>'
        return (f'<div class="side {kind}"><div class="side-head"><span>{esc(title)}</span>'
                f'<span class="chip neutral">{len(items)} 条</span></div><ol>{lis}</ol></div>')
    return (
        '<section class="card" id="evidence"><div class="card-head"><h2><span class="section-num">10</span>正反证据：两种读法并列</h2>'
        '<span class="hint">每条证据都有稳定 code，便于复核与引用</span></div>'
        '<div class="evidence">'
        + side("suspicion", "支持“可能存在信息优势”的迹象", report.get("suspicion") or [])
        + side("tempering", "削弱指控 / 公开信息可解释的因素", report.get("tempering") or [])
        + "</div></section>"
    )


def claims_block(report: dict[str, Any]) -> str:
    meta = report.get("meta") or {}
    claims = meta.get("article_claims") or []
    notes = meta.get("case_notes") or []
    if not claims and not notes:
        return ""
    rows = [
        [esc(c.get("item")), esc(c.get("article")), esc(c.get("observed")),
         f'<span class="claims-status st-{esc(c.get("status") or "info")}">{esc(claim_label(c.get("status")))}</span>']
        for c in claims
    ]
    table = _table([("项目", False), ("原文主张", False), ("本系统复核（重算/链上）", False), ("状态", False)], rows) if rows else ""
    notes_html = "".join(f"<li>{esc(n)}</li>" for n in notes)
    status = meta.get("platform_status")
    return (
        '<section class="card" id="claims"><div class="card-head"><h2><span class="section-num">11</span>原文主张 vs 本系统复核</h2>'
        '<span class="hint">原文数字不直接采信；能重算的重算，不能重算的标注“无法核验”</span></div>'
        f'{table}'
        + (f'<div class="banner info" style="margin-top:12px"><strong>平台状态：</strong>{esc(status)}</div>' if status else "")
        + (f'<ul class="clean small muted">{notes_html}</ul>' if notes_html else "")
        + "</section>"
    )


def limits_block(report: dict[str, Any]) -> str:
    limits = "".join(f"<li>{esc(item)}</li>" for item in report.get("limitations") or [])
    sources = "".join(
        f'<li>{link(s.get("url"), s.get("name") or s.get("url") or "来源")}</li>' for s in report.get("sources") or []
    )
    return (
        '<section class="card" id="limits"><div class="card-head"><h2><span class="section-num">12</span>不可逾越的数据缺口与来源</h2></div>'
        f'<div class="grid2"><div><div class="small muted" style="font-weight:650">如实披露的局限</div><ul class="clean">{limits}</ul></div>'
        f'<div><div class="small muted" style="font-weight:650">数据来源</div><ul class="clean small">{sources}</ul></div></div></section>'
    )


def case_page(report: dict[str, Any]) -> str:
    alert = report.get("alert")
    body = "".join([
        hero_block(report),
        conclusion_block(report),
        tiles_block(report),
        market_block(report),
        alert_block(report),
        profile_block(report),
        funding_block(report),
        pnl_block(report),
        flow_block(report),
        price_block(report),
        timing_block(report),
        timeline_block(report),
        evidence_block(report),
        claims_block(report),
        limits_block(report),
    ])
    right = f"case/{esc(report.get('case_id'))}" + (f" · score {alert.get('score')}" if alert else "")
    return shell(f"{report.get('title') or report.get('case_id')}", body, active="cases", right_meta=right)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


def _case_card(meta: dict[str, Any], report: dict[str, Any] | None) -> str:
    alert = (report or {}).get("alert") or {}
    profile = (report or {}).get("profile") or {}
    pnl = (report or {}).get("pnl") or {}
    chips = [chip(KIND_LABELS.get(alert.get("kind"), alert.get("kind") or "—"), kind_tone(alert.get("kind")))]
    if alert:
        chips.append(chip(f"评分 {alert.get('score')}/100", "red" if (alert.get("score") or 0) >= 80 else "amber"))
    if profile.get("name"):
        chips.append(chip(profile.get("name"), "neutral"))
    suspicion_n = len((report or {}).get("suspicion") or [])
    tempering_n = len((report or {}).get("tempering") or [])
    return (
        f'<a class="case-card" href="/case/{esc(meta.get("case_id"))}">'
        f'<div class="row">{score_badge(alert.get("score") if alert else None)}{"".join(chips)}</div>'
        f'<h3>{esc(meta.get("title") or meta.get("case_id"))}</h3>'
        '<div class="nums">'
        f'<div><div class="k">窗口买入</div><div class="v">{fmt_num(alert.get("notional"))} USDC</div></div>'
        f'<div><div class="k">VWAP</div><div class="v">{fmt_num(alert.get("vwap"), 4)}</div></div>'
        f'<div><div class="k">已实现盈亏</div><div class="v">{fmt_num(pnl.get("realized_pnl_usdc"))} USDC</div></div>'
        '</div>'
        f'<div class="small muted">正反证据 {suspicion_n} vs {tempering_n} 条 · 时间线 {len((report or {}).get("timeline") or [])} 条 · '
        f'更新 {esc(fmt_utc(meta.get("updated_at")))}</div>'
        '<span class="go">打开案卷 →</span></a>'
    )


def dashboard_page(
    store: Any,
    *,
    kind: str | None = None,
    min_score: int | None = None,
    scan_running: bool = False,
    can_scan: bool = False,
) -> str:
    reports_meta = store.list_reports()
    reports = {m["case_id"]: store.get_report(m["case_id"]) for m in reports_meta}
    cards = "".join(_case_card(m, reports.get(m["case_id"])) for m in reports_meta)
    if not cards:
        cards = ('<div class="empty">还没有案卷。先运行 <code>python -m polymarket_radar serve --refresh-cases</code> '
                 '或 <code>python -m polymarket_radar case nvidia --live</code> 生成报告。</div>')

    alerts = store.list_alerts(kind=kind, min_score=min_score, limit=200)
    kinds_info = store.alert_kinds()
    total_alerts = store.count_alerts()
    options = ['<option value="">全部类型</option>'] + [
        f'<option value="{esc(k["kind"])}"{" selected" if kind == k["kind"] else ""}>'
        f'{esc(KIND_LABELS.get(k["kind"], k["kind"]))}（{k["count"]}）</option>'
        for k in kinds_info
    ]
    filter_form = (
        '<form class="toolbar" method="get" action="/alerts">'
        f'<label class="small muted">类型 <select name="kind">{"".join(options)}</select></label>'
        f'<label class="small muted">最低分 <input type="number" name="min_score" min="0" max="100" step="1" '
        f'value="{esc("" if min_score is None else min_score)}" style="width:82px"></label>'
        '<button class="btn" type="submit">筛选</button>'
        '<a class="small" href="/alerts">清除</a>'
        f'<span class="count">共 {total_alerts} 条告警，当前显示 {len(alerts)} 条</span></form>'
    )
    alert_rows = []
    for a in alerts:
        wallet_label = a.get("wallet_name") or "(无名)"
        case_id = a.get("_case_id")
        market_cell = (
            f'<div>{esc(str(a.get("market") or "")[:80])}</div><div class="small muted">结果 {esc(a.get("outcome"))} · '
            f'<code>{esc(short_hash(a.get("condition_id"), 10, 6))}</code> · 来源 {esc(a.get("_source"))}</div>'
        )
        links = []
        if case_id:
            links.append(f'<a href="/case/{esc(case_id)}">案卷</a>')
        elif can_scan:
            links.append(f'<button class="btn" data-investigate="{esc(a.get("alert_id"))}">生成案卷</button>')
        if a.get("slug"):
            links.append(link(f"https://polymarket.com/market/{a.get('slug')}", "市场"))
        links.append(link(f"https://polygonscan.com/address/{a.get('wallet')}", "钱包"))
        alert_rows.append([
            chip(KIND_LABELS.get(a.get("kind"), a.get("kind")), kind_tone(a.get("kind"))),
            f'<strong class="mono">{esc(a.get("score"))}</strong>',
            f'<span class="mono small">{esc(a.get("as_of_utc") or fmt_utc(a.get("as_of")))}</span>',
            f'{esc(wallet_label)}<div class="small muted mono">{esc(short_hash(a.get("wallet"), 10, 6))}</div>',
            market_cell,
            f"{fmt_num(a.get('notional'))}",
            f"{fmt_num(a.get('vwap'), 4)}",
            f"{fmt_pct(a.get('concentration'))}",
            " · ".join(links),
        ])
    alerts_table = _table(
        [("类型", False), ("评分", True), ("信号时间", False), ("钱包", False), ("市场", False),
         ("USDC", True), ("VWAP", True), ("集中度", True), ("链接", False)],
        alert_rows,
    ) if alert_rows else '<div class="empty">还没有告警。运行 <code>python -m polymarket_radar watch</code> 或点击右上“触发扫描”开始监控。</div>'

    scans = store.latest_scans(14)
    scan_rows = []
    for s in scans:
        finished = s.get("finished_at")
        dur = f"{max(0, int(finished) - int(s['started_at']))} s" if finished else "—"
        scan_rows.append([
            f'<span class="mono">{s["scan_id"]}</span>',
            chip(KIND_LABELS.get(s.get("kind"), s.get("kind")), kind_tone(s.get("kind"))),
            f'<span class="status-dot {esc(s.get("status"))}"></span>{esc(s.get("status"))}',
            f'<span class="mono small">{esc(fmt_utc(s.get("started_at")))}</span>',
            f"{esc(dur)}", f"{esc(s.get('markets_scanned'))}", f"{esc(s.get('candidates'))}",
            f"{esc(s.get('alerts_new'))} / {esc(s.get('alerts_total'))}",
            esc(s.get("summary") or s.get("error") or ""),
        ])
    scans_table = _table(
        [("ID", True), ("类型", False), ("状态", False), ("开始 (UTC)", False), ("耗时", True),
         ("市场", True), ("候选", True), ("新增/总", True), ("摘要", False)],
        scan_rows,
    ) if scan_rows else '<div class="empty">还没有扫描记录。</div>'

    monitor = store.get_meta("monitor", {}) or {}
    monitor_chip = chip("监控进程运行中", "green") if monitor.get("running") else chip("监控进程未运行", "neutral")
    monitor_line = (
        f'<span class="small muted">最近心跳 {esc(monitor.get("last_tick_at") or "—")} · 轮次 {esc(monitor.get("ticks", 0))} · '
        f'间隔 {esc(monitor.get("interval") or "—")} 秒 · 类型 {esc(", ".join(monitor.get("kinds") or []) or "—")}</span>'
    )
    scan_controls = ""
    if can_scan:
        kind_options = "".join(
            f'<option value="{esc(k)}">{esc(KIND_LABELS.get(k, k))}</option>' for k in ("disputed", "accumulation")
        ) + '<option value="">两类都扫</option>'
        scan_status = chip("扫描进行中…", "amber") if scan_running else chip("空闲", "neutral")
        scan_controls = (
            '<div class="toolbar">'
            f'<select id="scan-kind" aria-label="扫描类型">{kind_options}</select>'
            f'<button id="scan-btn" class="btn primary" {"disabled" if scan_running else ""}>'
            f'{"扫描中…" if scan_running else "触发一次扫描（实时网络）"}</button>{scan_status}'
            '<span class="small muted">扫描为只读公开接口调用：Gamma 争议市场 → 条件成交流水 → 补拉候选钱包全历史 → 写入 SQLite</span></div>'
        )
    tools = (
        '<form id="investigate-form" class="toolbar">'
        '<label>钱包 <input required name="wallet" placeholder="0x…" pattern="0x[a-fA-F0-9]{40}"></label>'
        '<label>市场 <input name="condition" placeholder="ID 或 slug，默认最近成交"></label>'
        '<button class="btn primary" type="submit">生成取证报告</button></form>'
    ) if can_scan else ""
    last_ok = store.last_ok_scan()
    kinds_summary = " · ".join(
        f"{KIND_LABELS.get(k['kind'], k['kind'])} {k['count']}" for k in kinds_info
    ) or "尚无"
    last_ok_text = esc(fmt_utc(last_ok["finished_at"])) if last_ok else "—"
    last_ok_summary = esc((last_ok or {}).get("summary", "尚无扫描记录"))[:60]
    stats_tiles = (
        '<div class="tiles">'
        f'<div class="tile"><div class="k">已存案卷</div><div class="v">{len(reports_meta)}</div><div class="s">钱包调查与案例复盘</div></div>'
        f'<div class="tile"><div class="k">告警总数</div><div class="v">{total_alerts}</div>'
        f'<div class="s">{esc(kinds_summary)}</div></div>'
        f'<div class="tile"><div class="k">最近成功扫描</div><div class="v small">{last_ok_text}</div>'
        f'<div class="s">{last_ok_summary}</div></div>'
        f'<div class="tile"><div class="k">监控进程</div><div class="v small">{monitor_chip}</div><div class="s">SQLite WAL · 去重主键 alert_id</div></div>'
        '</div>'
    )
    body = (
        '<div class="banner"><strong>这是什么：</strong>把“发现异常钱包 → 画像是谁 → 钱从哪来 → 盘口与成交怎么配合 → 公开事件何时发生 → 正反两种读法”'
        '做成一条可重复运行的流水线。争议检测按成交当时可见的市场状态计分。只读公开数据，不下单。</div>'
        + stats_tiles + tools
        + '<section class="card" id="cases"><div class="card-head"><h2>取证案卷</h2>'
          '<span class="hint"><a href="/api/links">查看钱包关联与资金来源 JSON</a></span></div>'
        + f'<div class="case-grid">{cards}</div></section>'
        + '<section class="card" id="alerts"><div class="card-head"><h2>告警</h2>'
          '<span class="hint">来自 SQLite alerts 表：案卷注入 + 实时扫描新增，按信号时间倒序</span></div>'
        + filter_form + alerts_table + '</section>'
        + '<section class="card" id="scans"><div class="card-head"><h2>扫描记录与监控</h2>'
          f'<span class="hint">{monitor_line}</span></div>'
        + scan_controls + scans_table + '</section>'
    )
    return shell("总览", body, active="alerts" if kind or min_score else "dashboard",
                 right_meta=f"alerts {total_alerts} · cases {len(reports_meta)}")


def alerts_page(store: Any, *, kind: str | None = None, min_score: int | None = None,
                scan_running: bool = False, can_scan: bool = False) -> str:
    return dashboard_page(store, kind=kind, min_score=min_score, scan_running=scan_running, can_scan=can_scan)


def message_page(title: str, message: str, *, hint: str = "") -> str:
    body = (
        '<div class="card" style="max-width:720px;margin:40px auto">'
        f'<h2 style="margin-top:0">{esc(title)}</h2><p>{esc(message)}</p>'
        + (f'<p class="small muted">{esc(hint)}</p>' if hint else "")
        + '<p><a href="/">← 返回总览</a></p></div>'
    )
    return shell(title, body, active="")


__all__ = [
    "CASE_ID_RE",
    "alerts_page",
    "case_page",
    "dashboard_page",
    "esc",
    "message_page",
    "safe_url",
]
