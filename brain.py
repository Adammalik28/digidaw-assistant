import json
import os
import re
import sys
import time
import difflib
import datetime
import functools
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from rich.console import Console
from rich.markup import escape

import config
from digidaw import workflow, performance
import diag
import metrics
import events
import llm
import memory
import safety
import system_control as sc
import media
import window_manager
import ai_skills
import protocols
import routines
import hud_server
import project_builder
import security_scan
import screen_context
import generator
import alarms
import agenda
import mobile_server
import notifications
import gcal_sync
import weather
import smarthome
import home_auto
import watchers
import daily
import web_agent
import morning_report
import whatsapp
import antigravity_analysis
import habits
import persona
import mind
import undo
import assist
import keyboard_light
import local_llm
import local_router
import knowledge
import experience
import file_tools
import pc_control
import everyday
import teaching
import name_spotter
import quick_facts
import sysadmin
import screen_agent
from route_constants import FORECAST_WHEN, NUMBER_WORDS, WORKSPACE, WS_NUM
import routes
from routes import FAST_ROUTES
import intent_router
from text_preprocessor import (
    OTHER_TITLES, COMPOUND_JOINED, COMPOUND_BARE,
    normalize_command as _normalize, fix_title
)

console = Console()
T = config.USER_TITLE

_history_lock = threading.RLock()
_state_lock = threading.RLock()
_history: list = []            # the conversation, as google.genai Content objects
_tool_results: list[str] = []
_system_notes: list[str] = []  # things that happened outside Gemini (fast commands, confirmations)

MAX_HISTORY_CONTENTS = 40      # trim older turns beyond this to keep requests fast
KEEP_HISTORY_CONTENTS = 16

# Tools that return raw data Gemini still has to turn into an answer. Every other tool already
# returns the finished sentence, so DIGIDAW speaks it without a second Gemini round-trip.
NEEDS_REPLY_TOOLS = {"web_search", "get_news", "find_files", "list_running_apps", "list_windows",
                     "get_clipboard", "recall_memories", "list_protocols", "run_command",
                     "get_selected_text"}
COMPOUND_SPLIT = re.compile(COMPOUND_JOINED + rf"|\s+(?={COMPOUND_BARE})")   # "buka firefox tutup notepad", "tutup agenda lanjutkan musik": said without "dan" (each part must still be a known command)
BROWSER_OPEN = re.compile(r"(?:buka|jalankan|open) (chrome|google chrome|firefox|mozilla|edge|microsoft edge|brave|opera)")
WEB_STEP = re.compile(r"(?:cari|carikan|search|buka|open|ke) (?:di (?:google )?)?(.+)")
NUMBER_WORDS = {"satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7, "delapan": 8,
                "sembilan": 9, "sepuluh": 10}
# ...unless the user also asked a question that needs explaining
QUESTION_RE = re.compile(r"\?|\b(?:siapa|apakah|kenapa|mengapa|bagaimana|gimana|jelaskan|ceritakan|"
                         r"kapan|dimana|di mana|who|why|how|explain)\b", re.IGNORECASE)
# Gemini also receives open-ended "apa / berapa / mana" questions ("tanggal merah apa saja", "berapa harga..."):
# never short-circuit raw tool output when Gemini should synthesize an answer.
GEMINI_QUESTION_RE = re.compile(r"\?|\b(?:siapa|apa|apakah|berapa|kenapa|mengapa|bagaimana|gimana|jelaskan|ceritakan|"
                                r"kapan|dimana|di mana|mana|who|what|why|how|explain)\b", re.IGNORECASE)

TAB_WORD = re.compile(r"\btab\b", re.IGNORECASE)
_user_text = ""                # the command Gemini is working on (for guards on its tool calls)
# "bukan itu, maksud saya X" / "salah, yang saya maksud X" right after a command: fix it and learn the word
CORRECTION_RE = re.compile(
    r"(?:(?:bukan|salah)(?: itu| yang itu| (?P<wrong>.+?))?(?: (?:tapi|tetapi))? (?:maksud(?:nya|ku| saya| aku)?|yang (?:saya|aku) maksud(?:kan)?) (?P<right>.+)"
    r"|(?:maksud(?:nya|ku| saya| aku)|yang (?:saya|aku) maksud(?:kan)?) (?:itu |adalah )?(?P<right2>.+))")
CORRECTION_WINDOW = 120        # seconds after a command in which "maksud saya ..." corrects it
TARGET_ARGS = ("name", "site", "query", "workspace", "names")
# names of things (apps, sites, windows) are worth learning as mishearings; song titles and search queries aren't
LEARN_FROM_TOOLS = {"open_application", "open_website", "open_many", "focus_window", "close_application", "close_many",
                    "move_to_workspace", "close_tab", "switch_tab"}
DICTATION_RE = re.compile(r"^\s*(?:ketik|ketikkan|tulis|tuliskan|catat|catatan|dikte)\b", re.IGNORECASE)
_last_action: dict = {}        # text, calls, at — the previous command, for corrections
_recent_app: dict = {"opened": "", "closed": "", "at": 0.0}     # for "tutup itu", "buka lagi"
RECENT_APP_SECONDS = 15 * 60


def _that_app(which: str):
    """The app just opened or closed, while that is recent: what "itu" means."""
    return _recent_app[which] if time.time() - _recent_app["at"] < RECENT_APP_SECONDS else ""

EXIT_PHRASES = {"keluar", "exit", "quit", "shutdown digidaw", "matikan digidaw", "tutup digidaw",
                "goodbye", "selamat tinggal", "sampai jumpa"}


# ─────────────────────────── tool registry ───────────────────────────

def _logged(fn):
    """Wrap a skill so every tool call is shown on the console + HUD and its result recorded."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        _check_cancel()                  # the user was already told this command took too long: do nothing more
        if fn.__name__ in SCREEN_TOOLS and screen_agent.running():
            screen_agent.cancel()        # the user moved on: a job must not go on clicking in what they do now
            _job_stopped_now.append(True)
            console.print("[dim]  ⏹ tugas di layar dihentikan: ada perintah baru[/dim]")
        arg_str = ", ".join(f"{k}={v!r}" for k, v in kwargs.items())
        console.print(f"[dim cyan]  ⚙ {fn.__name__}({arg_str})[/dim cyan]")
        events.emit("tool", name=fn.__name__, args={k: str(v)[:80] for k, v in kwargs.items()})
        try:
            from digidaw import obsidian_brain as _ob
            _mod = getattr(fn, "__module__", "")
            events.emit("neural_fire", tool=fn.__name__, module=_mod, domain=_ob.domain_for_tool(fn.__name__, _mod))
        except Exception:
            pass
        way_back = undo.snapshot(fn.__name__, kwargs)       # how things are now, for "kembalikan"
        try:
            result = fn(*args, **kwargs)
        except ModuleNotFoundError as e:
            import oscompat
            result = (f"Modul Python '{e.name}' belum terinstall. Jalankan setup_digidaw "
                      f"atau: {oscompat.venv_pip_hint(e.name)}")
        except Exception as e:
            result = f"Error saat menjalankan {fn.__name__}: {e}"
        if not _is_cancelled():
            turn = performance.current_turn()
            if turn and not safety.has_pending() and workflow.completed_result(result):
                turn.mark("e2e_tool")
            with _state_lock:
                _tools_used.append(fn.__name__)
                if fn.__name__ == "point_and_speak":
                    # Retain tool metadata, never a second copy of the target in AI or habit history.
                    _calls_this_turn.append((fn.__name__, dict(kwargs), ""))
                    return result
                _tool_results.append(str(result))
                _calls_this_turn.append((fn.__name__, dict(kwargs), str(result)))
            try:
                if getattr(_command_local, "id", None) == _current_command and not protocols.running():
                    workflow.note_action(fn.__name__, kwargs, str(result))
                habits.record(fn.__name__, kwargs, str(result))
                daily.note_tool(fn.__name__)
                mind.record(fn.__name__, kwargs, str(result))
                if way_back and not mind.FAILED.search(str(result)[:200]):
                    undo.did(fn.__name__, way_back)
            except Exception:
                pass
        return result
    return wrapper


_tools_used: list[str] = []
_calls_this_turn: list[tuple[str, dict, str]] = []     # (tool, kwargs, result) of the current command
_job_stopped_now: list[bool] = []                      # this command stopped a job on the screen: the reply says so
# skills that change what is on the screen or send input: the user is doing something else now
SCREEN_TOOLS = {"open_application", "open_many", "open_website", "open_folder", "open_file", "open_generated", "open_last_screenshot", "close_last_screenshot",
                "close_application", "close_many", "close_all_apps", "close_tab", "close_current_tab", "switch_tab",
                "focus_window", "window_action", "switch_workspace", "move_to_workspace", "navigate", "google_search",
                "search_youtube", "search_site", "play_youtube", "play_favourite", "play_spotify", "type_text", "press_keys", "show_hud", "hide_hud",
                "lock_workstation", "click_here", "run_protocol", "open_script_manager", "run_script", "close_script_window", "open_agenda_page", "close_agenda_page", "close_notes_window", "sound_settings", "open_setup_settings",
                "side_by_side", "place_window", "swap_windows", "tidy_windows", "focus_previous", "open_on_workspace", "play_music_on_workspace", "move_all_to_workspace",
                "close_others", "open_terminal_in", "restore_workspace_session"}
# tools that start work in the background: no open "follow-up" window afterwards, so a stray word
# ("Star") isn't taken as a second image / file / scan
BACKGROUND_TOOLS = {"research_web", "browse_web", "news_details", "train_my_call", "song_as_alarm", "do_on_screen", "click_on_screen", "generate_image", "create_file", "security_scan", "defender_scan", "improve_project",
                    "restore_project_version", "scan_file", "analisis_sistem"}


def started_background_job() -> bool:
    for t in _tools_used:
        if t == "click_on_screen":
            # Instant local clicks finish synchronously; only treat as background if Vision thread is actually running
            if screen_agent.running():
                return True
        elif t in BACKGROUND_TOOLS:
            return True
    return False


DROPPED_TOOLS: list[str] = []     # tools Gemini couldn't read (left out instead of breaking every request)


def self_check() -> dict:
    """One tiny request with exactly the setup every command uses (system prompt + all tools), so a broken
    tool, a rejected key or a missing connection shows up right away instead of at the first real command."""
    from google.genai import types
    result = {"ok": False, "model": "", "ms": 0, "dropped": list(DROPPED_TOOLS), "reason": "", "kind": ""}
    try:
        client = llm.get_client()
    except Exception:
        client = None
    if not client:
        llm.mark_failed(tried=False)
        result["reason"] = llm.short_reason()
        return result
    llm.mark_checking()
    tried = False
    # every model, not only the first two: on a busy evening the two fastest both answered "high demand" while the
    # others worked, and Digidaw announced the AI as unusable at every start
    for model in llm.candidates():
        tried = True
        started = time.time()
        try:
            cfg = _generation_config(model).model_copy(update={
                "max_output_tokens": 16,
                "tool_config": types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="NONE"))})
            llm.record_call(model)
            client.models.generate_content(model=model, contents="Balas hanya dengan satu kata: OK", config=cfg)
            llm.mark_ok(model)
            result.update(ok=True, model=model, ms=int((time.time() - started) * 1000))
            return result
        except Exception as e:
            console.print(f"[dim red]  \\[cek AI {model}] {escape(llm.report_error(model, e))}[/dim red]")
            if llm.classify(e) in llm.GLOBAL_FAILURES:
                break
    llm.mark_failed(tried)
    result["reason"] = llm.short_reason()
    result["kind"] = llm._last_error.get("kind", "") if tried else ""
    return result


def ai_status() -> str:
    """Check right now whether the AI (Gemini) works, and if not, why ('status AI', 'cek koneksi AI',
    'kenapa AI tidak jalan')."""
    r = self_check()
    local = (f" Otak lokal {config.LOCAL_MODEL} siap." if local_llm.available(refresh=True)
             else f" Otak lokal tidak aktif: {local_llm.status_reason()}.")
    if config.BRAIN_MODE == "gemini":
        local = ""
    if r["ok"]:
        extra = (f" Catatan: {len(r['dropped'])} fitur dinonaktifkan karena error ({', '.join(r['dropped'][:3])})."
                 if r["dropped"] else "")
        return (f"AI berfungsi normal, {T}. Model {r['model'].replace('gemini-', '')} menjawab dalam "
                f"{r['ms'] / 1000:.1f} detik.{local}{extra}")
    return f"Gemini sedang tidak bisa dipakai, {T}: {r['reason']}.{local}"


def say(text: str) -> str:
    """Say exactly this text out loud ('katakan halo', 'ucapkan selamat ulang tahun')."""
    text = text.strip()
    return text[:1].upper() + text[1:] + ("" if text[-1:] in ".!?" else ".")


def learned_habits() -> str:
    """What Digidaw has learned by itself about the user: favourite apps, sites, music and the misheard
    words it now corrects ('apa yang kamu pelajari tentang saya', 'apa kebiasaan saya')."""
    said = habits.summary()
    try:
        routines = mind.habits_noticed()
        if routines:
            said = f"{said} Dari kebiasaan sehari-hari: {'; '.join(routines[:5])}."
    except Exception:
        pass
    return said


def forget_correction(word: str) -> str:
    """Forget a learned speech correction (the misheard word, e.g. 'ho') when it was learned wrongly."""
    return (f"Koreksi untuk '{word}' sudah saya lupakan, {T}." if habits.forget_alias(word)
            else f"Tidak ada koreksi tersimpan untuk '{word}', {T}.")


import agent_monitor
import automations
import gesture_mouse
import point_speak
import local_rag
import obsidian_notes
import self_health
import setup_manager
import workspace_sessions

ALL_SKILLS = (everyday.AI_TOOLS + web_agent.AI_TOOLS + morning_report.AI_TOOLS + quick_facts.AI_TOOLS + sysadmin.AI_TOOLS + name_spotter.AI_TOOLS + sc.AI_TOOLS + media.AI_TOOLS + window_manager.AI_TOOLS + ai_skills.AI_TOOLS
              + protocols.AI_TOOLS + hud_server.AI_TOOLS + project_builder.AI_TOOLS + security_scan.AI_TOOLS + antigravity_analysis.AI_TOOLS + screen_context.AI_TOOLS + generator.AI_TOOLS + alarms.AI_TOOLS + agenda.AI_TOOLS + mobile_server.AI_TOOLS + gcal_sync.AI_TOOLS + notifications.AI_TOOLS + weather.AI_TOOLS + smarthome.AI_TOOLS + home_auto.AI_TOOLS + watchers.AI_TOOLS + daily.AI_TOOLS + whatsapp.AI_TOOLS + metrics.AI_TOOLS + pc_control.AI_TOOLS + file_tools.AI_TOOLS + screen_agent.AI_TOOLS + mind.AI_TOOLS + undo.AI_TOOLS + assist.AI_TOOLS + keyboard_light.AI_TOOLS
              + agent_monitor.AI_TOOLS + automations.AI_TOOLS + workspace_sessions.AI_TOOLS + setup_manager.AI_TOOLS + gesture_mouse.AI_TOOLS + local_rag.AI_TOOLS + obsidian_notes.AI_TOOLS + self_health.AI_TOOLS
              + [ai_status, learned_habits, forget_correction, say])
def _usable(fn) -> bool:
    """Gemini must be able to build a schema from the function signature; one bad tool would make every
    AI request fail, so such a tool is left out (and reported) instead."""
    try:
        from google.genai import types
        types.FunctionDeclaration.from_callable_with_api_option(callable=fn, api_option="GEMINI_API")
        return True
    except Exception as e:
        print(f"[brain] tool {fn.__name__} dilewati: tidak bisa dibaca Gemini ({str(e)[:120]})")
        DROPPED_TOOLS.append(fn.__name__)
        return False


def _build_verified_tools(skills) -> list:
    """Validate all tool signatures once per code change; reuse cached verification on unchanged production boots
    (cuts ~490 ms of 285x Pydantic schema introspection down to ~2 ms on service restarts)."""
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return [_logged(f) for f in skills if _usable(f)]
    cache_file = config.LOG_DIR / "tool_schema_cache.json"
    import hashlib
    h = hashlib.sha256()
    seen_mods: dict[str, int] = {}
    for f in skills:
        mod_name = getattr(f, "__module__", "")
        if mod_name not in seen_mods:
            mod = sys.modules.get(mod_name)
            fpath = getattr(mod, "__file__", "") if mod else ""
            try:
                seen_mods[mod_name] = os.stat(fpath).st_mtime_ns if fpath else 0
            except OSError:
                seen_mods[mod_name] = 0
        h.update(f"{mod_name}.{f.__name__}:{seen_mods[mod_name]};".encode("utf-8"))
    sig = h.hexdigest()[:24]
    try:
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if cached.get("sig") == sig and isinstance(cached.get("ok"), list):
            ok_set = set(cached["ok"])
            DROPPED_TOOLS[:] = list(cached.get("dropped") or [])
            return [_logged(f) for f in skills if f.__name__ in ok_set]
    except Exception:
        pass
    verified = [f for f in skills if _usable(f)]
    try:
        cache_file.write_text(json.dumps({"sig": sig, "ok": [f.__name__ for f in verified], "dropped": list(DROPPED_TOOLS)}), encoding="utf-8")
    except OSError:
        pass
    return [_logged(f) for f in verified]


TOOLS = _build_verified_tools(ALL_SKILLS)
TOOL_MAP = {f.__name__: f for f in TOOLS}
# Cursor targets are resolved only for direct commands, never selected by a generative model.
TOOL_MAP["point_and_speak"] = _logged(point_speak.point_and_speak)
mind.RUN = lambda tool, args: TOOL_MAP[tool](**(args or {})) if tool in TOOL_MAP else ""      # what a habit offers is done by the same skills


# ─────────────────────────── Gemini agent ───────────────────────────

def _system_prompt() -> str:
    """Only what rarely changes: Gemini reuses (caches) an unchanged prompt prefix, which is faster and saves quota.
    The clock, the active window and the open windows go into each message instead (_dynamic_context)."""
    prompt = config.SYSTEM_PROMPT
    prompt += (f"\nThe user's title is '{T}' (exactly this spelling and capitalisation; never Sir, Tuan, King or another "
               f"title). Use it sparingly, not in every reply.")
    prompt += (f"\nCall yourself 'aku'. Never say 'kamu' or 'Anda' to the user: where you would, say '{T}' instead, as a personal "
               f"assistant does ('{T} mau aku putarkan lagi?'). Apart from that, don't add the title to every sentence."
               if config.ADDRESS_STYLE == "kamu" and getattr(config, "TITLE_AS_YOU", True) else
               "\nCall yourself 'aku' and the user 'kamu' (close, friendly)." if config.ADDRESS_STYLE == "kamu"
               else "\nCall yourself 'saya' and the user 'Anda' (never 'aku/kamu'), relaxed and warm.")
    prompt += ("\nEach user message starts with a [Konteks: ...] line: the current date/time, the window the user is "
               "looking at and, for window commands, the open windows. When they say 'ini' (this page/tab/text/link) "
               "they mean the active window: use summarize_current_page, close_current_tab, save_current_link, "
               "copy_current_link or get_selected_text. Use the open-window list to pick the right target (a site open "
               "in a browser is closed with close_tab, an app with close_application).")
    if config.PROJECT_DIR:
        prompt += (f"\nThe user's focus project folder is: {config.PROJECT_DIR}. When they say 'project', "
                   "'proyek saya' or ask to find/create files without a location, it's this folder "
                   "(open_project opens it).")
    try:
        prompt += habits.prompt_hint()
    except Exception:
        pass
    try:
        from digidaw import obsidian_brain as _ob
        prompt += _ob.custom_instructions_prompt()
    except Exception:
        pass
    return prompt


WINDOW_TALK_RE = re.compile(r"\b(?:buka|tutup|close|pindah|beralih|fokus|ke|kembali|balik|jendela|aplikasi|tab|minimize|"
                            r"maximize|kecilkan|besarkan|workspace|layar|ini|itu)\b")


def _windows_hint(limit: int = 8) -> str:
    """'jendela terbuka: Firefox (TikTok - Make Your Day); Discord (Friends - Discord); Kitty (zsh)'."""
    try:
        import window_manager as wm
        wins = wm.closable_windows()[:limit]
    except Exception:
        return ""
    if not wins:
        return "tidak ada jendela aplikasi yang terbuka"
    parts = []
    for w in wins:
        label = wm._app_label(w)
        title = re.sub(r"\s+[—–-]\s+(?:Mozilla Firefox|Google Chrome|Chromium|Brave|Discord)$", "", w["title"]).strip()[:45]
        parts.append(f"{label} ({title})" if title and title.lower() != label.lower() else label)
    return "jendela terbuka: " + "; ".join(parts)


def _voice_hint(text: str) -> str:
    if performance.current_turn() and workflow.brief_voice(text):
        return "Untuk suara, langsung jawab inti dalam satu atau dua kalimat bila cukup. Pertahankan angka, batasan, dan peringatan penting."
    return ""


def _dynamic_context(text: str, windows: bool | None = None, active: bool = True) -> str:
    """The changing facts for one message: time, active window, and the open windows for window commands.
    active=False leaves the active window out unless the request points at it ("ini", "halaman ini"): the small
    local model otherwise starts commenting on it ("Aku lihat jendela Waydroid aktif")."""
    now = datetime.datetime.now()
    part = "pagi" if 4 <= now.hour < 11 else "siang" if now.hour < 15 else "sore" if now.hour < 18 else "malam"
    context = [f"sekarang {sc.HARI[now.weekday()]} {part}, {now:%d-%m-%Y %H:%M}"]
    try:
        w = screen_context.current() if active or DEICTIC_RE.search(_normalize(text)) else None
        if w:
            kind = f"tab {screen_context.BROWSERS[w['process'].lower()]}" if screen_context.is_browser(w) \
                else w["process"].removesuffix(".exe")
            context.append(f'jendela aktif: "{w["title"][:90]}" ({kind})')
    except Exception:
        pass
    if windows if windows is not None else WINDOW_TALK_RE.search(_normalize(text)):
        hint = _windows_hint()
        if hint:
            context.append(hint)
    if active and (hint := _voice_hint(text)):
        context.append(hint)
    return "[Konteks: " + " | ".join(context) + "]"


def _enrich_with_memory(message: str, query: str | None = None) -> str:
    """Prepend only memories relevant to this turn so neither Gemini nor local models drag unrelated facts into every reply,
    while keeping the system prompt static for prefix caching."""
    try:
        target = query if query is not None else message
        if memory.needs_lookup():
            relevant = memory.retrieve_relevant(target)
        else:
            matched = _facts_about(target, memory.all_facts())
            relevant = "; ".join(matched)
        if relevant:
            return f"[Konteks memori relevan (gunakan hanya bila nyambung langsung, jangan diungkit paksa): {relevant}]\n{message}"
    except Exception:
        pass
    return message


_GEMINI_CORE_TOOLS = frozenset({
    "web_search", "remember", "recall_memories", "open_application", "close_application", "open_website",
    "focus_window", "window_action", "list_windows", "play_youtube", "media_control", "set_volume",
    "set_brightness", "get_weather", "get_time", "get_date", "get_system_status", "write_note",
    "google_search", "undo_last", "say", "ai_status",
})
_WEB_DETAILS_RE = re.compile(r"\b(?:rincian|detail|hasil riset|riset(?:nya)? tadi)\b", re.IGNORECASE)
_GEMINI_DOMAIN_CLUSTERS: list[tuple[re.Pattern, set[str], set[str]]] = [
    # (pattern, module_names, explicit_tool_names)
    (re.compile(r"\b(?:berita|news|headline|briefing|laporan pagi|harga|kurs|emas|kripto|crypto|bitcoin|saham|ihsg|"
                r"cari|riset|internet|google|web|browsing|situs|bandingkan|rekomendasi|tanggal merah|libur|cuti bersama|"
                r"siapa|kapan|terbaru|terkini|trending|viral|skor|klasemen|jam di|waktu di|sumber)\b", re.I),
     {"morning_report", "quick_facts"},
     {"web_search", "get_news", "daily_briefing", "research_web", "browse_web", "open_web_source"}),
    (re.compile(r"\b(?:layar|screen|lihat|baca ini|apa ini|klik|click|tab|halaman|artikel|ringkas|rangkum|terjemah|"
                r"blok|pilih|sorot|screenshot|screenshoot|tangkap|rekam|ocr|salin teks|error|debug|gagal|ini)\b", re.I),
     {"screen_context", "screen_agent"},
     {"analyze_screen", "debug_screen", "capture_agenda_from_screen", "take_screenshot", "open_last_screenshot",
      "close_last_screenshot", "copy_screen_text", "explain_last_error", "click_here", "screen_record"}),
    (re.compile(r"\b(?:file|berkas|folder|direktori|dokumen|pdf|doc|docx|excel|xlsx|ppt|pptx|catatan|note|notepad|materi|indeks|"
                r"obsidian|vault|skill|skills|playbook|sop|jurnal|harian|daily|"
                r"clipboard|salin|copy|kopi|tempel|paste|ketik|tulis|dikte|tekan|tombol|shortcut|hapus|buang|"
                r"pindah|rename|ganti nama|sampah|trash|recycle|bersih\w*|pembersihan|cache|temp|penyimpanan|storage|disk|ssd|aur|yay|paru|pacman|journal)\b", re.I),
     {"file_tools", "rag_skills", "local_rag", "obsidian_notes"},
     {"open_folder", "create_folder", "find_files", "open_file", "delete_file", "open_project", "project_location",
      "empty_recycle_bin", "recycle_bin_status", "clean_temp_files", "system_cleanup", "storage_cleanup_status", "list_notes",
      "open_last_note", "close_notes_window", "delete_last_note", "append_to_last_note", "read_last_note", "get_clipboard",
      "set_clipboard", "clipboard_history", "paste_previous", "type_text", "press_keys", "start_dictation",
      "index_local_knowledge", "search_local_knowledge", "knowledge_index_status",
      "obsidian_add_note", "obsidian_daily_log", "obsidian_list_notes", "obsidian_read_note", "obsidian_search", "obsidian_open_note", "obsidian_open_all_notes",
      "obsidian_link_notes", "obsidian_update_skill", "obsidian_add_task", "obsidian_complete_task",
      "obsidian_save_last_analysis", "obsidian_save_dev_log", "obsidian_daily_recap", "obsidian_quiz", "obsidian_vault_insights",
      "obsidian_list_tasks", "obsidian_reschedule_task", "open_obsidian_tasks", "close_obsidian_tasks",
      "obsidian_sync_brain", "obsidian_open_brain",
      "obsidian_open_canvas", "obsidian_reload_instructions", "obsidian_open_instructions",
      "obsidian_run_playbook", "obsidian_weekly_review",
      "open_knowledge_graph", "close_knowledge_graph"}),
    (re.compile(r"\b(?:buka|tutup|close|keluar|pindah|beralih|fokus|jendela|window|workspace|ws|ruang kerja|sesi|layout|"
                r"aturan|otomasi|protokol|protocol|rutinitas|mode senyap|tanpa suara|mode bisu|mode mute|mode silent|bersuara|eksekusi langsung|senyap|diam|hud|setup|pengaturan|hp|qr|wi ?fi|bluetooth|headset|"
                r"kipas|fan|daya|power|audio|speaker|mikrofon|mic|skrip|script|dnd|jangan ganggu|notif|"
                r"terminal|perintah|command|bagi layar|berdampingan|rapikan|susun|gelap|terang|dark|gestur|gesture)\b", re.I),
     {"window_manager_linux", "workspace_sessions", "pc_control", "hud_server", "gesture_mouse", "protocols", "automations",
      "setup_manager", "mobile_server"},
     {"open_many", "close_many", "close_all_apps", "list_running_apps", "apps_open", "heavy_apps",
      "close_heaviest", "dark_mode", "edit_action", "show_commands", "hide_commands", "pause_listening", "set_silent_mode",
      "close_notes_window", "search_site", "run_command"}),
    (re.compile(r"\b(?:musik|lagu|video|youtube|spotify|putar|setel|mainkan|play|pause|jeda|next|skip|ulang|"
                r"playlist|favorit|kesukaan|suka lagu|volume|suara|keras|kecil|bisu|mute|alarm lagu|sleep timer)\b", re.I),
     {"media", "alarm_sounds"},
     {"search_youtube", "search_site", "play_music_on_workspace", "play_spotify", "volume_up", "volume_down", "volume_mute", "get_volume", "app_volume", "sleep_timer"}),
    (re.compile(r"\b(?:alarm|timer|ingatkan|ingetin|pengingat|reminder|agenda|acara|jadwal|kuliah|kelas|matkul|"
                r"kalender|calendar|gcal|tidur|bangun|pergi|pulang|berangkat|pamit|cuaca|hujan|prakiraan|matahari|"
                r"pantau|awasi|kabari|rekap|rangkuman hari|screen time|deadline|tenggat|capek|sedih|stres|bosan|"
                r"stopwatch|hitung mundur|berapa hari lagi)\b", re.I),
     {"agenda", "alarms", "alarm_sounds", "gcal_sync", "jadwal_kuliah", "watchers", "daily", "assist", "weather", "home_auto"},
     {"go_to_sleep", "wake_up", "sleep_summary", "handle_emotion", "check_deadlines", "days_until",
      "stopwatch", "count_aloud", "how_long_away"}),
    (re.compile(r"\b(?:lampu|lamp|warna|merah|biru|hijau|kuning|ungu|putih|hangat|suasana|redup|terang|rgb|keyboard|"
                r"backlight|baterai|batre|ram|cpu|gpu|vga|rtx|vram|suhu|panas|disk|penyimpanan|uptime|kecepatan internet|"
                r"speedtest|kecerahan|brightness|matikan|shutdown|restart|reboot|kunci|lock|sleep|log ?out|log ?off)\b", re.I),
     {"smarthome", "home_auto", "keyboard_light"},
     {"open_keyboard_settings", "close_keyboard_settings", "get_battery", "get_ram", "get_cpu", "get_gpu", "get_temperature", "get_network_info", "disk_space",
      "uptime", "internet_speed", "brightness_step", "get_brightness", "power_mode", "fan_speed",
      "lock_workstation", "unlock_screen", "shutdown_pc", "restart_pc", "sleep_pc", "log_off", "cancel_shutdown"}),
    (re.compile(r"\b(?:project|proyek|buatkan|bikin|generate|gambar|logo|poster|wallpaper|presentasi|slide|excel|word|"
                r"agen|agent|antigravity|agy|claude|codex|aider|git|diubah|sudo|root|update|perbarui|paket|pacman|aur|"
                r"keamanan|security|scan|pindai|virus|malware|diagnos|analisis sistem|port|service|servis|systemctl|"
                r"error|galat|crash|masalah|kesehatan|sehat|pulihkan|sembuhkan|kode|coding|program|skrip|terminal)\b", re.I),
     {"project_builder", "agent_monitor", "sysadmin", "security_scan", "antigravity_analysis", "diagnostics", "self_health", "generator"},
     {"run_command", "port_process", "open_ports", "service_control", "explain_last_error", "check_updates",
      "system_update", "open_terminal_in", "open_project", "project_location"}),
    (re.compile(r"\b(?:pesan|chat|notif|notifikasi|whatsapp|wa\b|telegram|email|surel|balas|bales|kirim|telepon|panggilan|"
                r"ingat|lupa|memori|kebiasaan|rutinitas|kinerja|performa|mutu|latih|hitung|berapa|ulang|terakhir|bisa apa)\b", re.I),
     {"notifications", "whatsapp", "mind", "metrics", "name_spotter", "brain", "undo"},
     {"forget", "forget_latest", "what_i_can_do", "repeat_reply", "last_command", "small_talk", "how_long_away", "calculate"}),
]


def _gemini_tools(text: str = "") -> list:
    """Return a deterministic subset of TOOLS relevant to `text` (cuts 285 schemas down to ~35-95 per turn),
    while keeping core tools, recent-turn tools, and never exposing `web_details` unless explicitly requested."""
    if not text or not getattr(config, "GEMINI_PRUNE_TOOLS", True):
        return TOOLS
    wanted_names: set[str] = set(_GEMINI_CORE_TOOLS)
    wanted_mods: set[str] = set()
    matched = 0
    for pattern, mods, names in _GEMINI_DOMAIN_CLUSTERS:
        if pattern.search(text):
            matched += 1
            wanted_mods |= mods
            wanted_names |= names
    if matched == 0:
        # Unmatched general query: keep core + web/quick facts so Gemini can still search without 250 desktop schemas
        wanted_mods |= {"morning_report", "quick_facts"}
        wanted_names |= {"web_search", "get_news", "research_web", "calculate"}
    if _WEB_DETAILS_RE.search(text):
        wanted_names.add("web_details")
    if _last_action and time.time() - _last_action.get("at", 0) < CORRECTION_WINDOW:
        for name, _, _ in _last_action.get("calls", ()):
            if name != "web_details" or _WEB_DETAILS_RE.search(text):
                wanted_names.add(name)
    picked = [
        fn for fn in TOOLS
        if (fn.__name__ in wanted_names or fn.__module__ in wanted_mods)
        and (fn.__name__ != "web_details" or "web_details" in wanted_names)
    ]
    return picked or TOOLS


def _generation_config(model: str, text: str = ""):
    from google.genai import types
    only_words = getattr(_command_local, "only_words", _only_words)
    config_ = types.GenerateContentConfig(
        system_instruction=_system_prompt(),
        tools=_gemini_tools(text),
        temperature=0.6,
        max_output_tokens=1024,
        thinking_config=llm.thinking_config(model),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    if only_words:
        config_.tool_config = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="NONE"))
    return config_


def _trimmed_history(history: list) -> list:
    """Keep the recent turns, starting at a plain user message (never mid tool-call)."""
    recent = history[-KEEP_HISTORY_CONTENTS:]
    for i, content in enumerate(recent):
        parts = content.parts or []
        if content.role == "user" and parts and all(p.text for p in parts):
            return recent[i:]
    return []


def _commit(contents: list):
    global _history
    with _history_lock:
        _history = contents if len(contents) <= MAX_HISTORY_CONTENTS else _trimmed_history(contents)


def reset_conversation():
    global _history
    with _history_lock:
        _history = []
    _dialog.clear()
    _unsynced.clear()
    point_speak.forget()


def _combine(results: list[str]) -> str:
    """Turn one or more tool results into what DIGIDAW says."""
    parts = []
    for r in (r.strip() for r in results):
        if r.startswith(safety.CONFIRMATION_TOKEN):
            r = safety.question()
        parts.append(r)
    # "A, Sir. B, Sir." -> "A. B, Sir."
    parts = [p.removesuffix(f", {T}.").rstrip(".") + "." for p in parts[:-1]] + parts[-1:]
    return " ".join(parts)


# ── a slow Google answer must not freeze Digidaw for 20-40 s ──
HEDGE_AFTER = 7.0          # no answer yet after this many seconds: ask the next model too if quota has headroom
FIRST_CALL_BUDGET = 9.5    # cap hard Gemini stalls so local Ollama takes over promptly instead of waiting 12+ s
                           # online questions a search answered by the local model takes over (_local_search_answer)
# A command that ran out of time must not open / close / type anything afterwards. Each command runs on its own
# thread with its own number, so cancelling the late one never touches the next command.
_command_local = threading.local()
_command_ids = iter(range(1, 10**12))
_current_command = 0
_cancelled: set[int] = set()


class Cancelled(Exception):
    pass


def cancel_current():
    """The command took too long and the user was told so: stop it before it does anything else."""
    with _state_lock:
        _cancelled.add(_current_command)
        if len(_cancelled) > 200:
            cutoff = _current_command - 100
            _cancelled.difference_update({cid for cid in _cancelled if cid < cutoff})


def _is_cancelled() -> bool:
    cid = getattr(_command_local, "id", None)
    if cid is None:
        return False
    with _state_lock:
        return cid in _cancelled


def _check_cancel():
    if _is_cancelled():
        raise Cancelled("perintah dibatalkan karena terlalu lama")


def _turn_contents(message: str) -> list:
    from google.genai import types
    with _history_lock:
        base = list(_history)
    return base + [types.Content(role="user", parts=[types.Part(text=message)])]


# ── speaking an answer while it is being written (config.STREAM_REPLIES) ──
# core gives each spoken command a tts.LiveSpeech; a question's answer is then streamed from Gemini and every finished
# sentence is said at once, instead of waiting for the whole answer (a long one takes seconds longer to write).
_live = None
_voiced: set[int] = set()            # id() of responses whose text went to the live voice


_unsure_call = False                 # set by core while a phrase after a call that wasn't sure is handled


def set_unsure_call(unsure: bool):
    """The call before this phrase wasn't a sure one (core.on_heard): what the local brain doesn't understand isn't sent on to Gemini."""
    global _unsure_call
    _unsure_call = bool(unsure)


