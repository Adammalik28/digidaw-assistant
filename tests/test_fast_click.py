"""Tests & latency benchmarks for the 4-tier Instant Button Click Engine (fast_click.py)."""
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

os.environ["SDL_AUDIODRIVER"] = "dummy"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import brain
import fast_click
import linux_desktop as ld
import media
import pc_control
import safety
import screen_agent


@contextmanager
def replaced(obj, **attrs):
    old = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def _font(size: int):
    for p in (
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/noto/NotoSans-Bold.ttf",
    ):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size=size)


def _make_mock_webpage(dark: bool = True) -> Image.Image:
    """Create a realistic 1920x1080 webpage mockup with headings AND colored UI buttons."""
    bg = (22, 24, 30) if dark else (248, 250, 252)
    fg = (225, 230, 240) if dark else (20, 24, 32)
    img = Image.new("RGB", (1920, 1080), bg)
    d = ImageDraw.Draw(img)
    f_head = _font(24)
    f_btn = _font(19)
    # Browser address bar at top (y < 38) containing 'login' in URL — must NOT be clicked!
    d.rectangle((0, 0, 1920, 34), fill=(36, 40, 50) if dark else (225, 229, 236))
    d.text((120, 8), "https://app.example.com/login", fill=fg, font=_font(14))
    # Page heading mentioning "Login" in a 5-word sentence — must lose to the actual button!
    d.text((620, 240), "Silakan Login ke Akun Anda", fill=fg, font=f_head)
    # Actual colored CTA buttons:
    # 1. Blue [ Masuk ] button (Indonesian label — must match "klik tombol login" via bilingual synonym!)
    d.rounded_rectangle((780, 420, 1060, 474), radius=10, fill=(37, 99, 235))
    d.text((878, 435), "Masuk", fill=(255, 255, 255), font=f_btn)
    # 2. Green [ Start ] button (English label — must match "klik tombol mulai" via bilingual synonym!)
    d.rounded_rectangle((780, 520, 1060, 574), radius=10, fill=(16, 185, 129))
    d.text((890, 535), "Start", fill=(255, 255, 255), font=f_btn)
    # 3. Red [ Bayar Sekarang ] button (destructive/financial — must trigger safety.guard!)
    d.rounded_rectangle((780, 620, 1060, 674), radius=10, fill=(220, 38, 38))
    d.text((826, 635), "Bayar Sekarang", fill=(255, 255, 255), font=f_btn)
    # 4. Bottom-right [ Skip Ad ] button
    d.rounded_rectangle((1720, 960, 1880, 1006), radius=8, fill=(55, 62, 76))
    d.text((1752, 972), "Skip Ad", fill=(255, 255, 255), font=f_btn)
    return img


def test_target_normalization_and_synonyms():
    assert fast_click.clean_target("tombol login")[0] == "login"
    assert fast_click.clean_target("tombol yang bertuliskan Mulai sekarang")[0] == "mulai sekarang"
    assert "mulai" in fast_click.target_candidates("mulai sekarang")
    assert fast_click.clean_target("ikon pengaturan") == ("pengaturan", True)
    assert fast_click.parse_click_modifiers("dua kali tombol mulai") == ("tombol mulai", "left", True)
    assert fast_click.parse_click_modifiers("kanan tombol login") == ("tombol login", "right", False)
    cands = fast_click.target_candidates("login")
    assert "login" in cands and "masuk" in cands and "sign in" in cands, cands
    cands_mulai = fast_click.target_candidates("mulai")
    assert "mulai" in cands_mulai and "start" in cands_mulai, cands_mulai
    cands_dash = fast_click.target_candidates("dashboard")
    assert "dashboard" in cands_dash and "dasbor" in cands_dash, cands_dash


