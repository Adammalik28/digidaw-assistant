"""
Confirmation gate for dangerous / irreversible actions.

A dangerous skill calls guard(...) instead of executing directly. The action is
parked as "pending" and DIGIDAW asks the user to confirm with "ya"/"tidak".
brain.process_command() resolves the pending action on the next user input.
"""
import random
import re
import time

import config

CONFIRMATION_TOKEN = "MENUNGGU_KONFIRMASI"

YES_WORDS = {"ya", "iya", "yes", "yup", "betul", "benar", "lanjut", "lanjutkan", "oke", "ok",
             "setuju", "boleh", "silakan", "confirm", "konfirmasi", "do it", "lakukan", "gas"}
NO_WORDS = {"tidak", "nggak", "ngga", "gak", "ga", "enggak", "jangan", "no", "batal", "batalkan", "batalin",
            "cancel", "stop", "tunggu", "tunda", "nanti"}
# words that may follow the answer without changing it ("ya, matikan saja", "tidak usah dulu")
# Note: "sudah" is intentionally excluded so "ya sudah" / "oke sudah" never accidentally confirms a dangerous action.
FILLER_WORDS = {"saja", "aja", "dong", "deh", "sih", "sekarang", "yakin", "tolong", "please", "digidaw", "tuan", "gitu", "begitu",
                "bener", "betul", "benar", "jadi", "usah", "perlu", "dulu", "mau", "terus", "jalankan", "kerjakan"}
_NO_LEAD = {"ya", "iya", "oke", "ok", "siap", "udah", "sudah", "yaudah", "lah"}
PENDING_SECONDS = 60          # an unanswered question expires: much later, "ya" means something else

_pending = None  # dict(description=str, fn=callable, kwargs=dict, at=float)


def guard(description: str, fn, always: bool = False, asking: str = "", details: str = "", on_cancel=None, on_ignore=None,
          proactive_offer: bool = False, private_result: bool = False, **kwargs) -> str:
    """Park an action until the user confirms it (or run it now if confirmations are off). always: ask even then
    (sending a message in the user's name). proactive_offer: unsolicited proactive suggestion / misheard guess — NEVER auto-executed
    even in Mode Tanpa Suara (SILENT_EXECUTION_MODE). asking: the question, when "Yakin ...?" isn't what is meant.
    details: what "apa saja?" is answered with while the question waits (the packages of an update).
    on_cancel: called at a "tidak" (what it returns, if a text, is the answer instead of "Aksi ... dibatalkan": an offer declined
    needs only "Baik"); on_ignore: called when nobody answered or the user went on to something else."""
    global _pending
    silent_direct = bool(getattr(config, "SILENT_EXECUTION_MODE", False)) and not proactive_offer
    if silent_direct or (not config.CONFIRM_DANGEROUS_ACTIONS and not always):
        return fn(**kwargs)
    _pending = {"description": description, "fn": fn, "kwargs": kwargs, "at": time.time(), "asking": asking, "details": details,
                "on_cancel": on_cancel, "on_ignore": on_ignore, "private_result": private_result}
    return (f"{CONFIRMATION_TOKEN}: Aksi '{description}' butuh konfirmasi. "
            f"Tanyakan ke user apakah yakin, minta jawab 'ya' atau 'tidak'.")


def then(fn, **kwargs):
    """What to do after the action now waiting for "ya" has run. A "tidak" drops both."""
    if not _pending:
        return
    first, first_kwargs = _pending["fn"], _pending["kwargs"]

    def both():
        return f"{first(**first_kwargs)} {fn(**kwargs)}"
    _pending.update(fn=both, kwargs={})


def has_pending() -> bool:
    global _pending
    if _pending is not None and time.time() - _pending["at"] > PENDING_SECONDS:
        dropped, _pending = _pending, None      # nobody answered: the action is dropped, not run later by a stray "ya"
        _tell(dropped.get("on_ignore"))
    return _pending is not None


def pending_description() -> str:
    return _pending["description"] if _pending else ""


def pending_private() -> bool:
    """Keep the reply to a sensitive confirmation out of general AI conversation history."""
    return bool(_pending and _pending.get("private_result"))


