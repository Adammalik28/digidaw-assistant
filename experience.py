"""
Digidaw learns from what worked, without any training run: when the online AI (the smart teacher) handled a sentence
with one skill, that pair is kept. The next time something similar is said, the local brain gets those pairs as
examples (local_router.pick), so more and more goes right on this laptop, at once and without the internet.

A pair only counts once it was seen MIN_SEEN times: of the first 8 pairs, 5 were wrong, all from one garbled sentence or
an answer the user took back ("tutup screen" turned the screen off). A value of a setting that was never said isn't
learned at all ("atur power" became power mode "seimbang"). A correction ("bukan, maksudnya …") removes the pair again.
Messages are never kept. Stays on this PC, for this user only (logs/experience.json, MAX_ITEMS newest).
"""
import atexit
import inspect
import os
import re
import threading
import time

import config
import storage

FILE = config.LOG_DIR / "experience.json"
MAX_ITEMS = 800
MIN_SEEN = 2                      # the same sentence, the same skill, this many times, before it's an example
SAID_ARGS = {"mode", "level", "percent", "color", "scene", "time_hhmm", "date", "time", "minutes", "action"}   # never a guess
MIN_SIMILARITY = 0.32             # (character trigrams) below this a sentence isn't really like the new one
NEVER = {"reply_message", "type_text", "set_clipboard", "write_note", "append_to_last_note", "remember", "run_command", "run_as_root",
         "web_search", "google_search", "say", "ai_status",
         "summarize_current_page", "analyze_screen", "debug_screen", "explain_last_error", "point_and_speak",
         "analisis_dokumen", "do_on_screen", "research_web"}   # private or screen/page-specific content that must never be replayed stale

_lock = threading.Lock()
_items: list[dict] | None = None
_save_timer: threading.Timer | None = None
SAVE_DEBOUNCE_SECONDS = 8.0


def _schedule_save():
    global _save_timer
    if FILE != config.LOG_DIR / "experience.json" or os.environ.get("SDL_AUDIODRIVER") == "dummy":
        # In isolated tests with custom FILE, persist immediately so file assertions stay synchronous
        try:
            storage.save_json(FILE, _items, mode=storage.PRIVATE)
        except OSError:
            pass
        return
    if _save_timer is None:
        def _flush():
            global _save_timer
            with _lock:
                _save_timer = None
                if _items is not None:
                    try:
                        storage.save_json(FILE, _items, mode=storage.PRIVATE)
                    except OSError:
                        pass
        t = threading.Timer(SAVE_DEBOUNCE_SECONDS, _flush)
        t.daemon = True
        _save_timer = t
        t.start()


def flush():
    global _save_timer
    with _lock:
        if _save_timer is not None:
            _save_timer.cancel()
            _save_timer = None
            if _items is not None:
                try:
                    storage.save_json(FILE, _items, mode=storage.PRIVATE)
                except OSError:
                    pass


atexit.register(flush)


def _load() -> list[dict]:
    global _items
    if _items is None:
        data = storage.load_json(FILE, [])
        _items = [x for x in data if isinstance(x, dict) and x.get("tool") not in NEVER] if isinstance(data, list) else []
    return _items


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower())).strip()


def _grams(text: str) -> set[str]:
    padded = f"  {_norm(text)} "
    return {padded[i:i + 3] for i in range(len(padded) - 2)}


def note(text: str, tool: str, args: dict | None = None):
    """The online AI answered this sentence with this one skill, and it worked."""
    key = _norm(text)
    if tool in NEVER or len(key.split()) < 2 or len(key) > 120:
        return                            # (one word is too often a mishearing to learn from)
    for name, value in (args or {}).items():
        if name in SAID_ARGS and str(value).lower() not in key:
            return                        # the AI chose this for the user: nothing the sentence teaches
    with _lock:
        items = _load()
        for item in items:
            if item["text"] == key:
                seen = item.get("seen", 1) + 1 if item["tool"] == tool else 1    # (another answer: it starts over)
                if item["tool"] != tool or item.get("args") != (args or {}):
                    for field in ("corrected", "means", "alike", "pick_only", "reviewed"):
                        item.pop(field, None)
                item.update(tool=tool, args=args or {}, at=time.time(), seen=seen)
                break
        else:
            items.append({"text": key, "tool": tool, "args": args or {}, "at": time.time(), "seen": 1})
        del items[:-MAX_ITEMS]
        _schedule_save()


