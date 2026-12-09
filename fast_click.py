"""
Instant local button-click engine for Digidaw (Arch Linux / Hyprland).

Makes spoken click commands ("klik tombol login", "klik tombol mulai", "klik tombol fullscreen",
"klik tombol play", "klik tombol simpan", "klik tombol skip iklan", ...) execute locally in
~0.02 - 0.45 s synchronously instead of waiting 5 - 8 s for two sequential cloud Gemini Vision calls.

4-tier architecture:
  Tier 0: Semantic shortcuts (fullscreen, play/pause, mute, skip ad) -> ~20 ms, works even when toolbars hide.
  Tier 1: Per-window pixel-patch verified hit cache -> ~35 ms on repeat clicks in the same window.
  Tier 2: Warm in-memory RapidOCR ONNX (active-window crop + bilingual ID/EN synonyms + OpenCV button-box
          contrast scoring + Tesseract TSV fallback) -> ~180 - 450 ms, 100% offline.
  Tier 3: Returns None so screen_agent runs its optimized 1-pass Vision fallback for unlabeled icons (gear, etc.).
"""
from __future__ import annotations

import collections
import difflib
import os
import re
import shutil
import subprocess
import threading
import time

import config
import diag
import events
import metrics
import safety

T = config.USER_TITLE

# Strip command wrappers so "klik tombol login sekarang" -> "login"
_WRAPPER_PREFIX_RE = re.compile(
    r"^(?:(?:tombol|button|btn|ikon|icon|link|tautan|menu|pilihan|opsi|tulisan|teks|kata|bagian)\s+)+",
    re.IGNORECASE,
)
_WRAPPER_MID_RE = re.compile(
    r"^(?:(?:yang\s+)?(?:bertuliskan|bertulis|bernama|berlabel|berisi|dengan\s+tulisan)\s+)+",
    re.IGNORECASE,
)
_WRAPPER_SUFFIX_RE = re.compile(
    r"\s+(?:di\s+layar|di\s+sini|dong|ya|tuan)$",
    re.IGNORECASE,
)
_ICON_HINT_RE = re.compile(r"^(?:ikon|icon)\b", re.IGNORECASE)
_DOUBLE_PREFIX_RE = re.compile(r"^(?:dua\s+kali|dobel|double(?:\s+click)?)\s+", re.IGNORECASE)
_RIGHT_PREFIX_RE = re.compile(r"^(?:kanan|right)\s+", re.IGNORECASE)
_semantic_local = threading.local()

# Truly destructive / financial actions still ask "Yakin?" even when requested explicitly.
# Safe navigation & form entry buttons (login, masuk, mulai, simpan, daftar, lanjut, fullscreen, play) click immediately.
RISKY_CLICK_RE = re.compile(
    r"\b(?:bayar|pay|beli|buy|checkout|check out|pesan sekarang|order sekarang|transfer|"
    r"hapus|delete|buang|uninstall|format|logout|log out|sign ?out|keluar akun|"
    r"hapus akun|delete account|langganan|subscribe|konfirmasi pembayaran)\b",
    re.IGNORECASE,
)

# Bidirectional Indonesian <-> English UI button synonyms
UI_SYNONYMS: dict[str, tuple[str, ...]] = {
    "login": ("login", "log in", "masuk", "sign in", "signin"),
    "log in": ("log in", "login", "masuk", "sign in", "signin"),
    "sign in": ("sign in", "signin", "login", "log in", "masuk"),
    "masuk": ("masuk", "login", "log in", "sign in", "signin", "enter", "join"),
    "mulai": ("mulai", "start", "get started", "mulai sekarang", "begin", "play"),
    "start": ("start", "mulai", "get started", "begin"),
    "mulai sekarang": ("mulai sekarang", "get started", "start now", "start", "mulai"),
    "daftar": ("daftar", "sign up", "signup", "register", "buat akun", "create account"),
    "sign up": ("sign up", "signup", "daftar", "register", "buat akun"),
    "register": ("register", "daftar", "sign up", "signup", "buat akun"),
    "lanjut": ("lanjut", "lanjutkan", "next", "continue", "berikutnya", "selanjutnya", "proceed"),
    "lanjutkan": ("lanjutkan", "lanjut", "continue", "next", "proceed"),
    "selanjutnya": ("selanjutnya", "next", "lanjut", "lanjutkan", "continue", "berikutnya"),
    "berikutnya": ("berikutnya", "next", "lanjut", "selanjutnya", "continue"),
    "next": ("next", "lanjut", "lanjutkan", "selanjutnya", "berikutnya", "continue"),
    "kembali": ("kembali", "back", "sebelumnya", "previous"),
    "back": ("back", "kembali", "previous"),
    "simpan": ("simpan", "save", "apply", "terapkan", "simpan perubahan", "save changes"),
    "save": ("save", "simpan", "apply", "terapkan"),
    "batal": ("batal", "batalkan", "cancel"),
    "batalkan": ("batalkan", "batal", "cancel"),
    "cancel": ("cancel", "batal", "batalkan"),
    "tutup": ("tutup", "close", "dismiss", "got it", "mengerti", "ok", "oke"),
    "close": ("close", "tutup", "dismiss"),
    "kirim": ("kirim", "send", "submit", "kirimkan"),
    "send": ("send", "kirim", "submit"),
    "submit": ("submit", "kirim", "simpan", "masuk"),
    "unduh": ("unduh", "download"),
    "download": ("download", "unduh"),
    "cari": ("cari", "search", "telusuri", "find"),
    "search": ("search", "cari", "find"),
    "terima": ("terima", "setuju", "accept", "allow", "izinkan", "agree", "accept all", "terima semua", "ok", "oke"),
    "setuju": ("setuju", "terima", "agree", "accept", "allow", "izinkan", "ok"),
    "izinkan": ("izinkan", "allow", "accept", "terima", "setuju"),
    "accept": ("accept", "terima", "setuju", "allow", "agree"),
    "allow": ("allow", "izinkan", "terima", "accept"),
    "tolak": ("tolak", "reject", "decline", "deny", "jangan izinkan"),
    "lewati": ("lewati", "skip", "skip ad", "skip ads", "lewati iklan", "nanti saja", "not now"),
    "skip": ("skip", "lewati", "skip ad", "skip ads", "lewati iklan"),
    "skip iklan": ("skip ad", "skip ads", "lewati iklan", "skip", "lewati"),
    "lewati iklan": ("lewati iklan", "skip ad", "skip ads", "skip", "lewati"),
    "skip ad": ("skip ad", "skip ads", "lewati iklan", "skip", "lewati"),
    "keluar": ("keluar", "logout", "log out", "sign out", "exit", "quit"),
    "logout": ("logout", "log out", "sign out", "keluar"),
    "konfirmasi": ("konfirmasi", "confirm", "ya", "yes", "ok"),
    "confirm": ("confirm", "konfirmasi", "yes", "ok"),
    "pengaturan": ("pengaturan", "settings", "setelan", "preferences"),
    "settings": ("settings", "pengaturan", "setelan"),
    "putar": ("putar", "play", "mulai", "tonton", "watch"),
    "play": ("play", "putar", "mulai", "tonton"),
    "jeda": ("jeda", "pause"),
    "pause": ("pause", "jeda"),
    "hapus": ("hapus", "delete", "remove", "buang"),
    "delete": ("delete", "hapus", "remove"),
    "tambah": ("tambah", "tambahkan", "add", "new", "baru"),
    "add": ("add", "tambah", "tambahkan", "new"),
    "ubah": ("ubah", "edit", "sunting", "ganti"),
    "edit": ("edit", "ubah", "sunting"),
    "bagikan": ("bagikan", "share"),
    "share": ("share", "bagikan"),
    "salin": ("salin", "copy"),
    "copy": ("copy", "salin"),
    "muat ulang": ("muat ulang", "refresh", "reload", "coba lagi", "retry", "try again"),
    "refresh": ("refresh", "reload", "muat ulang", "retry"),
    "coba lagi": ("coba lagi", "retry", "try again", "reload"),
    "retry": ("retry", "try again", "coba lagi"),
    "gabung": ("gabung", "bergabung", "join", "join now", "gabung sekarang"),
    "join": ("join", "join now", "gabung", "bergabung"),
    "buka": ("buka", "open", "lihat", "view"),
    "open": ("open", "buka", "view"),
    "ya": ("ya", "yes", "iya", "ok", "confirm"),
    "yes": ("yes", "ya", "ok", "confirm"),
    "tidak": ("tidak", "no", "batal", "cancel"),
    "no": ("no", "tidak", "cancel"),
    "selesai": ("selesai", "done", "finish", "complete"),
    "done": ("done", "selesai", "finish"),
    "profil": ("profil", "profile", "akun", "account"),
    "beranda": ("beranda", "home", "dasbor", "dashboard"),
    "home": ("home", "beranda", "dashboard", "dasbor"),
    "dashboard": ("dashboard", "dasbor", "beranda", "home"),
    "dasbor": ("dasbor", "dashboard", "beranda", "home"),
    "buat": ("buat", "create", "new", "baru", "tambah"),
    "create": ("create", "buat", "new", "baru"),
    "komentar": ("komentar", "comment", "comments"),
    "comment": ("comment", "komentar", "comments"),
    "berlangganan": ("berlangganan", "subscribe"),
    "langganan": ("langganan", "subscribe"),
    "subscribe": ("subscribe", "berlangganan", "langganan"),
}

