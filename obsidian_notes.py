"""
Obsidian Second Brain & Skill Notes integration for Digidaw.

Connects Digidaw directly to the user's Obsidian Vault (auto-detected from ~/.config/obsidian/obsidian.json
or configured via config.OBSIDIAN_VAULT):
- Capture structured skill, project, class, playbook/SOP, inbox, and daily log notes by voice or HUD
- Keep notes cleanly formatted with YAML frontmatter, wikilinks, and timestamped entries
- Sync automatically into Digidaw's offline SQLite FTS5 RAG (`local_rag.py`) for instant offline Q&A
- Open notes directly in the Obsidian desktop app via `obsidian://open` URI
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import config
import diag
from digidaw import obsidian_tasks as checklist

T = config.USER_TITLE
_lock = threading.RLock()

OBSIDIAN_CONFIG = Path.home() / ".config" / "obsidian" / "obsidian.json"
DEFAULT_VAULT = Path.home() / "Documents" / "Obsidian Vault"

SKIP_DIRS = frozenset({".obsidian", ".trash", ".git", "99-Templates", "99-Attachments", "06-Digidaw-Notes", "07-Otak-Digidaw"})
GENERATED_INDEX_NOTE = "Semua Catatan Digidaw.md"
DIGIDAW_SYNC_FOLDER = "06-Digidaw-Notes"
BRAIN_SYNC_FOLDER = "07-Otak-Digidaw"
MAX_NOTE_BYTES = 2 * 1024 * 1024

# Category metadata: folder, yaml type, default tag, target section heading, MOC backlink
CATEGORIES: dict[str, dict[str, str]] = {
    "skill": {
        "folder": "02-Skills",
        "type": "skill",
        "tag": "skill",
        "section": "## Catatan & Pembelajaran",
        "moc": "[[Skills MOC]]",
        "label": "skill",
    },
    "proyek": {
        "folder": "04-Proyek",
        "type": "proyek",
        "tag": "proyek",
        "section": "## Catatan & Log Perubahan",
        "moc": "[[Proyek MOC]]",
        "label": "proyek",
    },
    "kuliah": {
        "folder": "03-Kuliah",
        "type": "kuliah",
        "tag": "kuliah",
        "section": "## Ringkasan Materi",
        "moc": "[[Kuliah MOC]]",
        "label": "kuliah",
    },
    "playbook": {
        "folder": "05-Playbooks",
        "type": "playbook",
        "tag": "playbook",
        "section": "## Catatan & Pembelajaran",
        "moc": "[[Playbooks MOC]]",
        "label": "playbook",
    },
    "daily": {
        "folder": "01-Daily",
        "type": "daily",
        "tag": "daily",
        "section": "## Log Hari Ini",
        "moc": "[[Home]]",
        "label": "harian",
    },
    "inbox": {
        "folder": "00-Inbox",
        "type": "inbox",
        "tag": "inbox",
        "section": "## Catatan Masuk",
        "moc": "[[Home]]",
        "label": "inbox",
    },
}

_CAT_ALIASES = {
    "skill": "skill", "skills": "skill", "keahlian": "skill", "belajar": "skill",
    "proyek": "proyek", "project": "proyek", "projek": "proyek",
    "kuliah": "kuliah", "matkul": "kuliah", "kelas": "kuliah", "class": "kuliah", "kampus": "kuliah",
    "playbook": "playbook", "playbooks": "playbook", "sop": "playbook", "panduan": "playbook", "prosedur": "playbook",
    "daily": "daily", "harian": "daily", "jurnal": "daily", "log": "daily",
    "inbox": "inbox", "umum": "inbox", "cepat": "inbox", "lainnya": "inbox",
}


def _normalize_category(category: str) -> str:
    low = (category or "").strip().lower()
    return _CAT_ALIASES.get(low, "inbox" if not low else "skill" if "skill" in low else "inbox")


# ───────────────────────── Vault Discovery & Safety ─────────────────────────

def vault_path(*, allow_missing: bool = False) -> Path | None:
    """Resolve the active Obsidian vault directory safely."""
    configured = (getattr(config, "OBSIDIAN_VAULT", "") or "").strip()
    if configured:
        p = Path(configured).expanduser()
        return p.resolve() if (p.is_dir() or allow_missing) else None

    # Keep unrelated unit tests hermetic from the user's real Obsidian vault
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return None

    try:
        if OBSIDIAN_CONFIG.is_file():
            raw = json.loads(OBSIDIAN_CONFIG.read_text(encoding="utf-8"))
            vaults = raw.get("vaults") if isinstance(raw, dict) else None
            if isinstance(vaults, dict) and vaults:
                ranked = sorted(
                    (v for v in vaults.values() if isinstance(v, dict) and v.get("path")),
                    key=lambda v: (1 if v.get("open") else 0, float(v.get("ts") or 0)),
                    reverse=True,
                )
                for item in ranked:
                    cand = Path(str(item["path"])).expanduser()
                    if cand.is_dir():
                        return cand.resolve()
    except (OSError, ValueError, TypeError):
        pass

    if DEFAULT_VAULT.is_dir() or allow_missing:
        return DEFAULT_VAULT.resolve()
    return None


def _sanitize_title(raw: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", (raw or "").strip())
    s = re.sub(r"\.\.+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" ._-")
    if not s:
        return ""
    if s.islower():
        # Preserve common acronyms while title-casing normal words
        acronyms = {"ai", "llm", "api", "sql", "css", "html", "git", "ssh", "tcp", "udp", "dns", "vpn", "rag", "sop", "ui", "ux", "os", "aur"}
        s = " ".join(w.upper() if w.lower() in acronyms else w.capitalize() for w in s.split())
    return s[:80]


def _safe_vault_file(vault: Path, rel_path: Path | str) -> Path | None:
    """Resolve `rel_path` strictly inside `vault`, refusing traversal and `.obsidian/` writes."""
    try:
        root = vault.resolve()
        if Path(rel_path).is_absolute() or any(part.startswith(".") for part in Path(rel_path).parts):
            return None
        candidate = (root / rel_path).resolve()
        if candidate != root / rel_path:
            return None
        candidate.relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return None
    rel_parts = candidate.relative_to(root).parts
    if not rel_parts or any(part.startswith(".") for part in rel_parts):
        return None
    return candidate


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".digidaw_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def ensure_vault_structure(vault: Path | None = None) -> dict:
    """Ensure standard Second Brain folders exist inside the vault without overwriting any notes."""
    v = vault or vault_path(allow_missing=True)
    if v is None:
        return {"ok": False, "error": "Folder vault Obsidian belum ditemukan."}
    created: list[str] = []
    with _lock:
        v.mkdir(parents=True, exist_ok=True)
        for sub in ("00-Inbox", "01-Daily", "02-Skills", "03-Kuliah", "04-Proyek", "05-Playbooks", DIGIDAW_SYNC_FOLDER, BRAIN_SYNC_FOLDER, "99-Templates", "99-Attachments"):
            d = v / sub
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
                created.append(sub)
    return {"ok": True, "vault": str(v), "created": created}


# ───────────────────────── Markdown & Matching Helpers ─────────────────────────

def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def iter_vault_notes(vault: Path | None = None, *, include_templates: bool = False) -> list[Path]:
    """Return sorted `.md` files inside the vault, skipping hidden dirs and templates by default."""
    v = vault or vault_path()
    if not v or not v.is_dir():
        return []
    skip = set(SKIP_DIRS)
    if include_templates:
        skip.discard("99-Templates")
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(v):
        dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith("."))
        for fname in sorted(filenames):
            if not fname.lower().endswith(".md") or fname.startswith("."):
                continue
            if Path(dirpath).resolve() == v.resolve() and fname == GENERATED_INDEX_NOTE:
                continue
            p = Path(dirpath) / fname
            try:
                if not p.is_symlink() and p.is_file() and p.stat().st_size <= MAX_NOTE_BYTES:
                    out.append(p)
            except OSError:
                continue
    return out


def _category_of(vault: Path, path: Path) -> str:
    try:
        rel = path.relative_to(vault)
    except ValueError:
        return "lainnya"
    top = rel.parts[0] if len(rel.parts) > 1 else ""
    for cat, meta in CATEGORIES.items():
        if meta["folder"] == top:
            return cat
    return "root"


def _find_note(vault: Path, query: str, *, category: str = "") -> Path | None:
    """Find best-matching note in `vault` by exact stem, normalized stem, or unambiguous token/substring match."""
    q_norm = _norm_key(query)
    if not q_norm:
        return None
    q_tokens = set(q_norm.split())

    notes = iter_vault_notes(vault)
    if category and category in CATEGORIES:
        folder = CATEGORIES[category]["folder"]
        scoped = [p for p in notes if len(p.relative_to(vault).parts) > 1 and p.relative_to(vault).parts[0] == folder]
        # Prefer notes inside the requested category folder first
        candidates = scoped + [p for p in notes if p not in scoped]
    else:
        candidates = notes

    # 1. Exact normalized stem match (or relative path without .md)
    for p in candidates:
        rel_no_ext = _norm_key(p.relative_to(vault).with_suffix("").as_posix())
        if _norm_key(p.stem) == q_norm or rel_no_ext == q_norm:
            return p

    # 2. Substring / token match (skip MOC notes unless explicitly asked for "moc")
    ask_moc = "moc" in q_tokens
    scored: list[tuple[float, int, Path]] = []
    for idx, p in enumerate(candidates):
        stem_norm = _norm_key(p.stem)
        if not ask_moc and stem_norm.endswith(" moc"):
            continue
        stem_tokens = set(stem_norm.split())
        if not stem_tokens:
            continue
        if q_norm in stem_norm:
            score = 0.92 + (0.05 if q_tokens <= stem_tokens else 0.0)
        elif q_tokens and q_tokens <= stem_tokens:
            score = 0.88
        else:
            inter = len(q_tokens & stem_tokens)
            if inter == 0:
                continue
            score = inter / max(len(q_tokens), len(stem_tokens))
            if score < 0.5:
                continue
        # Slight bonus if note is in the preferred category
        in_cat = 1 if (category and _category_of(vault, p) == category) else 0
        scored.append((score + in_cat * 0.08, -idx, p))

    if not scored:
        return None
    scored.sort(reverse=True)
    return scored[0][2]


def strip_frontmatter_for_rag(text: str) -> str:
    """Convert YAML frontmatter into a compact searchable line and return clean Markdown body."""
    raw = (text or "").lstrip("\ufeff")
    if not raw.startswith("---"):
        return raw.strip()
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", raw, re.DOTALL)
    if not m:
        return raw.strip()
    fm = m.group(1)
    body = raw[m.end():].strip()
    meta_bits: list[str] = []
    for key in ("type", "level", "status", "domain", "semester"):
        km = re.search(rf"^{key}:\s*([^\n#]+)", fm, re.MULTILINE)
        if km and km.group(1).strip().strip('"\''):
            meta_bits.append(f"{key}: {km.group(1).strip().strip(chr(34) + chr(39))}")
    tags = re.findall(r"^\s*-\s*([A-Za-z0-9_/-]+)\s*$", fm, re.MULTILINE)
    if tags:
        meta_bits.append("tags: " + ", ".join(tags))
    prefix = (" | ".join(meta_bits) + "\n\n") if meta_bits else ""
    return (prefix + body).strip()


def _strip_frontmatter_and_md(text: str) -> str:
    raw = re.sub(r"^---\s*\n.*?\n---\s*\n?", "", (text or "").lstrip("\ufeff"), count=1, flags=re.DOTALL)
    raw = re.sub(r"```.*?```", " [potongan kode] ", raw, flags=re.DOTALL)
    raw = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", raw)
    raw = re.sub(r"\[\[([^\]]+)\]\]", r"\1", raw)
    raw = re.sub(r"[#*_`>]+", "", raw)
    lines: list[str] = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s or s.startswith("| ---"):
            continue
        cleaned = re.sub(r"^[-•]\s*(?:\[[ xX]\]\s*)?", "", s).strip(" .")
        if not cleaned or cleaned.lower().startswith("bagian dari "):
            continue
        lines.append(cleaned)
    return re.sub(r"\s+", " ", ". ".join(lines[:16])).strip()


def _update_frontmatter_date(text: str, today_iso: str) -> str:
    if not text.startswith("---"):
        return text
    m = re.match(r"^(---\s*\n)(.*?)(\n---\s*\n)", text, re.DOTALL)
    if not m:
        return text
    fm = m.group(2)
    if re.search(r"^updated:", fm, re.MULTILINE):
        # A blank updated field must never consume the next YAML property.
        fm = re.sub(r"^updated:.*$", f"updated: {today_iso}", fm, count=1, flags=re.MULTILINE)
    else:
        fm = fm.rstrip() + f"\nupdated: {today_iso}"
    return m.group(1) + fm + m.group(3) + text[m.end():]


def _append_under_section(text: str, heading: str, bullet: str) -> str:
    """Insert `bullet` cleanly at the end of `heading` section, or append a new section if absent."""
    lines = text.splitlines()
    h_idx = -1
    for i, ln in enumerate(lines):
        if ln.strip().lower() == heading.strip().lower():
            h_idx = i
            break
    if h_idx < 0:
        base = text.rstrip()
        return f"{base}\n\n{heading}\n{bullet}\n"

    insert_at = len(lines)
    for j in range(h_idx + 1, len(lines)):
        if lines[j].startswith("## "):
            insert_at = j
            break
    # Trim trailing blank lines right before the next heading
    while insert_at > h_idx + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, bullet)
    return "\n".join(lines).rstrip() + "\n"


def _build_new_note(title: str, category: str, entry: str, today_iso: str, now_hm: str) -> str:
    meta = CATEGORIES.get(category, CATEGORIES["inbox"])
    tag_slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    extra_tag = f"\n  - {tag_slug}" if tag_slug and tag_slug != meta["tag"] else ""
    if category == "skill":
        return (
            f"---\ntype: skill\nlevel: dasar\nstatus: aktif\ntags:\n  - skill{extra_tag}\n"
            f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
            f"# {title}\n\nBagian dari [[Skills MOC]].\n\n"
            f"## Ringkasan & Tujuan\n- \n\n"
            f"## Konsep Inti\n- \n\n"
            f"{meta['section']}\n- **{today_iso} {now_hm}** — {entry}\n\n"
            f"## Proyek Terkait\n- [[Proyek MOC]]\n"
        )
    if category == "proyek":
        return (
            f"---\ntype: proyek\nstatus: aktif\ntags:\n  - proyek{extra_tag}\n"
            f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
            f"# {title}\n\nBagian dari [[Proyek MOC]].\n\n"
            f"## Tujuan Proyek\n- \n\n"
            f"## Stack & Skill Terkait\n- [[Skills MOC]]\n\n"
            f"{meta['section']}\n- **{today_iso} {now_hm}** — {entry}\n"
        )
    if category == "kuliah":
        return (
            f"---\ntype: kuliah\ntags:\n  - kuliah{extra_tag}\n"
            f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
            f"# {title}\n\nBagian dari [[Kuliah MOC]].\n\n"
            f"{meta['section']}\n- **{today_iso} {now_hm}** — {entry}\n\n"
            f"## Tugas & Deadline\n- [ ] \n"
        )
    if category == "playbook":
        return (
            f"---\ntype: playbook\ntags:\n  - playbook\n  - sop{extra_tag}\n"
            f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
            f"# {title}\n\nBagian dari [[Playbooks MOC]].\n\n"
            f"## Langkah-Langkah (SOP)\n1. \n\n"
            f"{meta['section']}\n- **{today_iso} {now_hm}** — {entry}\n"
        )
    return (
        f"---\ntype: inbox\ntags:\n  - inbox{extra_tag}\n"
        f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
        f"# {title}\n\n"
        f"{meta['section']}\n- **{today_iso} {now_hm}** — {entry}\n"
    )


def _sync_rag_quietly() -> None:
    try:
        import local_rag
        local_rag.sync_memories_and_notes(use_embed=False)
    except Exception as e:
        diag.warn_once("obsidian.rag_sync", "sinkronisasi RAG Obsidian gagal", e)


_VOICE_SEP_RE = re.compile(r"\s+(?:bahwa|tentang|soal|yaitu|adalah|isi|isinya)\s+", re.IGNORECASE)
_VOICE_CAT_PREFIX_RE = re.compile(
    r"^(?:\W*(?:tolong|coba|mohon)\s+)?(?:catat|catatkan|tulis|buat|bikin|tambah|tambahkan|simpan)"
    r"(?:\s+(?:ke|di))?(?:\s+(?:catatan|note))?(?:\s+obsidian)?\s+"
    r"(?:skill|proyek|project|kuliah|matkul|playbook|sop)\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_VOICE_INBOX_PREFIX_RE = re.compile(
    r"^(?:\W*(?:tolong|coba|mohon)\s+)?(?:catat|catatkan|tulis|tambah|tambahkan|simpan)"
    r"(?:\s+catatan)?\s+(?:ke|di)\s+obsidian(?:\s*[:,-])?\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_VOICE_DAILY_PREFIX_RE = re.compile(
    r"^(?:\W*(?:tolong|coba|mohon)\s+)?(?:(?:catat|catatkan|tulis|tambah|tambahkan)(?:\s+ke)?\s+"
    r"(?:catatan harian|jurnal harian|daily note|log harian)|catat harian)(?:\s+obsidian)?(?:\s*[:,-])?\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def parse_cat_body(category: str, body: str) -> tuple[str, str]:
    """Split a voice/typed body like 'Python: pakai venv' or 'linux hyprland pakai hyprctl' into (topic, content)."""
    raw = (body or "").strip()
    if not raw:
        return "", ""
    cat = _normalize_category(category)
    if cat == "inbox":
        if ":" in raw:
            left, right = raw.split(":", 1)
            if 1 <= len(left.strip()) <= 50 and right.strip():
                return left.strip(), right.strip()
        return "", raw

    # 1. Explicit colon ("Python: pakai asyncio.wait_for()")
    if ":" in raw:
        left, right = raw.split(":", 1)
        if 1 <= len(left.strip()) <= 50 and right.strip():
            return left.strip(), right.strip()

    # 2. Explicit Indonesian connector ("linux dan hyprland tentang hyprctl notify")
    m_sep = _VOICE_SEP_RE.search(raw)
    if m_sep and 1 <= m_sep.start() <= 55 and raw[m_sep.end():].strip():
        return raw[:m_sep.start()].strip(" ,-"), raw[m_sep.end():].strip()

    # 3. Match prefix against an existing note name in the vault (longest match first)
    v = vault_path()
    if v and v.is_dir():
        raw_norm = _norm_key(raw)
        candidates: list[tuple[int, str]] = []
        for p in iter_vault_notes(v):
            if p.stem.lower().endswith("moc"):
                continue
            sn = _norm_key(p.stem)
            if sn and (raw_norm == sn or raw_norm.startswith(sn + " ")):
                candidates.append((len(sn), p.stem))
        if candidates:
            candidates.sort(reverse=True)
            best_len, best_stem = candidates[0]
            # Strip matching token count from original `raw`
            n_words = len(_norm_key(best_stem).split())
            toks = raw.split(None, n_words)
            if len(toks) > n_words:
                return best_stem, toks[n_words].lstrip(":,- ").strip()

    # 4. Natural spoken fallback: first word is topic, remainder is content
    parts = raw.split(None, 1)
    if len(parts) == 2:
        return parts[0].strip(":,-"), parts[1].strip()
    return raw, ""


def extract_voice_payload(text: str, name: str, kwargs: dict) -> dict:
    """Recover original capitalization & punctuation from `text` for Obsidian voice/typed commands."""
    raw = (text or "").strip()
    out = dict(kwargs)
    if name == "obsidian_add_task":
        m = re.match(r"^(?:(?:tolong|coba|mohon)\s+)?(?:tambah|tambahkan|catat|buat)\s+"
                     r"(?:tugas|target|checklist|fokus)\s+(?:harian(?: obsidian)?|(?:di )?obsidian|skill|kuliah|proyek|playbook)"
                     r"\s*[:,]?\s+(.+)$", raw, re.I)
        if m:
            if out["category"] == "daily":
                out["task"] = m[1].strip()
            else:
                title, task = parse_cat_body(out["category"], m[1])
                out.update(topic=title, task=task or title)
        return out
    if name == "obsidian_daily_log":
        m = _VOICE_DAILY_PREFIX_RE.match(raw)
        if m and m[1].strip():
            out["content"] = m[1].strip()
        return out
    if name == "obsidian_add_note":
        cat = str(out.get("category") or "inbox")
        if cat == "inbox":
            m = _VOICE_INBOX_PREFIX_RE.match(raw)
            if m and m[1].strip():
                t, c = parse_cat_body("inbox", m[1].strip())
                out["topic"], out["content"] = t, c
        else:
            m = _VOICE_CAT_PREFIX_RE.match(raw)
            if m and m[1].strip():
                t, c = parse_cat_body(cat, m[1].strip())
                if c:
                    out["topic"], out["content"] = t, c
    return out


# ───────────────────────── Public Status (for HUD / API) ─────────────────────────

def obsidian_status() -> dict:
    """Return structured vault summary for HUD Control Panel & diagnostics."""
    v = vault_path()
    if not v or not v.is_dir():
        return {
            "available": False,
            "vault": str(config.OBSIDIAN_VAULT or DEFAULT_VAULT),
            "name": "",
            "counts": {"skill": 0, "proyek": 0, "kuliah": 0, "playbook": 0, "daily": 0, "inbox": 0, "total": 0},
            "skills": [],
            "recent": [],
        }

    notes = iter_vault_notes(v)
    counts = {"skill": 0, "proyek": 0, "kuliah": 0, "playbook": 0, "daily": 0, "inbox": 0, "total": len(notes)}
    skills: list[dict] = []
    recent_rows: list[tuple[float, dict]] = []

    for p in notes:
        cat = _category_of(v, p)
        is_moc = p.stem.lower().endswith("moc")
        if cat in counts and not is_moc:
            counts[cat] += 1
        rel = p.relative_to(v).as_posix()
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        item = {"title": p.stem, "rel": rel, "category": cat, "mtime": round(mtime, 1)}
        if cat == "skill" and not is_moc:
            skills.append(item)
        if p.stem.lower() not in ("welcome", "untitled"):
            recent_rows.append((mtime, item))

    recent_rows.sort(key=lambda x: x[0], reverse=True)
    return {
        "available": True,
        "vault": str(v),
        "name": v.name,
        "counts": counts,
        "skills": skills[:20],
        "recent": [r[1] for r in recent_rows[:12]],
    }


_WIKILINK_RE = re.compile(r"!?\[\[([^\[\]]+)\]\]")
_INLINE_TAG_RE = re.compile(r"(?<!\w)#([A-Za-z][A-Za-z0-9_/-]{1,32})\b")
_AUTO_LINK_STOP = frozenset({
    "setup", "dev", "app", "home", "note", "notes", "catatan", "mode", "quick", "capture",
    "perintah", "template", "daily", "inbox", "skill", "proyek", "kuliah", "playbook", "web",
})
_SKILL_LEVELS = ["dasar", "bertumbuh", "menengah", "mahir", "ahli"]
_SKILL_LEVEL_ALIASES = {
    "pemula": "dasar", "awal": "dasar", "beginner": "dasar", "dasar": "dasar",
    "bertumbuh": "bertumbuh", "berkembang": "bertumbuh", "growing": "bertumbuh",
    "menengah": "menengah", "intermediate": "menengah", "lumayan": "menengah",
    "mahir": "mahir", "lanjutan": "mahir", "advanced": "mahir", "kuat": "mahir",
    "ahli": "ahli", "expert": "ahli", "master": "ahli",
}


def _extract_frontmatter_field(raw_text: str, key: str) -> str:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", (raw_text or "").lstrip("\ufeff"), re.DOTALL)
    if not m:
        return ""
    km = re.search(rf"^{re.escape(key)}:\s*([^\n#]+)", m.group(1), re.MULTILINE)
    return km.group(1).strip().strip('"\'') if km else ""


def _upsert_frontmatter_field(raw_text: str, key: str, value: str) -> str:
    raw = (raw_text or "").lstrip("\ufeff")
    m = re.match(r"^(---\s*\n)(.*?)(\n---\s*\n)", raw, re.DOTALL)
    if not m:
        return f"---\n{key}: {value}\n---\n\n{raw}"
    fm = m.group(2)
    if re.search(rf"^{re.escape(key)}:\s*.*$", fm, re.MULTILINE):
        fm = re.sub(rf"^{re.escape(key)}:\s*.*$", f"{key}: {value}", fm, count=1, flags=re.MULTILINE)
    else:
        fm = fm.rstrip() + f"\n{key}: {value}"
    return m.group(1) + fm + m.group(3) + raw[m.end():]


_extract_tasks = checklist.extract


def _revision(path: Path, raw: str) -> str:
    return hashlib.sha256(f"{path}\0{raw}".encode()).hexdigest()


def _editable_note(vault: Path, rel: str) -> Path:
    target = _safe_vault_file(vault, rel)
    parts = Path(rel).parts
    in_instruksi = len(parts) >= 3 and parts[0] == BRAIN_SYNC_FOLDER and parts[1] == "Instruksi"
    blocked_dir = any(part in SKIP_DIRS for part in parts) and not in_instruksi
    if (not target or target.suffix.lower() != ".md" or not target.is_file()
            or blocked_dir or target == vault / GENERATED_INDEX_NOTE
            or target.stat().st_size > MAX_NOTE_BYTES):
        raise ValueError("Catatan tidak tersedia untuk disunting.")
    return target


def _read_note(path: Path, revision: str | None = None) -> str:
    try:
        raw = path.read_bytes().decode("utf-8")
    except UnicodeError:
        raise ValueError("Catatan harus memakai format UTF-8.") from None
    if revision is not None and _revision(path, raw) != revision:
        raise ValueError("Catatan sudah berubah. Muat ulang sebelum melanjutkan.")
    return raw


def _auto_wikilink(vault: Path, text: str, *, self_stem: str = "") -> str:
    """Automatically convert plain mentions of existing Vault Skill/Project/Kuliah/Playbook notes
    into Obsidian `[[wikilinks]]`, skipping existing wikilinks, inline code, and URLs."""
    if not text or not vault or not vault.is_dir():
        return text
    self_norm = _norm_key(self_stem)
    # Build (pattern_phrase, target_stem) sorted longest-first
    alias_map: dict[str, str] = {}
    for p in iter_vault_notes(vault):
        cat = _category_of(vault, p)
        if cat not in ("skill", "proyek", "kuliah", "playbook"):
            continue
        stem = p.stem
        if stem.lower().endswith("moc") or _norm_key(stem) == self_norm:
            continue
        if len(stem) >= 3:
            alias_map.setdefault(stem.lower(), stem)
        # Distinctive sub-tokens for compound names like "Linux & Hyprland" or "Jaringan & Cyber"
        for tok in re.split(r"[\s&/+-]+", stem):
            low = tok.strip().lower()
            if len(low) >= 4 and low not in _AUTO_LINK_STOP and low != self_norm:
                alias_map.setdefault(low, stem)

    if not alias_map:
        return text

    # Protect existing wikilinks, inline code, and URLs from modification
    protected: list[str] = []

    def _stash(m: re.Match) -> str:
        protected.append(m.group(0))
        return f"\x00P{len(protected) - 1}\x00"

    work = re.sub(r"!?\[\[[^\]]+\]\]|`[^`]+`|https?://\S+", _stash, text)
    linked_targets: set[str] = set()
    for phrase in sorted(alias_map.keys(), key=len, reverse=True):
        target = alias_map[phrase]
        if target in linked_targets:
            continue
        pat = re.compile(rf"(?<![\w\[/])({re.escape(phrase)})(?![\w\]/])", re.IGNORECASE)
        m = pat.search(work)
        if not m:
            continue
        matched = m.group(1)
        replacement = f"[[{target}]]" if matched.lower() == target.lower() else f"[[{target}|{matched}]]"
        # Replace first occurrence only to keep prose clean and readable
        work = work[:m.start()] + _stash(type("M", (), {"group": lambda self, i=0, r=replacement: r})()) + work[m.end():]
        linked_targets.add(target)

    for idx, orig in enumerate(protected):
        work = work.replace(f"\x00P{idx}\x00", orig)
    return work


def _extract_tags(raw_text: str) -> list[str]:
    tags: list[str] = []
    seen: set[str] = set()
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", (raw_text or "").lstrip("\ufeff"), re.DOTALL)
    body = raw_text
    if m:
        fm = m.group(1)
        body = raw_text[m.end():]
        for t in re.findall(r"^\s*-\s*([A-Za-z0-9_/-]+)\s*$", fm, re.MULTILINE):
            low = t.strip().lower()
            if low and low not in seen:
                seen.add(low)
                tags.append(low)
        inline_fm = re.search(r"^tags:\s*\[([^\]]+)\]", fm, re.MULTILINE)
        if inline_fm:
            for t in inline_fm.group(1).split(","):
                low = t.strip().strip('"\'').lower()
                if low and low not in seen:
                    seen.add(low)
                    tags.append(low)
    body_no_code = re.sub(r"```.*?```", " ", body, flags=re.DOTALL)
    for t in _INLINE_TAG_RE.findall(body_no_code):
        low = t.strip().lower()
        if low and low not in seen:
            seen.add(low)
            tags.append(low)
    return tags[:12]


def _extract_wikilinks(raw_text: str) -> list[str]:
    body_no_code = re.sub(r"```.*?```", " ", raw_text or "", flags=re.DOTALL)
    out: list[str] = []
    seen: set[str] = set()
    for raw_target in _WIKILINK_RE.findall(body_no_code):
        target = raw_target.split("|", 1)[0].split("#", 1)[0].strip()
        if not target:
            continue
        key = target.lower()
        if key not in seen:
            seen.add(key)
            out.append(target)
    return out


def build_graph(
    *,
    include_tags: bool = True,
    include_memories: bool = False,
    include_digidaw_notes: bool = True,
    include_digidaw_brain: bool = True,
) -> dict:
    """Build a force-directed neural knowledge graph (nodes + edges) from the Obsidian Vault,
    optional synced Digidaw Notes, tag bridges, and optional Digidaw long-term memories."""
    v = vault_path()
    if not v or not v.is_dir():
        return {
            "available": False,
            "vault": str(config.OBSIDIAN_VAULT or DEFAULT_VAULT),
            "vault_name": "",
            "nodes": [],
            "edges": [],
            "stats": {"notes": 0, "tags": 0, "links": 0, "digidaw_notes": 0, "memories": 0},
        }

    # Collect vault notes (skip Welcome/Untitled/generated overview)
    raw_notes = [p for p in iter_vault_notes(v) if p.stem.lower() not in ("welcome", "untitled")]
    dn_dir = v / DIGIDAW_SYNC_FOLDER
    digidaw_sync_notes: list[Path] = []
    if include_digidaw_notes and dn_dir.is_dir() and not dn_dir.is_symlink():
        digidaw_sync_notes = sorted(
            p for p in dn_dir.iterdir()
            if not p.is_symlink() and p.is_file() and p.suffix.lower() == ".md" and not p.name.startswith(".")
        )[:40]

    nodes: list[dict] = []
    node_by_id: dict[str, dict] = {}
    id_by_rel_norm: dict[str, str] = {}
    id_by_stem_norm: dict[str, str] = {}
    raw_links_by_src: list[tuple[str, list[str]]] = []
    tag_to_notes: dict[str, list[str]] = {}

    heat_map: dict[str, float] = {}
    try:
        from digidaw import obsidian_brain
        heat_map = obsidian_brain.domain_heat(7)
    except Exception:
        heat_map = {}

    def _register_note(p: Path, forced_cat: str = "", force_editable: bool | None = None) -> str:
        rel_posix = p.relative_to(v).as_posix()
        nid = p.relative_to(v).with_suffix("").as_posix()
        cat = forced_cat or _category_of(v, p)
        if p.stem.lower() == "home" or p.stem.lower().endswith("moc"):
            cat = "moc"
        try:
            st = p.stat()
            mtime = round(st.st_mtime, 1)
            raw_txt = _read_note(p)
        except (OSError, ValueError):
            mtime = 0.0
            raw_txt = ""
        tags = _extract_tags(raw_txt)
        tasks = _extract_tasks(raw_txt)
        open_tasks = sum(1 for t in tasks if not t["done"])
        level = _extract_frontmatter_field(raw_txt, "level")
        status_val = _extract_frontmatter_field(raw_txt, "status")
        preview = _strip_frontmatter_and_md(raw_txt)
        if len(preview) > 220:
            preview = preview[:217].rsplit(" ", 1)[0] + "..."
        body_clean = re.sub(r"^---\s*\n.*?\n---\s*\n?", "", raw_txt.lstrip("\ufeff"), count=1, flags=re.DOTALL).strip()
        if len(body_clean) > 4000:
            body_clean = body_clean[:3997].rstrip() + "..."
        is_editable = (cat not in ("digidaw", "brain") and bool(mtime)) if force_editable is None else (force_editable and bool(mtime))
        node = {
            "id": nid,
            "title": p.stem,
            "category": cat,
            "rel": rel_posix,
            "tags": tags,
            "level": level,
            "status": status_val,
            "tasks": tasks[:25],
            "open_tasks": open_tasks,
            "orphan": False,
            "degree": 0,
            "heat": float(heat_map.get(p.stem, 0.0)),
            "preview": preview or "(catatan kosong)",
            "body": body_clean,
            "mtime": mtime,
            "revision": _revision(p, raw_txt),
            "editable": is_editable,
        }
        nodes.append(node)
        node_by_id[nid] = node
        id_by_rel_norm[_norm_key(nid)] = nid
        id_by_stem_norm.setdefault(_norm_key(p.stem), nid)
        raw_links_by_src.append((nid, _extract_wikilinks(raw_txt)))
        for t in tags:
            if t not in ("moc", "home"):
                tag_to_notes.setdefault(t, []).append(nid)
        return nid

    for p in raw_notes:
        _register_note(p)

    dn_ids: list[str] = []
    for p in digidaw_sync_notes:
        dn_ids.append(_register_note(p, forced_cat="digidaw"))

    brain_dir = v / BRAIN_SYNC_FOLDER
    brain_ids: list[str] = []
    if include_digidaw_brain and brain_dir.is_dir() and not brain_dir.is_symlink():
        for p in sorted(brain_dir.iterdir()):
            if not p.is_symlink() and p.is_file() and p.suffix.lower() == ".md" and not p.name.startswith("."):
                brain_ids.append(_register_note(p, forced_cat="brain", force_editable=False))
        inst_dir = brain_dir / "Instruksi"
        if inst_dir.is_dir() and not inst_dir.is_symlink():
            for p in sorted(inst_dir.iterdir()):
                if not p.is_symlink() and p.is_file() and p.suffix.lower() == ".md" and not p.name.startswith("."):
                    brain_ids.append(_register_note(p, forced_cat="brain", force_editable=True))

    edges: list[dict] = []
    seen_edges: set[tuple[str, str]] = set()

    def _add_edge(src: str, dst: str, kind: str) -> None:
        if not src or not dst or src == dst:
            return
        if src not in node_by_id or dst not in node_by_id:
            return
        pair = (src, dst) if src < dst else (dst, src)
        if pair in seen_edges:
            return
        seen_edges.add(pair)
        edges.append({"source": src, "target": dst, "kind": kind})
        node_by_id[src]["degree"] += 1
        node_by_id[dst]["degree"] += 1

    # 1. Resolve [[wikilinks]] between notes
    for src, targets in raw_links_by_src:
        for t in targets:
            t_norm = _norm_key(t)
            dst = id_by_rel_norm.get(t_norm) or id_by_stem_norm.get(t_norm)
            if dst:
                _add_edge(src, dst, "wikilink")

    # Connect synced Digidaw Notes to Home so they form a coherent cluster
    home_id = id_by_stem_norm.get("home")
    if dn_ids and home_id:
        for dnid in dn_ids:
            _add_edge(home_id, dnid, "digidaw")

    # 2. Optional tag bridge nodes (only tags shared by >= 2 notes to keep graph clean)
    tag_count = 0
    if include_tags:
        for tag, members in sorted(tag_to_notes.items()):
            uniq = list(dict.fromkeys(members))
            if len(uniq) < 2:
                continue
            tid = f"tag:{tag}"
            tnode = {
                "id": tid,
                "title": f"#{tag}",
                "category": "tag",
                "rel": "",
                "tags": [tag],
                "degree": 0,
                "preview": f"Tag #{tag} menghubungkan {len(uniq)} catatan di Vault Obsidian.",
                "body": "Catatan bertag #" + tag + ":\n" + "\n".join(f"- {node_by_id[m]['title']}" for m in uniq),
                "mtime": 0.0,
                "editable": False,
            }
            nodes.append(tnode)
            node_by_id[tid] = tnode
            tag_count += 1
            for m in uniq:
                _add_edge(m, tid, "tag")

    # 3. Optional Digidaw long-term memories cluster
    mem_count = 0
    if include_memories:
        try:
            import memory
            facts = [f.strip() for f in memory.all_facts() if f and f.strip()][:20]
        except Exception:
            facts = []
        if facts:
            hub_id = "memory:hub"
            hub = {
                "id": hub_id,
                "title": "Memori Digidaw",
                "category": "memory",
                "rel": "",
                "tags": ["memory"],
                "degree": 0,
                "preview": f"{len(facts)} fakta jangka panjang tersimpan di Digidaw.",
                "body": "\n".join(f"- {f}" for f in facts),
                "mtime": 0.0,
                "editable": False,
            }
            nodes.append(hub)
            node_by_id[hub_id] = hub
            if home_id:
                _add_edge(home_id, hub_id, "memory")
            for idx, fact in enumerate(facts):
                mid = f"memory:{idx}"
                short = fact if len(fact) <= 36 else fact[:33].rstrip() + "..."
                mnode = {
                    "id": mid,
                    "title": short,
                    "category": "memory",
                    "rel": "",
                    "tags": ["memory"],
                    "degree": 0,
                    "preview": fact,
                    "body": fact,
                    "mtime": 0.0,
                    "editable": False,
                }
                nodes.append(mnode)
                node_by_id[mid] = mnode
                _add_edge(hub_id, mid, "memory")
                mem_count += 1

    # Mark note orphans (0 wikilink edges to other notes) and count open tasks
    note_wikilink_deg: dict[str, int] = {}
    for e in edges:
        if e["kind"] == "wikilink":
            note_wikilink_deg[e["source"]] = note_wikilink_deg.get(e["source"], 0) + 1
            note_wikilink_deg[e["target"]] = note_wikilink_deg.get(e["target"], 0) + 1

    orphan_count = 0
    total_open_tasks = 0
    for n in nodes:
        if n["category"] not in ("tag", "memory", "moc"):
            is_orphan = note_wikilink_deg.get(n["id"], 0) == 0 and n["degree"] == 0
            n["orphan"] = is_orphan
            if is_orphan:
                orphan_count += 1
        total_open_tasks += int(n.get("open_tasks") or 0)

    return {
        "available": True,
        "vault": str(v),
        "vault_name": v.name,
        "nodes": nodes,
        "edges": edges,
        "stats": {
            "notes": len(raw_notes),
            "tags": tag_count,
            "links": len(edges),
            "digidaw_notes": len(dn_ids),
            "brain_notes": len(brain_ids),
            "memories": mem_count,
            "orphans": orphan_count,
            "open_tasks": total_open_tasks,
        },
    }


# ───────────────────────── Voice & AI Skills ─────────────────────────

def obsidian_daily_log(content: str) -> str:
    """Append a timestamped entry to today's Obsidian Daily Note ('catat harian ...', 'log harian obsidian ...')."""
    text = (content or "").strip()
    if not text:
        return f"Apa yang ingin ditambahkan ke catatan harian Obsidian, {T}?"
    v = vault_path(allow_missing=True)
    if not v:
        return f"Folder Vault Obsidian belum diatur, {T}."
    ensure_vault_structure(v)

    now = datetime.datetime.now()
    today_iso = now.strftime("%Y-%m-%d")
    now_hm = now.strftime("%H:%M")
    target = _safe_vault_file(v, Path("01-Daily") / f"{today_iso}.md")
    if not target:
        return f"Path catatan harian tidak valid, {T}."

    linked_text = _auto_wikilink(v, text, self_stem=today_iso)
    bullet = f"- **{now_hm}** — {linked_text}"
    with _lock:
        if target.is_file():
            existing = target.read_text(encoding="utf-8", errors="ignore")
            updated = _append_under_section(existing, "## Log Hari Ini", bullet)
        else:
            updated = (
                f"---\ntype: daily\ndate: {today_iso}\ntags:\n  - daily\n---\n\n"
                f"# {today_iso}\n\n## Fokus Hari Ini\n- [ ] \n\n"
                f"## Log Hari Ini\n{bullet}\n\n"
                f"## Yang Dipelajari Hari Ini\n- \n"
            )
        _atomic_write(target, updated)
    _sync_rag_quietly()
    return f"Sudah dicatat ke Daily Note Obsidian {today_iso}, {T}."