CORRECTION_SIMILARITY = 0.3       # the second try has to be the first one said better, not another command
SURE_SIMILARITY = 0.5             # this alike (or corrected CORRECTED_TWICE times): the first sentence simply means the second from now on
CORRECTED_TWICE = 2
_NUMBER_RE = re.compile(r"\d+|\b(?:satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh|setengah|penuh|maksimal|minimal)\b")


SAYS_NOTHING_RE = re.compile(r"(?:coba |ulangi |sekali )?(?:lagi|ulang|ulangi|itu|ini|yang tadi|tadi)(?: dong| ya)?")   # "coba lagi" means something else every time


def _similarity(a: str, b: str) -> float:
    one, two = _grams(a), _grams(b)
    return len(one & two) / max(1, len(one | two))


_SELF_CORRECTION_PREFIX_RE = re.compile(r"^(?:(?:eh|oh)\s+)?(?:maksud(?:nya| saya| aku|ku)?)\s+(?=\S)", re.IGNORECASE)
_TARGET_ARGS = ("name", "app", "site", "query", "target", "device", "folder", "path", "project")
_DESTRUCTIVE_VERBLESS_TOOLS = {"close_all_apps", "shutdown_pc", "restart_pc", "delete_file", "empty_recycle_bin", "delete_last_note"}
_DESTRUCTIVE_VERBS_RE = re.compile(r"\b(?:tutup|close|matikan|shutdown|restart|reboot|hapus|buang|delete|kosongkan|bersihkan)\b")
_SLEEP_LEAVE_TOOLS = {"go_to_sleep", "sleep_pc", "leaving"}
_SLEEP_LEAVE_VERBS_RE = re.compile(r"\b(?:tidur|istirahat|ngantuk|mengantuk|sleep|pergi|berangkat|keluar|pamit)\b")


def _missing_required_args(tool: str, args: dict) -> bool:
    """True when `tool` requires arguments that are absent/empty in `args` (unsafe for Tier-0 fast_route replay)."""
    try:
        import brain
        fn = brain.TOOL_MAP.get(tool)
        if not fn:
            return False
        for pname, param in inspect.signature(fn).parameters.items():
            if param.default is inspect.Parameter.empty and param.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                if pname not in args or args[pname] in (None, ""):
                    return True
    except Exception:
        pass
    return False