def set_live(live):
    global _live
    _live = live
    _voiced.clear()


def get_live():
    """Return the active tts.LiveSpeech object for the current foreground command turn, or None."""
    return _live


def stream_gemini(
    contents,
    *,
    system_instruction: str | None = None,
    max_tokens: int = 600,
    temperature: float = 0.4,
    prefix: str = "",
) -> str:
    """Generate a Gemini text answer and stream completed sentences straight to LiveSpeech when active.
    Sets `live.covered = True` on completion so `core.py` does not speak the same answer twice."""
    live = _live if (_live is not None and config.STREAM_REPLIES) else None
    if live is None:
        ans = llm.generate(contents, system_instruction=system_instruction, max_tokens=max_tokens, temperature=temperature)
        return f"{prefix} {ans}".strip() if prefix else ans

    voiced = {"any": False, "prefixed": False}

    def on_chunk(delta: str):
        if not delta:
            return
        if prefix and not voiced["prefixed"]:
            live.feed(prefix.rstrip() + " ")
            voiced["prefixed"] = True
            voiced["any"] = True
        live.feed(delta)
        voiced["any"] = True

    ans = llm.generate_stream(
        contents,
        system_instruction=system_instruction,
        max_tokens=max_tokens,
        temperature=temperature,
        on_chunk=on_chunk,
    )
    if voiced["any"]:
        live.flush()
        live.covered = True
    return f"{prefix} {ans}".strip() if prefix else ans


def speaking_aloud() -> bool:
    """Does the PC say this answer? (Not when the phone, set to "HP saja", asked.)"""
    return _live is not None


class Superseded(Exception):
    """Another model already started answering (and speaking): this one's answer isn't needed."""


def _merge_stream(chunks: list):
    """The chunks of a streamed answer as one response, the same as generate_content would give: the text pieces
    joined (with the thought signature Gemini puts on the last one), function calls as they came."""
    from google.genai import types
    parts, finish = [], None
    for chunk in chunks:
        cand = chunk.candidates[0] if chunk.candidates else None
        if cand is None:
            continue
        finish = cand.finish_reason or finish
        for p in (cand.content.parts or []) if cand.content else []:
            if p.function_call:
                parts.append(p)
            elif p.thought:
                continue
            elif p.text is not None or p.thought_signature:
                last = parts[-1] if parts else None
                if last is not None and not last.function_call and last.text is not None:
                    parts[-1] = types.Part(text=(last.text or "") + (p.text or ""),
                                           thought_signature=p.thought_signature or last.thought_signature)
                else:
                    parts.append(types.Part(text=p.text or "", thought_signature=p.thought_signature))
    parts = [p for p in parts if p.function_call or p.text or p.thought_signature]
    content = types.Content(role="model", parts=parts) if parts else None
    return types.GenerateContentResponse(candidates=[types.Candidate(content=content, finish_reason=finish)])


def _stream_generate(model: str, contents: list, gen_config, claim: dict | None = None):
    """generate_content, streamed: the answer's text goes to the live voice while it arrives. With several models
    racing (claim), only the first one to answer speaks; the others stop (Superseded)."""
    live, mine, voiced = _live, claim is None, False
    chunks = []
    stream = llm.get_client().models.generate_content_stream(model=model, contents=contents, config=gen_config)
    for chunk in stream:
        chunks.append(chunk)
        if not mine:
            with claim["lock"]:
                claim["owner"] = claim["owner"] or model
                mine = claim["owner"] == model
            if not mine:
                raise Superseded(model)
        cand = chunk.candidates[0] if chunk.candidates else None
        if live is not None and cand is not None and cand.content:
            delta = "".join(p.text for p in cand.content.parts or [] if p.text and not p.thought)
            if delta:
                live.feed(delta)
                voiced = True
    if voiced:
        live.flush()
    response = _merge_stream(chunks)
    if voiced:
        _voiced.add(id(response))
    return response


def _first_response(models: list[str], contents: list, stream: bool = False, text: str = ""):
    """The first model's answer; if Google is slow (nothing after HEDGE_AFTER s) the next model is asked as well and
    the first answer wins. A model that fails at once (quota) is replaced at once. Returns (model, response).
    stream: the answer is spoken while it is written (only the model that answers first speaks; its answer is then
    the one used, however long the rest of it takes)."""
    client = llm.get_client()
    queue, pending = list(models), {}
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="gemini")
    start, hedged, last_error, busy_errors = time.time(), False, None, 0
    attempt_at = start
    key = llm.active_key()
    claim = {"owner": None, "lock": threading.Lock()} if stream else None
    backup = None                        # a finished answer from a model that isn't the one speaking

    def launch() -> bool:
        nonlocal key, attempt_at
        if not queue and llm.key_count() > 1:
            fresh = llm.candidates()         # every model of this key at its limit: another key may have room
            if llm.active_key() != key:
                key = llm.active_key()
                queue.extend(fresh)
        if not queue:
            return False
        model = queue.pop(0)
        attempt_at = time.time()
        llm.record_call(model)
        if stream:
            pending[pool.submit(_stream_generate, model, contents, _generation_config(model, text), claim)] = model
        else:
            pending[pool.submit(client.models.generate_content, model=model, contents=contents,
                                config=_generation_config(model, text))] = model
        return True

    def budget() -> float:               # an answer already being spoken may take as long as it needs to finish
        return config.AI_TIMEOUT_SECONDS + 15 if claim and claim["owner"] else FIRST_CALL_BUDGET

    try:
        launch()
        while pending and time.time() - start < budget():
            _check_cancel()
            done, _ = wait(list(pending), timeout=0.25, return_when=FIRST_COMPLETED)
            if not done:
                hedge_wait = 3.0 if busy_errors else HEDGE_AFTER
                if not hedged and queue and time.time() - attempt_at >= hedge_wait:
                    hedged = True
                    if llm.can_hedge(queue[0]):
                        console.print(f"[dim]  ↪ {', '.join(pending.values())} lambat, {queue[0]} ikut ditanya[/dim]")
                        launch()
                continue
            for future in done:
                model = pending.pop(future)
                try:
                    response = future.result()
                    if not response.candidates or response.candidates[0].content is None:
                        raise RuntimeError("respons kosong dari Gemini")
                except Superseded:
                    continue                     # the other model answered first and is speaking
                except Exception as e:
                    last_error = e
                    err_kind = llm.classify(e)
                    console.print(f"[dim red]  [{model}] {escape(llm.report_error(model, e))}[/dim red]")
                    if err_kind in llm.GLOBAL_FAILURES:
                        raise
                    if err_kind == "busy":
                        busy_errors += 1
                    if claim and claim["owner"] == model and backup:
                        return backup            # the one speaking broke off: the other's finished answer
                    if not pending:
                        hedged = False
                        launch()                 # failed at once (quota, busy, retired): the next model right away
                    continue
                if claim and claim["owner"] not in (None, model):
                    backup = backup or (model, response)
                    continue                     # the model that is speaking finishes its own answer
                if hedged:
                    console.print(f"[dim]  ↪ dijawab {model} ({time.time() - start:.1f} dtk)[/dim]")
                return model, response
        if backup:
            return backup
        if last_error and not pending:
            raise last_error
        raise TimeoutError(f"Gemini tidak menjawab dalam {FIRST_CALL_BUDGET:.0f} dtk")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)   # a late answer from the slower model is simply ignored


def _run_turn(model: str, message: str, direct_ok: bool, first=None, stream: bool = False, text: str = "") -> str:
    """One user turn with manual function calling. The history is only updated on success.
    first: the model's answer to the opening request when _first_response already got it.
    stream: the answer is spoken while it is written (tts.LiveSpeech)."""
    from google.genai import types
    client = llm.get_client()
    gen_config = _generation_config(model, text)
    contents = _turn_contents(message)
    for step in range(config.MAX_TOOL_CALLS):
        _check_cancel()
        if step == 0 and first is not None:
            response = first
        else:
            llm.record_call(model)
            if stream and _live is not None:
                response = _stream_generate(model, contents, gen_config)
            else:
                response = client.models.generate_content(model=model, contents=contents, config=gen_config)
        if not response.candidates or response.candidates[0].content is None:
            raise RuntimeError("respons kosong dari Gemini")
        contents.append(response.candidates[0].content)
        calls = response.function_calls or []
        if not calls:
            _commit(contents)
            reply = llm.clean(response.text)
            if _live is not None and id(response) in _voiced:
                _live.covered_text = reply       # said already, while it was written
            return reply

        results = []
        for call in calls:
            _check_cancel()                      # out of time: no action may happen after the user was told so
            fn = TOOL_MAP.get(call.name)
            user_text = getattr(_command_local, "user_text", _user_text)
            if call.name in ("close_application", "kill_process") and TAB_WORD.search(user_text):
                results.append("DITOLAK: user meminta menutup sebuah TAB, bukan seluruh aplikasi/browser. "
                               "Pakai close_tab dengan nama tabnya (atau close_current_tab untuk tab yang aktif).")
                continue
            results.append(str(fn(**(call.args or {}))) if fn else f"Tool '{call.name}' tidak tersedia.")
        contents.append(types.Content(role="user", parts=[
            types.Part(function_response=types.FunctionResponse(id=call.id, name=call.name,
                                                                response={"result": result}))
            for call, result in zip(calls, results)
        ]))
        if direct_ok and not any(call.name in NEEDS_REPLY_TOOLS for call in calls) \
                and not any(name in NEEDS_REPLY_TOOLS for name, _, _ in _calls_this_turn):
            reply = _combine(results)
            contents.append(types.Content(role="model", parts=[types.Part(text=reply)]))
            _commit(contents)
            return reply
    raise RuntimeError("terlalu banyak langkah tool")


def _answer_from_results(question: str) -> str:
    """The model ran out of quota after the search: one short, tool-free request to the next model that is free
    turns the results into an answer (a search takes 2-3 requests, and each model only has ~14 a minute)."""
    from google.genai import types
    results = "\n\n".join(r for _, _, r in _calls_this_turn[-3:])[:6000]
    prompt = (f"Pertanyaan user: {question}\n\nHasil pencarian/tool:\n{results}\n\n"
              f"Jawab pertanyaan itu dalam 1-3 kalimat singkat berbahasa Indonesia, hanya dari hasil di atas "
              f"(sebut angka/fakta terbaru dan sumbernya bila ada). Jangan memakai markdown. Sapa user dengan \"{T}\" paling banyak sekali.")
    for model in llm.candidates():
        try:
            llm.record_call(model)
            cfg = types.GenerateContentConfig(max_output_tokens=400, thinking_config=llm.thinking_config(model))
            reply = llm.clean(llm.get_client().models.generate_content(model=model, contents=prompt, config=cfg).text)
            if reply:
                llm.mark_ok(model)
                return reply
        except Exception as e:
            console.print(f"[dim red]  [{model}] {escape(llm.report_error(model, e))}[/dim red]")
    return f"Maaf {T}, hasil pencarian sudah ada tapi AI sedang penuh, jadi belum bisa saya ringkas. Coba tanya lagi sebentar lagi."


def ask_agent(text: str) -> str | None:
    """Let Gemini understand the request and run whatever skills it needs.
    Returns None if the AI is unavailable so the caller can fall back to local rules."""
    try:
        if not llm.get_client():
            llm.mark_failed(tried=False)
            return None
    except Exception as e:
        console.print(f"[dim red][Gemini Init Error] {escape(str(e))}[/dim red]")
        return None

    global _user_text
    _user_text = text
    _command_local.user_text = text
    message = text
    if _system_notes:
        message = "[Catatan sistem: " + " | ".join(_system_notes[-6:]) + "]\n" + text
        _system_notes.clear()
    message = _enrich_with_memory(message, text)
    message = _dynamic_context(text) + "\n" + message
    only_words = getattr(_command_local, "only_words", _only_words)
    direct_ok = not GEMINI_QUESTION_RE.search(text) and not only_words
    # a question's answer is spoken while it is written; an action's reply is the tool's own short result
    stream = _live is not None and not direct_ok and config.STREAM_REPLIES

    # always start from the fastest model that is available right now (never "sticks" to a slow one); a slow first
    # answer is hedged with the next model (_first_response) instead of waiting 20 s per model
    models = llm.candidates()
    tried, slow_failures, first, first_model = bool(models), 0, None, None
    if models:
        try:
            started = time.monotonic()
            first_model, first = _first_response(models, _turn_contents(message), stream=stream, text=text)
            performance.observe("gemini_first", time.monotonic() - started)
            performance.outcome("Gemini", True)
            models = [first_model] + [m for m in models if m != first_model]
        except Cancelled:
            return None
        except Exception as e:
            performance.outcome("Gemini", False)
            if not isinstance(e, TimeoutError):
                console.print(f"[dim red]  [Gemini] {escape(str(e)[:120])}[/dim red]")
            models = []
    for model in models:
        _tool_results.clear()
        had_pending = safety.has_pending()
        try:
            reply = _run_turn(model, message, direct_ok, first if model == first_model else None, stream=stream, text=text)
            first = None
        except Cancelled:
            return _combine(_tool_results[-1:]) if _tool_results else None
        except Exception as e:
            console.print(f"[dim red]  [{model}] {escape(llm.report_error(model, e))}[/dim red]")
            if _tool_results:  # a skill already ran; don't repeat it via fallback
                llm.mark_ok(model)
                if any(name in NEEDS_REPLY_TOOLS for name, _, _ in _calls_this_turn):
                    return _answer_from_results(text)       # raw search results must never be read out
                return _combine(_tool_results[-1:])
            kind = llm.classify(e)
            if kind in llm.GLOBAL_FAILURES:
                break          # no internet / bad key / a bug: the next model would fail the same way
            if kind == "busy":
                slow_failures += 1
                if slow_failures >= 2:
                    break      # Google is slow right now: don't make the user wait for every model
            continue           # quota / retired model: the next one answers immediately
        llm.mark_ok(model)

        if safety.has_pending() and not had_pending and "?" not in reply:
            reply = safety.question()
        if not reply:
            reply = _combine(_tool_results[-1:]) if _tool_results else f"Selesai, {T}."
        if _live is not None and getattr(_live, "covered_text", None) == reply:
            _live.covered = True                 # core must not say it a second time
        return reply

    llm.mark_failed(tried)
    return None