_BROWSER_CLASS_RE = re.compile(r"firefox|chrome|chromium|brave|edge|vivaldi|opera|zen|librewolf", re.IGNORECASE)
_OWN_WINDOW_RE = re.compile(r"\b(?:digidaw|hud|control panel)\b", re.IGNORECASE)

# Tier 1 verified pixel-patch cache
_CACHE_MAX = 64
_CACHE_TTL = 900.0
_PATCH_DIFF_MAX = 7.5
_cache_lock = threading.Lock()
_patch_cache: collections.OrderedDict[tuple[str, str], dict] = collections.OrderedDict()

# Tier 2 warm in-memory RapidOCR singleton
_ocr_lock = threading.Lock()
_ocr_engine = None
_ocr_unavailable = False
_ocr_last_used = 0.0
OCR_IDLE_UNLOAD_SECONDS = 3600.0
OCR_MAX_SIDE = 1280
MAX_OCR_SECONDS = 1.6
MIN_MATCH_SCORE = 0.68


def _norm_text(s: str) -> str:
    # Split CamelCase runs (e.g. PP-OCR 'BayarSekarang' / 'SkipAd' -> 'Bayar Sekarang' / 'Skip Ad')
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s or "")
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def clean_target(raw: str) -> tuple[str, bool]:
    """Strip conversational wrappers ('tombol', 'link', 'bertuliskan') -> (clean_target, is_icon_hint)."""
    s = (raw or "").strip(" .,!?\"'")
    is_icon = bool(_ICON_HINT_RE.match(s))
    prev = None
    while prev != s:
        prev = s
        s = _WRAPPER_PREFIX_RE.sub("", s).strip()
        s = _WRAPPER_MID_RE.sub("", s).strip()
        s = _WRAPPER_SUFFIX_RE.sub("", s).strip()
    return _norm_text(s), is_icon


def target_candidates(clean: str) -> list[str]:
    """Return ordered list of normalized candidate labels (literal first, then ID/EN synonyms)."""
    if not clean:
        return []
    out = [clean]
    for syn in UI_SYNONYMS.get(clean, ()):
        n = _norm_text(syn)
        if n and n not in out:
            out.append(n)
    # If user said "mulai sekarang" / "bayar sekarang", also allow matching shorter "[ Mulai ]" / "[ Bayar ]"
    if clean.endswith(" sekarang") and len(clean) > 10:
        stem = clean[:-9].strip()
        if stem and stem not in out:
            out.append(stem)
            for syn in UI_SYNONYMS.get(stem, ()):
                n = _norm_text(syn)
                if n and n not in out:
                    out.append(n)
    # Also try dropping trailing "nya" ("tombol loginnya" -> "login")
    if clean.endswith("nya") and len(clean) > 4:
        stem = clean[:-3].strip()
        if stem and stem not in out:
            out.append(stem)
            for syn in UI_SYNONYMS.get(stem, ()):
                n = _norm_text(syn)
                if n and n not in out:
                    out.append(n)
    return out


# ───────────────────────── Tier 0: Semantic Shortcuts ─────────────────────────

_SEM_FULLSCREEN_RE = re.compile(r"^(?:full ?screen|layar penuh|perbesar video|perbesar layar)$", re.IGNORECASE)
_SEM_PLAY_RE = re.compile(r"^(?:play|putar|putar video|putar musik|lanjutkan video)$", re.IGNORECASE)
_SEM_PAUSE_RE = re.compile(r"^(?:pause|jeda|hentikan video)$", re.IGNORECASE)
_SEM_MUTE_RE = re.compile(r"^(?:mute|unmute|bisukan|bisu|suara video)$", re.IGNORECASE)
_SEM_SKIP_AD_RE = re.compile(r"^(?:skip ads?|skip iklan|lewati iklan)$", re.IGNORECASE)