def note_correction(text: str, means: str, tool: str, args: dict | None = None) -> bool:
    """Digidaw didn't understand `text`, the user said it again as `means`, and that worked with this one skill ("putuskan blue" …
    "putuskan bluetooth", 11 Nov). The user themselves showed what the first sentence meant: it counts at once, no second time needed.
    A number or specific target only the second sentence has ("atur volume" … "atur volume 50", "munculkan lagi" … "munculkan lagi firefox")
    is not what the first one meant."""
    means_clean = _SELF_CORRECTION_PREFIX_RE.sub("", (means or "").strip())
    key, meant_key = _norm(text), _norm(means_clean)
    similarity = _similarity(key, meant_key)
    if tool in NEVER or len(key.split()) < 2 or len(key) > 120 or key == meant_key or similarity < CORRECTION_SIMILARITY or SAYS_NOTHING_RE.fullmatch(key):
        return False
    if set(_NUMBER_RE.findall(meant_key)) - set(_NUMBER_RE.findall(key)):
        return False
    for arg_name in _TARGET_ARGS:
        val = _norm(str((args or {}).get(arg_name, "")))
        if len(val) >= 2 and val in meant_key and val not in key and _similarity(key, meant_key.replace(val, "").strip()) >= 0.65:
            return False                  # "munculkan lagi" -> "munculkan lagi firefox": added an app name, not a phonetic fix
    if tool in _DESTRUCTIVE_VERBLESS_TOOLS and not _DESTRUCTIVE_VERBS_RE.search(key):
        return False                      # bare "semua aplikasi" must never permanently mean "tutup semua aplikasi"
    if tool in _SLEEP_LEAVE_TOOLS and not _SLEEP_LEAVE_VERBS_RE.search(key):
        return False                      # bare "saya ingin" must never permanently trigger go_to_sleep / leaving
    pick_only = any(name in SAID_ARGS and str(value).lower() not in key for name, value in (args or {}).items())
    if not pick_only and _missing_required_args(tool, args or {}):
        pick_only = True
    with _lock:
        items = _load()
        old = next((i for i in items if i["text"] == key), None)
        corrected = old.get("corrected", 0) + 1 if old and old.get("means") == meant_key else 1
        if old:
            items.remove(old)
        items.append({"text": key, "tool": tool, "args": {} if pick_only else args or {}, "at": time.time(), "seen": MIN_SEEN, "means": meant_key,
                      "corrected": corrected, "alike": round(similarity, 2), "pick_only": pick_only})
        del items[:-MAX_ITEMS]
        _schedule_save()
    return True


_ALIAS_TARGETS = {"open_application": "name", "focus_window": "name", "open_website": "site"}


def _alias_pair(item):
    """Only a corrected app/site name at the end of an otherwise identical request."""
    slot = _ALIAS_TARGETS.get(item.get("tool"))
    if not slot or not item.get("means") or item.get("pick_only"):
        return None
    target = _norm(str(item.get("args", {}).get(slot, "")))
    if not re.fullmatch(r"[a-z]{2,24}(?: [a-z]{2,24}){0,2}", target):
        return None
    prefix, sep, rest = item["means"].rpartition(" " + target)
    if not sep or rest or not prefix or not item["text"].startswith(prefix + " "):
        return None
    heard = item["text"][len(prefix) + 1:]
    if (heard == target or not re.fullmatch(r"[a-z]{2,24}(?: [a-z]{2,24}){0,2}", heard)
            or _NUMBER_RE.search(heard) or _NUMBER_RE.search(target)):
        return None
    return heard, target


# Failed lookups are weak evidence. Keep only names in memory, never replay these as commands.
_lookup_pairs = {}


def note_lookup_retry(before, after, tool, args):
    item = dict(text=_norm(before), means=_norm(after), tool=tool, args=args)
    pair = _alias_pair(item)
    if not pair or _similarity(*pair) < CORRECTION_SIMILARITY:
        return
    with _lock:
        _lookup_pairs[pair] = _lookup_pairs.pop(pair, 0) + 1
        if len(_lookup_pairs) > 64:
            del _lookup_pairs[next(iter(_lookup_pairs))]


def alias_suggestions():
    """Re-use local successful corrections. No new transcript storage or automatic global replacements."""
    import habits
    import routines
    known = habits.aliases()
    groups = {}
    with _lock:
        evidence = dict(_lookup_pairs)
        for item in _load():
            pair = _alias_pair(item)
            if pair and not item.get("reviewed"):
                evidence[pair] = evidence.get(pair, 0) + item.get("corrected", 0)
    for (heard, target), count in evidence.items():
        if heard in known or set(heard.split() + target.split()) & routines.PROTECTED_WORDS:
            continue
        groups.setdefault(heard, {})[target] = count
    choices = [dict(heard=k, meant=v, count=n) for k, targets in groups.items() if len(targets) == 1
               for v, n in targets.items() if n >= CORRECTED_TWICE]
    return sorted(choices, key=lambda row: -row["count"])[:8]


def mark_reviewed(heard: str, target: str):
    with _lock:
        _lookup_pairs.pop((heard, target), None)
        for item in _load():
            if _alias_pair(item) == (heard, target):
                item["reviewed"] = True
        _schedule_save()


