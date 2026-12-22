"""Digidaw on the internet by itself: what it reads, what it refuses, and that a job ends cleanly.
No network and no real AI (only the last test starts a hidden Chrome, on a page held in the address itself); files are temporary."""
import base64
import contextlib
import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import brain
import events
import llm
import metrics
import screen_agent
import shutil
import system_control
import web_agent as w

ARTICLE = "Ini kalimat panjang dari sebuah artikel tentang laptop gaming yang cukup untuk dibaca oleh asisten dengan baik.\n" * 6
SHOP = "\n".join(f"Laptop gaming nomor {i} harga murah sekali" for i in range(20))


@contextlib.contextmanager
def replaced(owner, **values):
    old = {name: getattr(owner, name) for name in values}
    for name, value in values.items():
        setattr(owner, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(owner, name, value)


@contextlib.contextmanager
def temporary_last():
    with tempfile.TemporaryDirectory() as folder, replaced(w, LAST_FILE=Path(folder) / "web_last.json"), replaced(events, emit=lambda *a, **k: None):
        yield


class Reply:
    def __init__(self, status=200, text=""):
        self.status_code, self.text = status, text


def yahoo_page(*urls):
    return "".join(f'<a href="https://r.search.yahoo.com/_ylt=x/RU={urllib.parse.quote(u, safe="")}/RK=2/RS=abc">t</a>' for u in urls)


def bing_page(*entries):
    def wrap(url):
        return "https://www.bing.com/ck/a?!&amp;&amp;u=a1" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=") + "&amp;ntb=1"
    return "".join(f'<li class="b_algo"><h2><a href="{wrap(u)}">{title}</a></h2><p>{snippet}</p></li>' for u, title, snippet in entries)


# ── addresses ──

def test_only_addresses_on_the_internet():
    for url in ("http://localhost:8765/", "http://127.0.0.1:11434/api", "http://192.168.1.3/", "http://10.0.0.1/", "http://100.100.1.1/", "http://[::1]/",
                "http://169.254.169.254/latest", "https://pc.tailnet.ts.net/", "http://printer.local/", "file:///etc/passwd", "javascript:alert(1)", "chrome://settings", ""):
        assert not w.is_public(url), url
    assert w.is_public("https://8.8.8.8/")


def test_a_name_that_points_home_is_not_public():
    with replaced(w.socket, getaddrinfo=lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 443)), (2, 1, 6, "", ("192.168.1.3", 443))]):
        assert not w.is_public("https://looks-public.example/")


# ── searching ──

def test_yahoo_links_are_unwrapped_and_its_own_pages_dropped():
    page = yahoo_page("https://example.com/a?b=1", "https://id.search.yahoo.com/x", "https://tekno.example.id/rtx")
    assert w._yahoo_links(page) == ["https://example.com/a?b=1", "https://tekno.example.id/rtx"]


def test_bing_only_counts_what_is_about_the_question():
    page = bing_page(("https://game.example/ff", "Free Fire terbaru", "Kode redeem"), ("https://wm.example/h", "Hyprland", "Compositor Wayland hyprland dan sway"))
    assert w._bing_links(page, w._keywords("apa beda hyprland dan sway")) == ["https://wm.example/h"]


def test_yahoo_is_asked_again_after_its_error():
    answers = iter([Reply(500), Reply(500), Reply(200, yahoo_page("https://a.example/1"))])
    with replaced(w.requests, get=lambda *a, **k: next(answers)), replaced(w.time, sleep=lambda s: None):
        assert w._yahoo_search("rtx") == ["https://a.example/1"]


def test_yahoo_down_leaves_bing():
    def get(url, **kwargs):
        return Reply(500) if "yahoo" in url else Reply(200, bing_page(("https://a.example/1", "RTX 4060", "ulasan rtx 4060")))
    with replaced(w.requests, get=get), replaced(w.time, sleep=lambda s: None):
        assert w.search_links("rtx 4060") == ["https://a.example/1"]