def parse_click_modifiers(raw: str, button: str = "left", double: bool = False) -> tuple[str, str, bool]:
    """Extract leading 'kanan' / 'dua kali' / 'dobel' modifiers from target ('dua kali ikon steam' -> ('ikon steam', 'left', True))."""
    s = (raw or "").strip()
    if _DOUBLE_PREFIX_RE.match(s):
        double = True
        s = _DOUBLE_PREFIX_RE.sub("", s, count=1).strip()
    if _RIGHT_PREFIX_RE.match(s):
        button = "right"
        s = _RIGHT_PREFIX_RE.sub("", s, count=1).strip()
    return s, button, double


def try_semantic_shortcut(clean: str, raw: str = "", button: str = "left", double: bool = False) -> str | None:
    """Handle universal media/fullscreen button clicks in ~20ms without needing visible icons or cloud Vision."""
    if button != "left" or double or not clean or getattr(_semantic_local, "active", False):
        return None
    import media

    _semantic_local.active = True
    try:
        if _SEM_FULLSCREEN_RE.fullmatch(clean):
            # For embedded click-only streaming players (e.g. LK21 where F doesn't work), let visual/cache tiers handle it
            web_vid = media.web_video_window() if hasattr(media, "web_video_window") else None
            if web_vid and web_vid[1] == "click":
                return None
            return media.media_control("fullscreen")

        if _SEM_SKIP_AD_RE.fullmatch(clean):
            if hasattr(media, "_alive") and media._alive():
                return media.media_control("skip_ad")
            return None

        media_active = False
        try:
            media_active = bool(
                media.is_playing()
                or (hasattr(media, "_alive") and media._alive())
                or (hasattr(media, "youtube_window") and media.youtube_window())
                or (hasattr(media, "web_video_window") and media.web_video_window())
            )
        except Exception:
            media_active = False

        if _SEM_PAUSE_RE.fullmatch(clean) and media_active:
            return media.media_control("pause")

        if _SEM_PLAY_RE.fullmatch(clean) and media_active:
            # Don't intercept if user is on a non-video page with a text button literally named "Play" unless video/media is active
            web_vid = media.web_video_window() if hasattr(media, "web_video_window") else None
            if web_vid and web_vid[1] == "click":
                return None
            return media.media_control("play")

        if _SEM_MUTE_RE.fullmatch(clean) and media_active:
            yt = media.youtube_window() if hasattr(media, "youtube_window") else None
            if yt and hasattr(media, "_keys_allowed") and media._keys_allowed():
                if media.ld.send_keys(["m"], yt["hwnd"]):
                    return f"Suara video diubah, {T}."
            import system_control as sc
            return sc.volume_mute()
        return None
    finally:
        _semantic_local.active = False


# ───────────────────────── Tier 1: Patch Cache ─────────────────────────

def _extract_patch(gray, cx: float, cy: float):
    """Extract an 8x8 luma fingerprint of the 64x32 region centered at (cx, cy)."""
    import cv2
    h, w = gray.shape[:2]
    x1 = max(0, int(cx) - 32)
    y1 = max(0, int(cy) - 16)
    x2 = min(w, int(cx) + 32)
    y2 = min(h, int(cy) + 16)
    if x2 - x1 < 8 or y2 - y1 < 8:
        return None
    crop = gray[y1:y2, x1:x2]
    return cv2.resize(crop, (8, 8), interpolation=cv2.INTER_AREA).astype("float32")


def _cache_lookup(win_class: str, target_norm: str, gray) -> tuple[float, float, str] | None:
    if not win_class or not target_norm or gray is None:
        return None
    key = (win_class.lower(), target_norm)
    with _cache_lock:
        entry = _patch_cache.get(key)
        if not entry:
            return None
        if time.time() - entry["at"] > _CACHE_TTL:
            _patch_cache.pop(key, None)
            return None
        _patch_cache.move_to_end(key)
        nx, ny, saved_patch, label = entry["nx"], entry["ny"], entry["patch"], entry["label"]
    h, w = gray.shape[:2]
    cur_patch = _extract_patch(gray, nx / 1000.0 * w, ny / 1000.0 * h)
    if cur_patch is None or saved_patch is None:
        return None
    import numpy as np
    diff = float(np.mean(np.abs(cur_patch - saved_patch)))
    if diff <= _PATCH_DIFF_MAX:
        return nx, ny, label
    return None


def _cache_store(win_class: str, target_norm: str, nx: float, ny: float, label: str, gray) -> None:
    if not win_class or not target_norm or gray is None:
        return
    h, w = gray.shape[:2]
    patch = _extract_patch(gray, nx / 1000.0 * w, ny / 1000.0 * h)
    if patch is None:
        return
    key = (win_class.lower(), target_norm)
    with _cache_lock:
        _patch_cache[key] = {"nx": nx, "ny": ny, "patch": patch, "label": label, "at": time.time()}
        _patch_cache.move_to_end(key)
        while len(_patch_cache) > _CACHE_MAX:
            _patch_cache.popitem(last=False)


def clear_cache() -> None:
    with _cache_lock:
        _patch_cache.clear()


# ───────────────────────── Tier 2: Local UI-OCR ─────────────────────────

