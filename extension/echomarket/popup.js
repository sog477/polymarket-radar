const $ = (s) => document.getElementById(s);
let current = null;
// This is the only function injected, and only into the active tab on popup open.
function inspect() {
  const area = document.querySelector("article") || document.querySelector("main") || document.body;
  const selection = String(window.getSelection()).trim();
  const subject = /polymarket|预测市场/i,
    number = /(?:\d{1,3}(?:\.\d+)?)\s*[%％]/;
  const prose = (selection || area.innerText).slice(0, 160000);
  const lines = prose.split(/\n+/).filter((l) => subject.test(l) && number.test(l));
  const text = (
    selection ||
    lines.slice(0, 2).join("\n") ||
    prose.split(/\n+/).find((l) => subject.test(l)) ||
    ""
  ).slice(0, 600);
  const links = [
    ...new Set(
      Array.from(area.querySelectorAll("a[href]"), (a) => a.href).filter(
        (u) => /^https?:\/\//i.test(u) && u.length < 1600 && u !== location.href,
      ),
    ),
  ].slice(0, 50);
  const stamp =
    document.querySelector('meta[property="article:published_time"]')?.content ||
    area.querySelector("time[datetime]")?.dateTime ||
    "";
  return {
    title: document.title.slice(0, 300),
    url: location.href,
    source: location.hostname,
    text,
    links,
    stamp,
    hits: lines.length,
  };
}
function key(url) {
  try {
    const u = new URL(url);
    u.hash = "";
    for (const k of [...u.searchParams.keys()])
      if (/^(utm_|fbclid$|gclid$)/i.test(k)) u.searchParams.delete(k);
    u.searchParams.sort();
    return (
      u.host.replace(/^www\./, "").replace(/^(mobile\.)?twitter\.com$/, "x.com") +
      u.pathname.replace(/\/$/, "") +
      u.search
    );
  } catch {
    return null;
  }
}
async function show() {
  const { report } = await chrome.storage.local.get("report");
  if (!report) {
    $("match").textContent = "载入 EchoMarket 导出的报告，在新闻原文旁查看地址与买入额。";
    return;
  }
  if (!current) {
    $("match").textContent = "已载入 " + report.title + "。请在公开文章页面打开。";
    return;
  }
  const d = report.documents.find((d) => key(d.url) === key(current.url));
  const market =
    report.slug &&
    [current.url, ...current.links].some((h) => {
      const url = new URL(h);
      return (
        /(^|\.)polymarket\.com$/.test(url.hostname) && url.pathname.split("/").includes(report.slug)
      );
    });
  const c = report.counts;
  const summary =
    (report.synthetic ? "合成数据 · " : "") +
    report.title +
    "\n" +
    report.outcome +
    " · " +
    c.direct +
    " 条直接引用，" +
    c.indirect +
    " 条间接引用，" +
    c.support +
    " 组独立支持，" +
    c.counter +
    " 组反证。";
  const first = report.large[0];
  const who = first ? "\n首笔大额买入 " + first.wallet.slice(0, 10) + "…　$" + first.amount : "";
  const info = d
    ? "\n" +
      (!d.reviewed ? "待核材料" : d.direct ? "直接引用" : d.indirect ? "间接引用" : "其他来源") +
      " · 前后 30 分钟买入额 " +
      (d.bounded ? "$" + d.before.buy + " → $" + d.after.buy : "观察窗不完整")
    : "\n仅合约链接匹配，尚未核对文章。";
  $("match").textContent =
    d || market ? summary + info + who : "当前 URL 和页面合约链接未匹配本地报告。";
}
function error(e) {
  $("feedback").textContent = e.message || String(e);
}
$("attach").onchange = async (e) => {
  try {
    const report = JSON.parse(await e.target.files[0].text());
    if (
      report.version !== "echo-1" ||
      !Array.isArray(report.documents) ||
      !report.counts ||
      !Array.isArray(report.large)
    )
      throw Error("请选择 EchoMarket 报告 JSON");
    await chrome.storage.local.set({ report });
    await show();
  } catch (e) {
    error(e);
  }
};
$("clear").onclick = async () => {
  await chrome.storage.local.remove("report");
  await show();
};
$("save").onclick = () => {
  try {
    const ts = $("ts").value;
    if (!ts || !$("title").value.trim()) throw Error("请核对标题并补齐 UTC 发布时间。");
    const links = $("links")
      .value.split(/\n/)
      .map((x) => x.trim())
      .filter(Boolean);
    if (links.length > 60 || links.some((x) => !/^https?:\/\//i.test(x)))
      throw Error("每行一条 http(s) 链接，最多 60 条。");
    const doc = {
      title: $("title").value,
      text: $("text").value,
      url: current.url,
      source: current.source,
      links,
      ts: new Date(ts + "Z").toISOString(),
      precision: "minute",
      kind: $("kind").value,
      reviewed: false,
    };
    const a = document.createElement("a");
    a.href = URL.createObjectURL(
      new Blob([JSON.stringify([doc], null, 2)], { type: "application/json" }),
    );
    a.download = "echo-source-" + Date.now() + ".json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    $("feedback").textContent = "已生成来源文件，请在工作台导入并核实。";
  } catch (e) {
    error(e);
  }
};
(async () => {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!/^https?:\/\//i.test(tab.url || "")) throw Error();
    const [page] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: inspect });
    current = page.result;
    $("title").value = current.title;
    $("text").value = current.text;
    $("links").value = current.links.join("\n");
    $("amount").textContent = "页面外链 " + current.links.length + " 条 · 删除无关项";
    $("scan").textContent = current.hits
      ? "疑似赔率引用 · " + current.hits + " 段"
      : "未匹配明确的百分比引用";
    if (/(Z|[+-]\d\d:?\d\d)$/i.test(current.stamp) && Number.isFinite(Date.parse(current.stamp)))
      $("ts").value = new Date(current.stamp).toISOString().slice(0, 19);
    if (/(^|\.)(x|twitter|reddit)\.com$/i.test(current.source)) $("kind").value = "post";
    $("save").disabled = false;
  } catch {
    $("scan").textContent = "请在可访问的公开文章或帖子页面打开。";
  }
  await show();
})();