def obsidian_add_note(topic: str = "", content: str = "", category: str = "skill") -> str:
    """Create or append a structured Markdown note inside the Obsidian Vault ('catat skill Python: ...',
    'catat proyek Digidaw: ...', 'catat kuliah Jaringan: ...', 'catat playbook ...', 'catat ke obsidian ...').
    category: 'skill' | 'proyek' | 'kuliah' | 'playbook' | 'daily' | 'inbox'."""
    cat = _normalize_category(category)
    raw_topic = (topic or "").strip()
    raw_content = (content or "").strip()

    if cat == "daily":
        return obsidian_daily_log(raw_content or raw_topic)

    # Allow single-string "Topik: isi catatan" convenience when topic omitted
    if not raw_topic and ":" in raw_content:
        left, right = raw_content.split(":", 1)
        if 1 <= len(left.strip()) <= 50 and right.strip():
            raw_topic, raw_content = left.strip(), right.strip()

    if not raw_content:
        if raw_topic and cat == "inbox":
            raw_content, raw_topic = raw_topic, ""
        else:
            return f"Isi catatan untuk Obsidian masih kosong, {T}."

    v = vault_path(allow_missing=True)
    if not v:
        return f"Folder Vault Obsidian belum diatur, {T}."
    ensure_vault_structure(v)

    now = datetime.datetime.now()
    today_iso = now.strftime("%Y-%m-%d")
    now_hm = now.strftime("%H:%M")
    meta = CATEGORIES[cat]

    with _lock:
        if cat == "inbox" and not raw_topic:
            target = _safe_vault_file(v, Path("00-Inbox") / "Quick Capture.md")
            matched_existing = bool(target and target.is_file())
            title = "Quick Capture"
        else:
            matched = _find_note(v, raw_topic, category=cat) if raw_topic else None
            # Reuse existing note in the same category (or any category when inbox)
            if matched and (cat == "inbox" or _category_of(v, matched) == cat):
                target = matched
                matched_existing = True
                title = matched.stem
            else:
                title = _sanitize_title(raw_topic) or "Quick Capture"
                target = _safe_vault_file(v, Path(meta["folder"]) / f"{title}.md")
                matched_existing = bool(target and target.is_file())

        if not target:
            return f"Nama catatan '{raw_topic}' tidak valid untuk Obsidian, {T}."

        linked_content = _auto_wikilink(v, raw_content, self_stem=title)
        if matched_existing and target.is_file():
            existing = target.read_text(encoding="utf-8", errors="ignore")
            existing = _update_frontmatter_date(existing, today_iso)
            bullet = f"- **{today_iso} {now_hm}** — {linked_content}"
            updated = _append_under_section(existing, meta["section"], bullet)
            _atomic_write(target, updated)
            verb = "ditambahkan ke"
        else:
            created_text = _build_new_note(title, cat, linked_content, today_iso, now_hm)
            _atomic_write(target, created_text)
            verb = "dibuat di"

    _sync_rag_quietly()
    return f"Catatan {meta['label']} {verb} Obsidian '{title}', {T}."