def test_network_gone_is_no_results_not_a_crash():
    def get(*a, **k):
        raise w.requests.ConnectionError("no network")
    with replaced(w.requests, get=get), replaced(w.time, sleep=lambda s: None):
        assert w.search_links("rtx 4060") == []


def test_one_page_per_site_and_no_downloads():
    page = yahoo_page("https://a.example/1", "https://www.a.example/2", "https://b.example/file.pdf", "https://c.example/3")
    with replaced(w.requests, get=lambda url, **k: Reply(200, page if "yahoo" in url else "")), replaced(w.time, sleep=lambda s: None):
        assert w.search_links("apa saja") == ["https://a.example/1", "https://c.example/3"]


def test_page_text_is_what_a_person_reads():
    title, text = w.page_text("<html><head><title>Judul</title><script>var rahasia='x'.repeat(99)</script></head><body><nav><li>Menu situs yang panjang sekali di sini</li></nav>"
                              "<article><h1>Judul artikel yang cukup panjang di sini</h1><p>Paragraf isi yang cukup panjang untuk dianggap sebagai bacaan.</p></article>"
                              "<footer><p>Hak cipta dan tautan panjang di bagian bawah halaman</p></footer></body></html>")
    assert title == "Judul" and "Paragraf isi" in text and "Judul artikel" in text
    assert "rahasia" not in text and "Menu situs" not in text and "Hak cipta" not in text


def test_articles_before_shops_and_off_topic_pages_dropped():
    pages = {"https://shop.example/": SHOP, "https://blog.example/": ARTICLE, "https://ff.example/": "Kode redeem Free Fire hari ini dibagikan untuk semua pemain setia.\n" * 8}
    with replaced(w, _fetch=lambda url: ("t", pages[url]), _rendered=lambda urls, stopped: []):
        read = w._read_pages(list(pages), lambda: False, w._keywords("laptop gaming"))
    assert [p["url"] for p in read] == ["https://blog.example/", "https://shop.example/"]


def test_one_broken_page_does_not_end_the_job():
    def fetch(url):
        if "bad" in url:
            raise ValueError("page broke")
        return "t", ARTICLE
    with replaced(w, _fetch=fetch, _rendered=lambda urls, stopped: []):
        assert [p["url"] for p in w._read_pages(["https://bad.example/", "https://ok.example/"], lambda: False)] == ["https://ok.example/"]


