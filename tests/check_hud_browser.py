"""Optional headless check of the real HUD with simulated events and no connection to Digidaw."""
import argparse
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

PAGE = Path(__file__).resolve().parents[1] / "hud" / "index.html"

MOCK = """
<script>
  const failures = [], requests = [];
  window.onerror = message => failures.push(message);
  window.onunhandledrejection = ev => failures.push(String(ev.reason));
  console.error = (...items) => failures.push(items.join(" "));
  window.EventSource = class { constructor() { window.hudEvents = this; } };
  let responseStatus = 200;
  const fields = [{section: "HUD di HP", label: "PIN masuk HP", key: "MOBILE_PIN",
    type: "pin", value: "", has_value: true}];
  window.fetch = async (url, opts) => {
    requests.push([url, JSON.parse(opts?.body || "{}")]);
    const data = responseStatus !== 200 ? {ok: false, error: "Penyimpanan gagal."}
      : url.startsWith("/api/settings") ? {ok: true, fields} : {};
    return new Response(JSON.stringify(data), {status: responseStatus});
  };
</script>
"""

CHECKS = """
<script>
(async () => {
  const el = id => document.getElementById(id);
  const send = data => hudEvents.onmessage({ data: JSON.stringify(data) });
  const check = (condition, label) => { if (!condition) failures.push(label); };
  const hello = state => send({ type: "hello", user_title: "Kak", ai_status: {providers: []},
    state: {status: "idle", voice_enabled: true, ...state} });
  const mic = el("micBtn"), input = el("cmdInput"), form = el("cmdForm");
  hudEvents.onopen();
  hello({voice_enabled: false, text_mode: true});
  check(mic.disabled && el("modeText").textContent === "TEKS", "text mode");
  check(el("aiCount").textContent === "—", "missing counters");
  hello({voice_input: {muted: true, volume: 60}});
  check(!mic.disabled && mic.classList.contains("muted"), "muted on reconnect");
  check(mic.getAttribute("aria-label").includes("Aktifkan"), "accessible unmute");
  mic.click();
  check(requests.at(-1)?.[1].action === "talk", "talk request");
  send({type: "voice_input", muted: false, volume: 0});
  check(mic.disabled && el("stateHint").textContent.includes("0%"), "silent microphone");
  send({type: "voice_input", recognition: "local", volume: 80});
  check(!mic.disabled && el("modeText").textContent.includes("LOKAL"), "local speech");
  send({type: "status", status: "paused"});
  check(el("stateHint").textContent.includes("Tidak mendengarkan"), "paused with local speech");
  send({type: "status", status: "idle"});
  send({type: "voice_input", recognition: "unavailable"});
  check(mic.disabled && !input.disabled, "typing fallback");
  send({type: "voice_input", recognition: "manual"});
  check(!mic.disabled && el("stateHint").textContent.includes("tombol"), "missing gate");
  send({type: "voice_input", recognition: "online"});
  send({type: "status", status: "listening"});
  check(mic.classList.contains("live"), "live microphone");
  send({type: "status", status: "idle"});
  const tick = () => new Promise(resolve => setTimeout(resolve, 20));
  input.value = "Cek baterai";
  responseStatus = 503;
  const before = requests.length;
  form.requestSubmit();
  form.requestSubmit();
  await tick();
  check(requests.length === before + 1, "duplicate submit");
  check(input.value === "Cek baterai", "failed submission lost draft");
  check(el("toasts").children.length > 0, "failed submission not reported");
  el("toasts").replaceChildren();
  responseStatus = 200;
  form.requestSubmit();
  input.value = "Buka terminal";
  await tick();
  check(input.value === "Buka terminal", "new draft lost while sending");
  form.requestSubmit();
  await tick();
  check(input.value === "", "submitted draft not cleared");
  el("cpBtn").click();
  await tick();
  const mobile = [...el("cpNav").children].find(b => b.textContent === "HUD di HP");
  mobile.click();
  const pin = () => el("cpBody").querySelector('input[aria-label="PIN masuk HP"]');
  const editPin = value => { pin().value = value; pin().dispatchEvent(new Event("input")); };
  const clear = () => el("cpBody").querySelector(".folder-row button");
  check(pin().type === "password" && !pin().value && pin().placeholder.includes("sudah"), "hidden mobile PIN");
  window.confirm = () => true;
  clear().click();
  check(pin().disabled && clear().textContent === "BATAL", "prepare PIN removal");
  clear().click();
  check(!pin().disabled, "undo PIN removal");
  const unchanged = requests.length;
  editPin("0188"); editPin("");
  el("cpSave").click();
  check(requests.length === unchanged, "empty PIN changed credentials");
  editPin("0188");
  responseStatus = 500;
  el("cpSave").click();
  await tick();
  check(pin().value === "0188" && el("cpStatus").classList.contains("err"), "failed PIN update lost draft");
  responseStatus = 200;
  el("cpSave").click();
  editPin("0253");
  await tick();
  check(requests.at(-1)[1].values.MOBILE_PIN === "0188" && pin().value === "0253", "overlapping edits");
  clear().click();
  el("cpSave").click();
  await tick();
  check(requests.at(-1)[1].clear_mobile_pin === true, "explicit PIN removal");
  el("cpClose").click();
  check(!pin(), "closed panel retained PIN");
  send({type: "voice_input", muted: true, volume: 80, recognition: "online"});
  const names = ["Gemini", "Qwen", "Antigravity", "Claude", "Google", "Whisper", "Ardi", "Piper", "Sidik suara", "Gambar"];
  send({type: "ai_status", providers: names.map((name, i) => ({id: "demo" + i, name, role: "Tes", state: "ok",
    status: "Siap", icon: "spark", detail: "Data simulasi"}))});
  check(el("aiCount").textContent === "10/10", "derived counters");
  check(el("brandSubtitle").textContent.includes("Kak"), "title");
  check(el("stateHint").offsetHeight > 0, "muted hint hidden");
  check(document.documentElement.scrollWidth <= innerWidth, "page overflows horizontally");
  const rect = form.getBoundingClientRect();
  check(rect.top > 0 && rect.bottom <= innerHeight && rect.left >= 0 && rect.right <= innerWidth, "command bar not visible");
  document.body.dataset.test = failures.length ? failures.join(", ") : "passed";
})().catch(err => document.body.dataset.test = String(err));
</script>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="Optional directory for screenshots of the test page")
    args = parser.parse_args()
    browser = next((shutil.which(name) for name in ("chromium", "google-chrome-stable", "google-chrome")
                    if shutil.which(name)), None)
    if not browser:
        parser.error("Install Chromium or Google Chrome for the optional browser check.")
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    html = PAGE.read_text(encoding="utf-8")
    html = re.sub(r'<link [^>]*href="https://[^>]+>', "", html)
    html = html.replace("<script>", MOCK + "<script>", 1).replace("</body>", CHECKS + "</body>")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        page = folder / "hud.html"
        page.write_text(html, encoding="utf-8")
        for width, height in [(1440, 900), (1280, 720), (900, 780)]:
            cmd = [browser, "--headless", "--no-first-run", "--disable-extensions", "--disable-background-networking",
                   "--disable-component-update", "--disable-sync", "--mute-audio", "--disable-gpu",
                   f"--user-data-dir={folder / 'profile'}", f"--window-size={width},{height}",
                   "--virtual-time-budget=4200", "--dump-dom"]
            if args.screenshots:
                cmd.append(f"--screenshot={args.screenshots.resolve() / f'hud-{width}.png'}")
            result = subprocess.run([*cmd, page.as_uri()], capture_output=True, text=True, timeout=30)
            status = re.search(r'<body[^>]+data-test="([^"]*)"', result.stdout)
            if result.returncode or not status or status[1] != "passed":
                raise RuntimeError(f"{width}x{height} failed: {status[1] if status else result.stderr[-500:]}")
            print(f"✓ HUD {width}×{height}")


if __name__ == "__main__":
    main()