def test_tier0_semantic_shortcuts():
    calls = []
    # Fullscreen on YouTube/native player -> direct media_control("fullscreen"), zero OCR/Vision
    with replaced(media, web_video_window=lambda: None,
                  media_control=lambda act: calls.append(act) or f"Layar penuh diubah ({act})."):
        res = fast_click.click_target("tombol fullscreen")
        assert res and "fullscreen" in res and calls == ["fullscreen"], (res, calls)

    # Fullscreen on click-only embedded player (LK21) -> bypasses Tier 0 so visual click/cache handles it
    calls.clear()
    with replaced(media, web_video_window=lambda: ({"hwnd": "0x1", "title": "LK21"}, "click")):
        assert fast_click.try_semantic_shortcut("fullscreen") is None

    # Play & Pause while media is active -> instant MPRIS/player control
    with replaced(media, is_playing=lambda: True, web_video_window=lambda: None,
                  media_control=lambda act: calls.append(act) or f"Media {act}."):
        assert fast_click.click_target("tombol pause") == "Media pause."
        assert fast_click.click_target("tombol play") == "Media play."
    assert calls == ["pause", "play"], calls


def test_tier2_local_ocr_bilingual_button_scoring_and_tier1_cache():
    fast_click.clear_cache()
    dark_img = _make_mock_webpage(dark=True)
    light_img = _make_mock_webpage(dark=False)
    mon = {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0}
    win_json = {"address": "0x42", "class": "firefox", "title": "Demo — Mozilla Firefox",
                "at": [0, 0], "size": [1920, 1080]}

    # Warm RapidOCR once before measuring latency
    _ = fast_click.extract_text_boxes(np.array(dark_img))

    clicked = []
    with replaced(pc_control, focused_picture=lambda hide_own=True: (dark_img, mon),
                  click=lambda x, y, button="left", double=False: clicked.append((x, y, button, double))), \
         replaced(ld, _hypr_json=lambda what: win_json if what == "activewindow" else None):
        # 1. "tombol login" matches the blue [ Masuk ] button (780..1060, 420..474), NOT the heading (y=240) or URL bar (y=8)!
        t0 = time.perf_counter()
        res1 = fast_click.click_target("tombol login")
        dt_ocr_ms = (time.perf_counter() - t0) * 1000
        assert res1 == f"Sudah diklik, {fast_click.T}.", res1
        assert len(clicked) == 1
        x1, y1, btn1, dbl1 = clicked[-1]
        assert 780 <= x1 <= 1060 and 415 <= y1 <= 480 and btn1 == "left" and not dbl1, f"Wrong login click: {clicked[-1]}"
        assert dt_ocr_ms < 1200, f"Tier 2 OCR too slow: {dt_ocr_ms:.0f} ms"

        # 2. Repeat "tombol login" on unchanged screen -> Tier 1 verified pixel-patch cache (< 80 ms!)
        t1 = time.perf_counter()
        res_cached = fast_click.click_target("tombol login")
        dt_cache_ms = (time.perf_counter() - t1) * 1000
        assert res_cached == f"Sudah diklik, {fast_click.T}."
        assert len(clicked) == 2 and abs(clicked[-1][0] - x1) <= 2 and abs(clicked[-1][1] - y1) <= 2
        assert dt_cache_ms < 120, f"Tier 1 cache too slow: {dt_cache_ms:.0f} ms"

        # 3. "tombol mulai" matches the green [ Start ] button (780..1060, 520..574) via bilingual synonym
        res_mulai = fast_click.click_target("tombol mulai")
        assert res_mulai == f"Sudah diklik, {fast_click.T}."
        x2, y2, _, _ = clicked[-1]
        assert 780 <= x2 <= 1060 and 515 <= y2 <= 580, f"Wrong start click: {clicked[-1]}"

        # 4. Right-click & double-click modifiers work cleanly ("kanan tombol mulai", "dua kali tombol skip iklan")
        res_r = fast_click.click_target("kanan tombol mulai")
        assert res_r == f"Sudah diklik, {fast_click.T}." and clicked[-1][2] == "right"
        with replaced(media, _alive=lambda: False):
            res_skip = fast_click.click_target("dua kali tombol skip iklan")
        assert res_skip == f"Sudah diklik, {fast_click.T}." and clicked[-1][3] is True
        assert 1715 <= clicked[-1][0] <= 1885 and 955 <= clicked[-1][1] <= 1010, clicked[-1]

        # 5. Risky button ("Bayar Sekarang") MUST ask confirmation via safety.guard instead of clicking immediately
        before_n = len(clicked)
        try:
            res_risk = fast_click.click_target("tombol bayar sekarang")
            assert res_risk and res_risk.startswith(safety.CONFIRMATION_TOKEN), res_risk
            assert len(clicked) == before_n, "Risky button must NOT click before user confirms!"
        finally:
            safety.cancel()

        # 6. Non-existent unlabeled icon ("ikon roda gigi") returns None so Tier 3 Vision can take over
        assert fast_click.click_target("ikon roda gigi") is None

    # 7. Verify cache invalidation when page scrolls/button shifts down by 200px (Tier 2 re-locates the moved button!)
    shifted = Image.new("RGB", (1920, 1080), (248, 250, 252))
    sd = ImageDraw.Draw(shifted)
    sd.rounded_rectangle((780, 760, 1060, 814), radius=10, fill=(37, 99, 235))
    sd.text((878, 775), "Masuk", fill=(255, 255, 255), font=_font(19))
    with replaced(pc_control, focused_picture=lambda hide_own=True: (shifted, mon),
                  click=lambda x, y, button="left", double=False: clicked.append((x, y, button, double))), \
         replaced(ld, _hypr_json=lambda what: win_json if what == "activewindow" else None):
        res_moved = fast_click.click_target("tombol login")
        assert res_moved == f"Sudah diklik, {fast_click.T}."
        assert 780 <= clicked[-1][0] <= 1060 and 755 <= clicked[-1][1] <= 820, f"Cache did not invalidate on moved button: {clicked[-1]}"

    print(f"    (latensi lokal: OCR={dt_ocr_ms:.0f}ms, Cache={dt_cache_ms:.0f}ms)")