def obsidian_list_notes(category: str = "") -> str:
    """List notes in the Obsidian Vault, optionally filtered by category: 'skill', 'proyek', 'kuliah', 'playbook', 'daily', 'inbox'."""
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}. Atur lokasinya di Control Panel."

    notes = [p for p in iter_vault_notes(v) if p.stem.lower() not in ("welcome", "untitled")]
    if not notes:
        return f"Vault Obsidian '{v.name}' masih kosong, {T}."

    cat_raw = (category or "").strip().lower()
    if cat_raw:
        cat = _normalize_category(cat_raw)
        meta = CATEGORIES[cat]
        items = [p.stem for p in notes if _category_of(v, p) == cat and not p.stem.lower().endswith("moc")]
        if not items:
            return f"Belum ada catatan {meta['label']} di Obsidian, {T}."
        shown = ", ".join(items[:10])
        more = f", dan {len(items) - 10} lainnya" if len(items) > 10 else ""
        return f"Ada {len(items)} catatan {meta['label']} di Obsidian, {T}: {shown}{more}."

    st = obsidian_status()
    c = st["counts"]
    parts = [f"{c[k]} {CATEGORIES[k]['label']}" for k in ("skill", "proyek", "kuliah", "playbook", "daily") if c.get(k)]
    summary = ", ".join(parts) if parts else f"{c['total']} catatan"
    skill_names = ", ".join(s["title"] for s in st["skills"][:6])
    if skill_names:
        return f"Vault Obsidian '{v.name}' berisi {summary}, {T}. Skill aktif: {skill_names}."
    return f"Vault Obsidian '{v.name}' berisi {summary}, {T}."