# ───────────────────────── local brain (Ollama) ─────────────────────────
# Everyday commands and light questions go to the local model: instant, offline and free. Gemini takes what
# needs the internet (news, prices, "terbaru"), the screen, documents and the big background jobs, and
# whatever the local model is unsure about.

LOCAL_TOOL_NAMES = [
    "open_application", "open_many", "open_website", "close_application", "close_many", "close_all_apps", "focus_window",
    "window_action", "list_windows", "switch_workspace", "move_to_workspace", "close_tab", "switch_tab", "close_current_tab", "navigate",
    "play_youtube", "media_control", "now_playing", "play_spotify", "set_volume", "volume_up", "volume_down",
    "volume_mute", "set_brightness", "take_screenshot", "open_last_screenshot", "close_last_screenshot", "type_text", "press_keys", "write_note", "read_last_note", "delete_last_note",
    "set_timer", "set_alarm", "set_reminder_at", "list_timers", "cancel_timers", "get_time", "get_date",
    "add_event", "list_events", "delete_event",
    "get_weather", "get_forecast", "get_system_status", "get_ram", "get_cpu", "get_gpu", "get_temperature", "open_folder",
    "lamp_power", "lamp_brightness", "lamp_color", "lamp_status", "open_file", "find_files", "remember", "recall_memories",
    "learned_habits", "learned_routines", "suggest_routine", "lock_workstation", "shutdown_pc", "restart_pc", "sleep_pc", "google_search",
    "read_notifications", "summarize_notifications", "reply_message", "lamp_scene", "sun_today", "watch_for", "list_watches", "cancel_watch", "daily_recap",
    "screen_time", "performance_report", "quality_report", "app_volume", "mic_control", "clipboard_history", "paste_previous",
    "copy_screen_text", "port_process", "open_ports", "service_control", "explain_last_error",
    "research_web", "browse_web", "web_details", "open_web_source", "daily_briefing", "news_details", "latest_news", "ihsg", "add_news_topic", "remove_news_topic", "list_news_topics", "leaving", "arriving",
]
# words that mean the answer has to come from the internet, the screen, a document or a big Gemini skill
ONLINE_TOPIC_RE = re.compile(
    r"\b(?:berita|news|headline|harga|kurs|nilai tukar|saham|bitcoin|crypto|kripto|ihsg|skor|klasemen|"
    r"hasil (?:pertandingan|pemilu|liga)|jadwal (?:pertandingan|tayang|rilis|kereta|pesawat|sholat|shalat)|"
    r"tanggal merah|hari libur|libur(?:an)? nasional|cuti bersama|"
    r"trending|viral|gempa|banjir|cari(?:kan)? (?:di |informasi |info )?(?:internet|google|web|online)|"
    r"juara|pemenang|siapa yang menang|musim (?:ini|lalu|kemarin)|tahun lalu|bulan lalu|minggu lalu|"
    r"googling|browsing|search|cek (?:di )?internet|link|website (?:resmi|untuk))\b")
RECENT_RE = re.compile(r"\b(?:terbaru|terkini|hari ini|kemarin|semalam|minggu ini|bulan ini|tahun ini|barusan|"
                       r"sekarang|saat ini|update|20[2-3]\d)\b")
# "ada" asks only at the start ("ada acara apa?"); "tanggal 2 ada pameran" is a statement
ASKING_RE = re.compile(r"\b(?:apa|apakah|siapa|berapa|kapan|bagaimana|gimana|mana|kenapa|mengapa)\b|^ada\b|\?")
GEMINI_SKILL_RE = re.compile(
    r"\b(?:layar|screen|lihat ini|baca ini|apa ini|error (?:apa|ini)|dokumen|file ini|pdf|halaman ini|artikel ini|"
    r"(?:rangkum(?:kan)?|ringkas(?:kan)?)(?! (?:semua |isi )?(?:pesan|chat|obrolan|percakapan|notif|notifikasi)\b)|"
    r"terjemahkan|teks yang (?:saya |aku )?(?:blok|pilih|sorot)|project|proyek|"
    r"gambar(?!\s+(?:jika|kalau|kalo|bila|apabila|begitu|saat|ketika)\b)|logo|poster|"
    r"wallpaper|presentasi|excel|word|protokol|protocol|scan|pindai|keamanan (?:laptop|komputer|pc|sistem)|"
    r"(?:cek|ada|scan|pindai) virus|malware|diagnos|briefing|"
    r"clipboard|perintah terminal|jalankan perintah)\b")
# questions that need real reasoning or a long, careful answer: the bigger model
COMPLEX_RE = re.compile(
    r"\b(?:analisis|analisa|analisislah|bandingkan|perbandingan|perbedaan|kelebihan dan "
    r"kekurangan|pro dan kontra|untung rugi|jelaskan (?:secara )?(?:detail|lengkap|mendalam|rinci)|secara (?:detail|"
    r"lengkap|mendalam|rinci)|langkah[- ]langkah|step by step|tutorial|strategi|rencana|rencanakan|susun(?:kan)?|"
    r"evaluasi|kritik|review|ulas|esai|essay|artikel|makalah|skripsi|proposal|"
    r"kode|coding|program(?:nya)?|script|skrip|python|javascript|html|css|sql|algoritma|debug|bug|error di|"
    r"rumus|persamaan|integral|turunan|matriks|probabilitas|statistik|hukum|pasal|medis|diagnosis|gejala|obat|dosis)\b")
LOCAL_UNSURE_RE = re.compile(
    r"tidak (?:tahu|yakin|memiliki (?:akses|informasi|data))|tidak (?:bisa|dapat) mengakses|informasi (?:terbaru|terkini|real)|"
    r"real-?time|batas pengetahuan|knowledge cutoff|data (?:saya|terakhir)|sebagai (?:model|ai)|i don't know|"
    r"tidak dapat (?:memberikan|mengetahui)|cek (?:sumber|situs) resmi|tidak ada tool|"
    r"tidak (?:bisa|dapat|mampu) (?:melakukan|mengubah|mengatur|membantu|menjalankan|membuka)", re.IGNORECASE)
LOCAL_MAX_STEPS = 4
DEICTIC_RE = re.compile(r"\b(?:ini|itu|tersebut|halaman|jendela|layar|tab|aplikasi yang|yang (?:sedang )?(?:dibuka|aktif))\b")
# a reply that says something was done ("Membuka tik", "Mencari YouTube di browser") although no tool ran
ACTION_CLAIM_RE = re.compile(
    r"^(?:baik[,.]? |oke[,.]? |siap[,.]? )?(?:saya )?(?:sedang |akan |sudah )?(?:membuka|mencari|memutar|menutup|"
    r"menjalankan|mengatur|menyetel|mengecilkan|membesarkan|menaikkan|menurunkan|mematikan|menyalakan|memindahkan|"
    r"mengetik|menyimpan|mencatat|membuat timer|beralih|mengaktifkan|menonaktifkan|memulai|menekan|pindah ke)\b|\b(?:sudah|telah) (?:di)?(?:jalankan|tekan|klik|ketik|restart|matikan)\w*|\bakan (?:restart|mati|dimatikan|"
    r"di-?restart|tidur)\b|\b(?:saya|aku) (?:sudah |telah )?(?:tekan|klik|pencet)\b|\b(?:sudah|telah|berhasil) "
    r"(?:saya )?(?:di|ter|me)?\w*(?:buka|tutup|putar|atur|setel|mati|nyala|aktif|pindah|catat|simpan|kunci|ketik)\w*\b",
    re.IGNORECASE)
# orders that must DO something on the PC (unlike "buatkan cerita" / "tulis puisi", which are answered in words)
# questions about THIS computer's current state: only a tool knows the answer
STATE_QUESTION_RE = re.compile(
    r"\b(?:berapa|apa saja|sisa|status|penggunaan|pemakaian|kondisi)\b.*\b(?:ram|memori|cpu|baterai|batre|disk|"
    r"penyimpanan|aplikasi|jendela|window|tab|timer|alarm|volume|kecerahan|wifi|jaringan|internet|jadwal|agenda|"
    r"acara|kegiatan)(?:ku|nya)?\b|\b(?:jadwal|agenda|acara)(?:ku|nya)?\b.*\b(?:apa|apa saja|ada|hari ini|besok)\b|"
    r"\b(?:apa|ada)\b.*\b(?:jadwal|agenda|acara|kegiatan)(?:ku|nya)?\b|"
    r"\b(?:ram|memori|cpu|baterai|aplikasi|jendela|timer|alarm|volume)\b.*\b(?:berapa|apa saja|yang (?:terbuka|aktif|berjalan))\b")
# small talk that may mention a PC word ("makasih sudah buka musiknya") but asks for nothing
CHAT_RE = re.compile(r"\b(?:makasih|terima kasih|thanks|mantap|keren|bagus|oke|ok|sip|wah|wow|haha|hehe|begitu dong|"
                     r"ceritakan|jelaskan|terangkan|pantun|puisi|cerita|dongeng|lelucon|joke|lawak|definisi|arti(?:nya)?|"
                     r"maksud(?:nya)?|sejarah|fakta|tips|saran)\b")
ACTION_VERB_RE = re.compile(
    r"^(?:tolong |coba |bisa |bisakah |mohon |dong |langsung ){0,2}(?:buka|bukakan|tutup|nyalakan|hidupkan|matikan|aktifkan|nonaktifkan|"
    r"putar|putarkan|setel|mainkan|jeda|pause|lanjutkan|hentikan|stop|kecilkan|besarkan|naikkan|turunkan|keraskan|"
    r"pelankan|atur|ubah|ganti|rubah|jalankan|pindah|pindahkan|kirim|ketik|ketikkan|tekan|klik|pencet|kunci|minimize|"
    r"balas|bales|balasin|balaskan|jawab|jawabin|bilang ke|bilangin|sampaikan|kabari|kabarin|berikan jawaban|"
    r"beri jawaban|kasih jawaban|"
    r"maximize|nonton|tonton|restart|reboot|shutdown|kembali ke|balik ke|ingat|ingatkan|ingetin|ingatin|catat|catatkan|"
    r"sembunyikan|tampilkan|perbesar|perkecil|redupkan|terangkan|ingatkan|bangunkan|hapus|simpan|salin|tangkap|ambil)\b")
# "Saya sudah buat puisi dan masukkan ke editor" / "Saya buka tab YouTube" / "sudah saya scan": a claimed deed
DONE_CLAIM_RE = re.compile(
    r"\b(?:saya|aku) (?:sudah |telah |baru saja |barusan )?(?!(?:sudah |telah )?(?:tahu|siap|paham|mengerti|ingat|"
    r"dengar|senang|di sini|bisa|akan|mau|ingin|kira|rasa|yakin|harap|sarankan|rekomendasikan)\b)"
    r"(?:buka|tutup|putar|putarkan|setel|atur|buat|bikin|tulis|catat|masukkan|simpan|kirim|scan|cek|periksa|"
    r"matikan|nyalakan|pindahkan|ketik|hapus|jalankan|cari|carikan)\b|"
    r"\b(?:sudah|telah) (?:saya |aku )?(?:buat|bikin|tulis|catat|masukkan|simpan|kirim|scan|cek|periksa|cari|"
    r"jalankan|hapus|ketik)\w*\b", re.IGNORECASE)
NUDGE = ("[Sistem] Kamu belum memanggil tool apa pun, jadi belum ada yang terjadi. Jika ini permintaan aksi, panggil "
         "tool yang tepat SEKARANG (untuk 'masukkan/tulis ke editor/catatan' pakai write_note dengan isi lengkapnya). "
         "Jika bukan permintaan aksi, jawab ulang langsung tanpa mengaku melakukan apa pun. Jika tidak ada tool yang "
         "cocok, panggil ask_online_ai.")
PLACEHOLDER_ARG_RE = re.compile(r"(?:current|default|auto|none|null|here|sekarang|saat ini|lokasi (?:saya|sekarang)|"
                                r"di sini|otomatis|kota saya|aktif)", re.IGNORECASE)
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
DIALOG_TURNS = 10              # recent turns both brains see (fits comfortably inside LOCAL_CONTEXT = 6144)
_dialog: list[dict] = []       # {"user", "reply", "brain"}: the conversation, whichever brain answered
_unsynced: list[dict] = []     # turns answered without Gemini that Gemini hasn't been told about yet
_brain_used = ""               # "local" / "gemini" / "fast" for the current command (shown on the console)


def ask_online_ai(reason: str) -> str:
    """Hand this request to the online AI (Gemini) when it needs the internet or current information: news, prices,
    exchange rates, scores, schedules, anything after your knowledge, a web search, a complex question that needs
    careful reasoning or a long detailed answer, or when you are not sure.
    reason: what the user needs."""
    return "ESCALATE"


MULTI_ACTION_RE = re.compile(r"(?:^|\b(?:dan|lalu|terus|kemudian|habis itu|setelah itu|sambil)\s+|,\s*)"
                             r"(?:buka|tutup|putar|putarkan|ketik|ketikkan|cari|carikan|catat|tulis|kirim|setel|"
                             r"atur|matikan|nyalakan|pindah|pindahkan|simpan|ingatkan|"
                             r"besarkan|perbesar|kecilkan|perkecil|maksimalkan|lanjutkan|jeda|pause|klik)\b")


TWO_SETTINGS_RE = re.compile(r"\b(?:volume|suara|kecerahan|lampu|layar)\b.*\b(?:dan|lalu|terus|sambil)\b.*"
                             r"\b(?:volume|suara|kecerahan|lampu|layar)\b")      # "atur volume 10 dan kecerahan 20"


# Only these skip the local model: it makes one choice, these sentences hold several. The rest of gemini_reason's answers
# are single words that also occur in plain commands ("hidupkan layar", "hari apa ini", "tutup script", "berapa baterai
# sekarang"): those went to Gemini and waited 9-13 s when it was busy, for a choice the local model makes in 0.3 s.
GEMINI_ONLY_REASONS = ("beberapa perintah sekaligus", "pertanyaan panjang")


def gemini_reason(text: str) -> str:
    """Why this request may need the online AI ('' = nothing suggests it). Instant keyword check."""
    cmd = _normalize(text)
    if len(MULTI_ACTION_RE.findall(cmd)) >= 2 or TWO_SETTINGS_RE.search(cmd):
        return "beberapa perintah sekaligus"
    if ONLINE_TOPIC_RE.search(cmd):
        return "butuh internet"
    if GEMINI_SKILL_RE.search(cmd):
        return "layar/dokumen/tugas besar"
    if RECENT_RE.search(cmd) and ASKING_RE.search(cmd) and not re.search(r"\b(?:jam|tanggal|hari apa)\b", cmd):
        return "data terbaru"   # "siapa juara liga sekarang" — but "jam berapa sekarang" is local
    if COMPLEX_RE.search(cmd):
        return "pertanyaan kompleks"
    words = len(cmd.split())
    if words > 30 or (words > 14 and len(ASKING_RE.findall(cmd)) >= 3):
        return "pertanyaan panjang"   # several questions in one go
    return ""


def needs_gemini(text: str) -> bool:
    return bool(gemini_reason(text))


# Only the tools a request can need go to the local model: a short prompt keeps the model inside the GPU's
# memory, which makes it 2-3x faster. A command that matches no group gets every tool (nothing is missed).
LOCAL_TOOL_GROUPS = [
    (r"buka|jalankan|open|tutup|close|keluar dari|aplikasi|app|situs|website|web", [
        "open_application", "open_many", "open_website", "close_application", "close_many", "close_all_apps", "focus_window"]),
    (r"^ke |kembali ke|balik ke|beralih|fokus|jendela|window|minimi|maksimal|maximi|kecilkan jendela|kiri|kanan|pindah|workspace|ruang kerja|desktop", [
        "window_action", "focus_window", "list_windows", "switch_workspace", "move_to_workspace"]),
    (r"tab|halaman|scroll|gulir|refresh|muat ulang|kembali|mundur", [
        "close_tab", "switch_tab", "close_current_tab", "navigate"]),
    (r"putar|putarkan|setel|mainkan|nyalakan|nonton|tonton|lagu|musik|music|video|youtube|spotify|pause|jeda|lanjut|next|skip|"
     r"berikutnya|sebelumnya|playlist|play|stop|hentikan", [
        "play_youtube", "media_control", "now_playing", "play_spotify"]),
    (r"suara|volume|keras|pelan|kecilkan|besarkan|naikkan|turunkan|mute|bisu|senyap|mikrofon|mic\b", [
        "set_volume", "volume_up", "volume_down", "volume_mute", "app_volume", "mic_control"]),
    (r"kecerahan|brightness|terang|redup|gelap", ["set_brightness"]),
    (r"catat|catatan|tulis|note|editor|masukkan|simpan ke", ["write_note", "read_last_note"]),
    (r"clipboard|salinan|tempel|paste|ocr|teks di layar", ["clipboard_history", "paste_previous", "copy_screen_text"]),
    (r"port\b|service|servis|layanan|systemctl|error|gagal", ["port_process", "open_ports", "service_control", "explain_last_error"]),
    (r"timer|alarm|ingatkan|ingetin|pengingat|reminder|bangunkan|menit|detik|jam \d|pukul", [
        "set_timer", "set_alarm", "set_reminder_at", "list_timers", "cancel_timers"]),
    (r"acara|agenda|jadwal|ulang ?tahun|ultah|tanggal|rapat|meeting|kondangan|ujian|wisuda|arisan|janji|deadline", [
        "add_event", "list_events", "delete_event"]),
    (r"status|baterai|batre|cpu|ram|memori|sistem|laptop|komputer|pc|suhu|panas|kipas|temperatur|gpu|vga|rtx|vram|prosesor", [
        "get_system_status", "get_ram", "get_cpu", "get_gpu", "get_temperature"]),
    (r"cuaca|hujan|panas|suhu|dingin|cerah|weather|besok|lusa|prakiraan|ramalan", ["get_weather", "get_forecast"]),
    (r"lampu|lamp|suasana", ["lamp_power", "lamp_brightness", "lamp_color", "lamp_scene", "lamp_status"]),
    (r"matahari|terbenam|terbit|senja", ["sun_today"]),
    (r"kabari|kabarin|beri ?tahu|kasih ?tahu|pantau|awasi", ["watch_for", "list_watches", "cancel_watch"]),
    (r"rangkuman|rekap|ringkasan hari|hari ini ngapain|screen time|waktu layar|di depan laptop", [
        "daily_recap", "screen_time"]),
    (r"kinerja|performa|seberapa (?:bagus|baik|cepat)", ["performance_report"]),
    (r"\bmutu\b|memburuk|membaik", ["quality_report"]),
    (r"pesan|chat|notif|notifikasi|whatsapp|telegram|email|surel|obrolan|grup|telepon|telpon|telfon|nelpon|menelepon|menelpon|panggilan|missed call", [
        "read_notifications", "summarize_notifications"]),
    (r"balas|bales|kirim (?:pesan|wa|whatsapp)", ["reply_message"]),
    (r"file|berkas|folder|direktori|dokumen|materi|indeks|unduhan|download|obsidian|vault|skill|playbook|harian", [
        "open_folder", "open_file", "find_files", "search_local_knowledge", "index_local_knowledge", "knowledge_index_status",
        "obsidian_add_note", "obsidian_daily_log", "obsidian_list_notes", "obsidian_read_note", "obsidian_search", "obsidian_open_note", "obsidian_open_all_notes",
        "obsidian_link_notes", "obsidian_update_skill", "obsidian_add_task", "obsidian_complete_task",
        "obsidian_save_last_analysis", "obsidian_save_dev_log", "obsidian_daily_recap", "obsidian_quiz", "obsidian_vault_insights",
        "obsidian_list_tasks", "obsidian_reschedule_task", "open_obsidian_tasks", "close_obsidian_tasks",
        "obsidian_sync_brain", "obsidian_open_brain",
        "obsidian_open_canvas", "obsidian_reload_instructions", "obsidian_open_instructions",
        "obsidian_run_playbook", "obsidian_weekly_review",
        "open_knowledge_graph", "close_knowledge_graph"]),
    (r"ketik|ketikkan|tekan|shortcut|tombol|enter", ["type_text", "press_keys"]),
    (r"screenshot|screenshoot|tangkap layar|tangkapan layar", ["take_screenshot", "open_last_screenshot", "close_last_screenshot"]),
    (r"ingat|lupa|tentang saya|tentang aku|kebiasaan|favorit|kesukaan|pelajari|saran rutinitas", [
        "recall_memories", "search_local_knowledge", "learned_habits", "learned_routines", "suggest_routine"]),
    (r"kunci|matikan|shutdown|restart|mulai ulang|sleep|tidurkan", [
        "lock_workstation", "shutdown_pc", "restart_pc", "sleep_pc"]),
    (r"cari|carikan|google|search", ["google_search"]),
]
LOCAL_TOOL_GROUPS = [(re.compile(rf"\b(?:{p})"), names) for p, names in LOCAL_TOOL_GROUPS]
ALWAYS_LOCAL_TOOLS = ["remember"]
CORE_LOCAL_TOOLS = ["open_application", "open_website", "close_application", "focus_window", "window_action",
                    "play_youtube", "media_control", "set_volume", "write_note", "set_timer", "get_system_status",
                    "google_search"]
COMMAND_VERB_RE = re.compile(r"^(?:tolong |coba |bisa |bisakah |mohon |langsung ){0,2}(?:buka|tutup|nyalakan|matikan|atur|setel|ubah|ganti|"
                             r"jalankan|hidupkan|pindahkan|kirim|hapus|simpan|bikin|buat|tampilkan|sembunyikan|perbesar|perkecil)\b")
_schema_cache: dict[str, dict] = {}


def _schema(name: str) -> dict:
    if name not in _schema_cache:
        _schema_cache[name] = local_llm.tool_schema(TOOL_MAP[name] if name in TOOL_MAP else ask_online_ai)
    return _schema_cache[name]


def _local_tools(text: str = "", offline: bool = False) -> list[dict] | None:
    """The tools for this request: matching groups + the tools of the previous command (follow-ups such as
    'kecilkan lagi') + remember. None = a command no group covers: Gemini (which has every skill) takes it;
    when Gemini is down the local model gets the core tools instead."""
    cmd = _normalize(text)
    names: list[str] = []
    for pattern, group in LOCAL_TOOL_GROUPS:
        if pattern.search(cmd):
            names += group
    if not names and COMMAND_VERB_RE.search(cmd):
        if not offline:
            return None
        names = list(CORE_LOCAL_TOOLS)
    if _last_action and time.time() - _last_action.get("at", 0) < CORRECTION_WINDOW:
        names += [n for n, _, _ in _last_action["calls"]]
    names += ALWAYS_LOCAL_TOOLS
    wanted = set(names)
    seen = [n for n in LOCAL_TOOL_NAMES if n in wanted and n in TOOL_MAP]     # one fixed order: a stable prompt prefix
    return [_schema(n) for n in seen]


def _local_system_prompt(offline: bool) -> str:
    """Only things that rarely change: Ollama reuses the processed prompt (tools included) while it stays the same,
    which saves seconds per command. The clock and the active window go into the user message instead."""
    pronouns = (f'sebut dirimu "aku" dan panggil user "{T}" (jangan "kamu"), hangat dan santai seperti asisten pribadi yang sudah akrab.'
                if config.ADDRESS_STYLE == "kamu" and getattr(config, "TITLE_AS_YOU", True) else
                'sebut dirimu "aku" dan panggil user "kamu", akrab seperti teman dekat.' if config.ADDRESS_STYLE == "kamu"
                else 'sebut dirimu "saya" dan panggil user "Anda" (jangan "aku/kamu"), tetap santai.')
    import random
    hour = datetime.datetime.now().hour
    part = "pagi" if 4 <= hour < 11 else "siang" if hour < 15 else "sore" if hour < 18 else "malam"
    # the same examples for the whole part of the day: an unchanged prompt is reused by Ollama (~1 s saved per request)
    rng = random.Random(f"{datetime.date.today()}-{part}")
    chosen_keys = rng.sample(list(config.LOCAL_TONE_EXAMPLES), min(6, len(config.LOCAL_TONE_EXAMPLES)))
    examples = "\n".join(f"User: {q} → {persona._pronouns(rng.choice(config.LOCAL_TONE_EXAMPLES[q]))}" for q in chosen_keys)
    prompt = config.LOCAL_SYSTEM_PROMPT.format(title=T, pronouns=pronouns, examples=examples)
    if offline:
        prompt += ("\nAI online (Gemini) sedang tidak tersedia. Pengetahuan umum tetap dijawab; berita, harga, dan hal yang berubah "
                   "butuh internet.")
    try:
        prompt += habits.prompt_hint()
    except Exception:
        pass
    try:
        from digidaw import obsidian_brain as _ob
        prompt += _ob.custom_instructions_prompt()
    except Exception:
        pass
    return prompt


