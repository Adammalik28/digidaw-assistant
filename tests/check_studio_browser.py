"""Exercise real Studio and the local HUD endpoints with a clean, isolated profile."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
CHECK = """
<script>
(async()=>{
 const verify = (ok,label)=>{if(!ok)throw Error(label)};
 try{
   await refresh();
   verify($("system").children.length>0,"overview");
   verify($("timings").textContent.includes("Pengenalan suara"),"duration");
   verify($("timings").textContent.includes("respons pertama"),"end to end");
   for (const view of ["history","memory","privacy","recovery","overview"]) {
     document.querySelector('[data-tab="'+view+'"]').click();
     await refresh();
     verify(document.documentElement.scrollWidth<=innerWidth,view+" overflow");
     verify(!$(view).hidden,view);
     if(view==="history")verify($("aliases").textContent.includes("Ajarkan"),"word suggestion");
   }
   verify($("facts").textContent.includes("<i>contoh</i>")&&!$("facts").querySelector("i"),"fact should be text");
   await change("checkpoint");verify((await read("versions")).length,"checkpoint");
   await change("profile",{mode:"pelan"});verify((await read("meter")).profile==="pelan","mic");
   document.body.dataset.test="passed";
 }catch(e){document.body.dataset.test=String(e)}
})();
</script>
"""


def main():
    browser = next((shutil.which(b) for b in ("chromium", "google-chrome-stable", "google-chrome") if shutil.which(b)), None)
    if not browser:
        raise SystemExit("Chrome atau Chromium belum tersedia.")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        os.environ.update(HOME=folder, DIGIDAW_RUNTIME_DIR=folder, SDL_AUDIODRIVER="dummy", HF_HUB_OFFLINE="1")
        import hud_server
        from digidaw import listening, performance
        import memory
        memory._save([{"fact": "<i>contoh</i>"}])
        listening.select("uji")
        performance.observe("dikenali", .52)
        performance.observe("e2e_first", 1.03)
        import experience
        experience._items = [dict(text="buka firefoks", means="buka firefox", tool="open_application",
                                  args={"name": "firefox"}, corrected=2)]
        page = root / "studio.html"
        page.write_text((hud_server.HUD_FILE.parent / "studio.html").read_text().replace("</html>", CHECK + "</html>"))
        hud_server.HUD_FILE = root / "index.html"
        with hud_server._Server(("127.0.0.1", 0), hud_server._Handler) as server:
            port = server.server_address[1]
            hud_server.config.HUD_PORT = port
            hud_server.ALLOWED_HOSTS = {f"127.0.0.1:{port}"}
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for size in ("1360,870", "430,840"):
                    cmd = [browser, "--headless", "--no-first-run", "--disable-background-networking",
                           "--disable-component-update", "--disable-extensions", "--disable-sync", "--mute-audio",
                           "--disable-gpu", "--window-size=" + size, "--user-data-dir=" + str(root / "browser"),
                           "--virtual-time-budget=4500", "--dump-dom", f"http://127.0.0.1:{port}/studio"]
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=35)
                    status = re.search(r'<body[^>]*data-test="([^"]*)"', result.stdout)
                    if not status or status[1] != "passed":
                        raise RuntimeError(status[1] if status else result.stderr[-350:])
                    print("✓ Studio", size)
            finally:
                server.shutdown()


if __name__ == "__main__":
    main()