def obsidian_read_note(query: str) -> str:
    """Read a concise summary of a specific Obsidian note ('baca catatan skill Python', 'baca catatan obsidian Digidaw')."""
    q = (query or "").strip()
    if not q:
        return f"Catatan Obsidian mana yang ingin dibaca, {T}?"
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."
    target = _find_note(v, q)
    if not target or not target.is_file():
        return f"Catatan '{q}' tidak ditemukan di Vault Obsidian, {T}."

    raw = target.read_text(encoding="utf-8", errors="ignore")
    try:
        import rag_skills
        rag_skills._last.update(
            file=str(target),
            label=f"Obsidian: {target.stem}",
            question=f"Baca catatan Obsidian {target.stem}",
            full=raw,
            when=time.time(),
        )
    except Exception:
        pass

    spoken = _strip_frontmatter_and_md(raw)
    if not spoken:
        return f"Catatan Obsidian '{target.stem}' masih kosong, {T}."
    if len(spoken) > 420:
        spoken = spoken[:417].rsplit(" ", 1)[0] + "..."
    return f"Isi catatan Obsidian {target.stem}: {spoken}"


def obsidian_search(query: str) -> str:
    """Search across all Obsidian Vault notes (skills, projects, classes, playbooks, daily notes) completely offline
    ('cari di obsidian tentang PipeWire', 'cari catatan skill tentang FTS5')."""
    q = (query or "").strip()
    if not q:
        return f"Topik apa yang ingin dicari di Obsidian, {T}?"
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    import local_rag
    try:
        local_rag.sync_memories_and_notes(use_embed=False)
    except Exception as e:
        diag.warn_once("obsidian.search_sync", "sinkronisasi Obsidian sebelum pencarian gagal", e)

    hits = local_rag.search_chunks(q, top_k=5, kinds=("obsidian",))
    if not hits:
        # Fallback: direct title match
        direct = _find_note(v, q)
        if direct:
            return obsidian_read_note(direct.stem)
        return f"Saya tidak menemukan pembahasan tentang '{q}' di Vault Obsidian, {T}."

    context_blocks = []
    for i, h in enumerate(hits, 1):
        cit = local_rag._format_citation(h)
        context_blocks.append(f"[{i}. {cit}]\n{h['content']}")
    context = "\n\n".join(context_blocks)
    sys_prompt = (
        "Kamu menjawab pertanyaan berdasarkan catatan Vault Obsidian milik user di bawah ini. "
        "Jawab akurat HANYA dari konteks yang diberikan, ringkas (maksimal 3 kalimat lisan), bahasa Indonesia natural, "
        "tanpa markdown atau simbol, dan sebutkan nama catatan Obsidian yang relevan."
    )
    user_prompt = f"Pertanyaan user: {q}\n\n=== CATATAN OBSIDIAN ===\n{context}\n=== AKHIR ==="

    answer = ""
    try:
        import local_llm
        if local_llm.available():
            raw = local_llm.generate(sys_prompt, user_prompt, max_tokens=200, temperature=0.15)
            answer = re.sub(r"[*#_`>]+", "", raw or "").strip()
    except Exception as e:
        diag.warn_once("obsidian.local_llm", "sintesis Obsidian lokal gagal", e)

    if not answer:
        top = hits[0]
        snippet = re.sub(r"\s+", " ", top["content"]).strip()[:240]
        answer = f"Di {local_rag._format_citation(top)} tertulis: {snippet}, {T}."

    try:
        import rag_skills
        full_md = f"{answer}\n\n## Sumber Obsidian\n" + "\n\n".join(
            f"### {local_rag._format_citation(h)}\n{h['content']}" for h in hits
        )
        rag_skills._last.update(
            file=hits[0].get("path", ""),
            label=f"Obsidian: {q[:40]}",
            question=q,
            full=full_md,
            when=time.time(),
        )
    except Exception:
        pass
    return answer