def _coerce_args(fn, args: dict) -> dict:
    """Small models send '30' for an int or extra keys: fit the arguments to the skill's signature."""
    import inspect
    import typing
    try:
        params = inspect.signature(fn).parameters
        hints = typing.get_type_hints(fn)
    except (TypeError, ValueError):
        return args
    fixed = {}
    for key, value in (args or {}).items():
        if key not in params:
            continue
        kind = hints.get(key)
        if isinstance(value, str) and PLACEHOLDER_ARG_RE.fullmatch(value.strip()) and params[key].default == "":
            continue        # "current" / "default" / "lokasi saya": the skill's own default does it right
        try:
            if kind is int and not isinstance(value, int):
                value = int(float(str(value).strip().rstrip("%")))
            elif kind is float and not isinstance(value, (int, float)):
                value = float(str(value))
            elif kind is bool and isinstance(value, str):
                value = value.strip().lower() in ("true", "ya", "yes", "1")
            elif kind is str and not isinstance(value, str):
                value = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            elif typing.get_origin(kind) is list and isinstance(value, str):
                value = [v.strip() for v in re.split(r",| dan ", value) if v.strip()]
        except (TypeError, ValueError):
            continue
        fixed[key] = value
    return fixed


def ask_local(text: str, offline: bool = False, tools_only: bool = False) -> str | None:
    """Let the local model answer / run skills. None = hand the request to Gemini (or it failed)."""
    global _brain_used
    if not local_llm.available():
        return None
    if config.LOCAL_ROUTER:
        return _ask_routed(text, offline, tools_only)
    messages = [{"role": "system", "content": _local_system_prompt(offline)}]
    for turn in _dialog[-DIALOG_TURNS:]:
        messages += [{"role": "user", "content": turn["user"][:500]}, {"role": "assistant", "content": turn["reply"][:500]}]
    context = _dynamic_context(text, active=False)
    notes = " | ".join(_system_notes[-4:])
    rel_facts = _facts_about(text, memory.all_facts())
    mem_line = f"\n[Memori relevan: {'; '.join(rel_facts[:memory.ALL_IN_PROMPT])}]" if rel_facts else ""
    messages.append({"role": "user", "content": context + (f"\n[Catatan: {notes}]" if notes else "") + mem_line + "\n" + text})
    tools = _local_tools(text, offline)
    if tools is None:
        console.print("[dim]  ↪ perintah di luar kemampuan otak lokal, diteruskan ke Gemini[/dim]")
        return None
    tools += [] if offline else [_schema("ask_online_ai")]
    direct_ok = not QUESTION_RE.search(text)
    ran: list[str] = []
    nudged = False
    cmd_n = _normalize(text)
    # an order, or a PC request a tool group matched (but not a question): a reply in words only means nothing happened
    pc_request = any(pattern.search(cmd_n) for pattern, _ in LOCAL_TOOL_GROUPS)
    is_action = bool(ACTION_VERB_RE.search(cmd_n)) or (pc_request and not ASKING_RE.search(cmd_n)
                                                     and not CHAT_RE.search(cmd_n)) \
        or bool(STATE_QUESTION_RE.search(cmd_n))     # "berapa ram saya", "aplikasi apa saja yang terbuka"
    try:
        for _ in range(LOCAL_MAX_STEPS):
            msg = local_llm.chat(messages, tools)
            calls = msg.get("tool_calls") or []
            if not calls:
                reply = msg.get("content", "").strip()
                if not reply:
                    return _combine(ran[-1:]) if ran else None
                claims = ACTION_CLAIM_RE.search(reply) or DONE_CLAIM_RE.search(reply)
                if not ran and (claims or (is_action and not reply.rstrip().endswith("?"))):
                    if not nudged:          # "Membuka tik" without opening anything: make it really act
                        nudged = True
                        messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": NUDGE}]
                        continue
                    console.print("[dim]  ↪ otak lokal mengaku beraksi tanpa tool, diteruskan ke Gemini[/dim]")
                    metrics.count("eskalasi_lokal")
                    return None
                if not offline and not ran and config.BRAIN_MODE == "hybrid" and LOCAL_UNSURE_RE.search(reply):
                    console.print("[dim]  ↪ otak lokal ragu, diteruskan ke Gemini[/dim]")
                    return None
                _brain_used = "local"
                return EMOJI_RE.sub("", reply).strip()
            if any(c["function"]["name"] == "ask_online_ai" for c in calls):
                if ran:
                    return _combine(ran[-1:])
                console.print("[dim]  ↪ butuh info online, diteruskan ke Gemini[/dim]")
                return None
            messages.append({"role": "assistant", "content": msg.get("content", ""), "tool_calls": calls})
            results = []
            for call in calls:
                _check_cancel()
                name = call["function"]["name"]
                fn = TOOL_MAP.get(name) if name in LOCAL_TOOL_NAMES else None
                if not fn:
                    result = f"Tool '{name}' tidak tersedia."
                else:
                    result = str(fn(**_coerce_args(fn, call["function"].get("arguments") or {})))
                results.append(result)
                messages.append({"role": "tool", "content": result, "tool_name": name})
            ran += results
            if safety.has_pending():
                _brain_used = "local"
                return safety.question()
            if direct_ok and not any(c["function"]["name"] in NEEDS_REPLY_TOOLS for c in calls) \
                    and not any(name in NEEDS_REPLY_TOOLS for name, _, _ in _calls_this_turn):
                _brain_used = "local"
                return _combine(results)
        _brain_used = "local"
        return _combine(ran[-1:]) if ran else None
    except Cancelled:
        return _combine(ran[-1:]) if ran else None
    except Exception as e:
        console.print(f"[dim red]  \\[lokal {config.LOCAL_MODEL}] {escape(str(e)[:120])}[/dim red]")
        if "Connection" in type(e).__name__ or "connect" in str(e).lower():
            local_llm.mark_down("Ollama tidak berjalan")
        return _combine(ran[-1:]) if ran else None     # a skill already ran: never run it twice via Gemini


RETRY_RE = re.compile(r"coba(?: (?P<verb>\w+))? lagi|coba ulang(?:i)?|ulangi(?: lagi| yang tadi)?|sekali lagi")
RETRY_WINDOW = 180
RESUME_RE = re.compile(r"(?:oke |ok |ya |baik )?(?:sudah|udah|beres|selesai|lanjut|lanjutkan|terus|teruskan|terusin)"
                       r"(?: ya| dong| tugasnya| sekarang)?")
TALK_TEMPERATURE = 0.65            # expressive natural chat while guarded by LEAKED_THINKING_RE + low-temp retry
TALK_RULES = """Di giliran ini kamu hanya mengobrol: tidak ada aksi komputer yang dijalankan, jadi jangan pernah mengaku \
sudah atau sedang mengubah sesuatu di laptop. Tanggapi dengan hidup, hangat, cerdas, dan nyambung seperti sahabat sekaligus \
asisten pribadi yang benar-benar menyimak (termasuk saat user bercanda, curhat, merayakan sesuatu, atau meminta pendapat). \
Pertanyaan pengetahuan umum langsung dijawab ringkas dan jelas. Jangan mengarang angka atau nama."""


MUSIC_TALK_RE = re.compile(r"\b(?:musik|lagu|nyanyi|penyanyi|band|album|putar|dengar)\b", re.IGNORECASE)
AMBIENT_TALK_RE = re.compile(
    r"\b(?:suasana|cuaca|hujan|panas|dingin|adem|malam|sore|pagi|begadang|santai|sibuk|ngapain|bosan|gabut|"
    r"enaknya|saran|ide|mood|capek|lelah|ngoding|kerja|fokus|kopi|makan|lagu|musik)\b",
    re.IGNORECASE,
)


def _ambient_vibe() -> str:
    """Zero-I/O snapshot of live ambient context (weather, playing track, active coding agent) for natural chat."""
    bits: list[str] = []
    try:
        w = (hud_server._latest.get("weather") or {})
        if w.get("condition") and w.get("temp"):
            bits.append(f"cuaca di luar {w['condition'].lower()} {w['temp']}")
    except Exception:
        pass
    try:
        sessions = media.cached_sessions() or []
        playing = next((s for s in sessions if s.get("status") == media.PLAYING and len(str(s.get("title") or "")) >= 4), None)
        if playing:
            bits.append(f"lagu sedang berputar: {persona.song_title(playing['title'])}")
    except Exception:
        pass
    try:
        working = [s for s in agent_monitor.snapshot() if s.get("state") == "working"]
        if working:
            proj = working[0].get("project") or "terminal"
            bits.append(f"agen {working[0].get('brand', 'koding')} sedang bekerja di {proj}")
    except Exception:
        pass
    return "; ".join(bits)
ABOUT_ME_RE = re.compile(
    r"\b(?:tentang (?:aku|saya)|kenal (?:aku|saya)|ingat apa|siapa (?:aku|saya)|nama(?:ku| saya)|tahu apa tentang|"
    r"kesukaan(?:ku| saya)|favorit(?:ku| saya)|alergi(?:ku| saya)|kebiasaan(?:ku| saya)|profil (?:saya|aku)|data (?:saya|aku))\b",
    re.IGNORECASE,
)
TIME_TALK_RE = re.compile(r"\b(?:pagi|siang|sore|malam|jam|hari|tanggal|sekarang|besok|kemarin|tadi|nanti|bulan|tahun|minggu)\b", re.IGNORECASE)
LEAKED_THINKING_RE = re.compile(r"\b(?:user bertanya|user meminta|pertanyaan ini|konteks waktu|kita lanjutkan|kita harus|kita tahu|kita cukup|jawaban yang akurat|\[konteks)\b", re.IGNORECASE)


def _talk_prompt(offline: bool, text: str = "") -> str:
    """The character without the tool rules, and what it knows about the user: for answering in words."""
    prompt = _local_system_prompt(offline).split("Aturan kerja:")[0].rstrip() + "\n\n" + TALK_RULES
    if hint := _voice_hint(text):
        prompt += "\n" + hint
    if offline:
        prompt += "\nAI online sedang tidak bisa dipakai. Sejarah, sains, dan pengetahuan umum tetap kamu jawab; hanya berita, harga, dan hal yang berubah yang butuh internet."
    # only what the sentence is about: given everything, the small model brings it up ("aku lapar": "kamu alergi makanan manis", every chat: "mau dengar lagu favoritmu?")
    facts = _facts_about(text, memory.all_facts())
    if facts:
        prompt += ("\n\nYang kamu ingat tentang user, berkaitan dengan kalimat ini:\n" + "\n".join(f"- {f}" for f in facts[:memory.ALL_IN_PROMPT]))
    if MUSIC_TALK_RE.search(text):
        try:
            prompt += habits.prompt_hint()
        except Exception:
            pass
    try:
        from digidaw import obsidian_brain as _ob
        prompt += _ob.custom_instructions_prompt()
    except Exception:
        pass
    if AMBIENT_TALK_RE.search(text):
        vibe = _ambient_vibe()
        if vibe:
            prompt += f"\n\nSuasana sekitar saat ini (sebutkan HANYA jika benar-benar nyambung alami, jangan dipaksakan): {vibe}."
    example = _tone_example_for(text)
    if example:                 # (after everything that stays the same: Ollama still reuses the processed start of the prompt)
        prompt += f"\n\nKalimat user mirip contoh ini, jawab dengan gaya yang sama (kata-katamu sendiri):\nUser: {example[0]} → {example[1]}"
    return prompt


def _tone_example_for(text: str) -> tuple[str, str] | None:
    """The example of config.LOCAL_TONE_EXAMPLES this sentence is close to, with one of its answers. Only six of them are in the prompt
    at a time, and without its own the small model went its own way (21 Nov: "kamu lagi ngapain" -> "Mengintai apakah Tuan lagi ada di
    sini.", "makasih ya udah bantu" -> "Teman, selalu senang bisa bantu.")."""
    import random
    said = re.sub(r"[^\w\s]", "", text.lower()).strip()
    said = re.sub(r"\b(?:anda|kau|engkau|lu|lo|elo)\b", "kamu", said)          # ("Siapa anda" is "siapa kamu")
    if not said or len(said.split()) > 8:
        return None
    best, score = None, 0.0
    for key in config.LOCAL_TONE_EXAMPLES:
        ratio = 1.0 if sorted(said.split()) == sorted(key.split()) else difflib.SequenceMatcher(None, said, key).ratio()   # ("kamu siapa")
        if said.startswith(key + " ") and len(key.split()) >= 2:
            ratio = max(ratio, 0.85)                      # "makasih ya udah bantu" is "makasih ya" said longer
        if ratio > score:
            best, score = key, ratio
    if not best or score < 0.8:
        return None
    return best, persona._pronouns(random.choice(config.LOCAL_TONE_EXAMPLES[best]))


def _facts_about(text: str, facts: list[str]) -> list[str]:
    """The remembered facts this sentence touches: a shared word of 4 letters or more, or a question about what is known of the user."""
    stop = {"yang", "saya", "kamu", "anda", "tuan", "user", "pengg", "dong", "juga", "sudah", "lagi", "ini", "itu", "apa", "siapa", "punya"}
    words = {w[:5] for w in re.findall(r"[a-z]{4,}", text.lower())} - stop
    if ABOUT_ME_RE.search(text):
        return facts
    return [f for f in facts if words & ({w[:5] for w in re.findall(r"[a-z]{4,}", f.lower())} - stop)]


TALK_MAX_TOKENS = 120          # (160 let "siapa kamu" run to five sentences: talk_exam, "kepanjangan")
TALK_MOST_SENTENCES = 3
# a scene described instead of said: "*tersenyum*", "(mengangguk)", "Menatap layar dengan senyum kecil" (20 Nov, for "cukup itu saja")
STAGE_DIRECTION_RE = re.compile(r"^\s*(?:\*[^*]{1,80}\*|\([^)]{1,80}\)|(?:menatap|tersenyum|mengangguk|tertawa|terkekeh|menghela|sambil)\b[^.!?\n]*[.!?\n]?)\s*",
                                re.IGNORECASE)


# what the small model now and then calls the user instead of the title ("Teman, selalu senang bisa bantu.", 21 Nov)
OTHER_ADDRESS = ("teman", "kawan", "sobat", "bro", "sis", "sahabat", "sayang", "bestie", "bos", "kak", "gan")


def _other_address_re():
    words = [w for w in OTHER_ADDRESS if w != T.lower()]
    return re.compile(rf"^(?:{'|'.join(words)})\b,\s*|,\s*(?:{'|'.join(words)})\b(?=\s*[.!?]|\s*$)", re.IGNORECASE)


def _talk_trim(text: str, lead: bool = True) -> str:
    """A chat reply as it is said: no stage directions, no other way of calling the user, and three sentences at most."""
    if not text:
        return text
    text = re.sub(r"\*[^*]{1,80}\*", "", text)
    text = _other_address_re().sub("", text).strip()
    text = text[:1].upper() + text[1:]
    if lead:
        while (m := STAGE_DIRECTION_RE.match(text)) and m.end() > 0:
            text = text[m.end():]
    sentences = re.findall(r".+?(?:[.!?](?=\s|$)|$)", text.replace("\n", " "))
    return " ".join(p.strip() for p in sentences[:TALK_MOST_SENTENCES] if p.strip()).strip()


def _local_talk(text: str, offline: bool) -> str | None:
    """Small talk with the local model; None when it claims a deed anyway (the online AI takes over).
    When LiveSpeech is active, finished clean sentences are streamed to TTS while later sentences are still being generated."""
    global _brain_used
    import tts
    history = [(t["user"][:500], t["reply"][:500]) for t in _dialog[-DIALOG_TURNS:]]
    # the clock only when the sentence is about time: otherwise the small model comments on it ("Sudah pagi, hehe")
    said = f"{_dynamic_context(text, active=False)}\n{text}" if TIME_TALK_RE.search(text) or DEICTIC_RE.search(_normalize(text)) else text
    prompt = _talk_prompt(offline, text)
    live = _live if (_live is not None and config.STREAM_REPLIES) else None
    if live is not None:
        state = {"raw": "", "buf": "", "voiced": False, "aborted": False}

        def on_token(delta: str):
            if state["aborted"]:
                return
            state["raw"] += delta
            if "<think>" in state["raw"] and "</think>" not in state["raw"]:
                return
            cleaned = EMOJI_RE.sub("", local_llm.strip_thinking(state["raw"]))
            if LEAKED_THINKING_RE.search(cleaned) or (not offline and (ACTION_CLAIM_RE.search(cleaned) or DONE_CLAIM_RE.search(cleaned))):
                state["aborted"] = True
                if state["voiced"]:
                    live.abort()
                    tts.stop()
                return
            state["buf"] += delta
            if "<think>" in state["buf"]:
                state["buf"] = re.sub(r"<think>.*?</think>", "", state["buf"], flags=re.DOTALL)
            pieces = tts.LiveSpeech.BREAK_RE.split(state["buf"])
            if len(pieces) > 1:
                done_pieces, state["buf"] = pieces[:-1], pieces[-1]
                chunk = _talk_trim(EMOJI_RE.sub("", local_llm.strip_thinking(" ".join(done_pieces))).strip(), lead=not state["voiced"])
                if state.get("said", 0) >= TALK_MOST_SENTENCES:
                    return                       # (enough said: the rest is generated but not spoken)
                if len(chunk) >= tts.LiveSpeech.MIN_CHARS:
                    live.feed(chunk + " ")
                    state["voiced"] = True
                    state["said"] = state.get("said", 0) + len(re.findall(r"[.!?](?:\s|$)", chunk + " ")) or 1
                elif chunk:
                    state["buf"] = f"{chunk} {state['buf']}".lstrip()

        reply = local_llm.generate_stream(prompt, said, history=history, max_tokens=TALK_MAX_TOKENS, temperature=TALK_TEMPERATURE, on_token=on_token)
    else:
        state = {"voiced": False, "aborted": False, "buf": ""}
        reply = local_llm.generate(prompt, said, history=history, max_tokens=TALK_MAX_TOKENS, temperature=TALK_TEMPERATURE)
    if not reply or LEAKED_THINKING_RE.search(reply):    # nothing, or its reasoning came out as the answer: once more, more strictly
        if state["voiced"] and live is not None:
            live.abort()
            tts.stop()
            state["voiced"] = False
        reply = local_llm.generate(prompt, said, history=history, max_tokens=80, temperature=0.1)
        if LEAKED_THINKING_RE.search(reply or ""):
            return None
    if not reply or (not offline and (ACTION_CLAIM_RE.search(reply) or DONE_CLAIM_RE.search(reply))):
        if state["voiced"] and live is not None:
            live.abort()
            tts.stop()
        return None
    clean_reply = _talk_trim(EMOJI_RE.sub("", reply).strip()) or EMOJI_RE.sub("", reply).strip()
    if live is not None and state["voiced"] and not state["aborted"]:
        tail = _talk_trim(EMOJI_RE.sub("", local_llm.strip_thinking(state["buf"])).strip(), lead=False)
        if tail and state.get("said", 0) < TALK_MOST_SENTENCES:
            live.feed(tail)
        live.flush()
        live.covered = True
    _brain_used = "local"
    return clean_reply


def _stream_short_reply(system: str, user: str, max_tokens: int, temperature: float = 0.2, clean_fact: bool = False) -> str:
    """Stream a short factual or tool-summary answer sentence-by-sentence into LiveSpeech when active."""
    live = _live if (_live is not None and config.STREAM_REPLIES) else None
    if live is None:
        raw = local_llm.generate(system, user, max_tokens=max_tokens, temperature=temperature)
        return _spoken_answer(raw) if clean_fact else EMOJI_RE.sub("", raw or "").strip()
    import tts

    state = {"raw": "", "buf": "", "voiced": False, "aborted": False, "sentences": 0}

    def _clean_piece(piece: str) -> str:
        return _spoken_answer(piece) if clean_fact else EMOJI_RE.sub("", local_llm.strip_thinking(piece)).strip()

    def on_token(delta: str):
        if state["aborted"] or (clean_fact and state["sentences"] >= MOST_SENTENCES):
            return
        state["raw"] += delta
        if "<think>" in state["raw"] and "</think>" not in state["raw"]:
            return
        if LEAKED_THINKING_RE.search(local_llm.strip_thinking(state["raw"])):
            state["aborted"] = True
            if state["voiced"]:
                live.abort()
                tts.stop()
            return
        state["buf"] += delta
        if "<think>" in state["buf"]:
            state["buf"] = re.sub(r"<think>.*?</think>", "", state["buf"], flags=re.DOTALL)
        if clean_fact and state["buf"].count("(") > state["buf"].count(")"):
            return
        pieces = tts.LiveSpeech.BREAK_RE.split(state["buf"])
        if len(pieces) > 1:
            done_pieces, state["buf"] = pieces[:-1], pieces[-1]
            for p in done_pieces:
                if clean_fact and state["sentences"] >= MOST_SENTENCES:
                    state["buf"] = ""
                    break
                chunk = _clean_piece(p)
                if len(chunk) >= tts.LiveSpeech.MIN_CHARS:
                    live.feed(chunk + " ")
                    state["voiced"] = True
                    state["sentences"] += 1
                elif chunk:
                    state["buf"] = f"{chunk} {state['buf']}".lstrip()

    raw = local_llm.generate_stream(system, user, max_tokens=max_tokens, temperature=temperature, on_token=on_token)
    cleaned = _spoken_answer(raw) if clean_fact else EMOJI_RE.sub("", raw or "").strip()
    if state["voiced"] and not state["aborted"]:
        if not clean_fact or state["sentences"] < MOST_SENTENCES:
            tail = _clean_piece(state["buf"])
            if tail:
                live.feed(tail)
        live.flush()
        live.covered = True
    return cleaned


def _routed_tool(tool: str, text: str, context: str, offline: bool) -> str | None:
    """The chosen skill: its arguments, the run, the answer. None = the online AI takes over."""
    global _brain_used
    fn = TOOL_MAP.get(tool)
    if not fn:
        return None
    if tool == "add_event":              # what and when come from the sentence by rule (agenda._event_parts), never a guess
        result = agenda.add_from_sentence(text)
        _calls_this_turn.append((tool, {}, result))
        _brain_used = "local"
        return result
    args = local_router.literal_args(fn, text)
    if args is None:
        shots = [(i["text"], i["args"]) for i in experience.similar(text, tool=tool, limit=2) if not i.get("pick_only")]
        args = local_router.fill_args(fn, text, context, shots)
    else:
        performance.used("Ekstraksi tanpa AI")
    if args is None:
        console.print(f"[dim]  ↪ argumen {tool} belum jelas, diteruskan ke Gemini[/dim]")
        return None
    _check_cancel()
    result = str(fn(**_coerce_args(fn, args)))
    _brain_used = "local"
    if safety.has_pending():
        return safety.question()
    if (tool in {"get_time", "get_date", "get_cpu", "get_ram", "get_battery", "get_weather"}
            and QUESTION_RE.search(text) and 0 < len(result) <= 200 and "\n" not in result
            and not re.search(r"\b(?:kenapa|mengapa|jelaskan|analisis|bandingkan|normal|aman|jika|kalau|cukup|apakah|saran|cara|ceritakan|who|why|how|explain|siapa|kapan|dimana|di mana|dan|atau|bisa|perlu|harus)\b", text, re.I)):
        performance.used("Jawaban langsung")
        return _combine([result])
    if tool in NEEDS_REPLY_TOOLS or QUESTION_RE.search(text):     # asked something: the answer, not the whole report
        try:
            answer = _stream_short_reply(
                _talk_prompt(offline, text),
                f"Pertanyaan user: {text}\nHasil dari sistem: {result[:1500]}\nJawab singkat berdasarkan hasil itu saja, jangan menambah apa pun.",
                max_tokens=120,
                temperature=0.2,
            )
            if answer:
                return answer
        except Exception as e:
            diag.warn_once("local.phrase", "otak lokal gagal merangkai hasil alat", e)
    return _combine([result])


KNOW_SYSTEM = "Kamu menjawab pertanyaan pengetahuan umum dalam bahasa Indonesia. Jawab dengan fakta yang benar, langsung, satu atau dua kalimat, tanpa basa-basi."
SHORT_SYSTEM = "Jawab pertanyaan ini sesingkat mungkin: hanya nama, angka, atau kata jawabannya saja, tanpa kalimat."
CHECK_SYSTEM = "Periksa pernyataan berikut. Jawab hanya BENAR atau SALAH."
SHORT_TRIES = 3
SHORT_TEMPERATURE = 0.8
MOST_SENTENCES = 2
_know_stats = {"how": ""}      # how the last knowledge question was answered (for the exam and the console)


def _spoken_answer(reply: str | None) -> str:
    """The answer alone, the way it is said: no "Jawaban:" in front, no (ke-1) in the middle."""
    reply = EMOJI_RE.sub("", reply or "").strip()
    reply = re.sub(r"^.*\bJawaban\s*:\s*", "", reply, flags=re.DOTALL) if re.search(r"\bJawaban\s*:", reply) else re.sub(r"^(?:Jawab|Pertanyaan)\s*:\s*", "", reply)
    reply = re.sub(r"\s*\([^)]*\)", "", reply).strip()
    # two sentences at most: the first is what it knows, the third is where it makes things up ("es mengapung ... saat air menguap")
    sentences = re.findall(r".+?(?:[.!?](?=\s|$)|$)", reply.replace("\n", " "))
    return " ".join(s.strip() for s in sentences[:MOST_SENTENCES]).strip()


def _agreed_short_answer(text: str) -> str:
    """The short answer the model gives every time and stands by, or '' (see knowledge.py for what this is worth)."""
    if knowledge.AGREES_WRONGLY_RE.search(text):
        return ""
    short = knowledge.agreed([local_llm.generate(SHORT_SYSTEM, text, max_tokens=16, temperature=SHORT_TEMPERATURE, stop=["\n"]) for _ in range(SHORT_TRIES)])
    if short and "BENAR" not in local_llm.generate(CHECK_SYSTEM, f"Pertanyaan: {text}\nJawaban: {short}\nApakah jawaban itu benar?", max_tokens=4, temperature=0.0).upper():
        return ""
    return short


