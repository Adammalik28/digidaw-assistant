"""
Which of Google's guesses was meant. Google answers with up to 5 of them, and its first choice is often not the command:
with a noisy voice "tutup Brave" comes back as "tutup bread" first and "tutup Brave" fifth. Digidaw knows what is open and
what it can do, which Google doesn't, so a short phrase takes the guess Digidaw understands best. The first guess always
wins a tie, and sentences of talk are left as they are.
"""
import difflib
import re
import time

NOTHING, SOMETHING, SURE = 0, 1, 2
MAX_WORDS = 10            # a command is short; a longer phrase is talk or dictation, whose first guess is the best one
# skills whose route takes any words: that a route exists says nothing about them
FREE_TEXT = {"play_youtube", "search_youtube", "google_search", "web_search", "type_text", "say", "write_note", "set_clipboard",
             "generate_image", "create_file", "create_project", "navigate"}
NAMED = {"open_application": ("app", "site", "window"), "open_website": ("site",), "close_application": ("window", "app", "site"),
         "focus_window": ("window", "site", "app"), "close_tab": ("site", "window")}
QUESTION_OPEN_SECONDS = 60
MIN_ALIKE = 0.6


def level(text: str) -> int:
    """How well Digidaw understands this phrase by itself. SURE: a command with a known target."""
    import agenda
    import brain
    import habits
    import pc_control
    import resolver
    low = text.strip(" .,!?").lower()
    if agenda.OPEN_PAGE.fullmatch(low) or agenda.CLOSE_PAGE.fullmatch(low):
        return SURE
    route = brain._route(habits.apply_aliases(text))
    if not route:
        return NOTHING
    tool, args = route
    if tool == "_ask" or tool in FREE_TEXT:
        return SOMETHING
    if tool == "run_script":
        return SURE if pc_control.is_my_script(str(args.get("name", ""))) else SOMETHING
    if tool in NAMED:
        name = str(args.get("name") or args.get("site") or "")
        verdict, _ = resolver.resolve(name, NAMED[tool], sure_only=True)
        return SURE if verdict == "sure" else SOMETHING
    return SURE


def _answer_awaited() -> bool:
    """Digidaw asked something: "ya" must stay "ya", even when Google's next guess happens to be a command."""
    import brain
    import notifications
    import routines
    import safety
    if routines.teaching():              # "Lalu?" is answered with commands: their words are what the guesses are for
        return False
    if safety.has_pending() or brain._pending_pick or notifications.offered() is not None:
        return True
    turn = brain._dialog[-1] if brain._dialog else None
    return bool(turn and time.time() - turn.get("at", 0) < QUESTION_OPEN_SECONDS and turn["reply"].rstrip().endswith("?"))


def _phonetic_key(text: str) -> str:
    """Collapse common Indonesian / microphone consonant & vowel confusions ('chip'~'skip', 'padukan'~'majukan', 'daya bangun'~'saya bangun')."""
    s = text.lower().strip()
    s = re.sub(r"\b(?:daya|kaya|cahaya|sayang|saia)\b(?=\s+bangun)", "saya", s)
    s = re.sub(r"\bbangun(?:an|in)\b", "bangun", s)
    s = re.sub(r"ng", "n", s)
    s = re.sub(r"(?:ch|sk|sh)", "s", s)
    s = re.sub(r"\bc(?=[ei])", "s", s)
    s = re.sub(r"[bfv]", "p", s)
    s = re.sub(r"\bm(?=aju|adu)", "p", s)
    s = re.sub(r"au|aw", "o", s)
    s = re.sub(r"([aiueo])\1+", r"\1", s)
    s = re.sub(r"[dtg](?=\s|$)", "k", s)
    return re.sub(r"\s+", " ", s)


def _sounds_alike(first: str, other: str) -> bool:
    """Guesses for the same sound look alike ("tutup bread", "tutup Brave"). "lagi dong" and "IG" don't: a stray guess that
    happens to be a command, which once turned a call into a timer named IG."""
    f_low, o_low = first.lower(), other.lower()
    if difflib.SequenceMatcher(None, f_low, o_low).ratio() >= MIN_ALIKE:
        return True
    return len(f_low) >= 4 and len(o_low) >= 4 and \
        difflib.SequenceMatcher(None, _phonetic_key(f_low), _phonetic_key(o_low)).ratio() >= 0.68


def _wake_prefix_of(raw: str) -> str:
    """Preserve the original wake word/alias token when no candidate contained the exact 'Digidaw' name."""
    import core
    start_re, _ = core._alias_patterns()
    if start_re and (m := start_re.match(raw)):
        return raw[:m.end()].strip(" ,.!?") or "digital"
    m2 = core.WAKE_RE.search(raw)
    return m2.group(0).strip(" ,.!?") if m2 else "Digidaw"


def best_guess(guesses: list[str], prefer_wake: bool = True) -> str:
    """The guess to use (the first one unless another is understood better), including wake-addressed commands."""
    import core
    if not guesses:
        return ""
    first = guesses[0]
    if len(guesses) < 2 or _answer_awaited() or core.sounds_like_call(first):
        return first
    parsed = [(g, *core.detect_wake(g)) for g in guesses]
    _, addr0, cmd0, loose0 = parsed[0]
    has_exact_name = prefer_wake and any(addr and not loose for _, addr, _, loose in parsed)
    if addr0 or has_exact_name:
        # Bare wake call without a command ("Digidaw", "digital"): keep the exact name if any guess heard it, else first
        if not cmd0 and all(not c for _, a, c, _ in parsed if a):
            return next((g for g, a, _, l in parsed if a and not l), first)
        base_cmd = cmd0 or first
        if len(re.findall(r"\S+", base_cmd)) > MAX_WORDS:
            return first
        best_cmd = base_cmd
        best_lvl = level(base_cmd) if cmd0 else NOTHING
        for g, addr, cmd, _ in parsed[1:]:
            cand_cmd = cmd if addr else g
            if not cand_cmd or not _sounds_alike(base_cmd, cand_cmd):
                continue
            found = level(cand_cmd)
            if found > best_lvl:
                best_cmd, best_lvl = cand_cmd, found
                if found == SURE:
                    break
        if best_cmd == cmd0 and not (has_exact_name and loose0):
            return first
        wake_head = "Digidaw" if has_exact_name else _wake_prefix_of(first)
        return f"{wake_head} {best_cmd}".strip()

    if len(re.findall(r"\S+", first)) > MAX_WORDS:
        return first
    best, best_level = first, level(first)
    if best_level == SURE:
        return first
    for guess in guesses[1:]:
        if not _sounds_alike(first, guess):
            continue
        found = level(guess)
        if found > best_level:
            best, best_level = guess, found
            if found == SURE:
                break
    return best