def obsidian_open_note(query: str = "") -> str:
    """Open the Obsidian Vault or a specific note inside Obsidian ('buka catatan skill Python', 'buka catatan obsidian Home')."""
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    q = (query or "").strip()
    rel_no_ext = ""
    shown_name = v.name

    if q:
        if q.lower().endswith(".md"):
            target = _safe_vault_file(v, q)
            if target and not target.is_file():
                target = None
        else:
            target = _find_note(v, q)
        if not target:
            return f"Catatan '{q}' tidak ditemukan di Vault Obsidian, {T}."
        rel_no_ext = target.relative_to(v).with_suffix("").as_posix()
        shown_name = target.stem
    elif (v / "Home.md").is_file():
        rel_no_ext = "Home"
        shown_name = "Home"

    params = {"vault": v.name}
    if rel_no_ext:
        params["file"] = rel_no_ext
    uri = "obsidian://open?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)

    try:
        import oscompat
        oscompat.open_url(uri)
    except Exception as e:
        diag.warn_once("obsidian.open_uri", "gagal membuka URI Obsidian", e)
        return f"Gagal membuka Obsidian untuk '{shown_name}', {T}."
    return f"Membuka '{shown_name}' di Obsidian, {T}."


def sync_digidaw_notes_to_vault(vault: Path | None = None) -> dict:
    """Sync all `.txt`/`.md` notes from Digidaw Notes (`sc._notes_dir()`) into `06-Digidaw-Notes/`
    and rebuild the master overview note `Semua Catatan Digidaw.md` inside the Obsidian Vault."""
    import system_control as sc

    v = vault or vault_path(allow_missing=True)
    if not v:
        return {"ok": False, "error": "Folder Vault Obsidian belum ditemukan.", "digidaw_notes": 0, "vault_notes": 0}
    ensure_vault_structure(v)

    now = datetime.datetime.now()
    today_iso = now.strftime("%Y-%m-%d")
    now_stamp = now.strftime("%Y-%m-%d %H:%M")

    notes_dir = sc._notes_dir()
    synced_entries: list[dict] = []

    with _lock:
        if notes_dir.is_dir():
            src_files = sorted(
                (p for p in notes_dir.iterdir() if p.is_file() and p.suffix.lower() in (".txt", ".md")),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for src in src_files:
                try:
                    st = src.stat()
                    if st.st_size > MAX_NOTE_BYTES:
                        continue
                    raw_body = src.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    continue
                safe_name = _sanitize_title(src.stem) or "Catatan Digidaw"
                dst = _safe_vault_file(v, Path(DIGIDAW_SYNC_FOLDER) / f"{safe_name}.md")
                if not dst:
                    continue
                mtime_str = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
                md_text = (
                    f"---\ntype: digidaw-note\nsource: digidaw-notes\nsource_file: \"{src.name}\"\n"
                    f"updated: {mtime_str[:10]}\ntags:\n  - digidaw-notes\n---\n\n"
                    f"# {safe_name}\n\n"
                    f"> Sumber: `{src.name}` · Diperbarui {mtime_str}\n\n"
                    f"{raw_body or '*(catatan kosong)*'}\n"
                )
                if not dst.is_file() or dst.read_text(encoding="utf-8", errors="ignore") != md_text:
                    _atomic_write(dst, md_text)
                synced_entries.append({
                    "title": safe_name,
                    "rel": dst.relative_to(v).with_suffix("").as_posix(),
                    "mtime": mtime_str,
                    "body": raw_body,
                })

        # Gather all structured Obsidian vault notes (grouped by category)
        vault_notes = [
            p for p in iter_vault_notes(v)
            if p.stem.lower() not in ("welcome", "untitled", "home") and not p.stem.lower().endswith("moc")
        ]
        grouped: dict[str, list[dict]] = {k: [] for k in ("skill", "proyek", "kuliah", "playbook", "daily", "inbox")}
        for p in vault_notes:
            cat = _category_of(v, p)
            if cat not in grouped:
                continue
            try:
                raw_txt = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                raw_txt = ""
            preview = _strip_frontmatter_and_md(raw_txt)
            if len(preview) > 260:
                preview = preview[:257].rsplit(" ", 1)[0] + "..."
            grouped[cat].append({
                "title": p.stem,
                "rel": p.relative_to(v).with_suffix("").as_posix(),
                "preview": preview or "(kosong)",
            })

        total_vault = sum(len(v_list) for v_list in grouped.values())
        lines = [
            "---",
            "type: index",
            "tags:",
            "  - digidaw",
            "  - index",
            "  - moc",
            f"updated: {today_iso}",
            "---",
            "",
            "# Semua Catatan Digidaw",
            "",
            f"Diperbarui otomatis oleh **Digidaw** pada `{now_stamp}` · **{len(synced_entries)}** catatan dari *Digidaw Notes* + **{total_vault}** catatan terstruktur di Vault Obsidian. Kembali ke [[Home]].",
            "",
            "---",
            "",
            f"## Catatan Digidaw ({len(synced_entries)})",
            "",
        ]
        if synced_entries:
            for item in synced_entries[:50]:
                lines.append(f"### [[{item['rel']}|{item['title']}]]")
                lines.append(f"*Diperbarui {item['mtime']}*")
                lines.append("")
                snippet = item["body"] or "*(catatan kosong)*"
                if len(snippet) > 2000:
                    snippet = snippet[:1997].rstrip() + "... *(klik judul untuk isi lengkap)*"
                lines.append(snippet)
                lines.append("")
        else:
            lines.append("*(Belum ada file di folder Digidaw Notes.)*")
            lines.append("")

        cat_titles = [
            ("skill", "Skill & Pembelajaran"),
            ("proyek", "Proyek"),
            ("kuliah", "Kuliah"),
            ("playbook", "Playbook & SOP"),
            ("daily", "Catatan Harian (Daily Notes)"),
            ("inbox", "Inbox / Quick Capture"),
        ]
        lines.append("---")
        lines.append("")
        lines.append(f"## Catatan Vault Obsidian ({total_vault})")
        lines.append("")
        for cat_key, heading in cat_titles:
            items = grouped.get(cat_key) or []
            if not items:
                continue
            lines.append(f"### {heading} ({len(items)})")
            for it in items:
                lines.append(f"- **[[{it['rel']}|{it['title']}]]** — {it['preview']}")
            lines.append("")

        index_path = _safe_vault_file(v, GENERATED_INDEX_NOTE)
        if index_path:
            _atomic_write(index_path, "\n".join(lines).rstrip() + "\n")

    return {
        "ok": True,
        "vault": str(v),
        "index_file": GENERATED_INDEX_NOTE,
        "digidaw_notes": len(synced_entries),
        "vault_notes": total_vault,
    }


def obsidian_open_all_notes() -> str:
    """Sync all Digidaw Notes (`~/Documents/Digidaw Notes`) into the Obsidian Vault, build a complete overview page
    ('Semua Catatan Digidaw.md') containing all Digidaw notes and structured vault notes, and open it in Obsidian
    ('buka semua isi catatan digidaw di obsidian', 'buka semua catatan di obsidian')."""
    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."

    res = sync_digidaw_notes_to_vault(v)
    if not res.get("ok"):
        return f"{res.get('error') or 'Gagal menyiapkan catatan Obsidian'}, {T}."

    rel_no_ext = Path(GENERATED_INDEX_NOTE).stem
    uri = "obsidian://open?" + urllib.parse.urlencode(
        {"vault": v.name, "file": rel_no_ext},
        quote_via=urllib.parse.quote,
    )
    try:
        import oscompat
        oscompat.open_url(uri)
    except Exception as e:
        diag.warn_once("obsidian.open_all_uri", "gagal membuka semua catatan di Obsidian", e)
        return f"Catatan sudah disiapkan di '{rel_no_ext}', tetapi Obsidian gagal dibuka otomatis, {T}."

    return (
        f"Membuka semua isi catatan Digidaw di Obsidian, {T}: "
        f"{res['digidaw_notes']} catatan Digidaw dan {res['vault_notes']} catatan vault siap dilihat di '{rel_no_ext}'."
    )


# ───────────────────────── Second Brain v2: Linking, Skill Mastery, Tasks, Capture & Insights ─────────────────────────

def _ensure_link_in_note(path: Path, target_stem: str, today_iso: str) -> bool:
    """Append `- [[target_stem]]` under a related-links section if not already linked. Returns True if modified."""
    raw = path.read_text(encoding="utf-8", errors="ignore")
    if re.search(rf"\[\[{re.escape(target_stem)}(?:\|[^\]]+)?\]\]", raw, re.IGNORECASE):
        return False
    raw = _update_frontmatter_date(raw, today_iso)
    heading = "## Terkait"
    for cand in ("## Proyek Terkait", "## Stack & Skill Terkait", "## Terkait"):
        if re.search(rf"^{re.escape(cand)}\s*$", raw, re.MULTILINE | re.IGNORECASE):
            heading = cand
            break
    updated = _append_under_section(raw, heading, f"- [[{target_stem}]]")
    _atomic_write(path, updated)
    return True


def obsidian_link_notes(source: str, target: str) -> str:
    """Connect two Obsidian notes bidirectionally with `[[wikilinks]]` so they link in the Neural Graph
    ('hubungkan catatan Python ke Digidaw', 'tautkan skill Docker dengan proyek Digidaw')."""
    s_q = (source or "").strip()
    t_q = (target or "").strip()
    if not s_q or not t_q:
        return f"Sebutkan dua nama catatan Obsidian yang ingin dihubungkan, {T}."
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    p_src = _find_note(v, s_q)
    p_dst = _find_note(v, t_q)
    if not p_src:
        return f"Catatan '{s_q}' tidak ditemukan di Vault Obsidian, {T}."
    if not p_dst:
        return f"Catatan '{t_q}' tidak ditemukan di Vault Obsidian, {T}."
    if p_src.resolve() == p_dst.resolve():
        return f"Kedua nama mengarah ke catatan yang sama ('{p_src.stem}'), {T}."

    today_iso = datetime.date.today().isoformat()
    with _lock:
        c1 = _ensure_link_in_note(p_src, p_dst.stem, today_iso)
        c2 = _ensure_link_in_note(p_dst, p_src.stem, today_iso)
    if c1 or c2:
        _sync_rag_quietly()
        return f"Catatan '{p_src.stem}' dan '{p_dst.stem}' sudah dihubungkan dengan wikilink di Obsidian, {T}."
    return f"Catatan '{p_src.stem}' dan '{p_dst.stem}' memang sudah saling terhubung, {T}."


def _sync_skills_moc_row(vault: Path, title: str, level: str, status: str) -> None:
    moc = _safe_vault_file(vault, Path("02-Skills") / "Skills MOC.md")
    if not moc or not moc.is_file():
        return
    raw = moc.read_text(encoding="utf-8", errors="ignore")
    lines = raw.splitlines()
    row_re = re.compile(rf"^\|\s*\[\[{re.escape(title)}(?:\|[^\]]+)?\]\]\s*\|", re.IGNORECASE)
    found = False
    for i, ln in enumerate(lines):
        if row_re.match(ln):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            cur_lvl = level or (cells[1] if len(cells) > 1 else "dasar")
            cur_st = status or (cells[2] if len(cells) > 2 else "aktif")
            cur_proj = cells[3] if len(cells) > 3 else "—"
            lines[i] = f"| [[{title}]] | {cur_lvl} | {cur_st} | {cur_proj} |"
            found = True
            break
    if not found:
        insert_at = len(lines)
        for i, ln in enumerate(lines):
            if ln.strip().startswith("| ---"):
                j = i + 1
                while j < len(lines) and lines[j].strip().startswith("|"):
                    j += 1
                insert_at = j
                break
        lines.insert(insert_at, f"| [[{title}]] | {level or 'dasar'} | {status or 'aktif'} | — |")
    updated = _update_frontmatter_date("\n".join(lines).rstrip() + "\n", datetime.date.today().isoformat())
    _atomic_write(moc, updated)


def obsidian_update_skill(skill: str, level: str = "", status: str = "") -> str:
    """Update a Skill note's mastery level ('dasar'|'bertumbuh'|'menengah'|'mahir'|'ahli'|'naik')
    or status ('aktif'|'fokus'|'selesai'|'arsip') and sync `Skills MOC.md`
    ('naikkan level skill Python ke mahir', 'ubah status skill Jaringan jadi fokus')."""
    q = (skill or "").strip()
    if not q:
        return f"Skill mana yang ingin diperbarui di Obsidian, {T}?"
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    target = _find_note(v, q, category="skill")
    if not target or _category_of(v, target) != "skill":
        return f"Catatan skill '{q}' tidak ditemukan di folder 02-Skills, {T}."

    today_iso = datetime.date.today().isoformat()
    with _lock:
        raw = target.read_text(encoding="utf-8", errors="ignore")
        cur_level = _extract_frontmatter_field(raw, "level").lower() or "dasar"
        cur_status = _extract_frontmatter_field(raw, "status").lower() or "aktif"

        new_level = ""
        lvl_in = (level or "").strip().lower()
        if lvl_in in ("naik", "naikkan", "up", "+1"):
            idx = _SKILL_LEVELS.index(cur_level) if cur_level in _SKILL_LEVELS else 0
            new_level = _SKILL_LEVELS[min(len(_SKILL_LEVELS) - 1, idx + 1)]
        elif lvl_in:
            new_level = _SKILL_LEVEL_ALIASES.get(lvl_in, lvl_in)

        new_status = (status or "").strip().lower()
        if not new_level and not new_status:
            return f"Skill '{target.stem}' saat ini berada di level {cur_level} dengan status {cur_status}, {T}."

        if new_level:
            raw = _upsert_frontmatter_field(raw, "level", new_level)
        if new_status:
            raw = _upsert_frontmatter_field(raw, "status", new_status)
        raw = _update_frontmatter_date(raw, today_iso)
        _atomic_write(target, raw)
        _sync_skills_moc_row(v, target.stem, new_level or cur_level, new_status or cur_status)

    _sync_rag_quietly()
    changes = []
    if new_level:
        changes.append(f"level {new_level}")
    if new_status:
        changes.append(f"status {new_status}")
    return f"Skill Obsidian '{target.stem}' diperbarui ke {' dan '.join(changes)}, {T}."


# ───────────────────────── Vault-wide checklist ─────────────────────────

_TASK_HEADINGS = {
    "skill": "## Checklist / Target", "proyek": "## Checklist / Roadmap",
    "kuliah": "## Tugas & Deadline", "daily": "## Fokus Hari Ini",
    "playbook": "## Perintah / Checklist Cepat", "inbox": "## Tugas Masuk",
}


def task_board() -> dict:
    """Read all checklists directly from Markdown. No graph preview limit or dependency on RAG."""
    v = vault_path()
    today = datetime.date.today().isoformat()
    data = dict(available=bool(v), vault_name=v.name if v else "", today=today, notes=[], tasks=[], skipped=0)
    if not v:
        return data
    for p in iter_vault_notes(v):
        try:
            raw = _read_note(p)
        except (OSError, ValueError):
            data["skipped"] += 1
            continue
        rel = p.relative_to(v).as_posix()
        note = dict(rel=rel, title=p.stem, category=_category_of(v, p), revision=_revision(p, raw))
        data["notes"].append(note)
        for task in _extract_tasks(raw):
            data["tasks"].append({**task, **note})
    data["tasks"].sort(key=lambda t: (t["done"], t["due"] or "9999-12-31", t["rel"].casefold(), t["line"]))
    return data


def obsidian_list_tasks(period: str = "") -> str:
    """List Obsidian tasks. period can be 'hari ini', 'besok', 'terlambat', 'tanpa tenggat', 'selesai' or 'aktif'."""
    board = task_board()
    if not board["available"]:
        return f"Vault Obsidian belum ditemukan, {T}."
    period = (period or "aktif").strip().lower()
    today = board["today"]
    tasks = [t for t in board["tasks"] if t["done"] == (period == "selesai")]
    if period == "terlambat":
        tasks = [t for t in tasks if t["due"] and t["due"] < today]
    elif period == "tanpa tenggat":
        tasks = [t for t in tasks if not t["due"]]
    elif period not in ("aktif", "selesai"):
        try:
            day = checklist.parse_date(period)
        except ValueError as exc:
            return str(exc)
        tasks = [t for t in tasks if t["due"] == day]
    if not tasks:
        return f"Tidak ada tugas Obsidian {period}, {T}."
    examples = ". ".join(f"{t['text'][:110]} di {t['title']}" for t in tasks[:4])
    more = " Buka papan tugas Obsidian untuk melihat sisanya." if len(tasks) > 4 else ""
    return f"Ada {len(tasks)} tugas Obsidian {period}. {examples}.{more}"


def _append_task(v: Path, task: str, topic: str, category: str, due: str, rel: str, revision: str | None) -> dict:
    text, due = checklist.entry(task, due)
    today = datetime.date.today().isoformat()
    cat = _normalize_category(category)
    if rel:
        target = _editable_note(v, rel)
        cat = _category_of(v, target)
    elif cat == "daily" or not topic.strip():
        cat = "daily"
        target = _safe_vault_file(v, Path("01-Daily") / f"{today}.md")
    else:
        title = _sanitize_title(topic)
        if not title:
            raise ValueError("Nama catatan tidak valid.")
        # Fuzzy matches are useful for reading, but unsafe for a write (e.g. C++ vs C#).
        matches = [p for p in iter_vault_notes(v) if _category_of(v, p) == cat and p.stem.casefold() == title.casefold()]
        if len(matches) > 1:
            raise ValueError("Ada beberapa catatan dengan judul itu. Pilih catatan di papan tugas Obsidian.")
        target = matches[0] if matches else _safe_vault_file(v, Path(CATEGORIES[cat]["folder"]) / f"{title}.md")
    if not target:
        raise ValueError("Catatan target tidak valid.")
    if target.exists():
        target = _editable_note(v, target.relative_to(v).as_posix())
        original = _read_note(target, revision)
        raw = _update_frontmatter_date(original.replace("\r\n", "\n"), today)
    elif cat == "daily":
        original = ""
        raw = (f"---\ntype: daily\ndate: {today}\ntags:\n  - daily\n---\n\n# {today}\n\n"
               "## Fokus Hari Ini\n\n## Log Hari Ini\n- \n")
    else:
        original = ""
        raw = _build_new_note(target.stem, cat, f"Target awal: {text}", today, datetime.datetime.now().strftime("%H:%M"))
    linked = _auto_wikilink(v, text, self_stem=target.stem)
    if due:
        linked = checklist.with_marker(linked, "📅 " + due)
    updated = _append_under_section(raw, _TASK_HEADINGS.get(cat, "## Tugas"), f"- [ ] {linked}")
    if len(_extract_tasks(updated)) != len(_extract_tasks(raw)) + 1:
        raise ValueError("Tugas belum tersimpan. Periksa batas blok kode di catatan.")
    if "\r\n" in original:
        updated = updated.replace("\n", "\r\n")
    _atomic_write(target, updated)
    label = f"Daily Note Obsidian {today}" if cat == "daily" and target.stem == today else f"Obsidian '{target.stem}'"
    suffix = f" dengan tenggat {due}" if due else ""
    return {"ok": True, "message": f"Target ditambahkan ke {label}{suffix}, {T}.", "due": due}


def add_task(task: str, topic: str = "", category: str = "skill", due: str = "", *,
             rel: str = "", revision: str | None = None) -> dict:
    v = vault_path(allow_missing=not rel)
    if not v:
        return {"ok": False, "error": "Vault Obsidian belum ditemukan."}
    try:
        with _lock:
            result = _append_task(v, task, topic, category, due, rel, revision)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError:
        return {"ok": False, "error": "Gagal menyimpan tugas. Periksa akses ke catatan."}
    _sync_rag_quietly()
    return result


def obsidian_add_task(task: str, topic: str = "", category: str = "skill", due: str = "") -> str:
    """Add a checklist item to Obsidian. Optional due date in YYYY-MM-DD or Indonesian ('besok', 'lusa')."""
    result = add_task(task, topic, category, due)
    return result.get("message") or result["error"]


def toggle_task_in_note(rel: str, line_index: int, *, revision: str | None = None, due: str | None = None) -> dict:
    """Toggle a checklist or, if due is supplied, set/remove a deadline without changing completion."""
    v = vault_path()
    if not v:
        return {"ok": False, "error": "Vault Obsidian belum ditemukan."}
    try:
        with _lock:
            target = _editable_note(v, rel)
            raw = _read_note(target, revision)
            today = datetime.date.today().isoformat()
            updated, item = checklist.change(raw, line_index, today=today, due=due)
            if updated != raw:
                updated = _update_frontmatter_date(updated.replace("\r\n", "\n"), today)
                _atomic_write(target, updated.replace("\n", "\r\n") if "\r\n" in raw else updated)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError:
        return {"ok": False, "error": "Gagal memperbarui tugas. Periksa akses ke catatan."}
    _sync_rag_quietly()
    return dict(ok=True, done=item["done"], due=item["due"], task=item["text"], note=target.stem)


def _change_named_task(query: str, note: str, due: str | None) -> str:
    q = _norm_key(query)
    if not q:
        return f"Sebutkan nama tugas Obsidian, {T}."
    board = task_board()
    if not board["available"]:
        return f"Vault Obsidian belum ditemukan, {T}."
    candidates = [t for t in board["tasks"] if not t["done"]
                  and (not note or _norm_key(note) in (_norm_key(t["title"]), _norm_key(t["rel"][:-3])))]
    matches = [t for t in candidates if _norm_key(t["text"]) == q]
    if not matches:
        matches = [t for t in candidates if set(q.split()) <= set(_norm_key(t["text"]).split())]
    if not matches:
        return f"Tugas aktif yang cocok dengan '{query}' tidak ditemukan di Obsidian, {T}."
    if len(matches) > 1:
        return f"Ada {len(matches)} tugas yang cocok. Pilih satu di papan tugas Obsidian, {T}."
    item = matches[0]
    result = toggle_task_in_note(item["rel"], item["line"], revision=item["revision"], due=due)
    if not result["ok"]:
        return result["error"]
    change = f"dijadwalkan untuk {result['due']}" if due is not None else "ditandai selesai"
    return f"Tugas '{item['text']}' di catatan '{item['title']}' sudah {change}, {T}."


def obsidian_complete_task(query: str, note: str = "") -> str:
    """Mark one unambiguous open Obsidian checklist item as completed."""
    return _change_named_task(query, note, None)


def obsidian_reschedule_task(query: str, due: str, note: str = "") -> str:
    """Change one open Obsidian task's deadline, e.g. 'tunda tugas laporan di obsidian sampai besok'."""
    if not due.strip():
        return checklist.DATE_ERROR
    return _change_named_task(query, note, due)


def note_for_edit(rel: str) -> dict:
    """Fetch the complete editable body on demand, never the graph preview."""
    v = vault_path()
    if not v:
        return {"ok": False, "error": "Vault Obsidian belum ditemukan."}
    try:
        target = _editable_note(v, rel)
        raw = _read_note(target)
        fm = checklist.FRONTMATTER.match(raw)
        body = raw[fm.end():] if fm else raw.lstrip("\ufeff")
        if len(body.encode()) > 200_000:
            return {"ok": False, "error": "Catatan terlalu panjang. Sunting langsung di Obsidian."}
        return dict(ok=True, body=body, revision=_revision(target, raw))
    except (ValueError, OSError):
        return {"ok": False, "error": "Catatan tidak tersedia untuk disunting."}


def edit_note_body(rel: str, body: str, *, revision: str | None = None) -> dict:
    """Preserve frontmatter and reject stale edits from a different snapshot."""
    v = vault_path()
    if not v:
        return {"ok": False, "error": "Vault Obsidian belum ditemukan."}
    if not body.strip() or len(body.encode()) > 200_000:
        return {"ok": False, "error": "Isi catatan kosong atau terlalu panjang."}
    try:
        with _lock:
            target = _editable_note(v, rel)
            raw = _read_note(target, revision)
            fm = checklist.FRONTMATTER.match(raw)
            prefix = fm[0] if fm else ("\ufeff" if raw.startswith("\ufeff") else "")
            prefix = _update_frontmatter_date(prefix.replace("\r\n", "\n"), datetime.date.today().isoformat())
            updated = prefix + body.replace("\r\n", "\n")
            _atomic_write(target, updated.replace("\n", "\r\n") if "\r\n" in raw else updated)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError:
        return {"ok": False, "error": "Gagal menyimpan catatan."}
    _sync_rag_quietly()
    return {"ok": True, "message": f"Catatan '{target.stem}' tersimpan.", "title": target.stem}


def obsidian_save_last_analysis(topic: str = "", category: str = "inbox") -> str:
    """Save the most recent Digidaw document analysis (`rag_skills._last`) or web research (`web_agent._last()`)
    directly into the Obsidian Vault with YAML frontmatter, citations, and auto-wikilinks
    ('simpan hasil analisis ke obsidian', 'simpan hasil riset ke obsidian')."""
    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    ensure_vault_structure(v)

    rag_item = {}
    web_item = {}
    try:
        import rag_skills
        if rag_skills._last and rag_skills._last.get("full"):
            rag_item = dict(rag_skills._last)
    except Exception:
        pass
    try:
        import web_agent
        wl = web_agent._last()
        if wl and (wl.get("details") or wl.get("answer")):
            web_item = dict(wl)
    except Exception:
        pass

    rag_ts = float(rag_item.get("when") or 0)
    web_ts = float(web_item.get("at") or web_item.get("when") or 0)

    if not rag_item and not web_item:
        return f"Belum ada hasil analisis dokumen atau riset web yang bisa disimpan ke Obsidian, {T}."

    use_rag = bool(rag_item) and (not web_item or rag_ts >= web_ts)
    today_iso = datetime.date.today().isoformat()
    now_hm = datetime.datetime.now().strftime("%H:%M")
    cat = _normalize_category(category)
    meta = CATEGORIES[cat]

    if use_rag:
        raw_title = (topic or "").strip() or str(rag_item.get("label") or "Hasil Analisis")
        body_text = str(rag_item.get("full") or "").strip()
        src_line = f"- **Sumber:** `{rag_item['file']}`\n" if rag_item.get("file") else ""
        q_line = f"- **Pertanyaan:** {rag_item.get('question', '')}\n" if rag_item.get("question") else ""
        source_tag = "analisis"
    else:
        raw_title = (topic or "").strip() or str(web_item.get("topic") or web_item.get("query") or "Hasil Riset Web")
        body_text = str(web_item.get("details") or web_item.get("answer") or "").strip()
        sources = web_item.get("sources") or []
        src_md = "\n".join(
            f"- [{s.get('title') or s.get('url')}]({s.get('url')})"
            for s in sources[:8] if isinstance(s, dict) and s.get("url")
        )
        src_line = f"\n## Referensi Web\n{src_md}\n" if src_md else ""
        q_line = ""
        source_tag = "riset"

    title = _sanitize_title(raw_title) or f"Hasil {source_tag.capitalize()} {today_iso}"
    target = _safe_vault_file(v, Path(meta["folder"]) / f"{title}.md")
    if not target:
        return f"Nama catatan '{raw_title}' tidak valid untuk Obsidian, {T}."

    linked_body = _auto_wikilink(v, body_text, self_stem=title)
    md = (
        f"---\ntype: {meta['type']}\nsource: {source_tag}\ntags:\n  - {meta['tag']}\n  - {source_tag}\n"
        f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
        f"# {title}\n\nBagian dari {meta['moc']}.\n\n"
        f"{q_line}{src_line if use_rag else ''}\n## Ringkasan ({today_iso} {now_hm})\n\n"
        f"{linked_body}\n{src_line if not use_rag else ''}"
    )
    with _lock:
        _atomic_write(target, md)
    _sync_rag_quietly()
    return f"Hasil {source_tag} sudah disimpan ke Obsidian '{title}', {T}."


def obsidian_save_dev_log(project: str = "") -> str:
    """Record current coding project git status/changes into both `04-Proyek/<Project>.md` and today's Daily Note
    ('catat progres koding ke obsidian', 'simpan log koding digidaw ke obsidian')."""
    import agent_monitor

    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    ensure_vault_structure(v)

    projects = agent_monitor._discover_projects()
    chosen = None
    pq = (project or "").strip().lower()
    if pq:
        for p in projects:
            if pq == p["name"].lower() or pq in p["name"].lower():
                chosen = p
                break
    elif projects:
        chosen = projects[0]

    if not chosen:
        return f"Proyek koding '{project}' tidak ditemukan, {T}."

    gs = agent_monitor.git_summary(chosen["path"])
    changed = gs.get("files") or []
    branch = gs.get("branch") or "main"
    if changed:
        shown = ", ".join(f"`{f}`" for f in changed[:6])
        more = f" (+{len(changed) - 6} file lainnya)" if len(changed) > 6 else ""
        entry = f"Progres cabang `{branch}`: {len(changed)} file diubah ({shown}{more})."
    else:
        entry = f"Cabang `{branch}` bersih (tidak ada perubahan belum di-commit)."

    res_proj = obsidian_add_note(topic=chosen["name"], content=entry, category="proyek")
    obsidian_daily_log(f"Koding {chosen['name']}: {entry}")
    return f"Log koding proyek '{chosen['name']}' dicatat ke Obsidian (Proyek & Daily Note), {T}. {res_proj.split(',', 1)[0]}."


def obsidian_daily_recap() -> str:
    """Write Digidaw's automated end-of-day activity recap into today's Obsidian Daily Note
    ('rekap hari ini ke obsidian', 'simpan rangkuman hari ini ke obsidian')."""
    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    ensure_vault_structure(v)

    try:
        import daily
        recap = (daily.daily_recap() or "").strip()
    except Exception:
        recap = ""
    if not recap:
        recap = "Belum ada data aktivitas hari ini untuk direkap."

    now = datetime.datetime.now()
    today_iso = now.strftime("%Y-%m-%d")
    now_hm = now.strftime("%H:%M")
    target = _safe_vault_file(v, Path("01-Daily") / f"{today_iso}.md")
    if not target:
        return f"Path catatan harian tidak valid, {T}."

    linked = _auto_wikilink(v, recap, self_stem=today_iso)
    with _lock:
        if target.is_file():
            raw = target.read_text(encoding="utf-8", errors="ignore")
            updated = _append_under_section(raw, "## Rekap Otomatis Digidaw", f"- **{now_hm}** — {linked}")
        else:
            updated = (
                f"---\ntype: daily\ndate: {today_iso}\ntags:\n  - daily\n---\n\n# {today_iso}\n\n"
                f"## Rekap Otomatis Digidaw\n- **{now_hm}** — {linked}\n"
            )
        _atomic_write(target, updated)
    _sync_rag_quietly()
    return f"Rekap hari ini sudah disimpan ke Daily Note Obsidian {today_iso}, {T}."


def obsidian_quiz(topic: str = "") -> str:
    """Generate 2–3 active-recall quiz questions from an Obsidian Skill/Kuliah/Playbook note to test mastery
    ('uji skill Python saya', 'kuis catatan Jaringan', 'tes pemahaman Linux')."""
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    q = (topic or "").strip()
    target = _find_note(v, q) if q else None
    if not target and not q:
        skills = [p for p in iter_vault_notes(v) if _category_of(v, p) == "skill" and not p.stem.lower().endswith("moc")]
        target = skills[0] if skills else None
    if not target or not target.is_file():
        return f"Catatan '{q}' tidak ditemukan di Vault Obsidian untuk dijadikan kuis, {T}."

    raw = target.read_text(encoding="utf-8", errors="ignore")
    clean = strip_frontmatter_for_rag(raw)
    if len(clean) < 30:
        return f"Catatan '{target.stem}' masih terlalu singkat untuk dibuat kuis, {T}."

    sys_prompt = (
        "Kamu adalah mentor belajar. Dari catatan Obsidian milik user di bawah ini, buat TEPAT 2 pertanyaan kuis "
        "active-recall singkat dalam bahasa Indonesia yang menguji pemahaman konsep inti (tanpa langsung membocorkan jawabannya, "
        "tanpa markdown bintang/pagar, enak didengar lewat suara)."
    )
    user_prompt = f"Catatan: {target.stem}\n\n{clean[:2200]}"

    answer = ""
    try:
        import local_llm
        if local_llm.available():
            out = local_llm.generate(sys_prompt, user_prompt, max_tokens=220, temperature=0.35)
            answer = re.sub(r"[*#_`>]+", "", out or "").strip()
    except Exception:
        answer = ""

    if not answer:
        # 100% deterministic offline fallback from headings/bullets
        bullets = []
        for ln in clean.splitlines():
            s = ln.strip()
            if s.startswith("- ") and len(s) > 14 and not s.startswith("- **20"):
                bullets.append(re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", re.sub(r"\[\[([^\]]+)\]\]", r"\1", s[2:])).strip())
        if bullets:
            q1 = f"Pertama, jelaskan dengan kata-kata sendiri apa fungsi atau cara kerja dari: {bullets[0][:110]}?"
            q2 = (f" Kedua, bagaimana penerapan {bullets[1][:110]}?" if len(bullets) > 1 else "")
            answer = f"Kuis cepat catatan {target.stem}, {T}. {q1}{q2}"
        else:
            answer = f"Kuis cepat {target.stem}, {T}: sebutkan dua konsep inti paling penting yang sudah Anda catat di {target.stem}."

    return answer


def obsidian_vault_insights() -> str:
    """Audit the Obsidian Vault: reports skill mastery levels, orphan notes (0 links), pending checklist tasks,
    and most connected hubs ('audit vault obsidian', 'cek catatan yatim di obsidian', 'ringkas progres skill saya')."""
    v = vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    g = build_graph(include_tags=False, include_memories=False, include_digidaw_notes=False)
    nodes = g["nodes"]
    skills = [n for n in nodes if n["category"] == "skill"]
    orphans = [n["title"] for n in nodes if n.get("orphan")]

    pending_tasks: list[tuple[str, str]] = []
    for n in nodes:
        for t in n.get("tasks") or []:
            if not t["done"]:
                pending_tasks.append((n["title"], t["text"]))

    top_hubs = sorted(
        (n for n in nodes if n["category"] != "moc"),
        key=lambda x: x["degree"],
        reverse=True,
    )[:3]

    parts: list[str] = []
    if skills:
        by_lvl: dict[str, int] = {}
        for s in skills:
            lv = s.get("level") or "dasar"
            by_lvl[lv] = by_lvl.get(lv, 0) + 1
        lvl_txt = ", ".join(f"{cnt} {lv}" for lv, cnt in by_lvl.items())
        parts.append(f"{len(skills)} skill aktif ({lvl_txt})")
    if top_hubs and top_hubs[0]["degree"] > 0:
        parts.append("hub terkuat: " + ", ".join(f"{h['title']} ({h['degree']} link)" for h in top_hubs if h["degree"] > 0))
    if orphans:
        parts.append(f"{len(orphans)} catatan yatim belum terhubung ({', '.join(orphans[:4])})")
    else:
        parts.append("tidak ada catatan yatim")
    if pending_tasks:
        sample = "; ".join(f"{t} ({nt})" for nt, t in pending_tasks[:2])
        parts.append(f"{len(pending_tasks)} tugas belum selesai, di antaranya: {sample}")
    else:
        parts.append("tidak ada tugas tertunda")

    return f"Audit Vault Obsidian '{v.name}', {T}: " + ". ".join(parts) + "."


def obsidian_sync_brain() -> str:
    """Export a live, non-secret mirror of Digidaw's entire brain (all registered skills, AI architecture,
    memories, habits, routines, automations, agenda/alarms/classes, coding projects, and diagnostics)
    into `07-Otak-Digidaw/` inside the Obsidian Vault ('sinkronkan otak digidaw ke obsidian')."""
    from digidaw import obsidian_brain

    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    res = obsidian_brain.sync_brain_to_vault(v)
    if not res.get("ok"):
        return f"{res.get('error') or 'Gagal menyinkronkan otak Digidaw'}, {T}."
    return (
        f"Isi otak Digidaw sudah disinkronkan ke Obsidian ({res['folder']}), {T}: "
        f"{res['skills']} skill, {res['memories']} memori, {res['routines']} rutinitas, "
        f"dan {res['projects']} proyek dalam {res['total_files']} catatan saling terhubung."
    )


def obsidian_open_brain() -> str:
    """Sync Digidaw's live brain mirror (`07-Otak-Digidaw/`) and open the central 'Otak Digidaw' hub note
    directly in Obsidian ('buka otak digidaw di obsidian', 'lihat isi otak digidaw')."""
    from digidaw import obsidian_brain

    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    res = obsidian_brain.sync_brain_to_vault(v)
    if not res.get("ok"):
        return f"{res.get('error') or 'Gagal menyiapkan otak Digidaw'}, {T}."
    uri = "obsidian://open?" + urllib.parse.urlencode(
        {"vault": v.name, "file": res["hub"]},
        quote_via=urllib.parse.quote,
    )
    try:
        import oscompat
        oscompat.open_url(uri)
    except Exception as e:
        diag.warn_once("obsidian.open_brain_uri", "gagal membuka Otak Digidaw di Obsidian", e)
        return f"Otak Digidaw sudah disinkronkan ({res['skills']} skill), tetapi Obsidian gagal dibuka otomatis, {T}."
    return (
        f"Membuka Otak Digidaw di Obsidian ({res['skills']} skill, {res['memories']} memori, "
        f"dan {res['total_files']} catatan otak siap dijelajahi), {T}."
    )


def morning_tasks_line() -> str:
    """Concise 1-sentence morning briefing summary of Obsidian tasks due today or overdue ('' when none)."""
    board = task_board()
    if not board.get("available"):
        return ""
    today = board["today"]
    due_today = [t for t in board["tasks"] if not t["done"] and t["due"] == today]
    overdue = [t for t in board["tasks"] if not t["done"] and t["due"] and t["due"] < today]
    if not due_today and not overdue:
        return ""
    bits: list[str] = []
    if due_today:
        bits.append(f"{len(due_today)} tugas hari ini")
    if overdue:
        bits.append(f"{len(overdue)} tugas terlambat")
    return f"Di Obsidian ada {' dan '.join(bits)}."


def obsidian_open_canvas() -> str:
    """Generate/update the native Obsidian Canvas (`07-Otak-Digidaw/Peta Otak Digidaw.canvas`) and open it in Obsidian
    ('buka canvas otak digidaw', 'buka peta otak digidaw di obsidian')."""
    from digidaw import obsidian_brain

    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    res = obsidian_brain.sync_brain_to_vault(v)
    if not res.get("ok"):
        return f"{res.get('error') or 'Gagal menyiapkan canvas otak Digidaw'}, {T}."
    uri = "obsidian://open?" + urllib.parse.urlencode(
        {"vault": v.name, "file": res["canvas"]},
        quote_via=urllib.parse.quote,
    )
    try:
        import oscompat
        oscompat.open_url(uri)
    except Exception as e:
        diag.warn_once("obsidian.open_canvas_uri", "gagal membuka canvas Otak Digidaw", e)
        return f"Canvas '{obsidian_brain.BRAIN_CANVAS}' sudah dibuat, tetapi Obsidian gagal dibuka otomatis, {T}."
    return f"Membuka papan visual Canvas Otak Digidaw di Obsidian, {T}."


def obsidian_reload_instructions() -> str:
    """Reload editable Two-Way Brain instructions (`Instruksi Pribadi.md`) and custom speech aliases
    (`Kamus Koreksi Suara.md`) from Obsidian ('muat ulang instruksi obsidian')."""
    from digidaw import obsidian_brain

    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    obsidian_brain.ensure_instruction_notes(v)
    obsidian_brain._inst_cache["mtime"] = -1.0
    prompt_txt = obsidian_brain.custom_instructions_prompt()
    n_rules = len([ln for ln in prompt_txt.splitlines() if ln.startswith("- ")])
    n_aliases = obsidian_brain.sync_custom_aliases(force=True)
    return f"Instruksi Obsidian dimuat ulang, {T}: {n_rules} aturan pribadi aktif dan {n_aliases} koreksi suara disinkronkan."


def obsidian_open_instructions() -> str:
    """Open the user-editable `Instruksi Pribadi.md` note directly in Obsidian ('buka instruksi digidaw di obsidian')."""
    from digidaw import obsidian_brain

    v = vault_path(allow_missing=True)
    if not v:
        return f"Vault Obsidian belum ditemukan, {T}."
    obsidian_brain.ensure_instruction_notes(v)
    rel_no_ext = obsidian_brain.INSTRUKSI_FILE.removesuffix(".md")
    uri = "obsidian://open?" + urllib.parse.urlencode(
        {"vault": v.name, "file": rel_no_ext},
        quote_via=urllib.parse.quote,
    )
    try:
        import oscompat
        oscompat.open_url(uri)
    except Exception as e:
        diag.warn_once("obsidian.open_inst_uri", "gagal membuka Instruksi Pribadi di Obsidian", e)
        return f"Gagal membuka Instruksi Pribadi di Obsidian, {T}."
    return f"Membuka Instruksi Pribadi Digidaw di Obsidian, {T}."


def obsidian_run_playbook(name: str) -> str:
    """Execute a validated SOP/Playbook note from `05-Playbooks/` containing a `digidaw-steps` block
    ('jalankan playbook Mode Fokus Kerja', 'jalankan sop presentasi')."""
    from digidaw import obsidian_brain
    return obsidian_brain.run_playbook(name)


def obsidian_weekly_review() -> str:
    """Generate this week's Obsidian Weekly Review note (`01-Daily/Weekly-YYYY-Www.md`) summarizing Daily Notes,
    updated skills/projects, completed vs overdue tasks, and Digidaw 7-day usage ('buat review mingguan di obsidian')."""
    from digidaw import obsidian_brain

    res = obsidian_brain.generate_weekly_review()
    if not res.get("ok"):
        return f"{res.get('error') or 'Gagal membuat review mingguan'}, {T}."
    return (
        f"Review mingguan '{res['title']}' sudah dibuat di Obsidian, {T}: "
        f"{res['daily_count']} catatan harian, {res['done_week']} tugas selesai minggu ini, "
        f"dan {res['open_tasks']} tugas aktif ({res['overdue']} terlambat)."
    )


AI_TOOLS = [
    obsidian_add_note,
    obsidian_daily_log,
    obsidian_list_notes,
    obsidian_read_note,
    obsidian_search,
    obsidian_open_note,
    obsidian_open_all_notes,
    obsidian_link_notes,
    obsidian_update_skill,
    obsidian_add_task,
    obsidian_complete_task,
    obsidian_list_tasks,
    obsidian_reschedule_task,
    obsidian_save_last_analysis,
    obsidian_save_dev_log,
    obsidian_daily_recap,
    obsidian_quiz,
    obsidian_vault_insights,
    obsidian_sync_brain,
    obsidian_open_brain,
    obsidian_open_canvas,
    obsidian_reload_instructions,
    obsidian_open_instructions,
    obsidian_run_playbook,
    obsidian_weekly_review,
]