def meant(text: str) -> str:
    """What this exact sentence turned out to mean when the user corrected it, or ""."""
    key = _norm(text)
    with _lock:
        for item in _load():
            if item["text"] == key and item.get("means") and (item.get("alike", 0) >= SURE_SIMILARITY or item.get("corrected", 0) >= CORRECTED_TWICE):
                return item["means"]
    return ""


def forget(text: str):
    """The user corrected what happened for this sentence: it taught something wrong."""
    key = _norm(text)
    with _lock:
        items = _load()
        kept = [i for i in items if i["text"] != key and i.get("means") != key]      # (a learned meaning that then went wrong goes too)
        if len(kept) != len(items):
            items[:] = kept
            try:
                storage.save_json(FILE, items, mode=storage.PRIVATE)
            except OSError:
                pass


def similar(text: str, tool: str = "", limit: int = 3) -> list[dict]:
    """The sentences most like this one that worked before (of this tool only, if given), best first."""
    grams = _grams(text)
    scored = []
    with _lock:
        for item in _load():
            if (tool and item["tool"] != tool) or item.get("seen", 1) < MIN_SEEN:
                continue
            other = _grams(item["text"])
            score = len(grams & other) / max(1, len(grams | other))
            if score >= MIN_SIMILARITY:
                scored.append((score, item))
    scored.sort(key=lambda s: -s[0])
    return [item for _, item in scored[:limit]]


def count() -> int:
    with _lock:
        return len(_load())


_SLOT_RANGES = {"percent": (0, 100), "level": (0, 100), "minutes": (1, 720), "seconds": (1, 3600)}
_INT_TOKEN_RE = re.compile(r"\b\d{1,4}\b")


def _under_test() -> bool:
    import os
    return FILE == config.LOG_DIR / "experience.json" and os.environ.get("SDL_AUDIODRIVER") == "dummy"


def fast_route(text: str) -> tuple[str, dict] | None:
    """Tier-0 (<1 ms) local fast path for commands previously validated in experience.json (exact or safe 1-number slot transfer)."""
    if _under_test():
        return None
    key = _norm(text)
    words = key.split()
    if not 2 <= len(words) <= 16:
        return None
    try:
        import local_router
    except Exception:
        local_router = None

    def _ok(tool: str, args: dict) -> tuple[str, dict] | None:
        if tool in NEVER or _missing_required_args(tool, args):
            return None
        if local_router is not None and not local_router.believable(tool, text):
            return None
        return tool, dict(args)

    with _lock:
        items = list(_load())
    # 1. Exact validated match (newest first)
    for item in reversed(items):
        if item.get("pick_only") or item.get("seen", 1) < MIN_SEEN or item["tool"] in NEVER:
            continue
        if item["text"] == key:
            hit = _ok(item["tool"], item.get("args") or {})
            if hit:
                return hit

    # 2. Safe single-integer slot transfer (e.g. learned "setel kipas 20" -> "setel kipas 40")
    nums_now = _INT_TOKEN_RE.findall(key)
    if len(nums_now) == 1:
        masked_now = _INT_TOKEN_RE.sub("<N>", key)
        new_val = int(nums_now[0])
        for item in reversed(items):
            if item.get("pick_only") or item.get("seen", 1) < MIN_SEEN or item["tool"] in NEVER:
                continue
            nums_old = _INT_TOKEN_RE.findall(item["text"])
            if len(nums_old) != 1 or _INT_TOKEN_RE.sub("<N>", item["text"]) != masked_now:
                continue
            old_val = int(nums_old[0])
            args = dict(item.get("args") or {})
            matched_slots = [k for k, v in args.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) == old_val and k in _SLOT_RANGES]
            if len(matched_slots) == 1:
                slot = matched_slots[0]
                lo, hi = _SLOT_RANGES[slot]
                if lo <= new_val <= hi:
                    args[slot] = new_val
                    hit = _ok(item["tool"], args)
                    if hit:
                        return hit
    return None
