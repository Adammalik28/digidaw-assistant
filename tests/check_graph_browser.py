"""Optional graph navigation checks using a simulated vault and a disposable browser profile."""
from pathlib import Path

from check_hud_browser import run_checks

PAGE = Path(__file__).resolve().parents[1] / "hud" / "graph.html"

MOCK = """
<script>
const failures = [], requests = [];
let graphStatus = "ready";
window.onerror = message => failures.push(message);
window.onunhandledrejection = ev => failures.push(String(ev.reason));
const demo = [
  ["Home", "moc"], ["Python", "skill"], ["Asisten Suara", "proyek"], ["Jaringan Komputer", "kuliah"],
  ["JavaScript", "skill"], ["Desain Antarmuka", "proyek"], ["Trigonometri", "kuliah"],
  ["Rencana Mingguan", "daily"], ["Deploy Aplikasi", "playbook"], ["Ide baru", "inbox"],
  ["Docker", "skill"], ["Catatan 30 Desember", "daily"], ["Pemrograman", "moc"],
  ["Panduan Git", "playbook"], ["Basis Data", "kuliah"], ["#web", "tag"], ["#devops", "tag"],
];
window.fetch = async (url, opts) => {
  const req = JSON.parse(opts?.body || "{}");
  requests.push([url, req]);
  if (req.op === "read_body") return Response.json({ok:true, revision:"r1", body:"Contoh teks"});
  if (req.op === "save_body") return Response.json({ok:false, error:"Versi berubah"});
  if (req.op === "add") return Response.json({ok:false, error:"Gagal menyimpan"});
  if (opts?.method === "POST") return Response.json({ok:true});
  if (graphStatus === "unavailable") return Response.json({available:false});
  if (graphStatus === "empty") return Response.json({available:true, nodes:[], edges:[]});
  const nodes = demo.map(([title,category],i) => ({
    id:String(i), category, title, degree:0, editable:category !== "tag", rel:category !== "tag" ? title + ".md" : "",
    preview:i === 1 ? "Bahasa untuk otomasi" : "Ringkasan " + title, tags:i === 4 ? ["web"] : [],
    body:i === 1 ? "## Kursus\\nLihat [[Pemrograman|indeks]] dan [[Belum ada]]\\n<img src=x> **teks**" : "",
    tasks:i === 2 ? [{line:2, done:false, text:"Cek mikrofon"}] : [], open_tasks:i === 2 ? 1 : 0, orphan:i === 9
  })).filter(n => n.category !== "tag" || url.includes("tags=1"));
  const edges = [[0,12],[0,3],[0,5],[0,7],[0,2],[0,6],[1,2],[1,12],[4,5],[8,10],[3,6],[7,11],[12,4],
    [12,13],[12,10],[4,15],[5,15],[8,16],[10,16],[2,10],[12,14],[3,14],[2,5]]
    .filter(([,b]) => b < nodes.length).map(([a,b]) => {
      nodes[a].degree++; nodes[b].degree++;
      return {source:String(a),target:String(b),kind:b >= 15 ? "tag" : "wikilink"};
    });
  return Response.json({available:true, nodes, edges, vault_name:"Catatan Pribadi", vault:"/private/path", stats:{open_tasks:1,orphans:1}});
};
</script>
"""

