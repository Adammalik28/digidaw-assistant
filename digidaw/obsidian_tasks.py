"""Pure Markdown checklist handling shared by the Obsidian graph, task board and voice."""
from __future__ import annotations

import datetime
import re

TASK = re.compile(r"^([ \t]*(?:[-*+]|\d+[.)])[ \t]+)\[([ xX])\]([ \t]+)(\S.*?)([ \t]*)$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
DUE = re.compile(r"📅[ \t]*(\d{4}-\d{2}-\d{2})(?!\d)")
FINISHED = re.compile(r"✅[ \t]*(\d{4}-\d{2}-\d{2})(?!\d)")
BLOCK = re.compile(r"\s+(\^[a-zA-Z0-9-]+)$")
FRONTMATTER = re.compile(r"^\ufeff?---[ \t]*\r?\n.*?^(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", re.M | re.S)
DATE_ERROR = "Tenggat tidak valid. Gunakan hari ini, besok, lusa, nama hari, atau tanggal seperti 2027-01-15."


def parse_date(value: str) -> str:
    """Return one valid ISO date. Never guess a partial match or accept a time as a date."""
    value = value.strip().lower().rstrip(".!?")
    if not value:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return datetime.date.fromisoformat(value).isoformat()
        except ValueError:
            raise ValueError(DATE_ERROR) from None
    import agenda
    day, words = agenda.parse_date(value)
    if day and words == value:
        return day.isoformat()
    raise ValueError(DATE_ERROR)


def entry(text: str, due: str = "") -> tuple[str, str]:
    text = text.strip()
    if len(text) > 500 or len(text.splitlines()) > 1:
        raise ValueError("Tulis satu tugas per baris, maksimal 500 karakter.")
    suffix = re.search(r"\s+(?:tenggat|deadline)\s+(.+)$", text, re.I)
    if suffix:
        if due:
            raise ValueError("Pilih satu tenggat untuk tugas ini.")
        due = suffix[1]
        text = text[:suffix.start()].strip()
    if "📅" in text:
        if due or text.count("📅") != 1 or not DUE.search(text):
            raise ValueError(DATE_ERROR)
        due = DUE.search(text)[1]
        text = DUE.sub("", text).strip()
    if not text or "\x00" in text:
        raise ValueError("Isi tugas tidak boleh kosong.")
    return text, parse_date(due)


def with_marker(text: str, marker: str) -> str:
    # Obsidian block IDs must remain the very last token.
    match = BLOCK.search(text)
    at = match.start() if match else len(text)
    return text[:at].rstrip() + (" " + marker if marker else "") + text[at:]


def _remove_marker(field, body):
    match = field.search(body)
    return body[:match.start()].rstrip() + body[match.end():] if match else body


def _date(field, text):
    match = field.search(text)
    if match:
        try:
            return datetime.date.fromisoformat(match[1]).isoformat()
        except ValueError:
            pass
    return ""


def extract(raw: str) -> list[dict]:
    tasks = []
    fm = FRONTMATTER.match(raw)
    start = raw[:fm.end()].count("\n") if fm else 0
    fence = ""
    for idx, line in enumerate(raw.splitlines()):
        if idx < start:
            continue
        if fence:
            if re.fullmatch(r"\s*" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
            continue
        if match := FENCE.match(line):
            fence = match[1]
            continue
        if not (match := TASK.match(line)):
            continue
        body = match[4]
        due, completed = _date(DUE, body), _date(FINISHED, body)
        title = BLOCK.sub("", body)
        if due:
            title = DUE.sub("", title, count=1)
        if completed:
            title = FINISHED.sub("", title, count=1)
        title = re.sub(r"\[\[([^\[\]]+)\]\]", lambda m: m[1].split("|")[-1], title)
        tasks.append(dict(line=idx, done=match[2].lower() == "x", text=" ".join(title.split()) or body,
                          due=due, completed=completed))
    return tasks


def change(raw: str, line: int, *, today: str, due: str | None = None) -> tuple[str, dict]:
    """Update one real checklist row, retaining other lines, markdown, indentation and block IDs."""
    item = next((t for t in extract(raw) if t["line"] == line), None)
    if not item:
        raise ValueError("Baris tugas tidak ditemukan. Muat ulang daftar.")
    lines = raw.splitlines(keepends=True)
    old = lines[line]
    clean = old.rstrip("\r\n")
    match = TASK.fullmatch(clean)
    body = match[4]
    if due is None:
        item["done"] = not item["done"]
        body = _remove_marker(FINISHED, body)
        body = with_marker(body, "✅ " + today if item["done"] else "")
    else:
        if item["done"]:
            raise ValueError("Buka kembali tugas sebelum mengubah tenggat.")
        if body.count("📅") > 1 or ("📅" in body and not item["due"]):
            raise ValueError("Periksa penanda tanggal di catatan asli.")
        item["due"] = parse_date(due)
        marker = "📅 " + item["due"] if item["due"] else ""
        if not marker:
            body = _remove_marker(DUE, body)
        elif "📅" in body:
            body = DUE.sub(marker, body, count=1)
        else:
            body = with_marker(body, marker)
    check = "x" if item["done"] else " "
    lines[line] = f"{match[1]}[{check}]{match[3]}{body}{match[5]}" + old[len(clean):]
    return "".join(lines), item