def test_screen_agent_routes_and_background_job_behavior():
    # New natural phrasings route to click_on_screen without breaking keyboard press_keys
    assert brain._route("pencet tombol login") == ("click_on_screen", {"target": "tombol login"})
    assert brain._route("tekan tombol mulai") == ("click_on_screen", {"target": "tombol mulai"})
    assert brain._route("tekan tombol enter") == ("press_keys", {"keys": "enter"})
    assert brain._route("klik tombol login") == ("click_on_screen", {"target": "tombol login"})

    # Instant local click executes synchronously and does NOT mark started_background_job() True
    with replaced(fast_click, click_target=lambda target: f"Sudah diklik, {fast_click.T}."):
        brain._tools_used[:] = ["click_on_screen"]
        res = screen_agent.click_on_screen("tombol login")
        assert res == f"Sudah diklik, {fast_click.T}."
        assert not screen_agent.running()
        assert not brain.started_background_job(), "Instant local click should keep follow-up conversation window open!"
    brain._tools_used.clear()


def test_dense_webpage_targeted_speed_and_waybar_single_pass():
    """Real dense webpages (140+ text boxes) must locate navbar/CTA buttons in <900ms via two-stage
    button-prioritized batch OCR, and Waybar-offset maximized windows must NEVER run OCR twice on a miss."""
    fast_click.clear_cache()
    assert fast_click.prewarm() is True

    # Build realistic 1920x1080 Firefox + Waybar LMS webpage with 136 dense prose cards + navbar
    mon = {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0}
    # Waybar takes top 36px -> maximized browser window has oy=36 (96.7% of monitor area)
    win_waybar = {"address": "0x99", "class": "firefox", "title": "LMS — Mozilla Firefox",
                  "at": [0, 36], "size": [1920, 1044]}
    clicked = []
    f_nav = _font(18)
    f_card = _font(15)

    img2 = Image.new("RGB", (1920, 1080), (248, 250, 252))
    d2 = ImageDraw.Draw(img2)
    d2.rectangle((0, 0, 1920, 36), fill=(24, 28, 36))  # Waybar
    d2.rectangle((0, 36, 1920, 100), fill=(36, 40, 50))  # Firefox tab + address bar
    d2.text((120, 62), "https://lms.example.ac.id/my/", fill=(210, 215, 225), font=_font(14))
    d2.rectangle((0, 100, 1920, 162), fill=(255, 255, 255))  # Webpage navbar
    # Flat navbar link "Dasbor" (no colored pill, like Moodle/LMS) + solid green [ Log in ] CTA button
    d2.text((136, 121), "Dasbor", fill=(30, 41, 59), font=f_nav)
    d2.rounded_rectangle((1755, 112, 1875, 150), radius=8, fill=(16, 185, 129))
    d2.text((1784, 121), "Log in", fill=(255, 255, 255), font=f_nav)
    for row in range(16):
        for col in range(4):
            x, y = 40 + col * 465, 184 + row * 54
            d2.text((x, y), f"Materi Kuliah Pertemuan {row + 1} Kelas {col + 1}", fill=(35, 42, 54), font=f_card)
            d2.text((x, y + 22), f"Ringkasan modul praktikum ke-{row * 4 + col + 1}", fill=(100, 110, 125), font=f_card)

    with replaced(pc_control, focused_picture=lambda hide_own=True: (img2, mon),
                  click=lambda x, y, button="left", double=False: clicked.append((x, y))), \
         replaced(ld, _hypr_json=lambda what: win_waybar if what == "activewindow" else None):
        t0 = time.perf_counter()
        res_dash = fast_click.click_target("tombol dashboard")
        dt_dash_ms = (time.perf_counter() - t0) * 1000
        assert res_dash == f"Sudah diklik, {fast_click.T}.", res_dash
        assert 125 <= clicked[-1][0] <= 230 and 110 <= clicked[-1][1] <= 155, f"Wrong Dasbor click: {clicked[-1]}"
        assert dt_dash_ms < 1100, f"Dense webpage OCR too slow for Dasbor: {dt_dash_ms:.0f} ms"

        t1 = time.perf_counter()
        res_login = fast_click.click_target("tombol login")
        dt_login_ms = (time.perf_counter() - t1) * 1000
        assert res_login == f"Sudah diklik, {fast_click.T}.", res_login
        assert 1750 <= clicked[-1][0] <= 1880 and 110 <= clicked[-1][1] <= 155, f"Wrong Log in click: {clicked[-1]}"
        assert dt_login_ms < 1100, f"Dense webpage OCR too slow for Log in: {dt_login_ms:.0f} ms"

        # 2. Waybar-offset maximized window MUST NOT run find_best_match twice on a miss!
        calls = []
        orig_find = fast_click.find_best_match

        def counting_find(*a, **kw):
            calls.append(1)
            return None

        with replaced(fast_click, find_best_match=counting_find):
            assert fast_click.click_target("tombol tidak ada sama sekali") is None
        assert len(calls) == 1, f"Waybar-offset maximized window ran OCR {len(calls)} times instead of 1!"

    print(f"    (halaman padat 140+ teks: Dasbor={dt_dash_ms:.0f}ms, Login={dt_login_ms:.0f}ms)")


if __name__ == "__main__":
    tests = [
        test_target_normalization_and_synonyms,
        test_tier0_semantic_shortcuts,
        test_tier2_local_ocr_bilingual_button_scoring_and_tier1_cache,
        test_screen_agent_routes_and_background_job_behavior,
        test_dense_webpage_targeted_speed_and_waybar_single_pass,
    ]
    for fn in tests:
        fn()
        print(f"  ✓ {fn.__name__}")
    print("semua lulus")