QUESTION_START = "Yakin "


def question() -> str:
    """The yes / no question for the action that waits for an answer, short, as a person asks it: 'Yakin mengirim
    WhatsApp ke Rina: "oke", Tuan?' (it used to be 'Apakah Anda yakin ingin …, Tuan? Jawab ya atau tidak.': twice as
    long to say, and "Anda" even when Digidaw speaks with "kamu")."""
    if not _pending:
        return ""
    return _pending.get("asking") or f"{QUESTION_START}{pending_description()}, {config.USER_TITLE}?"


# "apa nama paketnya?", "paket apa saja?", "rinciannya?": a question about the action waiting for "ya" (7 Nov it dropped the update, and the
# local brain then said "Pembaruan pasang" though nothing was installed)
DETAILS_RE = re.compile(r"(?:apa (?:saja|aja|nama ?nya|namanya|nama paket(?:nya)?|isinya)|(?:paket|paketnya|yang) (?:apa|mana)(?: saja| aja)?(?: yang (?:mau |akan )?diperbarui)?|"
                        r"(?:rincian|detail|daftar)(?:nya)?(?: (?:paket|apa))?|(?:sebutkan|bacakan) (?:paket(?:nya)?|daftarnya|namanya))(?: (?:dong|ya|tuan))?")


def details() -> str:
    """The answer to "apa saja?" about the waiting action, and the question again; "" when it has none. The question stays open."""
    if not _pending or not _pending.get("details"):
        return ""
    _pending["at"] = time.time()
    return f"{_pending['details']} {question()}"


def classify_answer(text: str) -> str:
    """Return 'yes', 'no', or 'other'. The whole answer must be a yes / no: "ya, matikan saja" is yes,
    "oke batal" / "ya jangan" / "nanti dulu" is no, and "ya ampun" / "ya sudah" / "oke nanti aku telepon" is other."""
    import re
    words = re.sub(r"[^\w\s]", " ", text.lower()).split()
    if not words or len(words) > 5:
        return "other"
    joined = " ".join(words)
    action = pending_description().lower()
    title_words = set(config.USER_TITLE.lower().split())

    def action_word(w: str) -> bool:
        return len(w) >= 4 and w in action

    # Check refusals FIRST so phrases like "ya jangan", "oke batal", "ya udah nggak usah", "jangan ya", "nanti dulu"
    # are never misclassified as "yes" or dropped as "other".
    if joined in NO_WORDS or (
        any(w in NO_WORDS for w in words)
        and all(w in NO_WORDS or w in FILLER_WORDS or w in _NO_LEAD or w in title_words or action_word(w) for w in words)
    ):
        return "no"

    def only(answer_words: set) -> bool:
        if words[0] not in answer_words:
            return False
        for i, w in enumerate(words[1:], 1):
            if w in answer_words or w in FILLER_WORDS or w in title_words or action_word(w):
                continue
            # STT often splits "-kan" off an Indonesian action verb ("ya matikan" -> "ya mati kah" / "ya mati kan")
            if w in ("kan", "kah") and action_word(words[i - 1]):
                continue
            return False
        return True
    if joined in YES_WORDS or only(YES_WORDS):
        return "yes"
    return "other"


def confirm() -> str:
    global _pending
    action, _pending = _pending, None
    if not action:
        return ""
    try:
        return action["fn"](**action["kwargs"])
    except Exception as e:
        return f"Gagal menjalankan {action['description']}: {e}"


def _tell(callback):
    if callback:
        try:
            return callback()
        except Exception:
            return None
    return None


def cancel(moved_on: bool = False) -> str:
    """The user said no; moved_on: they said something else instead (not a no: the question just lapses)."""
    global _pending
    action, _pending = _pending, None
    if not action:
        return ""
    answer = _tell(action.get("on_ignore") if moved_on else action.get("on_cancel"))
    if isinstance(answer, str) and answer:
        return answer
    return random.choice([
        f"Baik, {config.USER_TITLE}, batal.",
        f"Baik, {config.USER_TITLE}, tidak jadi.",
        f"Oke, tidak jadi aku jalankan, {config.USER_TITLE}.",
    ])