OPEN_ADVICE_RE = re.compile(
    r"\b(?:menurut(?:mu| kamu| anda)|pilih(?:an)?|lebih (?:suka|baik|enak|bagus|cocok)|enak(?:nya)?|"
    r"mending(?:an)?|sebaiknya|ide|saran|tips|trik|motivasi)\b",
    re.IGNORECASE,
)


def _know_answer(text: str, offline: bool) -> str | None:
    """A knowledge question, answered here when that can be trusted. None = the online AI should answer it."""
    global _brain_used

    def say(how: str, user: str, max_tokens: int = 110, stream: bool = False) -> str | None:
        if stream:
            reply = _stream_short_reply(KNOW_SYSTEM, user, max_tokens=max_tokens, temperature=0.1, clean_fact=True)
        else:
            reply = _spoken_answer(local_llm.generate(KNOW_SYSTEM, user, max_tokens=max_tokens, temperature=0.1))
        if not reply:
            return None
        _know_stats["how"] = how
        metrics.count(f"jawab_{how.replace(' ', '_')}")
        console.print(f"[dim]  📚 dijawab sendiri: {how}[/dim]")
        return reply
    if knowledge.MAKES_SOMETHING_RE.search(text.strip()):      # a poem isn't a fact to check; the online AI writes better ones
        return _local_talk(text, offline) if offline else None
    if OPEN_ADVICE_RE.search(text):                            # open-ended ideas/tips aren't a 1-word trivia quiz
        return _local_talk(text, offline)
    facts = knowledge.find(text)
    if facts:
        reply = say("lembar fakta", "Fakta yang benar:\n" + "\n".join(f"- {f}" for f in facts) + f"\n\nJawab berdasarkan fakta di atas, satu kalimat. Pertanyaan: {text}", stream=True)
    elif knowledge.EXPLAINS_RE.search(text.strip()):
        reply = say("penjelasan", text, 120, stream=True)
    else:
        short = _agreed_short_answer(text)
        if short:
            reply = say("tiga jawaban sepakat", f"{text}\nJawaban yang benar: {short}\nTulis jawabannya dalam satu kalimat.", 60)
            if reply and not knowledge.said_in(short, reply):
                reply = f"{short.rstrip('.')}."
        elif offline:
            reply = say("sedang tanpa AI online", text)
            reply = f"{persona._pronouns('Setahu saya')}, {reply[0].lower()}{reply[1:]}" if reply else None
        else:
            _know_stats["how"] = ""
            metrics.count("jawab_ragu_ke_gemini")
            console.print("[dim]  ↪ belum tentu benar: diteruskan ke Gemini[/dim]")
            return None
    if reply:
        _brain_used = "local"
    return reply


LONG_SENTENCE = 5
# do_on_screen: a job clicks around and sends pictures of the screen, too much to start on the small model's word (a
# garbled "perbaiki lagi tidak bisa diklik" started one). The online AI decides; it can choose a simpler skill too.
NOT_LOCAL_CHOICES = (local_router.AI, local_router.KNOW, "do_on_screen")


def _ask_routed(text: str, offline: bool, tools_only: bool = False) -> str | None:
    """The local brain: one choice from a fixed list (local_router.py), then that choice carried out. None = the
    online AI takes the request (it needs the internet, or the local model failed). tools_only: a sentence with a
    big-job word in it ("analisis", "layar"): it runs a skill here if it plainly asks for one, words go to the online AI."""
    global _brain_used
    turn = _dialog[-1] if _dialog and time.time() - _dialog[-1].get("at", 0) < 120 and not _understood_as else None   # (a follow-up made whole stands alone)
    try:
        if not tools_only and knowledge.ASKS_RE.search(text) and knowledge.find(text):      # (of 705 real sentences, only real questions got here)
            return _know_answer(text, offline)
        similar = [(i["text"], i["tool"]) for i in experience.similar(text)]
        similar += [pair for pair in teaching.similar(text) if pair[0] not in {s[0] for s in similar}][:3 - len(similar)] if len(similar) < 3 else []
        choice = local_router.pick(text, (turn["user"], turn["reply"]) if turn else None, similar)
        console.print(f"[dim]  🧭 pilihan otak lokal: {choice}[/dim]")
        recent = _last_fast["tool"] if time.time() - _last_fast["at"] < REPEAT_SECONDS else ""
        if not recent and _last_action.get("calls") and time.time() - _last_action.get("at", 0) < REPEAT_SECONDS:
            recent = _last_action["calls"][-1][0]
        asked = bool(turn and turn["reply"].rstrip().endswith("?"))
        settled = local_router.settle(choice, text, recent, online=not offline, asked=asked)
        unsettled = settled != choice
        if unsettled:
            console.print(f"[dim]  ↪ {choice} tidak cocok dengan kalimatnya: {settled}[/dim]")
            choice = settled
        if _unsure_call and (choice in (local_router.ASK, local_router.CHAT)
                             or (unsettled and choice in NOT_LOCAL_CHOICES)):
            # talk between people after a call that wasn't one: "mati lagi dong Dino" went to Gemini, which switched the lamp off;
            # "gambar gede" had a picture made (13-14 Nov). core says nothing to this answer
            console.print("[dim]  ↪ panggilannya belum pasti dan kalimatnya tidak dipahami: tidak diteruskan ke Gemini[/dim]")
            _brain_used = "local"
            return f"Maaf {T}, kurang jelas. Maksudnya apa?"
        if tools_only and choice in (local_router.CHAT, local_router.ASK):
            console.print("[dim]  ↪ tugas besar, bukan perintah biasa: diteruskan ke Gemini[/dim]")
            return None
        if not tools_only and (choice == local_router.KNOW or (choice == local_router.AI and knowledge.find(text))):
            reply = _know_answer(text, offline)
            local_llm.rewarm()
            return reply
        if choice == local_router.AI and not offline:
            console.print("[dim]  ↪ diteruskan ke Gemini[/dim]")
            return None
        if choice == local_router.ASK:
            if len(text.split()) >= LONG_SENTENCE and not offline:
                console.print("[dim]  ↪ kalimat panjang: diteruskan ke Gemini[/dim]")
                return None              # someone explaining something isn't answered with "kurang jelas"
            _brain_used = "local"
            near = _near_phrase(text)
            if near:
                decline = lambda: persona._pick([f"Oke, maaf salah tangkap, {T}.", f"Baik, maksudnya apa tadi, {T}?", f"Maaf, aku keliru menebak, {T}. Maksudnya apa?",
                                                 f"Oh, bukan itu. Maaf, {T}."])
                safety.guard(near, _run_near, always=True, proactive_offer=True, asking=f"Maksudnya {near}, {T}?", on_cancel=decline, phrase=near)
                return safety.question()
            return f"Maaf {T}, kurang jelas. Maksudnya apa?"
        if choice == local_router.CHAT or (offline and choice in NOT_LOCAL_CHOICES):
            reply = _local_talk(text, offline)
            local_llm.rewarm()
            return reply
        if choice in NOT_LOCAL_CHOICES:
            console.print("[dim]  ↪ diteruskan ke Gemini[/dim]")
            return None
        return _routed_tool(choice, text, _dynamic_context(text, active=False), offline)
    except Cancelled:
        return None
    except Exception as e:
        console.print(f"[dim red]  \\[lokal {config.LOCAL_MODEL}] {escape(str(e)[:120])}[/dim red]")
        if "Connection" in type(e).__name__ or "connect" in str(e).lower():
            local_llm.mark_down("Ollama tidak berjalan")
        return _combine([r for _, _, r in _calls_this_turn[-1:]]) if _calls_this_turn else None   # never run a skill twice


# a scrap of speech with no request in it ("dan tik", "this", "yang itu tadi") — misheard; ask instead of guessing
# (natural 2-word follow-up questions like "terus gimana", "tapi kenapa", "lalu apa" are real questions, not fragments)
FRAGMENT_RE = re.compile(
    r"(?:dan|sama|terus|lalu|atau|tapi|trus|this|that|the|a|um|eh|hmm|anu)"
    r"(?: (?!(?:gimana|bagaimana|kenapa|mengapa|kapan|siapa|apa|apalagi|dimana|mana|berapa)\b)\S{1,12})?"
)


# short questions about one current fact: a web search answered by the local model takes ~2.5 s (Gemini 5-15 s)
QUICK_FACT_RE = re.compile(r"\b(?:harga|kurs|nilai tukar|skor|klasemen|hasil pertandingan|jadwal (?:sholat|shalat|imsak)|"
                           r"hasil (?:liga|pertandingan)|bitcoin|emas|saham|juara|pemenang)\b")
NOT_FOUND_RE = re.compile(r"belum ketemu|tidak (?:menyebutkan|ditemukan|ada informasi)|tidak memuat", re.IGNORECASE)


_search_answers: dict[str, tuple[float, str]] = {}     # the same question again within a minute: no second search


def _local_search_answer(text: str) -> str | None:
    """Gemini is down or too slow for a question about current facts: search the web here (~1 s) and let the local
    model answer from the results — never from its own (outdated) memory, which only makes numbers up."""
    global _brain_used
    key = _normalize(text)
    cached = _search_answers.get(key)
    if cached and time.time() - cached[0] < 60:
        _brain_used = "local"
        return cached[1]
    if not local_llm.available():
        return None
    try:
        results = ai_skills.quick_search(text)
    except Exception:
        return None
    if results.startswith("Pencarian untuk"):          # nothing found / no internet
        return None
    prompt = (f"{_dynamic_context(text, active=False)}\n[Hasil pencarian internet]\n{results[:4500]}\n\n"
              f"Jawab pertanyaan user HANYA dari hasil pencarian di atas, 1-2 kalimat lisan. Sebut angka/fakta terbaru "
              f"beserta sumbernya. Jika hasil di atas tidak memuat jawabannya, katakan belum ketemu; jangan menebak.\n"
              f"Pertanyaan: {text}")
    try:
        msg = local_llm.chat([{"role": "system", "content": _local_system_prompt(False)},
                              {"role": "user", "content": prompt}], None, max_tokens=200)
    except Exception:
        return None
    reply = EMOJI_RE.sub("", msg.get("content", "")).strip()
    if reply:
        _brain_used = "local"
        _search_answers[key] = (time.time(), reply)
        console.print("[dim]  ↪ dijawab otak lokal dari hasil pencarian web[/dim]")
    return reply or None


_only_words = False    # this one answer is written, not done: the AI's skills are off


def _told_out_loud(text: str) -> str | None:
    """A story, a poem or a joke by the online AI, with its skills off (see knowledge.wants_it_told); the local model when it can't be reached."""
    global _only_words, _brain_used
    _only_words = True
    _command_local.only_words = True
    _system_notes.append("Permintaan ini minta karya yang langsung diucapkan. Tulis langsung karyanya dalam jawaban, pendek: paling banyak 6 kalimat atau 1 bait, tanpa judul.")
    net_offline = not getattr(__import__("stt").stt_engine, "online", True)
    try:
        reply = None if net_offline else ask_agent(text)
    finally:
        _only_words = False
        _command_local.only_words = False
    if reply:
        _brain_used = "gemini"
        return reply
    return _local_talk(text, True) if config.BRAIN_MODE != "gemini" or local_llm.available() else None


def _think(text: str) -> str | None:
    """Pick the brain for a request that isn't a simple fast command."""
    global _brain_used
    mode = config.BRAIN_MODE
    cmd = _normalize(text)
    net_offline = not getattr(__import__("stt").stt_engine, "online", True)
    if FRAGMENT_RE.fullmatch(cmd) and not (_dialog and _dialog[-1]["reply"].rstrip().endswith("?")):
        _brain_used = "fast"
        return f"Maaf {T}, sepertinya kepotong. Maksudnya apa?"
    if knowledge.wants_it_told(text):
        reply = _told_out_loud(text)
        if reply:
            return reply
    reason = gemini_reason(text)
    if net_offline:
        if reason in ("butuh internet", "data terbaru"):
            _brain_used = "fast"
            return (f"Sedang tidak ada koneksi internet, {T}, jadi info online belum bisa saya cek. "
                    f"Perintah lokal seperti aplikasi, ruang kerja, Wi-Fi, lampu, alarm, dan obrolan tetap bisa.")
        if reason == "beberapa perintah sekaligus" and local_llm.available():
            parts = [p.strip() for p in COMPOUND_SPLIT.split(cmd) if p.strip()]
            if 2 <= len(parts) <= 3:
                step_replies = []
                for p in parts:
                    r = fast_route(p) or ask_local(p, offline=True, tools_only=True)
                    if r and "kurang jelas" not in r.lower():
                        step_replies.append(r)
                if step_replies:
                    _brain_used = "local"
                    return _combine(step_replies)
        if mode != "gemini" or local_llm.available():
            reply = ask_local(text, offline=True)
            if reply:
                return reply
        return None
    if mode == "hybrid" and reason in ("butuh internet", "data terbaru") and QUICK_FACT_RE.search(cmd) \
            and len(cmd.split()) <= 12 and not ACTION_VERB_RE.search(cmd):
        reply = _local_search_answer(text)             # "harga emas hari ini": searched + answered here, ~2.5 s
        if reply and not NOT_FOUND_RE.search(reply):
            return reply
    has_cloud = mode == "hybrid" and bool(llm.configured_keys())
    cloud_resting = mode == "hybrid" and (performance.cooling("Gemini") or (has_cloud and not llm.candidates()))
    prefer_local = cloud_resting or (mode == "hybrid" and performance.slow_link("gemini_first", 6))
    cold_local = has_cloud and not prefer_local and local_llm.is_cold()
    slow_local = (has_cloud and not prefer_local and not reason and len(cmd.split()) <= 12
                  and ASKING_RE.search(cmd) and not ACTION_VERB_RE.search(cmd)
                  and performance.slow_link("qwen_short", 3))
    if cold_local:
        local_llm.warm_in_background_if_ready()
        console.print("[dim]  ↪ otak lokal masih dingin di VRAM: langsung ke Gemini sambil dipanaskan di latar belakang[/dim]")
    elif slow_local:
        console.print("[dim]  ↪ Qwen lambat untuk beberapa pertanyaan singkat, mencoba Gemini[/dim]")
    elif mode != "gemini" and reason not in GEMINI_ONLY_REASONS:
        reply = ask_local(text, offline=True, tools_only=bool(reason)) if prefer_local else ask_local(text, tools_only=bool(reason))
        if reply:
            if reason:
                metrics.count("qwen_dulu_terjawab")   # used to wait for Gemini because of one word
            return reply
    elif mode != "gemini" and reason == "beberapa perintah sekaligus" and local_llm.available():
        parts = [p.strip() for p in COMPOUND_SPLIT.split(cmd) if p.strip()]
        if 2 <= len(parts) <= 3:
            step_replies = []
            for n, p in enumerate(parts):
                r = fast_route(p) or ask_local(p, tools_only=True)
                if not r or "kurang jelas" in r.lower():
                    if step_replies:             # what ran stays done: Gemini only gets the rest ("bisukan" twice is no mute)
                        step_replies.append(ask_agent(" lalu ".join(parts[n:])) or f"Bagian '{p}' kurang jelas, {T}.")
                    break
                step_replies.append(r)
            if step_replies:
                _brain_used = "local"
                return _combine(step_replies)
        console.print(f"[dim]  ↪ ke Gemini: {reason}[/dim]")
    elif reason and mode != "gemini":
        console.print(f"[dim]  ↪ ke Gemini: {reason}[/dim]")
    if cloud_resting and reason not in GEMINI_ONLY_REASONS:
        return None
    if _unsynced:                  # tell Gemini what was said while the local model answered
        _system_notes.append("percakapan sebelumnya (dijawab otak lokal): " + " / ".join(
            f"User: {t['user'][:120]} → Digidaw: {t['reply'][:160]}" for t in _unsynced[-4:]))
        _unsynced.clear()
    reply = ask_agent(text)
    if reply:
        _brain_used = "gemini"
        return reply
    if reason in ("butuh internet", "data terbaru"):
        reply = _local_search_answer(text)          # current facts: from a real search, never made up
        if reply:
            return reply
        return (f"Maaf {T}, AI online sedang lambat dan pencarian juga belum berhasil, jadi informasi terbarunya belum "
                f"bisa saya cek. Coba tanya lagi sebentar lagi.")
    if (mode != "gemini" or local_llm.available()) and not (prefer_local and reason not in GEMINI_ONLY_REASONS):
        reply = ask_local(text, offline=True)     # Gemini is down: the local model answers what it can
        if reply:
            return reply
    return None


def _remember_turn(user: str, reply: str):
    turn = {"user": user, "reply": reply, "brain": _brain_used or "fast", "at": time.time()}
    _dialog.append(turn)
    del _dialog[:-DIALOG_TURNS * 2]
    if turn["brain"] != "gemini":
        _unsynced.append(turn)
        del _unsynced[:-6]


# ───────────────────────── fast path (no Gemini) ─────────────────────────
# Short, unambiguous commands run instantly without a round-trip to Gemini. Anything that doesn't
# match these exact shapes still goes to Gemini, which understands free-form requests.

VAGUE_WORDS = {"yang", "favorit", "favoritku", "kesukaan", "kesukaanku", "tadi", "itu", "ini", "saya",
               "aku", "kemarin", "sebelumnya", "lagi", "apa", "sesuatu", "random", "acak", "enak", "bagus"}


def _num(text) -> int:
    if not text:
        return 0
    text = str(text).strip().lower()
    return int(text) if text.isdigit() else NUMBER_WORDS.get(text, 0)


def _flagged_delete():
    path = security_scan._state.get("flagged_file")
    return ("delete_file", {"path": path}) if path else None


_LOFI_STT_RE = re.compile(r"\b(?:lovy|lovi|lovie|loffi|lufi|lo fi)\b", re.IGNORECASE)
_LUFFY_LOFI_RE = re.compile(r"\bluffy\b", re.IGNORECASE)
_ANIME_HINT_RE = re.compile(r"\b(?:one piece|anime|ost|opening|ending|zoro|nami|sanji|bajak laut|pirate)\b", re.IGNORECASE)
_LOFI_CONTEXT_RE = re.compile(r"\b(?:musik|music|santai|belajar|fokus|tidur|kerja|chill|relax|beats?|hip ?hop|jazz|malam|hujan|study)\b", re.IGNORECASE)


def _normalize_music_query(query: str) -> str:
    """Fix frequent Google Indonesian STT mishearings of 'lofi' ('lovy', 'lufi', 'musik santai Luffy')."""
    q = _LOFI_STT_RE.sub("lofi", query)
    if _LUFFY_LOFI_RE.search(q) and not _ANIME_HINT_RE.search(q):
        if _LOFI_CONTEXT_RE.search(q) or q.strip().lower() in ("luffy", "musik luffy"):
            q = _LUFFY_LOFI_RE.sub("lofi", q)
    return re.sub(r"\s+", " ", q).strip()


def _play(query: str, mix: bool = False):
    query = _normalize_music_query(query.strip())
    if ALARM_WORDS.search(query):
        return None   # "setel alarm jam ..." is an alarm, not a song
    if not query or set(query.split()) & VAGUE_WORDS:
        return None   # "putar lagu yang tadi" needs Gemini's context
    return "play_youtube", {"query": query, "mix": mix}


OPEN_MANY_SPLIT = re.compile(r"\s+(?:dan|sama|serta|juga|plus|and|lalu|terus)\s+")


def _open_many(target: str):
    """'terminal dan mousepad' / 'terminal mousepad dan firefox' / '2 terminal' / 'terminal dan terminal lagi'
    -> open_many, when every part is an app or site."""
    count = re.fullmatch(rf"(\d|{'|'.join(NUMBER_WORDS)}) (.+)", target)
    if count and 2 <= _num(count[1]) <= 6:
        one = _open_known(count[2], single=True)
        if one and one[0] == "open_application":
            return "open_many", {"names": [count[2]] * _num(count[1])}
    parts = [re.sub(r" (?:lagi|juga|satu lagi)$", "", p) for p in OPEN_MANY_SPLIT.split(target) if p]
    names = []
    for part in parts:
        if _open_known(part, single=True):
            joined = part.replace(" ", "")
            names.append(joined if joined in sc.WEBSITES else part)     # "tik tok" -> tiktok (not a Google search)
            continue
        words = part.split()            # commas are gone after _normalize: "terminal mousepad"
        if len(words) < 2 or not all(_open_known(w, single=True) for w in words):
            return None
        names += words
    if len(names) < 2 or not all(_open_known(n, single=True)[0] in ("open_application", "open_website") for n in names):
        return None
    return "open_many", {"names": names}


def _open_known(target: str, single: bool = False):
    target = target.strip()
    if not single:
        many = _open_many(target)
        if many:
            return many
    site = re.fullmatch(r"(?:situs|website|web|laman|halaman) (.+)", target)
    if site:
        target = site.group(1)
        if not (target in sc.WEBSITES or re.fullmatch(r"[\w-]+(?:\.[\w-]+)+(?:/\S*)?", target)):
            return "open_website", {"site": target}      # "situs lms kampus": certainly a site, found by name (site_finder)
    drive = re.fullmatch(r"(?:drive|disk|local disk|partisi) ?([a-z])(?::)?|([a-z]):", target)
    if drive:
        return "open_folder", {"name": (drive.group(1) or drive.group(2)).upper()}
    if re.fullmatch(r"(?:file|folder|direktori) (?:project|proyek)(?: (?:saya|kita|ku))?", target):
        return "open_project", {}
    bare = re.sub(r"^(?:tab|situs|halaman|web) ", "", target)        # "buka tab youtube" -> youtube
    if bare.replace(" ", "") in sc.WEBSITES:
        target = bare
    if target.replace(" ", "") in sc.WEBSITES:
        target = target.replace(" ", "")              # "tik tok" -> tiktok
    if target in sc.APPS:
        return "open_application", {"name": target}
    if target in sc.WEBSITES or re.fullmatch(r"[\w-]+(?:\.[\w-]+)+(?:/\S*)?", target):
        return "open_website", {"site": target}
    prefixed = [k for k in sc.WEBSITES if len(target) >= 3 and k.replace(" ", "").startswith(target.replace(" ", ""))]
    if len(prefixed) == 1 and not (sc._start_apps_cache and sc._find_start_app(target)):
        return "open_website", {"site": prefixed[0]}      # "buka tik" (cut off) -> tiktok
    if sc._start_apps_cache and len(target) >= 3 and sc._find_start_app(target):
        return "open_application", {"name": target}      # any installed app (list already loaded)
    # misheard / cut off ("termi", "mouse pa", "ig"): the resolver; inside a list ("x dan y") only a sure match counts
    return _resolved("open", target, sure_only=single)


def _close_known(target: str, single: bool = False):
    target = target.strip()
    if re.match(r"semua (?!aplikasi|jendela|program|app|window|tab\b)\S", target):
        target = target[6:]                      # "tutup semua tik to": every TikTok tab / window = close TikTok
    if re.fullmatch(r"(?:web |semua )?browser(?:nya)?|peramban", target):
        return "close_many", {"names": ["browser"]}
    if not single and OPEN_MANY_SPLIT.search(target):   # "tutup firefox dan mousepad"
        parts = [p for p in OPEN_MANY_SPLIT.split(target) if p]
        known = [_close_known(p, single=True) for p in parts]
        if len(parts) >= 2 and any(known):       # an app that isn't running is simply reported as such
            return "close_many", {"names": [(k[1].get("names") or [k[1].get("name")])[0] if k else p
                                            for k, p in zip(known, parts)]}
    if target in sc.PROCESS_ALIASES:
        return "close_application", {"name": target}
    if len(target) >= 3 and not re.search(r"\b(?:semua|tab|ini|itu|jendela)\b", target) and sc._matching_processes(target):
        return "close_application", {"name": target}      # a running app, e.g. "tutup teamviewer"
    if len(target) >= 2 and not re.search(r"\b(?:semua|tab|ini|itu|jendela)\b", target):
        # misheard: "tutup file" -> File manager (not Firefox), "tutup tito" -> the TikTok tab; only what is open
        return _resolved("close", target, sure_only=single)
    return None


# ── names the lists don't know: the resolver ("buka termi", "ke disco", "tutup tito") ──
_pending_pick: dict = {}       # {"heard", "purpose", "options": [(label, key, (tool, kwargs))], "at"}: "Maksudnya X?"
PICK_SECONDS = 40
PICK_VERB = {"open": "buka", "close": "tutup", "focus": "pindah ke"}


def _is_open(m) -> bool:
    """For "tutup ...": is this candidate actually open right now?"""
    if m.kind == "window":
        return True
    if m.kind == "site":
        try:
            import screen_context
            return bool(screen_context._browser_windows())
        except Exception:
            return False
    try:
        import window_manager
        if any(w["process"].lower() == m.target for w in window_manager.closable_windows()):
            return True
    except Exception:
        pass
    return bool(sc._matching_processes(m.key))


def _action_for(m, purpose: str):
    if purpose == "close":
        return ("close_tab", {"name": m.key}) if m.kind == "site" else ("close_application", {"name": m.key})
    if purpose == "focus" or m.kind == "window":          # already open: bring it to the front
        if m.kind == "app":
            return "open_application", {"name": m.key}     # "ke telegram" while it isn't open: open it
        return "focus_window", {"name": m.key}
    return ("open_website", {"site": m.key}) if m.kind == "site" else ("open_application", {"name": m.key})


