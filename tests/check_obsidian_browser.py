"""Optional end-to-end HUD test using Chromium, loopback and throwaway notes only."""
import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHECKS = """
<script>
(async () => {
  const require = (x,label) => {if (!x) throw Error(label)};
  const wait = async () => {
    for (let i=0; i<150 && busy; i++) await new Promise(resolve => setTimeout(resolve,30));
    require(!busy && board,"board");
  };
  const pick = css => document.querySelector(css).click();
  try {
    await wait();
    require(document.querySelectorAll(".task").length===5,"initial");
    require(document.documentElement.scrollWidth<=innerWidth,"overflow");
    pick('[data-id="late"]');
    require(document.querySelectorAll(".task").length===1,"late");
    $("add").click();
    $("text").value="Tes formulir";
    $("note").value="04-Proyek/Digidaw.md";
    pick('[data-offset="1"]');
    $("save").click();
    await wait();
    require(board.tasks.some(t=>t.text==="Tes formulir" && t.due===day(1)),"create");
    $("query").value="tes formulir"; $("query").dispatchEvent(new Event("input"));
    require(document.querySelectorAll(".task").length===1,"search");
    pick(".task button.due");
    pick('[data-offset="0"]');
    $("save").click(); await wait();
    pick(".day.today");
    require(document.querySelectorAll(".task").length===1,"new deadline");
    pick(".task .check"); await wait();
    require(document.querySelectorAll(".task").length===0,"done");
    pick('[data-id="done"]'); pick(".task .check"); await wait();
    require(document.querySelectorAll(".task").length===0,"reopen");
    $("query").value=""; pick('[data-id="active"]');
    require(document.querySelectorAll(".task").length===6,"final");
    document.body.dataset.test="passed";
  } catch(e) {document.body.dataset.test=String(e.message);}
})();
</script>
"""


GRAPH_CHECKS = """
<script>
(async () => {
  const waitFor = async (ready, label) => {
    for (let i=0; i<120 && !ready(); i++) await new Promise(resolve => setTimeout(resolve,30));
    if (!ready()) throw new Error(label);
  };
  try {
    await waitFor(() => state.available, "load vault");
    $("btnNewNode").click();
    $("newNodeCat").value = "proyek";
    $("newNodeTitle").value = "Eksperimen";
    $("newNodeContent").value = "Uji navigasi";
    $("newNodeParent").value = "Python";
    $("newNodeSubmit").click();
    await waitFor(() => $("inspTitle").textContent === "Eksperimen", "open created note");
    $("inspFocus").click();
    if (!$("inspLinks").textContent.includes("Python")) throw new Error("missing link");
    $("inspEditBtn").click();
    await waitFor(() => state.editing, "edit");
    $("inspEditor").value += "\\nCatatan dari editor";
    $("inspSaveEdit").click();
    await waitFor(() => $("inspBody").textContent.includes("Catatan dari editor"), "save");
    document.body.dataset.test = "passed";
  } catch (err) { document.body.dataset.test = String(err); }
})();
</script>
"""


def run(tmp, shots):
    os.environ.update(DIGIDAW_RUNTIME_DIR=str(tmp/"runtime"), SDL_AUDIODRIVER="dummy", HOME=str(tmp))
    import config
    import hud_server
    import obsidian_notes

    browser = next((shutil.which(name) for name in ("chromium", "google-chrome-stable", "google-chrome", "brave")
                    if shutil.which(name)), None)
    if not browser:
        raise SystemExit("Butuh browser Chromium.")
    vault = tmp/"Ruang Belajar"
    config.OBSIDIAN_VAULT = str(vault)
    obsidian_notes._sync_rag_quietly = lambda: None
    obsidian_notes.ensure_vault_structure(vault)
    def date(delta):
        return (datetime.date.today()+datetime.timedelta(days=delta)).isoformat()
    (vault/"03-Kuliah/Jaringan.md").write_text(f"- [ ] Kirim laporan praktikum 📅 {date(-1)}\n- [ ] Pelajari subnetting 📅 {date(3)}\n")
    (vault/"02-Skills/Python.md").write_text(f"- [ ] Latihan tipe data 📅 {date(0)}\n- [x] Baca bab pertama\n- [ ] Buat contoh async\n")
    demo = vault/"04-Proyek/Digidaw.md"

    class Handler(hud_server._Handler):
        def _send(self, code, body, content_type, extra=None):
            if self.path == "/obsidian-tasks" and code == 200:
                body = body.replace(b"</body>", CHECKS.encode()+b"</body>")
            if self.path == "/graph" and code == 200:
                body = body.replace(b"</body>", GRAPH_CHECKS.encode()+b"</body>")
            super()._send(code, body, content_type, extra)

    with hud_server._Server(("127.0.0.1", 0), Handler) as server:
        host = "127.0.0.1:"+str(server.server_port)
        hud_server.ALLOWED_HOSTS = {host}
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            for page, width, height in [("obsidian-tasks",1160,830), ("obsidian-tasks",620,800), ("graph",1280,800)]:
                demo.write_text(f"# Digidaw\n- [ ] Cek mikrofon 📅 {date(1)}\n")
                cmd = [browser,"--headless","--no-first-run","--disable-extensions","--disable-background-networking",
                       "--disable-component-update","--disable-sync","--mute-audio","--disable-gpu",
                       f"--user-data-dir={tmp/'profile'}", f"--window-size={width},{height}",
                       "--virtual-time-budget=10000","--dump-dom"]
                if shots:
                    prefix = "board" if page == "obsidian-tasks" else "graph-detail"
                    cmd.append(f"--screenshot={shots/f'{prefix}-{width}.png'}")
                r = subprocess.run([*cmd, f"http://{host}/{page}"], capture_output=True, text=True, timeout=35)
                status = re.search(r'<body[^>]+data-test="([^"]*)"',r.stdout)
                assert status and status[1]=="passed", (width, status[1] if status else r.stderr[-400:])
                if page == "graph":
                    created = (vault/"04-Proyek/Eksperimen.md").read_text()
                    assert "[[Python]]" in created and "Catatan dari editor" in created
                else:
                    assert "- [ ] Tes formulir 📅 "+date(0) in demo.read_text()
                print("✓",page,width,height)
        finally:
            server.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="obsidian-browser-") as work:
        run(Path(work), Path(sys.argv[1]).resolve() if len(sys.argv)>1 else None)