CHECKS = """
<script>
(async () => {
  const check = (condition, label) => { if (!condition) failures.push(label); };
  const tick = () => new Promise(resolve => setTimeout(resolve, 70));
  const key = (element, key) => element.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles:true, cancelable:true}));
  const find = text => {
    $("searchBox").value = text;
    $("searchBox").dispatchEvent(new Event("input"));
  };
  const results = () => [...document.querySelectorAll(".result")];
  const initialSize = canvas.clientWidth;
  await tick();
  check(!document.body.innerText.includes("/private/path"), "vault path exposed");
  check(results().length === 17, "initial results");
  check($("explorer").hidden === (innerWidth <= 1100), "responsive explorer");
  key(document.body, "/");
  check(document.activeElement === $("searchBox"), "keyboard search");
  find("otomasi");
  check(results().length === 1 && results()[0].title.includes("Python"), "body search");
  key($("searchBox"), "ArrowDown");
  check(document.activeElement === results()[0], "arrow navigation");
  key(document.activeElement, "ArrowUp");
  check(document.activeElement === $("searchBox"), "back to search");
  key($("searchBox"), "Enter");
  await tick();
  check(state.selectedId === "1" && $("inspTitle").textContent === "Python", "enter to inspect");
  const preview = $("inspBody");
  check(!preview.querySelector("img") && preview.textContent.includes("<img src=x>") &&
    preview.querySelector("strong")?.textContent === "teks", "safe Markdown preview");
  check(preview.querySelectorAll("button.wiki").length === 1 &&
    preview.querySelector("button.wiki")?.textContent === "indeks", "wikilink alias");
  check($("inspector").scrollWidth === $("inspector").clientWidth, "detail overflow");
  if (innerWidth > 820) check(canvas.getBoundingClientRect().right <= $("inspector").getBoundingClientRect().left, "canvas overlapped");
  else check(canvas.getBoundingClientRect().bottom <= $("inspector").getBoundingClientRect().top, "sheet overlapped");
  $("inspFocus").click();
  check(state.local && results().length === 3, "direct neighbors");
  $("exitFocus").click();
  check(results().length === 17 && !state.local, "exit local view");
  preview.querySelector("button.wiki").click();
  check(state.selectedId === "12", "navigate via wikilink");
  results().find(n => n.title.startsWith("Python")).click();
  $("inspEditBtn").click();
  await tick();
  $("inspEditor").value = "Draf";
  $("inspClose").click();
  results()[0].click();
  check(state.editing && state.selectedId === "1", "draft protection");
  $("inspSaveEdit").click();
  await tick();
  check(state.editing && !$("inspEditor").readOnly && $("inspEditor").value === "Draf", "conflict handling");
  $("inspCancelEdit").click();
  await tick();
  $("inspClose").click();
  await tick();
  check(canvas.clientWidth === initialSize, "resize on close");
  key(document.body, "/");
  find("#web");
  check(results().length === 2, "tag search");
  find("no matches");
  check(!results().length && $("results").innerText.includes("Tidak ada hasil"), "empty results");
  check(!$("clearMapFilter").hidden, "missing map filter reset");
  $("clearMapFilter").click();
  check($("clearMapFilter").hidden && results().length === 17, "reset graph filters");
  $("toggleTasks").click();
  check(results().length === 1 && results()[0].textContent.includes("Asisten Suara"), "tasks");
  $("toggleTasks").click();
  $("toggleOrphans").click();
  check(results().length === 1 && results()[0].textContent.includes("Ide baru"), "orphans");
  $("resetFilters").click();
  $("legendPills").firstElementChild.click();
  check(results().length === 15, "categories");
  $("resetFilters").click();
  $("toggleTags").click();
  await tick();
  check(results().length === 15 && requests.at(-1)[0].includes("tags=0"), "hide tags");
  $("toggleTags").click();
  await tick();
  $("toggleConnect").click();
  results()[0].click();
  results()[1].click();
  await tick();
  check(requests.filter(([,r]) => r.op === "link" && r.source === "Home" && r.target === "Pemrograman").length === 1, "link via list");
  $("btnTaskBoard").click();
  check(requests.at(-1)[1].action === "open_obsidian_tasks", "board shortcut");
  $("btnNewNode").click();
  $("newNodeTitle").value = "Draf baru";
  $("newNodeContent").value = "Baris pertama";
  $("newNodeForm").requestSubmit();
  $("newNodeForm").requestSubmit();
  await tick();
  check(requests.filter(([,r]) => r.op === "add").length === 1, "duplicate add");
  check(!$("newNodeSubmit").disabled && $("newNodeContent").value === "Baris pertama" &&
    $("newNodeModal").classList.contains("open"), "create lost draft");
  key($("newNodeTitle"), "Escape");
  check(!$("newNodeModal").classList.contains("open"), "modal escape");
  const zoom = state.cam.zoom;
  $("zoomIn").click();
  check(state.cam.zoom > zoom, "zoom");
  $("zoomFit").click();
  check(state.autoFit, "restore camera");
  await tick();
  const node = state.nodeMap.get("0");
  const point = worldToScreen(node.x,node.y);
  const bounds = canvas.getBoundingClientRect();
  const clientX = bounds.left + point.x, clientY = bounds.top + point.y;
  canvas.dispatchEvent(new WheelEvent("wheel",{clientX,clientY,deltaY:-40,cancelable:true}));
  check(Math.abs(worldToScreen(node.x,node.y).x - point.x) < 1, "wheel anchor");
  canvas.dispatchEvent(new PointerEvent("pointerup",{clientX,clientY,isPrimary:true,button:0}));
  check(state.selectedId === node.id, "canvas hit with offset");
  $("inspClose").click();
  await tick();
  check(document.documentElement.scrollWidth <= innerWidth && canvas.clientHeight > 0, "viewport overflow");
  check(state.nodes.every(n => {
    const p = worldToScreen(n.x,n.y);
    return p.x > 0 && p.y > 0 && p.x < canvas.clientWidth && p.y < canvas.clientHeight;
  }), "all nodes in frame");
  graphStatus = "unavailable";
  await loadGraph();
  check(!state.nodeMap.size && !$("noticeAction").hidden && !results().length, "missing vault");
  graphStatus = "empty";
  $("noticeAction").click();
  await tick();
  check($("noticeAction").textContent.includes("pertama"), "empty vault");
  graphStatus = "ready";
  await loadGraph();
  check($("mapNotice").hidden && results().length === 17, "recovery");
  clearTimeout(toastTimer);
  $("toast").classList.remove("show");
  document.body.dataset.test = failures.join(", ") || "passed";
})().catch(err => document.body.dataset.test = String(err));
</script>
"""

if __name__ == "__main__":
    run_checks(PAGE, MOCK, CHECKS, [(1440, 900), (1280, 720), (900, 780), (520, 720)], "Graph", __doc__)