def _resolved(purpose: str, heard: str, sure_only: bool = False):
    """(tool, kwargs) for a sure match, ("_ask", {...}) to ask "Maksudnya X?", or None (the AI decides)."""
    import resolver
    kinds = {"open": ("app", "site", "window"), "close": ("window", "app", "site"),
             "focus": ("window", "site", "app")}[purpose]
    verdict, matches = resolver.resolve(heard, kinds, keep=_is_open if purpose == "close" else None,
                                        sure_only=sure_only)
    if verdict == "sure":
        return _action_for(matches[0], purpose)
    if verdict == "ask":
        return "_ask", {"heard": heard, "purpose": purpose,
                        "options": [(m.label, m.key, _action_for(m, purpose)) for m in matches]}
    return None


def _ask_close(target: str):
    import resolver
    verdict, matches = resolver.resolve(target, ("window", "app", "site"), keep=_is_open, sure_only=True)
    if verdict != "sure":
        return None
    m = matches[0]
    return "_ask", {"heard": target, "purpose": "close", "options": [(m.label, m.key, _action_for(m, "close"))]}


def _focus_known(target: str, raw_fallback: bool = True):
    target = re.sub(r"^(?:jendela|aplikasi|app) ", "", target.strip())
    try:
        import window_manager
        low_t = target.lower().strip()
        if (hasattr(window_manager, "MUSIC_WORDS") and window_manager.MUSIC_WORDS.fullmatch(low_t)) or (
            hasattr(window_manager, "HUD_WORDS") and window_manager.HUD_WORDS.fullmatch(low_t)
        ):
            if getattr(window_manager, "_window_by_word", lambda _: None)(low_t):
                return "focus_window", {"name": low_t}
        if hasattr(window_manager, "parse_window_qualifier"):
            base, q = window_manager.parse_window_qualifier(target)
            if (q.get("workspace") or q.get("active") or q.get("all") or q.get("index") is not None) and base:
                found_base = _resolved("focus", base)
                if found_base and found_base[0] in ("focus_window", "open_application"):
                    suffix = target[len(base):].strip()
                    return "focus_window", {"name": f"{found_base[1]['name']} {suffix}".strip()}
                if window_manager.find_app(base):
                    return "focus_window", {"name": target}
    except Exception:
        pass
    found = _resolved("focus", target)
    if found and found[0] == "focus_window":
        return found
    try:
        import window_manager
        if window_manager.find_app(target) or getattr(window_manager, "find_minimized_app", lambda _: None)(target):
            return "focus_window", {"name": target}   # "pindah ke WhatsApp" with WhatSie open, "pindah ke terminal" with kitty
    except (AttributeError, OSError):                 # (Windows: no such lookup)
        pass
    if found:
        return found
    return ("focus_window", {"name": target}) if raw_fallback else None


def _ask_pick(info: dict) -> str:
    _pending_pick.clear()
    _pending_pick.update(info, at=time.time())
    verb = PICK_VERB[info["purpose"]]
    labels = [label for label, _, _ in info["options"]]
    what = f"{labels[0]} atau {labels[1]}" if len(labels) > 1 else labels[0]
    return f"Maksudnya {verb} {what}, {T}?"


PICK_YES_RE = re.compile(r"(?:ya|iya|iyah|yap|yup|betul|benar|bener|oke|ok|okay|boleh|silakan|itu|yang itu|yang pertama|"
                         r"pertama|nomor satu|yang satu|lanjut)(?: (?:dong|deh|benar|betul|itu|yang itu|tuh))?")
PICK_SECOND_RE = re.compile(r"(?:yang )?(?:kedua|dua|nomor dua|terakhir|yang lain|yang satunya)")
PICK_NO_RE = re.compile(r"(?:bukan|tidak|nggak|enggak|gak|ga|salah|batal|jangan)\b.*")
# what an answer to "Maksudnya buka X atau Y?" may hold besides the name. Anything else is a new command: "tutup notepad" once OPENED Notepad
PICK_FILLER_RE = re.compile(r"\b(?:ya|iya|yang|itu|ini|aja|saja|dong|deh|lah|sih|kok|nah|oke|ok|tuan|digidaw|tolong|coba|maksud(?:ku|nya)?|saya|aku)\b")
PICK_SAME_VERB = {"open": r"buka|bukain|bukakan|open|jalankan", "close": r"tutup|tutupin|tutupkan|close|matikan",
                  "focus": r"pindah|pindahkan|pindahin|ke|lihat|tampilkan|fokus|focus"}
PICK_ANY_VERB_RE = re.compile(rf"\b(?:{'|'.join(PICK_SAME_VERB.values())})\b")


def _only_the_name(cmd: str, option: tuple, purpose: str) -> bool:
    """Does the reply name this option and say nothing else that would change what is done?"""
    rest = cmd.replace(option[0].lower(), " ").replace(option[1], " ")
    rest = re.sub(rf"\b(?:{PICK_SAME_VERB[purpose]})\b", " ", PICK_FILLER_RE.sub(" ", rest))
    return not rest.split()


def _worth_learning(heard: str, key: str, options: list) -> bool:
    """"tito" is a mishearing of TikTok. "firefox tutup notepad" is two commands: learned as a name it turned the sentence into "buka notepad"."""
    import resolver
    if not (3 <= len(heard) <= 30) or heard in resolver.NOT_NAMES or heard == key or len(heard.split()) > 3:
        return False
    if PICK_ANY_VERB_RE.search(heard):
        return False
    return not any(name in heard for label, known, _ in options for name in (label.lower(), known))


def _answer_pick(cmd: str) -> str | None:
    """The answer to "Maksudnya buka TikTok?": runs the choice and learns the mishearing for next time."""
    if not _pending_pick:
        return None
    if time.time() - _pending_pick["at"] > PICK_SECONDS:
        _pending_pick.clear()
        return None
    options = _pending_pick["options"]
    choice = None
    if PICK_YES_RE.fullmatch(cmd):
        choice = options[0]
    elif PICK_SECOND_RE.fullmatch(cmd) and len(options) > 1:
        choice = options[1]
    else:
        purpose = _pending_pick["purpose"]
        for option in options:
            if (option[0].lower() in cmd or option[1] in cmd) and _only_the_name(cmd, option, purpose):
                choice = option
                break
    heard = _pending_pick["heard"]
    if choice is None:
        _pending_pick.clear()
        if PICK_NO_RE.fullmatch(cmd):
            return f"Baik, {T}. Sebutkan lagi namanya."
        return None                                  # the user moved on to something else
    _pending_pick.clear()
    label, key, (name, kwargs) = choice
    result = str(TOOL_MAP[name](**kwargs))
    try:
        if _worth_learning(heard, key, options):
            habits.learn_alias(heard, key)           # "tito" -> tiktok from now on, no question
    except Exception:
        pass
    _system_notes.append(f"user memilih {label} untuk '{heard}': {result}")
    return result


# WORKSPACE & WS_NUM are imported from route_constants.py (single source of truth shared with routes.py)
WS_GLUED = re.compile(r"\b(word'?s?|world|works?|work|wars?|wors?|keywords?|quotes|chords?|towers?|powers?|for|kurs|kursus|course|kers) ?(?:ps|p(?= ?\d)) ?(\d{1,2})\b", re.IGNORECASE)   # "word's PS2" / "Wars PS1" -> "word's ps 2"


def _ws(words: str) -> str:
    word = re.split(r"[\s-]", words)[-1]          # "ke-4" / "nomor empat" -> the number
    return str(_num(word) or word)


def _ws_route(name: str, kwargs: dict):
    return (name, kwargs) if name in TOOL_MAP else None      # workspaces exist on Linux (Hyprland) only


FORECAST_WHEN = r"(?:besok|lusa|nanti(?: sore| malam| siang| pagi)?|hari ini|sore ini|malam ini|siang ini|sekarang)"


def _forecast_when(said: str) -> str:
    return next((w for w in ("lusa", "besok", "hari ini") if w in said), "nanti")


def _read_offered():
    """"ya" right after "Mau saya bacakan?": read what was offered. None = nothing was offered (a normal "ya")."""
    if notifications.offered() is None:
        return None
    return "read_notifications", notifications.offered_reading()


def _read_unread():
    """"bacakan" a while after the question: the messages still unread. (Nothing unread: not about messages at all.)"""
    return ("read_notifications", {"messages_only": True}) if notifications.unread_summary() else None




# said alone these are questions, even when an app has the same name (the clock app is "jam")
QUESTION_WORDS = {"jam", "waktu", "tanggal", "cuaca", "berita", "hari", "jam sekarang", "sekarang jam"}


def _bare_name(cmd: str):
    """Just the name of a site or app the user often opens ("instagram", "youtube", "ig", "tik tok dan instagram"):
    open it. Only exact names and short forms: a random word ("dingin") must never open something."""
    import resolver
    if cmd in QUESTION_WORDS:
        return None                      # "jam" alone asks the time ("buka jam" still opens the clock)
    cmd = resolver.SHORT.get(cmd, cmd)
    if cmd.replace(" ", "") in sc.WEBSITES:
        return "open_website", {"site": cmd.replace(" ", "")}
    if cmd in sc.WEBSITES:
        return "open_website", {"site": cmd}
    if cmd in sc.APPS:
        return "open_application", {"name": cmd}
    if OPEN_MANY_SPLIT.search(cmd):
        parts = [resolver.SHORT.get(p.strip(), p.strip()) for p in OPEN_MANY_SPLIT.split(cmd) if p.strip()]
        if len(parts) >= 2 and all(p.replace(" ", "") in sc.WEBSITES or p in sc.APPS for p in parts):
            return "open_many", {"names": [p.replace(" ", "") if p.replace(" ", "") in sc.WEBSITES else p for p in parts]}
    if re.fullmatch(r"[a-z]{3,12}", cmd) and cmd not in resolver.NOT_NAMES:
        ranked = resolver.rank(cmd, ("site", "app"))
        # one cut-off word ("tik"): only a near-certain start of a name, nothing merely similar ("dingin")
        if ranked and ranked[0].score >= 0.93 and (len(ranked) == 1 or ranked[1].score < ranked[0].score - 0.04):
            m = ranked[0]
            return ("open_website", {"site": m.key}) if m.kind == "site" else ("open_application", {"name": m.key})
    return None


def _open_in_browser(target: str, browser: str):
    """'buka github di firefox' -> that site in that browser."""
    import resolver
    target = resolver.SHORT.get(target.strip(), target.strip())
    if target.replace(" ", "") in sc.WEBSITES:
        return "open_website", {"site": target.replace(" ", ""), "browser": browser}
    if re.fullmatch(r"[\w-]+(?:\.[\w-]+)+(?:/\S*)?", target):
        return "open_website", {"site": target, "browser": browser}
    verdict, matches = resolver.resolve(target, ("site",), sure_only=True)
    return ("open_website", {"site": matches[0].key, "browser": browser}) if verdict == "sure" else None


def _active_title() -> str:
    try:
        import window_manager
        wins = window_manager.closable_windows()
        return (wins[0]["title"] if wins else "").lower()
    except Exception:
        return ""


def _search_route(query: str):
    """'cari kepiting': YouTube when YouTube is in front (or it is music / a video), otherwise Google."""
    query = re.sub(r"\s+(?:di google|di internet|di web|dong)$", "", query.strip())
    if not query:
        return None
    if re.match(r"berita\b", query):
        return None                      # "carikan berita X" is a question about the news (get_news), not a page of results
    asks = re.match(r"(?:harga|kurs|nilai|berapa|siapa|apa|kapan|dimana|di mana|kenapa|mengapa|bagaimana|gimana)\b", query)     # ("cari harga ...": YouTube was in front, and it searched there)
    if not asks and "youtube" in _active_title() or re.match(r"(?:video|musik|klip|lagu) ", query):
        return "search_youtube", {"query": query}
    return "google_search", {"query": query}


_COMMAND_VERB = (
    r"(?:buka|tutup|pindah|pindahkan|putar|ubah|ganti|matikan|nyalakan|hidupkan|ketik|cari|setel|atur|"
    r"lagu|musik|music|video|berikutnya|selanjutnya|sebelumnya|kembali|mundur|maju|madu|laju|pause|stop|jeda|lanjut|lanjutkan|"
    r"volume|kecerahan|layar|catat|catatan|baca|bacakan)\b"
)
# a stray word before a command, or a verb taken back; never a word that changes the meaning ("jangan buka ...")
STRAY_START_RE = re.compile(rf"^(?:(?:ini|itu|lagi|langsung(?! tutup semua)|oke|ok|nah|eh|hmm|terus|trus|lalu|dan|sekarang|yuk|ayo|"
                            rf"terima kasih|makasih|makasi|thanks|matur nuwun) (?={_COMMAND_VERB})|"
                            rf"(?:gigi|biji|bidang|di bidang|pigi|bigi|digi)(?: (?:daun|dau|daw|da|dong|chord|kord))?(?: digi)? (?={_COMMAND_VERB}|apakah\b|ada\b|cek\b|berapa\b)|"
                            rf"(?:7|tujuh) (?:daun|dau|daw|da)\b ?(?={_COMMAND_VERB}|apakah\b|ada\b|cek\b|berapa\b|gak\b|nggak\b)|"
                            r"(?:buka|tutup) (?=(?:buka|tutup)\b)|(?!(?:jangan|tidak|nggak|gak|enggak|belum|bukan|kalau|kenapa)\b)\w+ (?=pindah ke ))")


# how Google really wrote these (log, Nov 2026), only where they start a sentence
HEARD_VERBS = [(re.compile(r"^(?:tindakan|tindakkan|indahkan|bindahkan|pindakan|pendakan|mindahkan)(?= )"), "pindahkan"),
               (re.compile(r"^(?:kantor|kantong|antar|hatur|tato|papan) (?=kipas\b)"), "atur "),                  # ("kantor kipas ke-5", 7 Nov; "tato/papan kipas", 8 Nov)
               (re.compile(r"^(?:jual|sebuah|buah|tubuh) (?=lampu\b)"), "ubah "),                      # ("jual lampu ke mode warna merah", then a restart from the HUD, 6 Nov)
               (re.compile(r"^(?:atur(?:[ -]atur)?|tour|tur) (?:fan|van|ven|fen|friend|pan)(?= )"), "atur kipas"),
               (re.compile(r"^shaolin(?= (?:url|link|alamat|teks|tulisan|ini|itu)\b)"), "salin"),   # (it opened shaolin.org, 6 Nov)
               (re.compile(r"^muka(?= \w)"), "buka"),
               # ("Nyolakan wifi", "Naikkan wifi", "Naikkan wafir" while the internet was down, offline Whisper, 21 Nov: not understood)
               (re.compile(r"^(?:nyolakan|nyalakkan|nyalain|naikkan|naikan|nyolain) (?=wi ?fi\b|wafir\b)"), "nyalakan "),
               (re.compile(r"(?<=^nyalakan )wafir\b"), "wifi")]


def _route(text: str):
    """(tool name, kwargs) for a simple command, or None if Gemini should handle it."""
    cmd = WS_GLUED.sub(r"\1 ps \2", _normalize(text))
    cmd = re.sub(r"\b(ws|sp)(\d{1,2})\b", r"\1 \2", cmd)                 # "sp1" -> "sp 1" (= workspace 1)
    cmd = re.sub(r"\bke-(?=\d)", "ke ", cmd)                              # "atur kipas ke-5": the number was lost, it only read the status (7 Nov)
    cmd = re.sub(r"\bke(merah|putih|biru|hijau|kuning|ungu|pink|oranye|jingga|toska)\b", r"ke \1", cmd)   # "keputih"
    cmd = re.sub(r"^(.{3,40}?)(?: \1)+$", r"\1", cmd)     # "putar lagu. putar lagu. putar lagu": said once
    cmd = re.sub(r"^(\w+(?: ke)?) \1 (?=\S)", r"\1 ", cmd)  # "buka" … "buka Firefox" heard as one sentence
    cmd = STRAY_START_RE.sub("", cmd, count=1)              # "ini pindah ke word ps2", "buka tutup fire": the last verb counts
    if cmd != "maksudnya apa" or not point_speak.can_follow_up():
        cmd = re.sub(r"^(?:(?:eh|oh) )?maksud(?:nya| saya| aku|ku)? (?=\S)", "", cmd)
    for heard, verb in HEARD_VERBS:
        cmd = heard.sub(verb, cmd)
    cmd = re.sub(r"^(?:titik|tik|ketip|ketig|ketek) (?=.+ (?:dan|lalu|terus) (?:tekan |klik )?enter$)", "ketik ", cmd)
    cmd = re.sub(r"^(?:pindah )?keluar p[s ]?(\d{1,2})$", r"pindah ke workspace \1", cmd)
    cmd = re.sub(rf"\bpindah keluar (?={WORKSPACE} )", "pindah ke ", cmd)   # "pindah keluar SP1" = "pindah ke ws 1"
    bare = _bare_name(cmd)
    if bare:
        return bare
    action = intent_router.match_fast_route(cmd, FAST_ROUTES, getattr(routes, "DOMAIN_GROUPS", None))
    if not action:
        trimmed = _TRAILING_FILLER_RE.sub("", cmd).strip()
        if trimmed != cmd and len(trimmed.split()) >= 2 and not _TRAILING_KEEP_RE.match(trimmed):
            action = intent_router.match_fast_route(trimmed, FAST_ROUTES, getattr(routes, "DOMAIN_GROUPS", None))
    if action:
        if action[0] == "close_all_apps" and re.search(r"\b(?:langsung|tanpa konfirmasi|tanpa tanya|paksa)\b", text.lower()):
            action = ("close_all_apps", {**action[1], "immediate": True})
        if action[0] in VERBATIM_ARGS:
            action = _with_original_text(text, *action)
        return action
    owned = OWNED_QUESTION_RE.fullmatch(cmd)
    if owned and owned[1] not in NOT_OWNED:
        return _route(f"{owned[1]} {owned[2]}")       # "suhunya berapa", "baterainya berapa": "suhu berapa" (follow_exam, 20 Nov: "kurang jelas")
    # out after "aku pergi" (or back a moment ago), a short sentence with a word like "kembali" in it is the user home: "saya kambali", "saya
    # kombal di", "nggak usah kembali", "tidak ku kembali" were heard for "Digidaw, saya kembali" (20-21 Nov) and got small talk
    if routes._sounds_back(cmd):
        return "arriving", {}
    try:
        import experience
        learned = experience.fast_route(cmd)
        if learned:
            return learned
    except Exception:
        pass
    return None


_TRAILING_FILLER_RE = re.compile(r"\s+(?:dan|terus|trus|lalu|tapi|atau|nih|sih|kok|kan)$")
_TRAILING_KEEP_RE = re.compile(r"^(?:ketik|ketikkan|ketikin|tulis|tuliskan|catat|catatkan|katakan|ucapkan|bilang|cari|carikan|search|telusuri|kirim|balas|ingat|ingatkan)\b")
OWNED_QUESTION_RE = re.compile(r"(\w{3,}?)nya (berapa|berapa persen|apa)")
NOT_OWNED = {"apa", "sia", "ber", "dia"}           # (no word of their own: "apanya", "siapanya")


# what the user dictates is typed / said verbatim (punctuation preserved); type_text is always lowercased ("ketik Adam" -> "adam")
VERBATIM_ARGS = {"type_text": "text", "say": "text", "write_note": "content", "send_to_agent": "instruction",
                 "obsidian_add_note": "content", "obsidian_daily_log": "content", "obsidian_add_task": "task"}
_VERBATIM_RE = re.compile(r"^(?:\W*(?:tolong|coba|mohon)\s+)?(?:"
                          r"(?:ketik|ketikkan|ketikin|kirim|kirimkan)(?:\s+(?:instruksi|perintah|pesan))?\s+ke\s+(?:terminal\s+|agen\s+)?"
                          r"(?:antigravity|anti gravity|antifravity|agy|claude(?:\s+code)?|gemini(?:\s+cli)?|codex|aider|opencode|agen)(?:\s*[:,])?|"
                          r"catatkan|catat|tulis catatan|buat catatan|bikin catatan|ketikkan|ketikin|ketik|tuliskan di sini|type|katakan|ucapkan|"
                          r"coba katakan|coba ucapkan|coba bilang|bilang|sebutkan|sebut)\s+(.+?)(?:\s+(?:dan|lalu|terus|kemudian)\s+"
                          r"(?:tekan\s+|klik\s+|pencet\s+)?enter)?[\s.!]*$", re.IGNORECASE | re.DOTALL)


def _with_original_text(text: str, name: str, kwargs: dict):
    if name in ("obsidian_add_note", "obsidian_daily_log", "obsidian_add_task"):
        return name, obsidian_notes.extract_voice_payload(text, name, kwargs)
    m = _VERBATIM_RE.match(text.strip())
    if m:
        val = m[1].strip()
        if name == "type_text":
            val = val.lower()
        kwargs = dict(kwargs, **{VERBATIM_ARGS[name]: val})
    elif name == "type_text" and isinstance(kwargs.get("text"), str):
        kwargs = dict(kwargs, text=kwargs["text"].lower())
    return name, kwargs


def _step_route(part: str):
    """Route one clause of a compound sentence: fast route, agenda page, watcher, or alarm/timer."""
    low = part.lower().strip()
    if agenda.OPEN_PAGE.fullmatch(low):
        return "open_agenda_page", {}
    if agenda.CLOSE_PAGE.fullmatch(low):
        return "close_agenda_page", {}
    watch = watchers.parse(part)
    if watch:
        return "watch_for", {"what": watch[0], "target": watch[1], "value": watch[2]}
    alarm_act = _alarm_route(part)
    if alarm_act:
        return alarm_act
    if ALARM_WORDS.search(part):
        return "_alarm_handle", {"text": part}
    return _route(part)


ONE_APP_TOOLS = {"open_application", "focus_window", "open_website", "close_application"}


def _all_can_run(steps: list) -> bool:
    """Every step is known BEFORE the first one runs: a step failing later sent the whole sentence on to Gemini, which
    did the first ones again."""
    for step in steps:
        if not step:
            return False
        name, kwargs = step
        if name == "_alarm_handle":
            said = kwargs["text"].lower()
            if not (alarms.parse_clock(said) or alarms.parse_duration(said)):      # "ingatkan aku beli susu": when?
                return False
        elif name not in TOOL_MAP:       # (a step that would have to ask first: "_ask")
            return False
    return True


def _alarm_in_compound(cmd: str) -> bool:
    """"buka vscode lalu pasang timer 25 menit": a timer AND something else, not one timer called "buka vscode lalu".
    Only with a joining word ("ingatkan aku buka laptop jam 7" is one reminder), and a reminder that comes first keeps
    everything after it as what to remember ("ingatkan aku jam 7 kirim tugas dan tutup firefox", "bangunkan aku jam 6 dan
    nyalakan lampu")."""
    parts = [p.strip() for p in re.split(COMPOUND_JOINED, cmd) if p.strip()]
    if len(parts) < 2 or re.search(r"\b(?:ingatkan|ingetin|pengingat|reminder|bangunkan|bangunin)\b", parts[0]):
        return False
    return _all_can_run([_step_route(p) for p in parts])


def _run_steps(steps: list) -> str:
    return workflow.compound(steps, TOOL_MAP, _calls_this_turn, _check_cancel, _combine, _run_steps)


def _compound(text: str) -> str | None:
    """Several simple commands in one sentence, run in order. None -> let Gemini handle the sentence."""
    norm = _normalize(text)
    if re.match(r"^(?:katakan|ucapkan|coba katakan|coba ucapkan|ketik|ketikkan|tuliskan di sini|type)\b", norm):
        splitter = re.compile(COMPOUND_JOINED)
    else:
        splitter = COMPOUND_SPLIT
    parts = [p.strip() for p in splitter.split(norm) if p.strip()]
    if len(parts) == 1:
        m_tail = re.fullmatch(
            r"(.{3,}?)\s+((?:(?:aktifkan|nyalakan|hidupkan|masuk(?: ke)?|pakai) )?mode (?:senyap|privasi|diam|jeda|hening))$",
            norm,
        )
        if m_tail:
            parts = [m_tail[1].strip(), m_tail[2].strip()]
    if len(parts) < 2:
        return None
    steps = []
    browser = BROWSER_OPEN.fullmatch(parts[0])
    if browser:
        # "buka firefox dan cari instagram": do the web steps in THAT browser (it opens by itself)
        name = browser.group(1).split()[-1]
        for part in parts[1:]:
            web = WEB_STEP.fullmatch(part)
            steps.append(("open_website", {"site": web.group(1), "browser": name}) if web else _step_route(part))
        if not any(step and step[0] == "open_website" for step in steps):
            steps.insert(0, _step_route(parts[0]))   # nothing opens in the browser, so it has to be opened: "buka firefox dan tutup notepad"
    else:
        steps = [_step_route(p) for p in parts]
    # "Buka YouTube dan cari GTA 6 full gameplay" -> search directly on YouTube instead of opening YouTube + Google search
    merged = []
    i = 0
    while i < len(steps):
        cur = steps[i]
        nxt = steps[i + 1] if i + 1 < len(steps) else None
        if (cur and cur[0] == "open_website" and cur[1].get("site") == "youtube"
                and nxt and nxt[0] in ("google_search", "search_youtube") and nxt[1].get("query")):
            yt_args = {"query": nxt[1]["query"]}
            if cur[1].get("browser"):
                yt_args["browser"] = cur[1]["browser"]
            merged.append(("search_youtube", yt_args))
            i += 2
            continue
        if merged and cur and merged[-1] == cur:
            # Self-corrected phrase ("putar lanjutkan musik", "tutup matikan musik"): run once, not twice
            i += 1
            continue
        merged.append(cur)
        i += 1
    steps = merged
    if any(step and step[0] == "point_and_speak" for step in steps):
        return "Ucapkan perintah untuk objek yang ditunjuk secara terpisah agar sasarannya jelas."
    if not _all_can_run(steps):
        return None
    said = _run_steps(steps)
    _system_notes.append(f"perintah '{text}' dijalankan bertahap: {said}")
    del _system_notes[:-6]
    return said