def _get_ocr():
    """Lazy-load warm RapidOCR ONNX engine (returns None if unavailable)."""
    global _ocr_engine, _ocr_unavailable, _ocr_last_used
    if _ocr_unavailable:
        return None
    with _ocr_lock:
        if _ocr_engine is not None:
            _ocr_last_used = time.time()
            return _ocr_engine
        try:
            from rapidocr_onnxruntime import RapidOCR
            threads = max(2, min(6, (os.cpu_count() or 4) // 2))
            _ocr_engine = RapidOCR(
                det_use_cuda=False,
                rec_use_cuda=False,
                use_cls=False,
                det_limit_side_len=640,
                rec_batch_num=12,
                intra_op_num_threads=threads,
            )
            _ocr_last_used = time.time()
            try:
                import scheduler
                scheduler.every("fast-click-idle-unload", 120.0, unload_if_idle, async_io=False)
            except Exception:
                pass
            return _ocr_engine
        except Exception as e:
            _ocr_unavailable = True
            diag.warn_once("fast_click.rapidocr", "RapidOCR tidak tersedia, memakai fallback Tesseract", e)
            return None


def unload_if_idle() -> bool:
    """Release cached RapidOCR models after long inactivity to keep RAM lean."""
    global _ocr_engine
    with _ocr_lock:
        if _ocr_engine is not None and time.time() - _ocr_last_used > OCR_IDLE_UNLOAD_SECONDS:
            _ocr_engine = None
            return True
    return False


def prewarm() -> bool:
    """Warm RapidOCR ONNX sessions in the background so the very first voice click is instant."""
    ocr = _get_ocr()
    if ocr is None:
        return False
    try:
        import numpy as np
        blank = np.full((64, 160, 3), 245, dtype=np.uint8)
        with _ocr_lock:
            ocr.text_det(blank)
            ocr.text_rec([blank[:32, :96]])
        return True
    except Exception:
        return False


def _fast_box_priority(inp, ix1: int, iy1: int, ix2: int, iy2: int, is_browser: bool, want_tab: bool) -> float:
    """Ultra-fast (~0.02ms) geometric + background-contrast priority so real UI buttons are recognized
    BEFORE dense webpage prose, enabling early-exit in ~350-500ms instead of 5-15s."""
    import numpy as np
    ih, iw = inp.shape[:2]
    bw = max(1, ix2 - ix1)
    bh = max(1, iy2 - iy1)
    prio = 0.0

    # Browser tab strip (top ~24px at 1280 scale) is deprioritized unless asking for tab/url or it is a solid-colored button
    if is_browser and iy1 < 24 and not want_tab:
        prio -= 0.9
    elif iy1 <= 180:
        # Navbar / header / toolbar action buttons (Login, Dasbor, Buat, Cari, Daftar, Profil)
        prio += 0.35

    # Compact button geometry vs wide multi-word article titles / paragraphs
    if bw <= 150 and 10 <= bh <= 48:
        prio += 0.60
    elif bw <= 260 and 10 <= bh <= 56:
        prio += 0.25
    elif bw > 340:
        prio -= 0.45

    # Fast 4-corner inner-vs-outer fill contrast (solid colored CTA pill/button pops out immediately)
    in_y1, in_y2 = max(0, iy1 - 5), min(ih - 1, iy2 + 5)
    in_x1, in_x2 = max(0, ix1 - 7), min(iw - 1, ix2 + 7)
    out_y1, out_y2 = max(0, iy1 - 18), min(ih - 1, iy2 + 18)
    out_x1, out_x2 = max(0, ix1 - 24), min(iw - 1, ix2 + 24)
    cy = min(ih - 1, (iy1 + iy2) // 2)
    cx = min(iw - 1, (ix1 + ix2) // 2)
    in_pts = np.array([inp[cy, in_x1], inp[cy, in_x2], inp[in_y1, cx], inp[in_y2, cx]], dtype=np.float32)
    out_pts = np.array([inp[cy, out_x1], inp[cy, out_x2], inp[out_y1, cx], inp[out_y2, cx]], dtype=np.float32)
    contrast = float(np.linalg.norm(in_pts.mean(axis=0) - out_pts.mean(axis=0)))
    in_spread = float(in_pts.std(axis=0).mean())
    if contrast >= 28.0 and in_spread <= 35.0:
        prio += 1.00
    elif contrast >= 16.0 and in_spread <= 45.0:
        prio += 0.45
    return prio


def _ocr_rapid_targeted(
    rgb_arr,
    candidates: list[str],
    is_browser: bool = False,
    budget_s: float = MAX_OCR_SECONDS,
) -> tuple[dict | None, float]:
    """Two-stage targeted RapidOCR:
      1. Single fast `text_det` pass (~220ms) finds all text regions.
      2. Geometrically rank boxes (solid-fill buttons & compact navbar controls first) and partition into
         width buckets so wide prose lines NEVER pad compact button crops inside SVTR `text_rec`.
      3. Run `text_rec` in micro-batches of 8 with early-exit on strong match and hard `budget_s` cap.
    Returns (best_box, best_score) or (None, 0.0)."""
    ocr = _get_ocr()
    if ocr is None or not hasattr(ocr, "text_det") or not hasattr(ocr, "text_rec"):
        return None, 0.0
    import cv2

    t_start = time.perf_counter()
    h, w = rgb_arr.shape[:2]
    scale = 1.0
    inp = rgb_arr
    if max(w, h) > OCR_MAX_SIDE:
        scale = OCR_MAX_SIDE / float(max(w, h))
        inp = cv2.resize(rgb_arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    ih, iw = inp.shape[:2]
    inv = 1.0 / scale
    try:
        with _ocr_lock:
            dt_boxes, _ = ocr.text_det(inp)
    except Exception as e:
        diag.warn_once("fast_click.text_det", "deteksi teks RapidOCR gagal", e)
        return None, 0.0
    if dt_boxes is None or len(dt_boxes) == 0:
        return None, 0.0

    want_tab = any(k in candidates[0] for k in ("tab", "url", "alamat", "bookmark"))
    long_target = len(candidates[0]) > 14

    compact_q: list[tuple[float, int, int, int, int]] = []
    medium_q: list[tuple[float, int, int, int, int]] = []
    wide_q: list[tuple[float, int, int, int, int]] = []

    for poly in dt_boxes:
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        ix1 = max(0, int(min(xs)))
        iy1 = max(0, int(min(ys)))
        ix2 = min(iw, int(max(xs) + 0.5))
        iy2 = min(ih, int(max(ys) + 0.5))
        bw, bh = ix2 - ix1, iy2 - iy1
        if bw < 6 or bh < 6:
            continue
        prio = _fast_box_priority(inp, ix1, iy1, ix2, iy2, is_browser=is_browser, want_tab=want_tab)
        item = (prio, ix1, iy1, ix2, iy2)
        if bw <= 150:
            compact_q.append(item)
        elif bw <= 280:
            medium_q.append(item)
        else:
            wide_q.append(item)

    compact_q.sort(key=lambda t: t[0], reverse=True)
    medium_q.sort(key=lambda t: t[0], reverse=True)
    wide_q.sort(key=lambda t: t[0], reverse=True)

    buckets = [medium_q, compact_q, wide_q] if long_target else [compact_q, medium_q, wide_q]

    best_box = None
    best_score = 0.0
    scanned = 0
    batch_size = 8

    for bucket in buckets:
        for i in range(0, len(bucket), batch_size):
            if scanned > 0 and (time.perf_counter() - t_start) >= budget_s:
                return best_box, best_score
            chunk = bucket[i:i + batch_size]
            crops = []
            coords = []
            for _, ix1, iy1, ix2, iy2 in chunk:
                cx1, cy1 = max(0, ix1 - 3), max(0, iy1 - 2)
                cx2, cy2 = min(iw, ix2 + 3), min(ih, iy2 + 2)
                crop = inp[cy1:cy2, cx1:cx2]
                if crop.size == 0:
                    continue
                crops.append(crop)
                coords.append((ix1, iy1, ix2, iy2))
            if not crops:
                continue
            try:
                with _ocr_lock:
                    rec_res, _ = ocr.text_rec(crops)
            except Exception as e:
                diag.warn_once("fast_click.text_rec", "pengenalan teks RapidOCR gagal", e)
                return best_box, best_score
            scanned += len(crops)
            for (ix1, iy1, ix2, iy2), rec in zip(coords, rec_res or []):
                text = str(rec[0] or "").strip()
                conf = float(rec[1] or 0.0)
                if not text or conf < 0.45:
                    continue
                box = {
                    "text": text,
                    "conf": conf,
                    "x1": ix1 * inv, "y1": iy1 * inv,
                    "x2": ix2 * inv, "y2": iy2 * inv,
                }
                sc = score_candidate(box, candidates, rgb_arr=rgb_arr, is_browser=is_browser)
                if sc > best_score:
                    best_score = sc
                    best_box = box
            # Early exit as soon as we have a high-confidence button match
            if best_score >= 1.15 or (best_score >= 1.02 and scanned >= 16):
                return best_box, best_score
        # After exhausting a compact/medium button bucket, stop immediately if we already have an exact match
        # instead of wasting time recognizing wide prose paragraphs.
        if best_score >= 1.02:
            return best_box, best_score

    return best_box, best_score


def _ocr_rapid(rgb_arr) -> list[dict]:
    """Run RapidOCR on an RGB numpy array -> list of {text, conf, x1, y1, x2, y2}."""
    ocr = _get_ocr()
    if ocr is None:
        return []
    import cv2
    h, w = rgb_arr.shape[:2]
    scale = 1.0
    inp = rgb_arr
    if max(w, h) > OCR_MAX_SIDE:
        scale = OCR_MAX_SIDE / float(max(w, h))
        inp = cv2.resize(rgb_arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    with _ocr_lock:
        res, _ = ocr(inp, use_cls=False)
    boxes = []
    inv = 1.0 / scale
    for item in (res or []):
        poly, text, conf = item[0], str(item[1] or "").strip(), float(item[2] or 0.0)
        if not text or conf < 0.45:
            continue
        xs = [float(p[0]) * inv for p in poly]
        ys = [float(p[1]) * inv for p in poly]
        boxes.append({
            "text": text,
            "conf": conf,
            "x1": min(xs), "y1": min(ys),
            "x2": max(xs), "y2": max(ys),
        })
    return boxes


def _ocr_tesseract(rgb_arr) -> list[dict]:
    """Zero-dependency fallback via system tesseract TSV (returns both individual words and grouped line phrases)."""
    if not shutil.which("tesseract"):
        return []
    import cv2
    ok, png = cv2.imencode(".png", cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2BGR))
    if not ok:
        return []
    try:
        res = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng+ind", "--psm", "3", "tsv"],
            input=png.tobytes(),
            capture_output=True,
            timeout=4,
        )
    except Exception:
        return []
    if res.returncode != 0:
        return []
    words: list[dict] = []
    lines: dict[tuple[str, str, str], list[dict]] = {}
    for row in res.stdout.decode("utf-8", "ignore").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        txt = cols[11].strip()
        if not txt:
            continue
        try:
            conf = float(cols[10]) / 100.0
            left, top, bw, bh = float(cols[6]), float(cols[7]), float(cols[8]), float(cols[9])
        except ValueError:
            continue
        if conf < 0.40 or bw < 4 or bh < 6:
            continue
        item = {"text": txt, "conf": conf, "x1": left, "y1": top, "x2": left + bw, "y2": top + bh}
        words.append(item)
        lkey = (cols[2], cols[3], cols[4])
        lines.setdefault(lkey, []).append(item)
    out = list(words)
    for grp in lines.values():
        if len(grp) >= 2:
            out.append({
                "text": " ".join(w["text"] for w in grp),
                "conf": sum(w["conf"] for w in grp) / len(grp),
                "x1": min(w["x1"] for w in grp),
                "y1": min(w["y1"] for w in grp),
                "x2": max(w["x2"] for w in grp),
                "y2": max(w["y2"] for w in grp),
            })
    return out


def extract_text_boxes(rgb_arr) -> list[dict]:
    """Extract UI text bounding boxes using RapidOCR first, then Tesseract fallback."""
    boxes = _ocr_rapid(rgb_arr)
    if boxes:
        return boxes
    return _ocr_tesseract(rgb_arr)


def _button_visual_bonus(rgb_arr, box: dict) -> float:
    """Measure whether `box` sits inside a visually distinct button pill/rectangle vs flat page text."""
    import numpy as np
    h, w = rgb_arr.shape[:2]
    x1, y1, x2, y2 = int(box["x1"]), int(box["y1"]), int(box["x2"]), int(box["y2"])
    # Inner ring immediately around the text (inside the button fill) vs outer ring (page background)
    ix1, iy1 = max(0, x1 - 12), max(0, y1 - 8)
    ix2, iy2 = min(w, x2 + 12), min(h, y2 + 8)
    ox1, oy1 = max(0, x1 - 36), max(0, y1 - 24)
    ox2, oy2 = min(w, x2 + 36), min(h, y2 + 24)
    if ix2 - ix1 < 12 or iy2 - iy1 < 10 or ox2 - ox1 <= ix2 - ix1 + 6:
        return 0.0
    # Sample left/right/top/bottom strips around text (avoiding text pixels themselves)
    in_strips = []
    if x1 - ix1 >= 4:
        in_strips.append(rgb_arr[y1:y2, ix1:max(ix1 + 1, x1 - 2)])
    if ix2 - x2 >= 4:
        in_strips.append(rgb_arr[y1:y2, min(ix2 - 1, x2 + 2):ix2])
    if y1 - iy1 >= 3:
        in_strips.append(rgb_arr[iy1:max(iy1 + 1, y1 - 2), x1:x2])
    if iy2 - y2 >= 3:
        in_strips.append(rgb_arr[min(iy2 - 1, y2 + 2):iy2, x1:x2])
    out_strips = []
    if oy1 < iy1 - 4:
        out_strips.append(rgb_arr[oy1:iy1 - 4, ox1:ox2])
    if iy2 + 4 < oy2:
        out_strips.append(rgb_arr[iy2 + 4:oy2, ox1:ox2])
    if not in_strips or not out_strips:
        return 0.0
    in_px = np.concatenate([s.reshape(-1, 3) for s in in_strips if s.size], axis=0)
    out_px = np.concatenate([s.reshape(-1, 3) for s in out_strips if s.size], axis=0)
    if in_px.size == 0 or out_px.size == 0:
        return 0.0
    in_med = np.median(in_px, axis=0)
    out_med = np.median(out_px, axis=0)
    contrast = float(np.linalg.norm(in_med - out_med))
    in_std = float(np.mean(np.std(in_px, axis=0)))
    # Solid or gently-shaded button fill has high contrast against page background and low internal variance
    if contrast >= 30.0 and in_std <= 38.0:
        return 0.22
    if contrast >= 18.0 and in_std <= 45.0:
        return 0.12
    return 0.0


def score_candidate(box: dict, candidates: list[str], rgb_arr=None, is_browser: bool = False) -> float:
    """Score how strongly an OCR text box matches a requested clickable button."""
    raw_txt = box.get("text", "")
    norm = _norm_text(raw_txt)
    if not norm:
        return 0.0
    compact = norm.replace(" ", "")
    words = norm.split()
    n_words = len(words)

    best_text = 0.0
    for idx, cand in enumerate(candidates):
        cand_compact = cand.replace(" ", "")
        literal_bonus = 0.06 if idx == 0 else 0.0
        if norm == cand or compact == cand_compact:
            best_text = max(best_text, 1.00 + literal_bonus)
            break
        # Whole-word / phrase boundary containment or spaceless PP-OCR containment
        if re.search(rf"(?<!\w){re.escape(cand)}(?!\w)", norm) or (len(cand_compact) >= 4 and cand_compact in compact):
            cand_words = len(cand.split())
            extra_words = max(0, n_words - cand_words)
            coverage = len(cand_compact) / max(1, len(compact))
            if extra_words == 0 and coverage >= 0.85:
                s = 0.96 + literal_bonus
            elif extra_words <= 1 and n_words <= 3 and coverage >= 0.35:
                s = 0.84 + literal_bonus
            elif extra_words <= 2 and n_words <= 4 and coverage >= 0.35:
                s = 0.70 + literal_bonus
            else:
                # Mention buried inside a long heading or sentence ("Silakan Login ke Akun Anda")
                s = max(0.28, 0.52 * coverage)
            best_text = max(best_text, s)
        elif n_words <= 2 and len(cand_compact) >= 4:
            ratio = difflib.SequenceMatcher(None, compact, cand_compact).ratio()
            if ratio >= 0.84:
                best_text = max(best_text, 0.76 * ratio + literal_bonus)

    if best_text <= 0.0:
        return 0.0

    score = best_text
    # Real buttons are compact; long text lines are usually prose/headings
    if n_words <= 2:
        score += 0.08
    elif n_words >= 5:
        score -= 0.18

    visual_bonus = _button_visual_bonus(rgb_arr, box) if rgb_arr is not None else 0.0
    score += visual_bonus

    # Slight confidence weight
    score += (float(box.get("conf", 0.9)) - 0.85) * 0.15

    # Avoid flat browser tab/address bar text unless the user asked for a tab/url control
    if (
        is_browser
        and visual_bonus < 0.15
        and float(box.get("y1", 999)) < 38.0
        and not any(k in candidates[0] for k in ("tab", "url", "alamat", "bookmark"))
    ):
        score -= 0.28

    return score


def find_best_match(
    rgb_arr,
    target_raw: str,
    *,
    is_browser: bool = False,
    boxes: list[dict] | None = None,
) -> dict | None:
    """Locate the best matching clickable UI button in `rgb_arr`. Returns {x, y, text, score, box} or None."""
    clean, _ = clean_target(target_raw)
    cands = target_candidates(clean)
    if not cands:
        return None

    best = None
    best_score = 0.0

    if boxes is None:
        ocr = _get_ocr()
        if ocr is not None and hasattr(ocr, "text_det") and hasattr(ocr, "text_rec"):
            best, best_score = _ocr_rapid_targeted(rgb_arr, cands, is_browser=is_browser)
            if best is None or best_score < MIN_MATCH_SCORE:
                boxes = _ocr_tesseract(rgb_arr)
        else:
            boxes = extract_text_boxes(rgb_arr)

    if boxes is not None:
        if not boxes:
            return None
        for box in boxes:
            sc = score_candidate(box, cands, rgb_arr=rgb_arr, is_browser=is_browser)
            if sc > best_score:
                best_score = sc
                best = box

    if best is None or best_score < MIN_MATCH_SCORE:
        return None

    cx = (float(best["x1"]) + float(best["x2"])) / 2.0
    cy = (float(best["y1"]) + float(best["y2"])) / 2.0
    return {
        "x": cx,
        "y": cy,
        "text": best["text"],
        "score": round(best_score, 3),
        "box": best,
    }


def _active_window_info(hide_own: bool = True) -> dict:
    """Return active Hyprland window metadata `{pid, win_class, title, rect, is_browser, raw}`."""
    import linux_desktop as ld
    win = None
    try:
        raw = ld._hypr_json("activewindow") if hasattr(ld, "_hypr_json") else None
        if isinstance(raw, dict) and raw.get("address"):
            win = raw
        elif hasattr(ld, "active_window"):
            win = ld.active_window()
    except Exception:
        win = None
    if not win:
        return {"pid": 0, "win_class": "", "title": "", "rect": None, "is_browser": False, "raw": None}
    title = str(win.get("title") or "")
    if hide_own and "digidaw" in title.lower():
        return {"pid": 0, "win_class": "", "title": "", "rect": None, "is_browser": False, "raw": None}
    win_class = str(win.get("class") or win.get("process") or "")
    is_browser = bool(_BROWSER_CLASS_RE.search(win_class))
    at = win.get("at")
    size = win.get("size")
    rect = None
    if isinstance(at, (list, tuple)) and isinstance(size, (list, tuple)) and len(at) == 2 and len(size) == 2:
        rect = (float(at[0]), float(at[1]), float(size[0]), float(size[1]))
    try:
        pid = int(win.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return {"pid": pid, "win_class": win_class, "title": title, "rect": rect, "is_browser": is_browser, "raw": win}


def _active_window_crop(pil_img, monitor: dict, hide_own: bool) -> tuple[object, int, int, str, bool]:
    """Crop screenshot to the focused Hyprland window when cleanly inside `monitor`.
    Returns (cropped_pil_img, offset_x_px, offset_y_px, win_class, is_browser)."""
    info = _active_window_info(hide_own=hide_own)
    rect = info["rect"]
    if not rect:
        return pil_img, 0, 0, "", False
    scale = float(monitor.get("scale") or 1.0) or 1.0
    mx, my = float(monitor.get("x", 0)), float(monitor.get("y", 0))
    wx, wy, ww, wh = rect
    px1 = max(0, int(round((wx - mx) * scale)))
    py1 = max(0, int(round((wy - my) * scale)))
    px2 = min(pil_img.width, int(round((wx + ww - mx) * scale)))
    py2 = min(pil_img.height, int(round((wy + wh - my) * scale)))
    if px2 - px1 < 160 or py2 - py1 < 120:
        return pil_img, 0, 0, "", False
    return pil_img.crop((px1, py1, px2, py2)), px1, py1, info["win_class"], info["is_browser"]


def _try_atspi_locate(
    target_body: str,
    clean: str,
    *,
    hide_own: bool = True,
    monitor: dict | None = None,
    win_info: dict | None = None,
) -> dict | None:
    """Tier 0.5: Query native Linux AT-SPI2 accessibility tree (~8-25 ms, works on icon-only ARIA buttons too)."""
    try:
        import atspi_bridge
    except Exception:
        return None
    if getattr(atspi_bridge, "_worker_disabled", False) or os.environ.get("SDL_AUDIODRIVER") == "dummy":
        if getattr(atspi_bridge, "fetch_nodes", None) is getattr(atspi_bridge, "_REAL_FETCH_NODES", None):
            return None
    cands = target_candidates(clean)
    if not cands:
        return None
    info = win_info if win_info is not None else _active_window_info(hide_own=hide_own)
    want_tab = any(k in (target_body or "").lower() for k in ("tab", "tutup tab", "new tab"))
    try:
        return atspi_bridge.find_node(
            cands,
            win_pid=info["pid"],
            win_class=info["win_class"],
            win_title=info["title"],
            win_rect=info["rect"],
            monitor=monitor,
            want_tab=want_tab,
        )
    except Exception as e:
        diag.warn_once("fast_click.atspi", "AT-SPI2 lookup gagal, lanjut ke OCR", e)
        return None


def locate_target(
    target: str,
    *,
    full_img=None,
    monitor: dict | None = None,
    hide_own: bool = True,
    allow_ocr: bool = True,
) -> dict | None:
    """Locate a UI element locally via AT-SPI2 (Tier 0.5), patch cache (Tier 1), or local OCR (Tier 2)
    without clicking. Used by hybrid `screen_agent` to skip redundant cloud Vision `_aim()` calls."""
    import pc_control

    target_body, _, _ = parse_click_modifiers(target)
    clean, _ = clean_target(target_body)
    if not clean:
        return None

    # Tier 0.5: AT-SPI2 accessibility tree
    atspi_hit = _try_atspi_locate(target_body, clean, hide_own=hide_own, monitor=monitor)
    if atspi_hit is not None and atspi_hit.get("x") is not None and atspi_hit.get("y") is not None:
        lx, ly = int(atspi_hit["x"]), int(atspi_hit["y"])
        nx = ny = None
        if monitor:
            scale = float(monitor.get("scale") or 1.0) or 1.0
            mw = max(1.0, float(monitor.get("width") or 1) / scale)
            mh = max(1.0, float(monitor.get("height") or 1) / scale)
            nx = max(0.0, min(1000.0, (lx - float(monitor.get("x", 0))) / mw * 1000.0))
            ny = max(0.0, min(1000.0, (ly - float(monitor.get("y", 0))) / mh * 1000.0))
        return {
            "lx": lx, "ly": ly, "nx": nx, "ny": ny,
            "text": str(atspi_hit["text"]),
            "score": float(atspi_hit["score"]),
            "source": "atspi",
            "role": str(atspi_hit.get("role") or ""),
        }

    if not allow_ocr:
        return None

    import cv2
    import numpy as np

    if full_img is None or monitor is None:
        try:
            full_img, monitor = pc_control.focused_picture(hide_own=hide_own)
        except Exception:
            return None

    crop_img, ox, oy, win_class, is_browser = _active_window_crop(full_img, monitor, hide_own=hide_own)
    full_rgb = np.array(full_img.convert("RGB"))
    full_gray = cv2.cvtColor(full_rgb, cv2.COLOR_RGB2GRAY)

    cached = _cache_lookup(win_class, clean, full_gray)
    if cached is not None:
        nx, ny, label = cached
        lx, ly = pc_control.to_layout(monitor, nx, ny)
        return {"lx": lx, "ly": ly, "nx": nx, "ny": ny, "text": label, "score": 0.99, "source": "cache"}

    crop_rgb = np.array(crop_img.convert("RGB"))
    hit = find_best_match(crop_rgb, target_body, is_browser=is_browser)
    crop_area = crop_img.width * crop_img.height
    full_area = max(1, full_img.width * full_img.height)
    if hit is None and crop_area < 0.65 * full_area:
        hit = find_best_match(full_rgb, target_body, is_browser=False)
        if hit is not None:
            ox, oy = 0, 0
    if hit is None:
        return None
    fx = ox + float(hit["x"])
    fy = oy + float(hit["y"])
    nx = fx / float(full_img.width) * 1000.0
    ny = fy / float(full_img.height) * 1000.0
    lx, ly = pc_control.to_layout(monitor, nx, ny)
    return {
        "lx": lx, "ly": ly, "nx": nx, "ny": ny,
        "text": str(hit["text"]), "score": float(hit["score"]), "source": "ocr",
    }


def click_target(target: str, button: str = "left", double: bool = False) -> str | None:
    """Attempt instant local click for `target` (Tiers 0 -> 0.5 AT-SPI2 -> 1 Cache -> 2 OCR).
    Returns a spoken Indonesian reply if handled (or guarded), or None to fall back to Vision (Tier 3)."""
    import cv2
    import numpy as np
    import pc_control

    t0 = time.perf_counter()
    target_body, button, double = parse_click_modifiers(target, button=button, double=double)
    clean, _ = clean_target(target_body)
    if not clean:
        return None

    # ── Tier 0: Semantic native/media shortcuts (~20ms) ──
    sem = try_semantic_shortcut(clean, raw=target, button=button, double=double)
    if sem is not None:
        metrics.count("klik_instan_semantik")
        print(f"[klik-instan] Lapis 0 (semantik) '{clean}' -> {(time.perf_counter() - t0) * 1000:.0f} ms")
        return sem

    hide_own = not bool(_OWN_WINDOW_RE.search(target or ""))

    # ── Tier 0.5: AT-SPI2 Accessibility Tree (~8-25ms, zero screenshot needed for safe clicks!) ──
    atspi_hit = _try_atspi_locate(target_body, clean, hide_own=hide_own)
    if atspi_hit is not None:
        matched_label = str(atspi_hit["text"])
        has_xy = atspi_hit.get("x") is not None and atspi_hit.get("y") is not None
        action_ref = atspi_hit.get("action_ref")
        can_invoke = bool(action_ref) and button == "left" and not double
        if has_xy or can_invoke:
            guarded_front = pc_control.front_window() if hasattr(pc_control, "front_window") else ""

            def _perform_atspi(verify_live: bool = False) -> str:
                if verify_live:
                    cur_front = pc_control.front_window() if hasattr(pc_control, "front_window") else ""
                    if guarded_front and cur_front and cur_front != guarded_front:
                        return f"Jendela aktif sudah berubah, klik tombol {matched_label} dibatalkan demi keamanan, {T}."
                if has_xy:
                    lx, ly = int(atspi_hit["x"]), int(atspi_hit["y"])
                    pc_control.click(lx, ly, button=button, double=double)
                    loc = f"di ({lx},{ly})"
                else:
                    import atspi_bridge
                    if not atspi_bridge.invoke_node_action(action_ref):
                        return f"Tombol {matched_label} tidak merespons aksi aksesibilitas, {T}."
                    loc = "via aksi AT-SPI2"
                ms = (time.perf_counter() - t0) * 1000.0
                metrics.count("klik_instan_atspi")
                events.emit("tool", name="layar:klik_instan", args={"sasaran": matched_label[:50], "sumber": "atspi", "ms": round(ms)})
                print(f"[klik-instan] Lapis 0.5 (AT-SPI2 {atspi_hit.get('role') or 'ui'} skor {atspi_hit['score']}): '{matched_label}' {loc} dalam {ms:.0f} ms")
                return f"Sudah diklik, {T}."

            if RISKY_CLICK_RE.search(f"{_norm_text(target_body)} {_norm_text(matched_label)}"):
                return safety.guard(f"mengklik tombol {matched_label}", lambda: _perform_atspi(verify_live=True), always=True)
            return _perform_atspi()

    # Grab current focused monitor & crop to active window
    try:
        full_img, monitor = pc_control.focused_picture(hide_own=hide_own)
    except Exception as e:
        diag.warn_once("fast_click.capture", "tangkapan layar lokal gagal", e)
        return None

    crop_img, ox, oy, win_class, is_browser = _active_window_crop(full_img, monitor, hide_own=hide_own)
    full_rgb = np.array(full_img.convert("RGB"))
    full_gray = cv2.cvtColor(full_rgb, cv2.COLOR_RGB2GRAY)

    # ── Tier 1: Verified pixel-patch cache (~35ms) ──
    cached = _cache_lookup(win_class, clean, full_gray)
    tier_used = ""
    nx = ny = 0.0
    matched_label = ""

    cache_class = win_class
    if cached is not None:
        nx, ny, matched_label = cached
        tier_used = "cache"
    else:
        # ── Tier 2: Warm in-memory local UI-OCR (~250-600ms targeted) ──
        crop_rgb = np.array(crop_img.convert("RGB"))
        hit = find_best_match(crop_rgb, target_body, is_browser=is_browser)
        crop_area = crop_img.width * crop_img.height
        full_area = max(1, full_img.width * full_img.height)
        # Only re-scan full monitor when active window covered a small portion of the screen
        # (e.g. tiled/floating window or popup outside bounds), NOT a maximized window offset only by Waybar.
        if hit is None and crop_area < 0.65 * full_area:
            hit = find_best_match(full_rgb, target_body, is_browser=False)
            if hit is not None:
                ox, oy = 0, 0
                cache_class = ""
        if hit is None:
            return None
        fx = ox + float(hit["x"])
        fy = oy + float(hit["y"])
        nx = fx / float(full_img.width) * 1000.0
        ny = fy / float(full_img.height) * 1000.0
        matched_label = str(hit["text"])
        tier_used = f"ocr (skor {hit['score']})"

    lx, ly = pc_control.to_layout(monitor, nx, ny)
    guarded_front = pc_control.front_window() if hasattr(pc_control, "front_window") else ""
    guarded_patch = _extract_patch(full_gray, nx, ny)

    def _perform_click(verify_live: bool = False) -> str:
        if verify_live:
            cur_front = pc_control.front_window() if hasattr(pc_control, "front_window") else ""
            if guarded_front and cur_front and cur_front != guarded_front:
                return f"Jendela aktif sudah berubah, klik tombol {matched_label} dibatalkan demi keamanan, {T}."
            if guarded_patch is not None:
                try:
                    live_img, _ = pc_control.focused_picture(hide_own=hide_own)
                    live_gray = cv2.cvtColor(np.array(live_img.convert("RGB")), cv2.COLOR_RGB2GRAY)
                    live_patch = _extract_patch(live_gray, nx, ny)
                    if live_patch is None or live_patch.shape != guarded_patch.shape or float(np.mean(np.abs(live_patch.astype(np.float32) - guarded_patch.astype(np.float32)))) > _PATCH_DIFF_MAX:
                        return f"Tampilan layar sudah berubah, klik tombol {matched_label} dibatalkan demi keamanan, {T}."
                except Exception:
                    pass
        pc_control.click(lx, ly, button=button, double=double)
        if cache_class:
            _cache_store(cache_class, clean, nx, ny, matched_label, full_gray)
        ms = (time.perf_counter() - t0) * 1000.0
        metrics.count("klik_instan_cache" if tier_used == "cache" else "klik_instan_ocr")
        events.emit("tool", name="layar:klik_instan", args={"sasaran": matched_label[:50], "ms": round(ms)})
        print(f"[klik-instan] {tier_used}: '{matched_label}' di ({lx},{ly}) dalam {ms:.0f} ms")
        return f"Sudah diklik, {T}."

    # Guard only truly destructive / financial button clicks (split CamelCase OCR like 'BayarSekarang')
    if RISKY_CLICK_RE.search(f"{_norm_text(target_body)} {_norm_text(matched_label)}"):
        return safety.guard(f"mengklik tombol {matched_label}", lambda: _perform_click(verify_live=True), always=True)

    return _perform_click()