def test_a_redirect_home_is_not_followed():
    class Redirect:
        is_redirect, headers = True, {"location": "http://192.168.1.1/admin"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    asked = []

    def get(url, **kwargs):
        asked.append(url)
        return Redirect()
    with replaced(w.requests, get=get), replaced(w, is_public=lambda url: "192.168" not in url):
        assert w._fetch("https://public.example/") == ("", "")
    assert asked == ["https://public.example/"]


# ── research from question to spoken answer ──

def fake_llm(answers):
    """generate() that answers in turn; a schema tells which question this is."""
    asked = []

    def generate(contents, system_instruction=None, max_tokens=600, response_schema=None, temperature=0.4):
        asked.append(contents)
        return json.dumps(answers[len(asked) - 1])
    return generate, asked


def test_research_says_the_answer_and_keeps_its_sources():
    generate, asked = fake_llm([{"pencarian": ["laptop gaming"]},
                                {"terjawab": True, "jawaban": "Yang terbaik *Axioo*.", "rincian": "RTX 3050.", "sumber": [1]}])
    with temporary_last(), replaced(llm, generate=generate), replaced(w, search_links=lambda q: ["https://blog.example/a"], _fetch=lambda url: ("Ulasan", ARTICLE),
                                                                      _rendered=lambda urls, stopped: []):
        said = w._research("laptop gaming terbaik", lambda: False)
        assert "Axioo" in said and "*" not in said and "blog.example" in said
        assert w.web_details() == "RTX 3050."
        assert w._last()["sources"] == [{"title": "Ulasan", "url": "https://blog.example/a"}]
    assert "[Sumber 1]" in asked[1] and ARTICLE[:40] in asked[1]


def test_not_answered_searches_once_more_with_other_words():
    generate, asked = fake_llm([{"pencarian": ["kata satu"]},
                                {"terjawab": False, "pencarian_lain": ["kata dua"], "jawaban": "Belum jelas.", "rincian": "", "sumber": [1]},
                                {"terjawab": True, "jawaban": "Sudah jelas.", "rincian": "", "sumber": [2]}])
    searched = []

    def search(query):
        searched.append(query)
        return [f"https://{'satu' if query == 'kata satu' else 'dua'}.example/"]
    with temporary_last(), replaced(llm, generate=generate), replaced(w, search_links=search, _fetch=lambda url: ("t", ARTICLE + ("\nSumber kedua." if "dua" in url else "")), _rendered=lambda urls, stopped: []):
        assert "Sudah jelas" in w._research("laptop gaming", lambda: False)
    assert searched == ["kata satu", "kata dua"] and len(asked) == 3


def test_nothing_found_is_said_and_nothing_made_up():
    generate, asked = fake_llm([{"pencarian": ["apa"]}])
    with temporary_last(), replaced(llm, generate=generate), replaced(w, search_links=lambda q: []):
        assert "tidak menemukan" in w._research("apa saja", lambda: False)
    assert len(asked) == 1


def test_a_stopped_research_says_nothing():
    generate, _ = fake_llm([{"pencarian": ["a"]}])
    with temporary_last(), replaced(llm, generate=generate), replaced(w, search_links=lambda q: []):
        assert w._research("apa saja", lambda: True) == ""


def test_the_ai_gets_told_pages_are_not_orders():
    assert "DATA" in w.READING_RULES and "DATA" in w.STEP_RULES


# ── its own browser ──

class FakeBrowser:
    made = []

    def __init__(self):
        self.done, self.closed = [], False
        self.page = {"url": "https://toko.example/", "title": "Toko", "text": "isi", "items": [
            {"n": 1, "tag": "button", "type": "", "label": "Beli sekarang", "href": "", "field": ""},
            {"n": 2, "tag": "input", "type": "password", "label": "", "href": "", "field": "sandi"},
            {"n": 3, "tag": "input", "type": "text", "label": "", "href": "", "field": "q cari"},
            {"n": 4, "tag": "a", "type": "", "label": "Panel lampu", "href": "http://192.168.1.3/", "field": ""},
            {"n": 5, "tag": "a", "type": "", "label": "Harga RTX", "href": "https://8.8.8.8/rtx", "field": ""},
            {"n": 6, "tag": "input", "type": "text", "label": "", "href": "", "field": "alamat email"}]}
        FakeBrowser.made.append(self)

    def look(self):
        return self.page

    def open(self, url):
        self.done.append(("open", url))

    def click(self, number):
        self.done.append(("click", number))
        return True

    def type(self, number, text, enter):
        self.done.append(("type", number, text, enter))
        return True

    def scroll(self):
        self.done.append(("scroll",))

    def back(self):
        self.done.append(("back",))

    def close(self):
        self.closed = True


def browse(*steps, stopped=lambda: False):
    FakeBrowser.made = []
    answers = iter(steps)
    with temporary_last(), replaced(w, is_public=lambda url: url.startswith("https://")), replaced(
            llm, generate=lambda *a, **k: json.dumps(next(answers))):
        said = w._browse("cari harga", stopped, browser_class=FakeBrowser)
        details = w._last()
    browser = FakeBrowser.made[0]
    assert browser.closed, "the browser must always be closed"
    return said, browser.done, details


def test_a_task_goes_step_by_step_to_the_answer():
    said, done, last = browse({"aksi": "ketik", "nomor": 3, "teks": "rtx", "enter": True, "alasan": ""}, {"aksi": "klik", "nomor": 5, "alasan": ""},
                              {"aksi": "gulir", "alasan": ""}, {"aksi": "selesai", "jawaban": "Harganya *lima* juta.", "alasan": ""})
    assert said == "Harganya lima juta."
    assert done == [("type", 3, "rtx", True), ("click", 5), ("scroll",)]
    assert last["sources"][0]["url"] == "https://toko.example/"


def test_finishing_without_a_result_is_not_called_done():
    said, _, last = browse({"aksi": "selesai", "alasan": "Situsnya menolak browser ini"})
    assert "tidak mendapat hasilnya" in said and "menolak" in said and "selesai" not in said.lower()
    assert not last


def test_it_never_presses_what_pays_or_sends():
    said, done, _ = browse({"aksi": "klik", "nomor": 1, "alasan": "beli"})
    assert done == [] and "Beli sekarang" in said and "toko.example" in said


def test_risky_words_are_seen_on_the_button_itself():
    for label in ("Bayar", "Checkout", "Add to cart", "Masuk", "Log in", "Sign up", "Kirim", "Hapus akun", "Tambahkan ke keranjang", "Konfirmasi"):
        assert w._risky({"aksi": "klik", "nomor": 1}, {1: {"label": label, "field": "", "href": ""}}), label
    for label in ("Harga RTX 4060", "Halaman berikutnya", "Ulasan", "Masukan pengguna", "Keluarga"):
        assert not w._risky({"aksi": "klik", "nomor": 1}, {1: {"label": label, "field": "", "href": ""}}), label


def test_it_never_types_into_secret_fields():
    for number in (2, 6):
        said, done, _ = browse({"aksi": "ketik", "nomor": number, "teks": "abc", "alasan": ""})
        assert done == [] and "rahasia" in said


def test_it_never_goes_home():
    said, done, _ = browse({"aksi": "buka", "url": "http://127.0.0.1:8765/", "alasan": ""})
    assert done == [] and "di luar internet" in said
    said, done, _ = browse({"aksi": "klik", "nomor": 4, "alasan": ""})
    assert done == [] and "di luar internet" in said


def test_a_page_that_landed_home_ends_the_job():
    FakeBrowser.made = []

    class Home(FakeBrowser):
        def look(self):
            return {"url": "http://192.168.1.3/", "title": "", "text": "", "items": []}
    with temporary_last(), replaced(w, is_public=lambda url: url.startswith("https://")):
        said = w._browse("cari", lambda: False, browser_class=Home)
    assert "di luar internet" in said and FakeBrowser.made[0].closed


def test_the_same_step_three_times_ends_it():
    said, done, _ = browse(*[{"aksi": "gulir", "alasan": ""}] * 5)
    assert "macet" in said and len(done) == w.MAX_SAME - 1


def test_steps_are_limited():
    steps = [{"aksi": "klik", "nomor": 5, "teks": str(i), "alasan": ""} for i in range(w.MAX_STEPS + 2)]
    said, done, _ = browse(*steps)
    assert "batas langkah" in said and len(done) == w.MAX_STEPS


def test_stopped_browser_is_closed_and_quiet():
    said, done, _ = browse(stopped=lambda: True)
    assert said == "" and done == []


def test_the_real_chrome_works_and_leaves_nothing():
    if not any(shutil.which(c) for c in ("google-chrome-stable", "google-chrome", "chromium", "brave")):
        print("  (Chrome tidak terpasang, dilewati)")
        return
    page = ("data:text/html,<title>Uji</title><input id=q placeholder=cari oninput=\"document.getElementById('o').textContent='ketik '%2Bthis.value\">"
            "<button onclick=\"document.getElementById('o').textContent='diklik'\">Tombol</button><p id=o>awal</p>")
    browser = w._Browser()
    folder, pid = browser.folder, browser.proc.pid
    try:
        browser.open(page)
        look = browser.look()
        assert look["title"] == "Uji" and "awal" in look["text"]
        items = {i["label"]: i["n"] for i in look["items"]}
        assert browser.click(items["Tombol"]) and "diklik" in browser.look()["text"]
        assert browser.type(items["cari"], "halo", False) and "ketik halo" in browser.look()["text"]
    finally:
        browser.close()
    assert not os.path.exists(folder), "the temporary profile stays"
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    assert not Path(f"/proc/{pid}/cmdline").exists() or not Path(f"/proc/{pid}/cmdline").read_bytes(), "Chrome is still running"


# ── jobs ──

def wait_until(condition, seconds=3):
    deadline = time.time() + seconds
    while time.time() < deadline and not condition():
        time.sleep(0.01)
    assert condition()


def test_the_result_is_said_when_the_job_ends():
    said = []
    with replaced(w, ANNOUNCE=lambda text, kind: said.append(text)), replaced(metrics, count=lambda *a, **k: None):
        first = w._start("saya cari", lambda stopped: "Hasilnya ada.")
        wait_until(lambda: said)
    assert "Nanti saya kabari" in first and said == ["Hasilnya ada."] and not w.running()


def test_a_failed_job_says_so():
    said = []

    def boom(stopped):
        raise RuntimeError("Chrome tidak siap")
    with replaced(w, ANNOUNCE=lambda text, kind: said.append(text)), replaced(metrics, count=lambda *a, **k: None):
        w._start("saya cari", boom)
        wait_until(lambda: said)
    assert "gagal" in said[0] and "Chrome tidak siap" in said[0]


def test_stopping_silences_the_job_and_the_stop_word_reaches_it():
    said, go = [], threading.Event()

    def work(stopped):
        go.wait(3)
        return "Tidak boleh terdengar."
    with replaced(w, ANNOUNCE=lambda text, kind: said.append(text)), replaced(metrics, count=lambda *a, **k: None):
        w._start("saya cari", work)
        assert w.running()
        assert "hentikan" in screen_agent.stop_task()
        assert not w.running()
        go.set()
        time.sleep(0.1)
    assert said == []


def test_a_new_job_replaces_the_old_one():
    said, go = [], threading.Event()

    def old(stopped):
        go.wait(3)
        return "Yang lama."
    with replaced(w, ANNOUNCE=lambda text, kind: said.append(text)), replaced(metrics, count=lambda *a, **k: None):
        w._start("saya cari", old)
        second = w._start("saya cari lagi", lambda stopped: "Yang baru.")
        assert "hentikan" in second
        wait_until(lambda: said)
        go.set()
        time.sleep(0.1)
    assert said == ["Yang baru."]


# ── afterwards ──

def test_details_and_sources_with_nothing_kept():
    with temporary_last():
        assert "Belum ada" in w.web_details() and "Belum ada" in w.open_web_source()


def test_opening_a_source():
    opened = []
    with temporary_last(), replaced(system_control, open_website=lambda url: opened.append(url) or "ok"), replaced(w, is_public=lambda url: url.startswith("https://")):
        w._keep("q", "jawab", "", [{"title": "a", "url": "https://a.example/"}, {"title": "b", "url": "http://192.168.1.3/"}])
        assert w.open_web_source() == "ok" and opened == ["https://a.example/"]
        assert "tidak saya buka" in w.open_web_source(2) and len(opened) == 1
        assert "Hanya ada 2" in w.open_web_source(3)


def test_skills_are_known_and_run_in_the_background():
    for name in ("research_web", "browse_web"):
        assert name in brain.TOOL_MAP and name in brain.BACKGROUND_TOOLS
    assert "web_details" in brain.TOOL_MAP and "open_web_source" in brain.TOOL_MAP


if __name__ == "__main__":
    ok = True
    for test in [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]:
        try:
            test()
            print(f"✓ {test.__name__}")
        except Exception as e:
            ok = False
            import traceback
            print(f"✗ {test.__name__}: {e!r}")
            traceback.print_exc()
    print("semua lulus" if ok else "ADA YANG GAGAL")
    sys.stdout.flush()
    os._exit(0 if ok else 1)