ALARM_WORDS = re.compile(r"\b(?:timer|alarm|ingatkan|ingetin|pengingat|reminder|bangunkan|bangunin|weker|hitung mundur)\b")
ALARM_STOP = re.compile(r"(?:oke |ok |iya |ya )?(?:stop|setop|matikan|hentikan|cukup|sudah|udah|diam|berhenti|oke|ok|sip)"
                        r"(?: (?:alarm|alarmnya|timer|timernya|pengingat|pengingatnya|remindernya|semua|semuanya|bunyinya|dulu|ya|saja|aja|deh|sudah bangun))?(?: sudah bangun)?")
ALARM_SNOOZE = re.compile(r"(?:tunda|snooze|nanti dulu|nanti lagi|sebentar lagi|lima menit lagi|5 menit lagi)"
                          r"(?: alarm(?:nya)?)?(?: (?:selama |untuk )?(\d+|lima|sepuluh|lima belas) menit)?(?: lagi)?")


EXTEND_TIMER = re.compile(rf"(?:timer(?:nya)? )?(?:tambah|tambahkan|perpanjang|perpanjangkan)(?: waktu)?(?: timer(?:nya)?)?(?: (?:lagi|sebanyak))? (\d+|{'|'.join(NUMBER_WORDS)}) (detik|menit|jam)(?: lagi)?"
                          r"(?: (?:ke|di|untuk|buat|pada) timer(?:nya)?)?")      # ("tambah 5 menit ke timer" set a new timer called "tambah ke", 20 Nov)


def _alarm_route(cmd: str):
    if alarms.is_ringing():
        if ALARM_SNOOZE.fullmatch(cmd):
            m = ALARM_SNOOZE.fullmatch(cmd)
            return "snooze_alarm", {"minutes": _num(m[1]) or config.ALARM_SNOOZE_MINUTES} if m[1] else {}
        if ALARM_STOP.fullmatch(cmd):
            return "stop_alarm", {}
    more = EXTEND_TIMER.fullmatch(cmd)
    if more:
        return "extend_timer", {"minutes": _num(more[1]) * {"detik": 1 / 60, "menit": 1, "jam": 60}[more[2]]}
    if not ALARM_WORDS.search(cmd):
        if re.fullmatch(r"(?:berapa (?:lama|menit)|masih berapa(?: lama| menit)?|tinggal berapa(?: lama| menit)?) lagi", cmd):
            return "list_timers", {}
        return None
    if re.search(r"\b(?:sisa|tinggal|masih berapa|berapa menit lagi|jam berapa)\b", cmd) and not re.search(r"\b(?:setel|set|pasang|atur|buat|bikin)\b", cmd):
        return "list_timers", {}
    m = re.fullmatch(r"(?:batalkan|batalin|hapus|matikan|hentikan|cancel|stop) (?:semua )?(timer|alarm|pengingat|reminder)(?:nya)?(?: (.+))?", cmd)
    if m:
        kw = (f"{m[1]} {m[2]}" if m[2] and re.match(r"^(?:dan|serta|sama|atau|,)\b", m[2]) else m[2]) or ("semua" if "semua" in cmd else m[1])
        if "semua" in cmd and "semua" not in kw:
            kw = f"semua {kw}"
        return "cancel_timers", {"keyword": kw}
    if re.search(r"\b(?:apa saja|daftar|sisa waktu|berapa lama lagi|ada (?:timer|alarm)|kapan)\b", cmd) or \
            re.fullmatch(r"(?:(?:cek|lihat|status|tampilkan) )?(?:timer|alarm|pengingat)(?:nya| saya| ku)?", cmd):
        return "list_timers", {}
    return None


_pending_alarm: dict = {}


# "balas oke saya otw" (to the chat just heard about), "balas ke Rina bilang …", "kirim WhatsApp ke Budi isinya …":
# matched on the original text, so the message keeps its own capitals and punctuation
_REPLY_SEP = r"(?:\s+(?:isinya|bilang|bahwa|katakan)\b|\s*[:,])\s*"
REPLY_TO_RE = re.compile(r"^\s*(?:tolong\s+|coba\s+)?(?:balas|bales|balasin|balaskan)(?:lah)?(?:\s+(?:pesan|chat|wa)(?:nya)?)?"
                         r"\s+(?:ke|kepada|untuk|buat)\s+(?P<to>[^:,]{2,40}?)" + _REPLY_SEP + r"(?P<text>\S.*?)\s*$", re.I)
SEND_TO_RE = re.compile(r"^\s*(?:tolong\s+|coba\s+)?(?:kirim|kirimkan|kirimin)(?:\s+pesan)?\s+(?:wa|whatsapp|pesan wa|"
                        r"pesan whatsapp|pesan)\s+(?:ke|kepada|untuk|buat)\s+(?P<to>[^:,]{2,40}?)" + _REPLY_SEP +
                        r"(?P<text>\S.*?)\s*$", re.I)
REPLY_RE = re.compile(r"^\s*(?:tolong\s+|coba\s+)?(?:balas|bales|balasin|balaskan)(?:lah)?(?:\s+(?:pesan|chat|wa)(?:nya)?|"
                      r"\s+dia)?(?:\s+(?:isinya|bilang|bahwa|dengan))?\s*[:,]?\s+(?P<text>\S.*?)\s*$", re.I)


# "jawab oke", "bilang ke dia nanti saya telepon", "berikan jawaban oke": also a reply, but only right after a message
# was announced or read out (otherwise "jawab pertanyaan ini" is meant for Digidaw)
ANSWER_RE = re.compile(r"^\s*(?:tolong\s+|coba\s+)?(?:(?:jawab|jawabin|jawablah|jawabkan)(?:\s+(?:pesan|chat)(?:nya)?)?"
                       r"(?:\s+(?:ke\s+)?dia)?|(?:bilang|bilangin|sampaikan|katakan)\s+(?:ke|kepada|sama)\s+(?:dia|nya)|"
                       r"(?:berikan|beri|kasih|kirim|kirimkan)\s+(?:jawaban|balasan)(?:\s+(?:ke|kepada)\s+dia)?)"
                       r"(?:\s+(?:isinya|bilang|bahwa|kalau|dengan))?\s*[:,]?\s+(?P<text>\S.*?)\s*$", re.I)
# "bilang ke Rina kalau saya telat", "sampaikan ke Budi: oke"
TELL_RE = re.compile(r"^\s*(?:tolong\s+|coba\s+)?(?:bilang|bilangin|sampaikan|kabari|kabarin|kasih tahu|beri tahu|beritahu)"
                     r"\s+(?:ke|kepada|sama)\s+(?!(?:dia|saya|aku|gue)\b)(?P<to>[^:,]{2,40}?)"
                     r"(?:\s+(?:kalau|bahwa|isinya)\b\s*|\s*[:,]\s*)(?P<text>\S.*?)\s*$", re.I)
# what "balas pesan" leaves as its text when there is none: the words that name the message itself
NO_MESSAGE_RE = re.compile(r"(?:(?:pesan|chat|wa|whatsapp|balasan|jawaban)(?:nya)?|dia|nya|ke dia|lagi|sekarang|dong|ya)", re.I)
# "kirim lagi", "kirim ulang pesannya": the message just sent, once more (asks "yakin?" like any other)
SEND_AGAIN_RE = re.compile(r"(?:tolong |coba )?(?:kirim|kirimkan|kirimin)(?: (?:ulang|lagi|sekali lagi))(?: (?:pesan|chat)(?:nya)?| yang tadi)?(?: dong| ya)?")
# "kirim pesan ke bisnis rar": no "isinya" between the name and the message — split at a chat name Digidaw knows
SEND_LOOSE_RE = re.compile(r"^\s*(?:tolong\s+|coba\s+)?(?:kirim|kirimkan|kirimin)(?:\s+(?:pesan|chat))?(?:\s+(?:wa|whatsapp))?"
                           r"\s+(?:ke|kepada|untuk|buat)\s+(?P<rest>\S.*?)[\s.!?]*$", re.I)
# "kirim pesan WhatsApp" / "balas pesannya" with nothing else: Digidaw asks for what is missing
COMPOSE_RE = re.compile(r"(?:kirim|kirimkan|kirimin|bikin|buat|tulis) (?:pesan |chat )?(?:wa|whatsapp)|"
                        r"(?:kirim|kirimkan|kirimin) (?:pesan|chat)|(?:balas|bales|balasin|balaskan|jawab)(?: (?:pesan|chat)(?:nya)?| dia)?")


def _reply_route(text: str):
    """(to, message) for a spoken reply to a chat, or None."""
    for pattern in (REPLY_TO_RE, SEND_TO_RE, TELL_RE, REPLY_RE, ANSWER_RE):
        m = pattern.match(text)
        if m:
            to = (m.groupdict().get("to") or "").strip()
            message = m["text"].strip().rstrip(".")
            if pattern is REPLY_RE and re.match(r"(?:email|surel|komentar|chat ini|pesan ini|ke\b)", message, re.I):
                return None              # "balas email …": not a WhatsApp reply
            if pattern is ANSWER_RE and not notifications.last_chat(max_age=10 * 60):
                return None              # no message just came in: "jawab …" is for Digidaw itself
            if NO_MESSAGE_RE.fullmatch(message):
                return None              # "balas pesan": nothing to send yet (11 Nov 15:56 it sent the word "pesan"); compose asks for it
            return to, message
    m = SEND_LOOSE_RE.match(text)
    if m:
        rest = m["rest"].strip()
        for name in sorted(notifications.known_chats(), key=len, reverse=True):
            if rest.lower().startswith(name.lower() + " ") and len(rest) > len(name) + 1:
                return name, rest[len(name):].strip(" ,:")
    return None


def _plainly_a_command(text: str) -> bool:
    if not re.match(rf"(?:tolong |coba )?{_COMMAND_VERB}", _normalize(text)):
        return False
    action = _route(text)
    return bool(action) and action[0] != "_ask"


# "kirim whatsapp bisnis ke Rina: oke", "balas lewat wa bisnis oke saya datang": which of the two WhatsApps. Only before the message's
# own words start ("isinya whatsapp bisnis saya aktif" is text), and "kirim pesan ke Bisnis" is a chat called that.
BUSINESS_WA_RE = re.compile(r"(?:\s+(?P<by>lewat|pakai|via|dari|di|ke))?\s+(?:wa|whatsapp|whats app)[ -](?:bisnis|business)\b", re.IGNORECASE)
MESSAGE_START_RE = re.compile(r"\s*(?:tolong\s+|coba\s+)?(?:(?P<send>kirim|kirimkan|kirimin)|balas|bales|balasin|balaskan|jawab|jawabin|"
                              r"bilang|bilangin|sampaikan)\b", re.IGNORECASE)
MESSAGE_WORDS_RE = re.compile(r"\b(?:isinya|bilang|bahwa|kalau)\b|[:,]", re.IGNORECASE)


def _message_account(text: str) -> tuple[str, str]:
    """("bisnis", the sentence without that said), or ("", the sentence)."""
    start = MESSAGE_START_RE.match(text)
    if not start:
        return "", text
    words = MESSAGE_WORDS_RE.search(text, start.end())
    said = BUSINESS_WA_RE.search(text, start.end(), words.start() if words else len(text))
    if not said:
        return "", text
    # "kirim whatsapp bisnis ke Rina" is "kirim whatsapp ke Rina", "kirim pesan lewat wa bisnis ke Rina" is "kirim pesan ke Rina"
    keep = " whatsapp" if start["send"] and not said["by"] else ""
    return whatsapp.BUSINESS, f"{text[:said.start()]}{keep}{text[said.end():]}"


def _message_route(text: str) -> str | None:
    """Messages by voice: a reply / "bilang ke Rina kalau …" (asks "yakin?" before anything is sent), or a message
    built up step by step when a part is missing ("Ke siapa?", "Pesannya apa?")."""
    account, text = _message_account(text)
    if whatsapp.composing():
        # a new request isn't the message's text: "kirim pesan ke Adam" … "kirim pesan ke Bisnis" starts over, "buka terminal" is just that
        if not (SEND_LOOSE_RE.match(text) or COMPOSE_RE.fullmatch(_normalize(text)) or _plainly_a_command(text)):
            return _combine([whatsapp.compose_answer(text)])
        whatsapp.stop_composing()
    reply_to = _reply_route(text)
    if reply_to:
        return _combine([str(TOOL_MAP["reply_message"](text=reply_to[1], to=reply_to[0], **({"account": account} if account else {})))])
    cmd = _normalize(text)
    if SEND_AGAIN_RE.fullmatch(cmd):
        sent = whatsapp.last_sent()
        if not sent:
            return _combine([f"Belum ada pesan yang barusan saya kirim, {T}. Ke siapa, dan isinya apa?"])
        return _combine([str(TOOL_MAP["reply_message"](text=sent["text"], to=sent["name"], **({"account": sent["account"]} if sent["account"] else {})))])
    if COMPOSE_RE.fullmatch(cmd):
        last = notifications.last_chat(max_age=10 * 60) if cmd.startswith(("balas", "bales", "jawab")) else None
        if cmd.startswith(("balas", "bales", "jawab")) and not last:
            return None
        return whatsapp.compose(last["name"] if last else "", account)
    m = SEND_LOOSE_RE.match(text)
    if m and len(m["rest"].split()) <= 3 and not re.search(r"\b(?:workspace|ws|layar|monitor|desktop)\b", m["rest"], re.I):
        return whatsapp.compose(m["rest"].strip(), account)        # "kirim pesan ke Bisnis": the text is still missing
    return None


# "lagi", "dikit lagi", "sekali lagi": the last adjustment once more (volume, lamp, screen, next song)
_last_fast: dict = {"tool": "", "kwargs": {}, "at": 0.0}
REPEAT_SECONDS = 90
REPEATABLE = {"volume_up", "volume_down", "lamp_brightness", "media_control", "navigate"}


def _repeat_last(said: str):
    """The last fast command again ("lagi"), a little less of it ("dikit lagi": half the step), or None when there
    is nothing sensible to repeat (then the AI hears "lagi" as it is)."""
    tool, kwargs = _last_fast["tool"], dict(_last_fast["kwargs"])
    if time.time() - _last_fast["at"] > REPEAT_SECONDS or tool not in REPEATABLE:
        return None
    if tool == "lamp_brightness" and not kwargs.get("relative"):
        return None                      # "lampu 50%" again changes nothing
    if tool == "media_control" and kwargs.get("action") not in ("next", "previous", "skip_ad"):
        return None
    if tool == "navigate" and kwargs.get("action") not in ("scroll_down", "scroll_up", "next_tab", "previous_tab"):
        return None
    if re.search(r"\b(?:dikit|sedikit)\b", said):
        for key in ("amount", "percent", "times"):
            if isinstance(kwargs.get(key), (int, float)):
                kwargs[key] = int(kwargs[key] / 2) or (1 if kwargs[key] > 0 else -1)
    return tool, kwargs


def fast_route(text: str) -> str | None:
    """Run a simple command locally. Returns the reply, or None if Gemini should handle it."""
    sc._last_command.update(text=text, at=time.time())
    root = sysadmin.SUDO_SAID_RE.fullmatch(text.strip())
    if root:                                     # (before _normalize: a typed command keeps its capitals and dots)
        return _combine([str(TOOL_MAP["run_as_root"](command=root[1]))])
    message = _message_route(text)               # "balas oke saya otw", "kirim pesan ke Bisnis" … (always "yakin?")
    if message:
        return message
    watch = watchers.parse(text)                 # "kabari saya kalau …" (before the alarms: "ingatkan saya kalau …")
    if watch:
        return _combine([str(TOOL_MAP["watch_for"](*watch))])
    # An explicit Obsidian deadline belongs to a Markdown checkbox, not to an agenda event or alarm.
    if re.search(r"\b(?:obsidian|tugas|target|fokus harian|checklist)\b", text, re.I):
        task_action = _route(text)
        if task_action and task_action[0] in {"obsidian_add_task", "obsidian_list_tasks", "obsidian_complete_task",
                                             "obsidian_reschedule_task", "open_obsidian_tasks", "close_obsidian_tasks"}:
            name, kwargs = task_action
            _last_fast.update(tool="", kwargs={}, at=0.0)
            return _combine([str(TOOL_MAP[name](**kwargs))])
    if not alarms.is_ringing():
        try:
            reply = agenda.handle(text)          # dated events ("ulang tahun ibu tanggal 20 Oktober") before alarms
        except Exception as e:
            console.print(f"[dim red]  \\[agenda] {escape(str(e)[:100])}[/dim red]")
            reply = None
        if reply:
            _calls_this_turn.append(("agenda", {}, reply))
            return _combine([reply])
    cmd_alarm = _normalize(text)
    action = _alarm_route(cmd_alarm)
    if action:
        name, kwargs = action
        return _combine([str(TOOL_MAP[name](**kwargs))])
    pending = _pending_alarm.get("text")
    if pending and time.time() - _pending_alarm["at"] < 25 and not ALARM_WORDS.search(cmd_alarm):
        _pending_alarm.clear()
        joined = f"{pending} {'jam ' if re.match(r'^[0-9a-z]+(?:[.:][0-9]{2})?(?: (?:pagi|siang|sore|malam))?$', cmd_alarm) and not re.search(r'menit|detik', cmd_alarm) else ''}{text}"
        reply = alarms.handle(re.sub(r"\bjam\s+jam\b", "jam", joined))
        if reply:
            return _combine([reply])
    asked = getattr(window_manager, "workspace_asked", lambda: None)()
    answer = asked and re.fullmatch(rf"(?:(?:ke|di) )?(?:{WORKSPACE} )?({WS_NUM})", cmd_alarm)
    if answer:                                   # "Ke workspace berapa?" … "tiga"
        window_manager._asked.clear()
        return _combine([str(TOOL_MAP["move_to_workspace"](workspace=_ws(answer[1]), name=asked["name"], follow=asked["follow"]))])
    device = pc_control.bluetooth_answer(cmd_alarm)
    if device:                                   # "Disambungkan ke yang mana?" … "realme Boots" (= realme Buds Air8)
        return _combine([str(TOOL_MAP["bluetooth"](action="connect", device=device))])
    if ALARM_WORDS.search(cmd_alarm) and not _alarm_in_compound(cmd_alarm):
        reply = alarms.handle(text)
        if reply:
            return _combine([reply])
        if re.fullmatch(r"(?:set|setel|pasang|atur|buat|bikin)?\s*(?:alarm|timer|pengingat)(?: (?:jam|pukul|untuk))?", cmd_alarm):
            _pending_alarm.update(text=re.sub(r"\s+(?:jam|pukul|untuk)$", "", cmd_alarm), at=time.time())
            kind = "Timer berapa lama" if "timer" in cmd_alarm else "Jam berapa"
            return f"{kind}, {T}?"
    compound = _compound(text)
    if compound:
        return compound
    action = _route(text)
    if action:
        name, kwargs = action
        if name in ONE_APP_TOOLS and len(re.split(COMPOUND_JOINED, cmd_alarm)) > 1:
            return None                          # "buka discord lalu ingatkan aku rapat" opened Discord and dropped the rest: the AI gets all of it
        if name == "_ask":                       # a name heard only half-right: "Maksudnya buka TikTok?"
            return _ask_pick(kwargs)
        if name == "read_notifications":
            notifications.clear_offer()          # answered: another "ya" is about something else, unless this reply asks again
        result = str(TOOL_MAP[name](**kwargs))
        if name == "point_and_speak":
            # Do not repeat a pointer action or forward captured labels in Gemini system notes.
            _last_fast.update(tool="", kwargs={}, at=0.0)
            return _combine([result])
        if name != "_repeat":
            _last_fast.update(tool=name, kwargs=dict(kwargs), at=time.time())
        _system_notes.append(f"perintah '{text}' langsung dijalankan: {result}")
        del _system_notes[:-6]
        return _combine([result])
    return None


def ask_gemini(prompt: str) -> str:
    """Backwards-compatible plain question helper."""
    return ask_agent(prompt) or (
        "I heard your request, Sir, but my neural core is offline. Local system commands remain operational."
    )


# ───────────────────────── local fallback router ─────────────────────────

def local_route(text: str) -> str:
    """Keyword-based command handling used when Gemini is unavailable (no key / offline)."""
    cmd = text.lower().strip()

    def has(*keys):
        return any(k in cmd for k in keys)

    # Notes: "buka notepad dan catat ...", "catat berikut: ..."
    m = re.search(r"(?:catat(?:kan)?|tulis(?:kan)?(?: catatan)?)\s*(?:berikut|ini|bahwa)?\s*:?\s*(.+)", text, re.I)
    if m and m.group(1).strip():
        return sc.write_note(m.group(1).strip())

    # Protocols
    m = re.search(r"(?:protokol|protocol|mode)\s+(.+)|(.+?)\s+protocol$", cmd)
    if m and protocols._resolve(m.group(1) or m.group(2), protocols.load()):
        return protocols.run_protocol(m.group(1) or m.group(2))

    # Recycle bin / storage cleanup
    if has("penyimpanan", "storage", "disk", "ssd") and has("bersih", "hapus", "kosong", "clean"):
        return sc.system_cleanup("all")
    if has("aur", "yay", "paru") and has("bersih", "hapus", "buang") and has("cache", "bekas", "sisa"):
        return sc.system_cleanup("aur")
    if has("recycle bin", "tempat sampah", "sampah") and has("kosong", "hapus", "bersih", "empty"):
        return sc.empty_recycle_bin()
    if has("file temp", "file sementara", "bersihkan temp"):
        return sc.clean_temp_files()

    # Power
    if has("batalkan shutdown", "batal shutdown", "cancel shutdown", "batalkan restart"):
        return sc.cancel_shutdown()
    if has("matikan komputer", "matikan laptop", "shutdown komputer", "shutdown pc", "shut down"):
        return sc.shutdown_pc()
    if has("restart", "mulai ulang"):
        return sc.restart_pc()
    if has("sleep", "tidurkan"):
        return sc.sleep_pc()
    if has("kunci komputer", "kunci pc", "lock pc", "lock workstation", "kunci layar", "kunci laptop"):
        return sc.lock_workstation()

    # Diagnostics / info
    if has("analisis sistem", "analisa sistem", "analisis seluruh sistem"):
        return antigravity_analysis.analisis_sistem()
    if has("suhu gpu", "suhu rtx", "suhu vga"):
        return sc.get_temperature("gpu")
    if has("suhu cpu", "suhu prosesor"):
        return sc.get_temperature("cpu")
    if has("suhu laptop", "suhu komputer", "laptop panas", "laptop kepanasan"):
        return sc.get_temperature()
    if has("gpu", "vram", "rtx") and not has("status", "diagnostik", "cek sistem"):
        return sc.get_gpu()
    if has("baterai", "battery", "batre") and not has("status", "diagnostik", "cek sistem", "cpu", "ram"):
        return sc.get_battery()
    if has("status", "diagnostik", "diagnostic", "cek sistem", "baterai", "battery"):
        return sc.get_system_status()
    if has("cpu"):
        return sc.get_cpu()
    if has("ram"):
        return sc.get_ram()
    if has("jam berapa", "pukul berapa", "what time"):
        return sc.get_time()
    if has("tanggal berapa", "hari apa", "what date"):
        return sc.get_date()
    if has("cuaca", "weather"):
        m = re.search(r"(?:cuaca|weather)\s+(?:di\s+|in\s+)?(.+)", cmd)
        return sc.get_weather(m.group(1) if m else "")
    if has("screenshot", "tangkap layar"):
        return sc.take_screenshot()
    if has("berita", "news"):
        return ai_skills.get_news()

    # Timer / alarm / reminder: understood locally, also offline
    reply = alarms.handle(text)
    if reply:
        return reply

    # Volume
    m = re.search(r"volume\s+(?:ke\s+)?(\d{1,3})", cmd)
    if m:
        return sc.set_volume(int(m.group(1)))
    if has("volume naik", "volume up", "besarkan suara", "keraskan", "tambah volume"):
        return sc.volume_up()
    if has("volume turun", "volume down", "kecilkan suara", "pelankan", "kurangi volume"):
        return sc.volume_down()
    if has("mute", "bisu", "matikan suara", "unmute"):
        return sc.volume_mute()
    m = re.search(r"(?:kecerahan|brightness)\s+(?:ke\s+)?(\d{1,3})", cmd)
    if m:
        return sc.set_brightness(int(m.group(1)))

    # Media: explicit pause / resume / skip before "putar <judul>"
    if re.fullmatch(r"(?:tolong\s+)?(?:pause|paus|jeda|jeda dulu|stop|stop musik|stop lagu|hentikan(?: musik| lagu| video)?|berhenti)", cmd):
        return media.media_control("pause")
    if re.fullmatch(r"(?:tolong\s+)?(?:play|putar|putar lagi|lanjut|lanjutkan|resume|lanjutkan (?:musik|lagu|video))", cmd):
        return media.media_control("play")
    if has("lagu selanjutnya", "next track", "skip lagu", "lagu berikutnya", "video berikutnya"):
        return media.media_control("next")
    if has("lagu sebelumnya", "previous track", "video sebelumnya"):
        return media.media_control("previous")
    if has("lagu apa ini", "judul lagu", "sedang diputar", "now playing"):
        return media.now_playing()

    # YouTube / music: "putar lagu X", "play X di youtube", "putar playlist X"
    m = re.search(r"\b(?:putar(?:kan)?|play|setel|mainkan)\s+(playlist\s+|lagu-lagu\s+)?(?:lagu\s+|video\s+|musik\s+)?(.+?)(?:\s+(?:di|on)\s+youtube)?$", cmd)
    if m and not has("spotify") and m.group(2) not in ("musik", "lagu", "lagi"):
        return media.play_youtube(m.group(2), mix=bool(m.group(1)))
    m = re.search(r"(?:cari di youtube|search youtube)\s+(.+)", cmd)
    if m:
        return sc.search_youtube(m.group(1))

    # Windows
    m = re.search(r"(?:pindah ke|beralih ke|switch to|fokus ke)\s+(.+)", cmd)
    if m:
        return window_manager.focus_window(m.group(1))

    # Close app
    m = re.search(r"(?:paksa tutup|force close)\s+(?:aplikasi\s+)?(.+)", cmd)
    if m:
        return sc.close_application(m.group(1), force=True)
    m = re.search(r"(?:tutup|close|matikan)\s+(?:aplikasi\s+)?(.+)", cmd)
    if m:
        return sc.close_application(m.group(1))

    # Folders
    m = re.search(r"(?:buka|open)\s+folder\s+(.+)", cmd)
    if m:
        return sc.open_folder(m.group(1))

    # Launch app / website
    m = re.search(r"(?:buka|open|jalankan|launch)\s+(.+)", cmd)
    if m:
        return sc.open_app_or_web(m.group(1))

    # Web search
    m = re.search(r"(?:cari|search|googling)\s+(.+)", cmd)
    if m:
        return sc.google_search(m.group(1))

    if memory.all_facts() and has("ingat apa", "apa yang kamu ingat"):
        return memory.as_text()
    m = re.search(r"(?:ingat(?:lah)? bahwa|remember that)\s+(.+)", cmd)
    if m:
        return memory.add(m.group(1))

    return (f"Maaf {T}, otak AI saya sedang offline sehingga saya belum memahami perintah itu. "
            f"Perintah sistem dasar tetap bisa digunakan.")


