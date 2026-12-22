"""
Digidaw's log file (logs/digidaw.log, when it runs without a console): every line starts with the time, and the text
of messages read out loud (notifications.PRIVATE_TEXTS) is replaced by "‹isi pesan›" — the HUD still shows it.
"""
import re
import sys
import time


def overhearing() -> bool:
    """Ignored speech goes into the log: the setting, or for a limited time (logs/overheard_until.json, for one day of analysis; it ends by itself)."""
    import json
    import config
    if config.LOG_OVERHEARD:
        return True
    try:
        with open(config.STATE_DIR / config.OVERHEARD_UNTIL_FILE, encoding="utf-8") as f:
            return time.time() < float(json.load(f).get("until", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


class TimestampedLog:
    """The log file: every line starts with the time (most lines had none, so nothing could be traced back), and
    the text of messages read out loud is left out (notifications.PRIVATE_TEXTS)."""

    def __init__(self, f):
        self._f, self._line_start = f, True

    def write(self, text: str) -> int:
        if not text:
            return 0
        notes = sys.modules.get("notifications")
        for private in (list(getattr(notes, "PRIVATE_TEXTS", ())) if notes else ()):
            words = private.split()
            if words and words[0] in text:   # (spaces may be line breaks: the console wraps long lines, and a wrapped message went into the log whole)
                pat = r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)"
                text = re.sub(pat, "‹isi pesan›", text)
        pieces = []
        for chunk in text.splitlines(keepends=True):
            if self._line_start and chunk.strip():
                pieces.append(time.strftime("%H:%M:%S "))
            pieces.append(chunk)
            self._line_start = chunk.endswith("\n")
        self._f.write("".join(pieces))
        return len(text)

    def __getattr__(self, name):
        return getattr(self._f, name)