# ───────────────────────────── entry point ─────────────────────────────

# restarting Digidaw itself (a bare "restart" stays "restart the laptop?", which asks for confirmation)
RESTART_SELF_RE = re.compile(r"(?:tolong |coba )?(?:restart|mulai ulang|muat ulang|reboot|reload)"
                             r" (?:digidaw|dirimu|diri ?mu|diri sendiri|dirimu sendiri|kamu|sistem digidaw|aplikasi digidaw|"
                             r"asisten|program digidaw)(?: sekarang| dulu| dong| ya)?")
_restart_requested = False


def consume_restart() -> bool:
    """True once after "restart Digidaw" was said (core then restarts instead of shutting down)."""
    global _restart_requested
    flag, _restart_requested = _restart_requested, False
    return flag


def _is_exit(cmd: str) -> bool:
    cleaned = re.sub(r"[^\w\s]", "", cmd).replace("digidaw", "").strip()
    return cleaned in EXIT_PHRASES


WAKE_PREFIX_RE = re.compile(r"^\s*(?:(?:hei|hai|halo|oke|ok|hey)\s+)?(?:digidaw|digi daw|didaw|digidau)\b[\s,.!?]*",
                            re.IGNORECASE)


def process_command(text: str) -> tuple[str, bool]:
    """
    Process incoming user text / speech.
    Returns: (response_text, should_exit)
    """
    global _brain_used, _current_command, _understood_as
    with _state_lock:
        _current_command = next(_command_ids)
        _command_local.id = _current_command
        _command_local.user_text = text
        _command_local.only_words = False
        _command_local.private_result = False
        _tools_used.clear()
        _calls_this_turn.clear()
    _understood_as = ""
    mind.begin_turn()
    undo.begin_turn()
    _brain_used = ""
    _settle_lesson()
    text = WAKE_PREFIX_RE.sub("", text, count=1).strip() or text     # "Digidaw, buka Firefox." from the phone
    fixed = text if DICTATION_RE.match(text) else habits.apply_aliases(text)
    if not DICTATION_RE.match(text) and WS_GLUED.search(fixed):
        fixed = WS_GLUED.sub(r"workspace \2", fixed)
    if fixed != text:
        console.print(f"[dim]  ↪ dikoreksi: {escape(fixed)}[/dim]")
    said = fixed
    learned = "" if DICTATION_RE.match(text) or safety.has_pending() or whatsapp.composing() or _route(fixed) else experience.meant(fixed)
    if learned:
        console.print(f"[dim]  ↪ dipelajari dari koreksi: \"{escape(fixed)}\" = {escape(learned)}[/dim]")
        fixed = learned
    reply = _correction(fixed)
    should_exit = False
    if reply is None:
        reply, should_exit = _process_command(fixed)
    if _command_local.id in _cancelled:
        return "", False                 # timed out: its late answer and actions must not land in the next command
    if any(t in ("obsidian_list_tasks", "obsidian_add_task", "obsidian_complete_task", "obsidian_reschedule_task")
           for t in _tools_used):
        point_speak.end_followup()
        _command_local.private_result = True
    if "point_and_speak" in _tools_used or _command_local.private_result:
        # Skip retry learning, diagnostics and persona rewrites of literal screen text.
        _last_action.clear()
        _puzzle.clear()
        return reply, should_exit
    if _calls_this_turn:
        _last_action.update(text=fixed, calls=list(_calls_this_turn), at=time.time())
        for tool, args, _ in _calls_this_turn:
            if tool in ("open_application", "close_application") and args.get("name"):
                _recent_app.update({"opened" if tool == "open_application" else "closed": args["name"], "at": time.time()})
        if _brain_used == "gemini" and len(_calls_this_turn) == 1 and not habits.FAILED_RESULT.search(_calls_this_turn[0][2]):
            _lesson.update(text=fixed, tool=_calls_this_turn[0][0], args=_calls_this_turn[0][1], at=time.time())
    _learn_from_retry(said, reply)
    try:
        self_health.note_command_outcome(fixed, list(_calls_this_turn), reply or "")
        workflow.note_result(text, fixed, list(_calls_this_turn), reply)
    except Exception:
        pass
    if _job_stopped_now:
        _job_stopped_now.clear()
        reply = f"Tugas tadi saya hentikan. {reply}"
    if reply and not should_exit:
        point_speak.end_followup()
        _remember_turn(_understood_as or fixed, reply)
        if _brain_used:
            console.print(f"[dim]   🧠 {'lokal · ' + config.LOCAL_MODEL if _brain_used == 'local' else _brain_used}[/dim]")
    if not reply:
        return reply, should_exit
    ran = [(tool, args) for tool, args, _ in _calls_this_turn]
    extra = mind.after_command(ran, reply) if ran and not should_exit and not any(tool in NO_OFFER_AFTER for tool, _ in ran) else ""
    try:        # "seperti biasa": said once a day about what the user does at this hour on most days (not when an offer after it already says so)
        if not extra and len(_calls_this_turn) == 1 and ran[0][0] in USUAL_TOOLS \
                and not habits.FAILED_RESULT.search(_calls_this_turn[0][2]) and mind.usual_today(*ran[0]):
            persona.expect(usual=True)
    except Exception:
        pass
    if any(tool in READ_OUT_TOOLS for tool, _ in ran):
        # someone else's words (a message, a note) are read as written ("Dari Rina: saya otw, kamu di mana?" became "aku otw, Tuan di mana?");
        # only Digidaw's own words around them are put in its way of speaking (persona._pronouns leaves what follows "Dari Rina: " alone)
        spoken = persona._pronouns(fix_title(reply))
    else:
        spoken = persona.speak(fix_title(reply))
    if extra:
        # Avoid repeating the user's title in both halves ("Oke, kipas 5 persen, Tuan. Lampunya ... biasa, Tuan?")
        if re.search(rf"\b{re.escape(T)}\b", extra) and re.search(rf"\b{re.escape(T)}\b", spoken):
            trimmed = persona.strip_title(spoken).strip()
            if trimmed:
                spoken = trimmed[:1].upper() + trimmed[1:]
        spoken = f"{spoken} {extra}"
    return spoken, should_exit


USUAL_TOOLS = ("lamp_color", "lamp_scene", "fan_speed", "open_application")
READ_OUT_TOOLS = {"read_notifications", "read_last_note", "list_notes", "read_text_file", "get_clipboard", "get_selected_text", "copy_screen_text",
                  "clipboard_history"}
NO_OFFER_AFTER = ("undo_last", "never_mind", "stop_automatic", "learned_routines", "learned_habits", "leaving", "arriving", "go_to_sleep", "shutdown_pc",
                  "restart_pc", "sleep_pc", "lock_workstation", "run_protocol")


# What a misheard sentence may have been, instead of "kurang jelas": "pelatih panggilan" and "padi panggilan" were both
# "latih panggilan" (6 Nov). Each has a fast route (tests/test_router.py). Of the 27 real sentences answered "kurang jelas" up
# to then, NEAR_SCORE offers something for only the 3 that really were one of these; asked first, so a wrong guess costs a "tidak".
NEAR_PHRASES = ("latih panggilan", "salin url ini", "salin link ini", "buka terminal", "tutup terminal", "buka firefox", "tutup firefox",
                "buka discord", "tutup discord", "buka whatsapp", "tutup whatsapp", "putar musik", "tutup musik", "lanjutkan musik",
                "lagu berikutnya", "ganti lagu", "naikkan volume", "turunkan volume", "nyalakan lampu", "matikan lampu", "jam berapa",
                "cuaca hari ini", "baca pesan", "cek pesan", "buka skrip", "update sistem", "update aur", "cek update", "sisa baterai",
                "daftar timer", "batalkan timer", "kunci layar", "ambil screenshot", "rangkuman hari ini", "laporan kinerja",
                "port apa saja yang terbuka", "jelaskan error ini", "salin teks di layar", "riwayat clipboard", "buka sistem", "tutup sistem",
                "mode jangan ganggu", "matikan layar", "hidupkan layar")
NEAR_SCORE = 0.75


def _near_phrase(text: str) -> str:
    said = _normalize(text)
    if len(said) < 6:
        return ""
    score, phrase = max((difflib.SequenceMatcher(None, said, p).ratio(), p) for p in NEAR_PHRASES)
    return phrase if score >= NEAR_SCORE else ""


def _run_near(phrase: str) -> str:
    return run_phrase(phrase) or f"Itu belum bisa saya jalankan, {T}."


def run_phrase(phrase: str) -> str | None:
    """A step of a routine: the words, understood the way a spoken command is, without any AI. None: nothing to do now (what it
    closes isn't open, or Digidaw would have to ask which one is meant)."""
    reply = fast_route(habits.apply_aliases(phrase))
    if _pending_pick:
        _pending_pick.clear()
        return None
    return reply


_puzzle: dict = {}          # the sentence Digidaw just didn't understand: what the user says next may be what it meant
PUZZLE_SECONDS = 45
NOT_UNDERSTOOD_RE = re.compile(r"kurang jelas|kurang paham|tidak paham|maksudnya (?:apa|gimana|bagaimana)|bisa diulang|belum saya tangkap|belum aku tangkap|"
                               r"belum jelas|kurang tertangkap|belum tertangkap|salah dengar|belum (?:aku |saya )?(?:menangkap|mengerti|paham)", re.IGNORECASE)


def _learn_from_retry(said: str, reply: str):
    """"putuskan blue" got "Maaf, kurang jelas"; nine seconds later "putuskan bluetooth" worked. From then on the first means the second
    (experience.note_correction): learning from the user's own corrections, at once, with no training run."""
    puzzle = dict(_puzzle)
    _puzzle.clear()
    if not _calls_this_turn:
        if reply and NOT_UNDERSTOOD_RE.search(reply) and len(said.split()) >= 2:
            _puzzle.update(text=said, at=time.time())
        return
    if len(_calls_this_turn) != 1 or safety.has_pending():
        return
    tool, args, result = _calls_this_turn[0]
    if not workflow.completed_result(result):
        if tool in ("open_application", "focus_window", "open_website") and "tidak ditemukan" in str(result).lower():
            _puzzle.update(text=said, at=time.time(), lookup=tool)
        return
    if puzzle and time.time() - puzzle["at"] < PUZZLE_SECONDS:
        if puzzle.get("lookup"):
            if puzzle["lookup"] == tool:
                experience.note_lookup_retry(puzzle["text"], said, tool, args)
            return
        if experience.note_correction(puzzle["text"], said, tool, args):
            metrics.count("belajar_dari_koreksi")
            console.print(f"[dim]  ✎ dipelajari: \"{escape(puzzle['text'])}\" maksudnya \"{escape(said)}\"[/dim]")


_lesson: dict = {}          # what the online AI just did for a sentence (a lesson only if the user lets it stand)
LESSON_SECONDS = 20


def _settle_lesson():
    """The next command came: one right away means the answer wasn't what was wanted ("tutup screen" turned the screen off,
    18 s later "hidupkan layar"), or it may be; either way nothing to learn from."""
    if _lesson:
        if time.time() - _lesson["at"] >= LESSON_SECONDS:
            experience.note(_lesson["text"], _lesson["tool"], _lesson["args"])
        _lesson.clear()


def memory_question(text: str) -> str:
    """Something worth keeping in what the user just said? Parks "boleh saya ingat?" (answered like any "yakin?") and
    returns the question; core says it after the reply. Not when the sentence was a command that did something."""
    if not config.LEARN_FACTS or _calls_this_turn or safety.has_pending():
        return ""
    try:
        fact = memory.learnable(text)
    except Exception as e:
        diag.warn_once("memory.learn", "otak lokal gagal membaca fakta dari kalimat", e)
        return ""
    if not fact:
        return ""
    you = memory.about_you(fact)
    decline = lambda: persona._pick([f"Oke, tidak aku ingat yang itu, {T}.", f"Baik, tidak usah disimpan, {T}.", f"Baik, yang itu tidak aku simpan, {T}."])
    safety.guard(f"mengingat bahwa {you}", memory.add, always=True, proactive_offer=True, asking=f"Boleh saya ingat: {you}?", on_cancel=decline, fact=fact)
    console.print(f"[dim]  🧩 fakta baru: {escape(fact)}[/dim]")
    return persona.speak(fix_title(safety.question()))


def _correction(text: str) -> str | None:
    """'bukan itu, maksud saya hotspot' after 'buka ho': run the previous command again with the right word
    and remember the mishearing (ho -> hotspot) so it is understood correctly next time."""
    if not _last_action or time.time() - _last_action["at"] > CORRECTION_WINDOW:
        return None
    m = CORRECTION_RE.fullmatch(_normalize(text))
    if not m:
        return None
    right = (m["right"] or m["right2"] or "").strip()
    if not right or len(right.split()) > 6:
        return None
    before = _normalize(_last_action["text"])
    wrong = (m["wrong"] or "").strip()
    if not wrong:                                # the target the previous command acted on
        for _, kwargs, _ in _last_action["calls"]:
            for arg in TARGET_ARGS:
                value = kwargs.get(arg)
                value = " ".join(value) if isinstance(value, list) else str(value or "")
                if value and value.lower() in before:
                    wrong = value.lower()
                    break
            if wrong:
                break
    if not wrong or not re.search(rf"(?<!\w){re.escape(wrong)}(?!\w)", before):
        return None                              # can't tell what to replace: let Gemini handle it
    retry = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", right, before, count=1)
    tools = {name for name, _, _ in _last_action["calls"]}
    experience.forget(_last_action["text"])          # it did the wrong thing: not an example to learn from
    _last_action.clear()
    reply, _ = _process_command(retry)
    worked = bool(reply) and not habits.FAILED_RESULT.search(reply)     # only a correction that worked is learned
    learned = worked and bool(tools & LEARN_FROM_TOOLS) and len(wrong.split()) <= 2 and habits.learn_alias(wrong, right)
    console.print(f"[dim]  ↪ koreksi: '{escape(wrong)}' → '{escape(right)}' ({'diingat' if learned else 'sekali ini'})[/dim]")
    note = f" Lain kali '{wrong}' saya pahami sebagai {right}." if learned else ""
    return (reply or f"Baik, {T}.") + note


FOLLOW_UP_RE = re.compile(r"^(?:kalau|kalo|klo|terus|trus|lalu|nah|sama|yang|bagaimana dengan|gimana dengan|gimana kalau|(?:buka|baca|hapus|tutup|putar) yang)\b|\b\w{3,}nya (?:apa|siapa|berapa|mana|dimana|kapan)$")
NOT_FOLLOW_UP_RE = re.compile(r"^(?:yang (?:benar|bener|betul|mana|itu|ini|tadi)|(?:kalau|kalo|klo) (?:begitu|gitu|gitu aja)|(?:terus|trus|lalu) (?:kenapa|gimana|bagaimana|apa)|sama[- ]sama|sama (?:saja|aja)|nah (?:itu|kan|gitu))\b")
ANOTHER_ONE_RE = re.compile(r"(?:yang|lagu|musik) (?:lain|lainnya)(?: lagi)?|(?:ganti|tukar|skip|next)(?: yang lain)? lagi|ganti (?:yang )?lain(?:nya)?")
MUSIC_TOOLS = ("play_youtube", "play_spotify", "media_control", "now_playing")
TOPIC_FOLLOW_UP_RE = re.compile(r"(?:kalau|kalo|klo|terus|trus|lalu|sama|bagaimana dengan|gimana dengan|gimana kalau) (\w+(?: \w+)?)")
NUMBER_TOOLS = {"get_battery", "get_ram", "get_cpu", "get_gpu", "get_temperature", "get_system_status", "disk_space", "get_volume",
                "get_brightness", "uptime"}
FOLLOW_UP_WORDS = 5
FOLLOW_UP_SECONDS = 90
_understood_as = ""        # the whole sentence a follow-up meant: what the next follow-up builds on


def _expand_follow_up(text: str) -> str:
    """"kalau besok" means nothing alone and "kurang jelas" is no answer to it: said right after "cuaca hari ini" it is "cuaca
    besok", which every rule and tool understands. Anything the rules already read stays as it is."""
    global _understood_as
    _understood_as = ""
    cmd = _normalize(text)
    if (ANOTHER_ONE_RE.fullmatch(cmd)
            and _last_fast.get("tool") in MUSIC_TOOLS
            and time.time() - _last_fast.get("at", 0.0) <= FOLLOW_UP_SECONDS):
        console.print("[dim]  ↪ maksudnya: lagu berikutnya[/dim]")
        metrics.count("lanjutan_dilengkapi")
        _understood_as = "lagu berikutnya"
        return "lagu berikutnya"
    m_pct = re.fullmatch(r"(\d{1,3})\s*(?:%|persen)", cmd)
    if m_pct and 0 <= int(m_pct[1]) <= 100:
        now_t = time.time()
        pct_prefix = ""
        if now_t - _last_fast.get("at", 0.0) <= 60:
            pct_prefix = {
                "fan_speed": "kipas",
                "set_volume": "volume",
                "volume_up": "volume",
                "volume_down": "volume",
                "set_brightness": "kecerahan layar",
                "brightness_step": "kecerahan layar",
                "lamp_brightness": "lampu",
            }.get(_last_fast.get("tool", ""), "")
        if not pct_prefix:
            import tts as _tts
            if now_t - _tts._last_said.get("at", 0.0) <= 60:
                last_spoken = (_tts._last_said.get("text") or "").lower()
                if "kipas" in last_spoken and "persen" in last_spoken:
                    pct_prefix = "kipas"
        if pct_prefix:
            expanded_pct = f"{pct_prefix} {m_pct[1]} persen"
            console.print(f"[dim]  ↪ maksudnya: {escape(expanded_pct)}[/dim]")
            metrics.count("lanjutan_dilengkapi")
            _understood_as = expanded_pct
            return expanded_pct
    turn = _dialog[-1] if _dialog else None
    if (not turn or time.time() - turn.get("at", 0) > FOLLOW_UP_SECONDS or not 2 <= len(cmd.split()) <= FOLLOW_UP_WORDS or not FOLLOW_UP_RE.search(cmd) or NOT_FOLLOW_UP_RE.match(cmd)
            or config.BRAIN_MODE == "gemini" or _route(text) or not local_llm.available()
            or (config.BRAIN_MODE == "hybrid" and local_llm.is_cold() and bool(llm.configured_keys()))):
        return text
    topic = TOPIC_FOLLOW_UP_RE.fullmatch(cmd)
    if ANOTHER_ONE_RE.fullmatch(cmd) and _last_fast["tool"] in MUSIC_TOOLS:
        full = "lagu berikutnya"
    elif topic and _last_fast["tool"] in NUMBER_TOOLS and (_route(f"{topic[1]} berapa") or _route(f"berapa {topic[1]}")):
        full = f"{topic[1]} berapa"      # "baterai berapa" then "kalau ram": the same question about the RAM (the local brain wrote "berapa ram baterai")
    else:
        try:
            full = local_router.expand(cmd, turn["user"], turn.get("reply", ""))
        except Exception as e:
            diag.warn_once("local.expand", "otak lokal gagal melengkapi kalimat lanjutan", e)
            return text
    if not full or _normalize(full) == cmd or len(full.split()) > 16:
        return text
    console.print(f"[dim]  ↪ maksudnya: {escape(full)}[/dim]")
    metrics.count("lanjutan_dilengkapi")
    _understood_as = full
    return full


def _process_command(text: str) -> tuple[str, bool]:
    cmd = text.lower().strip()
    if not cmd:
        return "", False
    sc._last_command.update(text=text, at=time.time())

    if _is_exit(cmd):
        return f"Shutting down systems. Have a wonderful day, {T}.", True
    if RESTART_SELF_RE.fullmatch(re.sub(r"[^\w\s]", "", cmd).strip()):
        global _restart_requested
        _restart_requested = True
        return f"Baik, {T}. Saya mulai ulang sekarang, sekitar sepuluh detik.", True

    taught = routines.handle(text)                       # teaching a routine or a word, or running a routine (no AI needed)
    if taught is not None:
        _calls_this_turn.append(("routine", {}, taught))
        return _combine([taught]), False

    auto_rule = automations.handle(text)                 # "kalau baterai di bawah 25%...", "setiap jam 10 malam..."
    if auto_rule is not None:
        _calls_this_turn.append(("automation", {}, auto_rule))
        return _combine([auto_rule]), False

    picked = _answer_pick(_normalize(text))
    if picked is None and hasattr(window_manager, "answer_which_window"):
        picked = window_manager.answer_which_window(cmd)
    if picked is None and hasattr(alarms, "answer_which_alarm"):
        picked = alarms.answer_which_alarm(cmd)
    if picked is None and hasattr(pc_control, "answer_which_audio_app"):
        picked = pc_control.answer_which_audio_app(cmd)
    if picked is None:
        picked = pc_control.answer_which_script(cmd)     # "Ada beberapa skrip ... Yang mana?"
    if picked is None:
        picked = workspace_sessions.answer_about_session(cmd)
    if picked is None and _dialog and time.time() - _dialog[-1].get("at", 0) < 30:
        picked = pc_control.answer_about_script(cmd, _dialog[-1]["reply"]) or pc_control.answer_about_power(cmd, _dialog[-1]["reply"])
    if picked is not None:
        return picked, False

    # The screen job asked the user to do something ("isi kata sandinya"): "sudah" goes on
    if screen_agent.waiting() and RESUME_RE.fullmatch(cmd):
        return screen_agent.resume_task(), False

    # Answer to a pending "are you sure?" question
    if safety.has_pending():
        answer = safety.classify_answer(cmd)
        about = safety.details() if answer == "other" and safety.DETAILS_RE.fullmatch(re.sub(r"[.,!?]", "", cmd).strip()) else ""
        if about:
            return about, False
        if answer == "yes":
            desc = safety.pending_description()
            _command_local.private_result = safety.pending_private()
            result = safety.confirm()
            if not _command_local.private_result:
                _system_notes.append(f"user mengonfirmasi '{desc}', hasil: {result}")
            return result, False
        if answer == "no":
            desc = safety.pending_description()
            result = safety.cancel()
            _system_notes.append(f"user membatalkan '{desc}'")
            return result, False
        safety.cancel(moved_on=True)  # user moved on to something else

    planned = workflow.handle(text, _dialog)
    if planned is not None:
        return planned, False

    # "coba lagi" after something that failed: the same command once more ("coba sambungkan lagi" too)
    retry = RETRY_RE.fullmatch(re.sub(r"[.,!?]", "", cmd).strip())
    if retry and _last_action and time.time() - _last_action["at"] < RETRY_WINDOW:
        again = _last_action["text"]
        verb = retry["verb"]
        if not verb or any(w[:5] == verb[:5] for w in again.lower().split()):
            console.print(f"[dim]  ↪ diulang: {escape(again)}[/dim]")
            return _process_command(again)

    if cmd in ("reset", "lupakan percakapan", "mulai percakapan baru"):
        reset_conversation()
        return f"Percakapan sudah saya reset, {T}.", False

    text = _expand_follow_up(text)
    reply = fast_route(text)
    if reply:
        return reply, False

    reply = _think(text)
    if reply:
        return reply, False
    offline = local_route(text)
    if offline.startswith("Maaf") and "offline" in offline:
        return llm.explain(T), False
    return offline, False
