"""
Live Two-Way Brain Bridge between Digidaw and Obsidian (`07-Otak-Digidaw/`).

Provides 6 integrated capabilities:
1. Full Brain Mirror (`sync_brain_to_vault`) — 15 richly linked Markdown notes covering all live skills
   (`brain.ALL_SKILLS`), AI architecture, memories, habits, routines, automations, agenda/alarms/classes,
   coding projects, and self-health (never exporting API keys, tokens, PINs, or secrets).
2. Hebbian Usage Analytics (`tool_usage_7d`, `domain_heat`, `domain_for_tool`) — tracks 7-day real tool
   frequency from `daily.py` so active brain lobes glow brighter in `/graph` and surface in Obsidian.
3. Native Obsidian Canvas (`Peta Otak Digidaw.canvas`) — JSON Canvas 1.0 interactive visual board.
4. Two-Way Brain (`07-Otak-Digidaw/Instruksi/`) — user-editable `Instruksi Pribadi.md` (injected live into
   AI prompts via mtime cache) and `Kamus Koreksi Suara.md` (synced live into `habits.learn_alias`).
5. Executable Playbooks (`parse_playbook_steps`, `run_playbook`) — run validated `digidaw-steps` blocks
   from `05-Playbooks/*.md` safely via `routines.understood` + `protocols._run_steps`.
6. Weekly Review (`generate_weekly_review`) + Debounced Event Auto-Sync (`start_auto_sync`).
"""
from __future__ import annotations

import datetime
import inspect
import json
import os
import re
import threading
import time
from pathlib import Path

import config

BRAIN_FOLDER = "07-Otak-Digidaw"
BRAIN_HUB = "Otak Digidaw"
BRAIN_CANVAS = "Peta Otak Digidaw.canvas"
INSTRUKSI_FOLDER = "07-Otak-Digidaw/Instruksi"
INSTRUKSI_FILE = f"{INSTRUKSI_FOLDER}/Instruksi Pribadi.md"
KAMUS_FILE = f"{INSTRUKSI_FOLDER}/Kamus Koreksi Suara.md"

SKILL_DOMAINS: list[dict] = [
    {
        "slug": "Skill Suara, AI & Riset",
        "tag": "skill-ai",
        "color": "6",
        "summary": "Otak Gemini/Ollama, riset web mendalam, berita pagi, fakta cepat, generator gambar/dokumen, panggilan nama, dan pembatalan cepat.",
        "links": ["[[Otak Digidaw]]", "[[Daftar Skill Digidaw]]", "[[Arsitektur & Koneksi AI]]", "[[AI & LLM]]"],
        "modules": {"ai_skills", "brain", "generator", "morning_report", "name_spotter", "quick_facts", "web_agent", "assist", "undo"},
    },
    {
        "slug": "Skill Desktop, Jendela & Gestur",
        "tag": "skill-desktop",
        "color": "5",
        "summary": "Kontrol Hyprland/Wayland, ruang kerja, AT-SPI2 klik instan, agen layar, Gesture Mode v3 kamera, HUD Desktop & Mobile, serta pengaturan cepat.",
        "links": ["[[Otak Digidaw]]", "[[Daftar Skill Digidaw]]", "[[Rutinitas, Otomasi & Ruang Kerja]]", "[[Linux & Hyprland]]", "[[Hyprland Setup]]"],
        "modules": {"gesture_mouse", "hud_server", "mobile_server", "pc_control", "screen_agent", "screen_context", "window_manager_linux", "workspace_sessions", "setup_manager"},
    },
    {
        "slug": "Skill Dev, Proyek & Sysadmin",
        "tag": "skill-dev",
        "color": "4",
        "summary": "Kokpit agen koding (Antigravity/Claude/Codex), pembuat proyek, pembersih penyimpanan Arch Linux, sysadmin port/service/update, keamanan, dan file tools.",
        "links": ["[[Otak Digidaw]]", "[[Daftar Skill Digidaw]]", "[[Proyek & Agen Koding]]", "[[Python]]", "[[Linux & Hyprland]]", "[[Jaringan & Cyber]]"],
        "modules": {"agent_monitor", "antigravity_analysis", "file_tools", "project_builder", "security_scan", "sysadmin", "system_control"},
    },
    {
        "slug": "Skill Memori, RAG & Obsidian",
        "tag": "skill-memori",
        "color": "5",
        "summary": "Memori semantik jangka panjang, pencarian dokumen lokal offline (SQLite FTS5 + BM25), analisis PDF/Word/PPT, serta Obsidian Second Brain & Papan Tugas.",
        "links": ["[[Otak Digidaw]]", "[[Daftar Skill Digidaw]]", "[[Memori Digidaw]]", "[[AI & LLM]]", "[[Home]]"],
        "modules": {"local_rag", "mind", "obsidian_notes", "rag_skills"},
    },
    {
        "slug": "Skill Harian, Jadwal & Komunikasi",
        "tag": "skill-harian",
        "color": "3",
        "summary": "Alarm 100%, timer, pengingat, agenda & Google Calendar, jadwal kuliah & Mode Kuliah, cuaca, WhatsApp & ringkasan notifikasi lokal, rekap harian, dan tidur.",
        "links": ["[[Otak Digidaw]]", "[[Daftar Skill Digidaw]]", "[[Agenda, Alarm & Jadwal Kuliah]]", "[[Kuliah MOC]]"],
        "modules": {"agenda", "alarm_sounds", "alarms", "daily", "everyday", "gcal_sync", "jadwal_kuliah", "notifications", "weather", "whatsapp"},
    },
    {
        "slug": "Skill Media, Smart Home & Otomasi",
        "tag": "skill-otomasi",
        "color": "1",
        "summary": "Pemutar YouTube/Spotify, lampu pintar Tuya, lampu keyboard RGB 4-zona, rutinitas suara, aturan otomatis IF-THEN, pemantau latar, dan penyembuhan diri (self-health).",
        "links": ["[[Otak Digidaw]]", "[[Daftar Skill Digidaw]]", "[[Rutinitas, Otomasi & Ruang Kerja]]", "[[Kesehatan & Diagnostik Digidaw]]"],
        "modules": {"automations", "diagnostics", "home_auto", "keyboard_light", "media", "metrics", "protocols", "self_health", "smarthome", "watchers"},
    },
]

_MOD_TO_DOMAIN: dict[str, str] = {
    mod: d["slug"] for d in SKILL_DOMAINS for mod in d["modules"]
}

_inst_cache = {"path": "", "mtime": -1.0, "text": ""}
_alias_cache = {"path": "", "mtime": -1.0, "count": 0}
_sync_lock = threading.Lock()
_sync_timer: threading.Timer | None = None
_auto_started = False


# ───────────────────────── Domain Mapping & Hebbian Usage ─────────────────────────

def domain_for_tool(tool_name: str, module_name: str = "") -> str:
    """Resolve the Skill Domain slug for any tool/module (used by Live Neural Firing & Hebbian scaling)."""
    if module_name and module_name in _MOD_TO_DOMAIN:
        return _MOD_TO_DOMAIN[module_name]
    try:
        import brain
        for fn in getattr(brain, "ALL_SKILLS", []):
            if getattr(fn, "__name__", "") == tool_name:
                mod = getattr(fn, "__module__", "")
                return _MOD_TO_DOMAIN.get(mod, SKILL_DOMAINS[0]["slug"])
    except Exception:
        pass
    return SKILL_DOMAINS[0]["slug"]


def tool_usage_7d(days: int = 7) -> dict[str, int]:
    """Return real per-tool call counts over the last `days` days from `daily.py`."""
    counts: dict[str, int] = {}
    try:
        import daily
        today = datetime.date.today()
        for offset in range(max(1, days)):
            day_str = (today - datetime.timedelta(days=offset)).isoformat()
            data = daily._load(day_str)
            tools = data.get("tools") if isinstance(data, dict) else None
            if isinstance(tools, dict):
                for name, cnt in tools.items():
                    if isinstance(cnt, (int, float)) and cnt > 0:
                        counts[str(name)] = counts.get(str(name), 0) + int(cnt)
    except Exception:
        pass
    return counts


def domain_heat(days: int = 7) -> dict[str, float]:
    """Normalized 0.0..1.0 Hebbian activity heat per Skill Domain slug over the last `days` days."""
    usage = tool_usage_7d(days)
    if not usage:
        return {}
    by_dom: dict[str, int] = {}
    for tool_name, cnt in usage.items():
        dom = domain_for_tool(tool_name)
        by_dom[dom] = by_dom.get(dom, 0) + cnt
    peak = max(by_dom.values()) if by_dom else 1
    return {dom: round(min(1.0, cnt / peak), 3) for dom, cnt in by_dom.items()}


# ───────────────────────── Helpers ─────────────────────────

def _md_escape(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().replace("|", "\\|")


def _first_doc_line(fn) -> str:
    doc = inspect.getdoc(fn) or ""
    if not doc:
        return ""
    flat = re.sub(r"\s+", " ", doc).strip()
    if len(flat) > 150:
        cut = flat.find(". ", 40, 150)
        flat = flat[:cut + 1] if cut > 0 else flat[:147].rsplit(" ", 1)[0] + "..."
    return flat


def _skill_params(fn) -> str:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return ""
    names = [p.name for p in sig.parameters.values() if p.name != "self"]
    return ", ".join(names[:4]) + ("…" if len(names) > 4 else "")


def _collect_skills() -> tuple[int, dict[str, list[dict]]]:
    import brain
    import local_router

    catalog = getattr(local_router, "CATALOG", {}) or {}
    grouped: dict[str, list[dict]] = {d["slug"]: [] for d in SKILL_DOMAINS}
    seen: set[str] = set()
    total = 0
    for fn in getattr(brain, "ALL_SKILLS", []):
        name = getattr(fn, "__name__", "")
        if not name or name in seen:
            continue
        seen.add(name)
        mod = getattr(fn, "__module__", "core")
        domain = _MOD_TO_DOMAIN.get(mod, SKILL_DOMAINS[0]["slug"])
        desc = catalog.get(name) or _first_doc_line(fn) or f"Skill dari modul `{mod}`."
        grouped[domain].append({
            "name": name,
            "module": mod,
            "params": _skill_params(fn),
            "desc": desc,
        })
        total += 1
    for items in grouped.values():
        items.sort(key=lambda x: (x["module"], x["name"]))
    return total, grouped


def _frontmatter(kind: str, extra_tags: list[str], today_iso: str) -> str:
    tags = ["otak-digidaw", *extra_tags]
    tag_lines = "\n".join(f"  - {t}" for t in dict.fromkeys(tags))
    return (
        f"---\n"
        f"type: digidaw-brain\n"
        f"lobe: {kind}\n"
        f"source: digidaw-brain\n"
        f"generated: true\n"
        f"tags:\n{tag_lines}\n"
        f"updated: {today_iso}\n"
        f"---\n\n"
    )


def _write_if_changed(obs_mod, vault: Path, rel: Path, content: str) -> bool:
    target = obs_mod._safe_vault_file(vault, rel)
    if not target:
        return False
    if target.is_file():
        try:
            if target.read_text(encoding="utf-8", errors="ignore") == content:
                return False
        except OSError:
            pass
    obs_mod._atomic_write(target, content)
    return True


# ───────────────────────── Two-Way Brain (Editable Instructions & Aliases) ─────────────────────────

def ensure_instruction_notes(vault: Path | None = None) -> list[str]:
    """Create user-editable Two-Way Brain notes in `07-Otak-Digidaw/Instruksi/` only when missing."""
    import obsidian_notes as obs

    v = vault or obs.vault_path(allow_missing=True)
    if not v:
        return []
    today_iso = datetime.date.today().isoformat()
    created: list[str] = []

    p_inst = obs._safe_vault_file(v, INSTRUKSI_FILE)
    if p_inst and not p_inst.exists():
        obs._atomic_write(
            p_inst,
            f"---\ntype: digidaw-instruction\ntags:\n  - otak-digidaw\n  - instruksi\n"
            f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
            f"# Instruksi Pribadi Digidaw\n\n"
            f"Bagian dari [[Otak Digidaw]] · **Catatan ini boleh Anda edit langsung di Obsidian atau Jaringan Otak.**\n"
            f"Setiap poin di bawah `## Aturan & Preferensi Aktif` otomatis dibaca oleh otak AI Digidaw sebagai panduan pribadi Anda.\n\n"
            f"## Aturan & Preferensi Aktif\n"
            f"<!-- Contoh (hapus tanda komentar untuk mengaktifkan): -->\n"
            f"<!-- - Jika saya minta ringkasan teknis, prioritaskan contoh perintah Arch Linux / Hyprland. -->\n"
            f"<!-- - Saat malam hari setelah jam 22.00, jawab lebih singkat dan tenang. -->\n",
        )
        created.append(INSTRUKSI_FILE)

    p_kamus = obs._safe_vault_file(v, KAMUS_FILE)
    if p_kamus and not p_kamus.exists():
        obs._atomic_write(
            p_kamus,
            f"---\ntype: digidaw-aliases\ntags:\n  - otak-digidaw\n  - instruksi\n  - suara\n"
            f"created: {today_iso}\nupdated: {today_iso}\n---\n\n"
            f"# Kamus Koreksi Suara\n\n"
            f"Bagian dari [[Otak Digidaw]] · Terhubung ke [[Kebiasaan & Koreksi Suara]].\n"
            f"Tambahkan baris di tabel di bawah (atau format `- salah -> benar`) bila Google Speech / Whisper sering salah dengar kata tertentu. Digidaw otomatis memuatnya.\n\n"
            f"## Daftar Koreksi\n"
            f"| Terdengar | Maksud Sebenarnya |\n"
            f"| --- | --- |\n"
            f"<!-- Contoh: | kodeks | codex | -->\n",
        )
        created.append(KAMUS_FILE)

    return created


def _parse_instruction_bullets(raw: str) -> list[str]:
    clean = re.sub(r"^---\s*\n.*?\n---\s*\n?", "", (raw or "").lstrip("\ufeff"), count=1, flags=re.DOTALL)
    clean = re.sub(r"<!--.*?-->", "", clean, flags=re.DOTALL)
    clean = re.sub(r"```.*?```", "", clean, flags=re.DOTALL)

    lines = clean.splitlines()
    start_idx = 0
    for i, ln in enumerate(lines):
        if ln.strip().lower().startswith("## aturan"):
            start_idx = i + 1
            break

    rules: list[str] = []
    for ln in lines[start_idx:]:
        s = ln.strip()
        if s.startswith("## "):
            break
        m = re.match(r"^[-*]\s+(.+)$", s)
        if not m:
            continue
        item = re.sub(r"\s+", " ", m.group(1)).strip()
        if len(item) >= 4 and not item.lower().startswith("contoh"):
            rules.append(item[:180])
        if len(rules) >= 15:
            break
    return rules


def custom_instructions_prompt() -> str:
    """Fast mtime-cached loader returning user's custom rules from `Instruksi Pribadi.md` for AI prompts."""
    import obsidian_notes as obs

    v = obs.vault_path()
    if not v or not v.is_dir():
        return ""
    target = obs._safe_vault_file(v, INSTRUKSI_FILE)
    if not target or not target.is_file():
        return ""
    try:
        st = target.stat()
        key_path = str(target)
        if _inst_cache["path"] == key_path and abs(_inst_cache["mtime"] - st.st_mtime) < 0.01:
            return _inst_cache["text"]
        raw = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""

    rules = _parse_instruction_bullets(raw)
    if not rules:
        block = ""
    else:
        body = "\n".join(f"- {r}" for r in rules)[:1200]
        block = f"\n[Instruksi Pribadi dari Obsidian]\n{body}\n"

    _inst_cache.update(path=str(target), mtime=st.st_mtime, text=block)
    return block


def _parse_alias_pairs(raw: str) -> list[tuple[str, str]]:
    clean = re.sub(r"^---\s*\n.*?\n---\s*\n?", "", (raw or "").lstrip("\ufeff"), count=1, flags=re.DOTALL)
    clean = re.sub(r"<!--.*?-->", "", clean, flags=re.DOTALL)
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for ln in clean.splitlines():
        s = ln.strip()
        if not s:
            continue
        heard = meant = ""
        if s.startswith("|") and s.endswith("|"):
            cells = [c.strip().strip("`") for c in s.strip("|").split("|")]
            if len(cells) >= 2 and not re.fullmatch(r"[-:\s]+", cells[0]):
                if cells[0].lower() not in ("terdengar", "salah", "heard"):
                    heard, meant = cells[0], cells[1]
        else:
            m = re.match(r"^[-*]\s+(.+?)\s*(?:->|=>|→)\s*(.+)$", s)
            if m:
                heard, meant = m.group(1).strip(" `"), m.group(2).strip(" `")
        if heard and meant and heard.lower() != meant.lower() and heard.lower() not in seen:
            seen.add(heard.lower())
            pairs.append((heard, meant))
    return pairs[:50]


def sync_custom_aliases(*, force: bool = False) -> int:
    """Load custom speech corrections from `Kamus Koreksi Suara.md` into `habits.learn_alias` (mtime-cached)."""
    import habits
    import obsidian_notes as obs

    v = obs.vault_path()
    if not v or not v.is_dir():
        return 0
    target = obs._safe_vault_file(v, KAMUS_FILE)
    if not target or not target.is_file():
        return 0
    try:
        st = target.stat()
        key_path = str(target)
        if not force and _alias_cache["path"] == key_path and abs(_alias_cache["mtime"] - st.st_mtime) < 0.01:
            return _alias_cache["count"]
        raw = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0

    pairs = _parse_alias_pairs(raw)
    applied = 0
    for heard, meant in pairs:
        try:
            if habits.learn_alias(heard, meant, max_words=4):
                applied += 1
        except Exception:
            continue
    _alias_cache.update(path=str(target), mtime=st.st_mtime, count=applied)
    return applied


# ───────────────────────── Native Obsidian Canvas (JSON Canvas 1.0) ─────────────────────────

def build_brain_canvas_json() -> str:
    """Generate a clean, non-overlapping JSON Canvas 1.0 map of Digidaw's entire brain."""
    nodes: list[dict] = [
        {"id": "home", "type": "file", "file": "Home.md", "x": -180, "y": -520, "width": 360, "height": 120, "color": "5"},
        {"id": "arch", "type": "file", "file": f"{BRAIN_FOLDER}/Arsitektur & Koneksi AI.md", "x": -220, "y": -330, "width": 440, "height": 160, "color": "5"},
        {"id": "hub", "type": "file", "file": f"{BRAIN_FOLDER}/{BRAIN_HUB}.md", "x": -220, "y": -80, "width": 440, "height": 220, "color": "6"},
        {"id": "skills_hub", "type": "file", "file": f"{BRAIN_FOLDER}/Daftar Skill Digidaw.md", "x": -740, "y": -70, "width": 380, "height": 180, "color": "4"},
        {"id": "inst_rules", "type": "file", "file": INSTRUKSI_FILE, "x": -460, "y": 280, "width": 400, "height": 150, "color": "4"},
        {"id": "inst_kamus", "type": "file", "file": KAMUS_FILE, "x": 60, "y": 280, "width": 400, "height": 150, "color": "4"},
    ]
    edges: list[dict] = [
        {"id": "e_home_arch", "fromNode": "home", "fromSide": "bottom", "toNode": "arch", "toSide": "top", "color": "5"},
        {"id": "e_arch_hub", "fromNode": "arch", "fromSide": "bottom", "toNode": "hub", "toSide": "top", "color": "5"},
        {"id": "e_hub_skills", "fromNode": "hub", "fromSide": "left", "toNode": "skills_hub", "toSide": "right", "color": "6", "label": "339+ Skill"},
        {"id": "e_hub_inst1", "fromNode": "hub", "fromSide": "bottom", "toNode": "inst_rules", "toSide": "top", "color": "4", "label": "Dua Arah"},
        {"id": "e_hub_inst2", "fromNode": "hub", "fromSide": "bottom", "toNode": "inst_kamus", "toSide": "top", "color": "4", "label": "Koreksi Suara"},
    ]

    # Left column: 6 Skill Domains fanning out from `Daftar Skill Digidaw.md`
    for idx, d in enumerate(SKILL_DOMAINS):
        nid = f"dom_{idx}"
        y = -460 + idx * 170
        nodes.append({
            "id": nid,
            "type": "file",
            "file": f"{BRAIN_FOLDER}/{d['slug']}.md",
            "x": -1260,
            "y": y,
            "width": 390,
            "height": 135,
            "color": d.get("color", "5"),
        })
        edges.append({
            "id": f"e_skills_{nid}",
            "fromNode": "skills_hub",
            "fromSide": "left",
            "toNode": nid,
            "toSide": "right",
            "color": d.get("color", "5"),
        })

    # Right column: 6 Live Brain Lobes fanning out from `Otak Digidaw.md`
    lobes = [
        ("lobe_mem", "Memori Digidaw.md", "6"),
        ("lobe_hab", "Kebiasaan & Koreksi Suara.md", "5"),
        ("lobe_auto", "Rutinitas, Otomasi & Ruang Kerja.md", "4"),
        ("lobe_sched", "Agenda, Alarm & Jadwal Kuliah.md", "3"),
        ("lobe_proj", "Proyek & Agen Koding.md", "2"),
        ("lobe_health", "Kesehatan & Diagnostik Digidaw.md", "1"),
    ]
    for idx, (nid, fname, col) in enumerate(lobes):
        y = -460 + idx * 170
        nodes.append({
            "id": nid,
            "type": "file",
            "file": f"{BRAIN_FOLDER}/{fname}",
            "x": 420,
            "y": y,
            "width": 410,
            "height": 135,
            "color": col,
        })
        edges.append({
            "id": f"e_hub_{nid}",
            "fromNode": "hub",
            "fromSide": "right",
            "toNode": nid,
            "toSide": "left",
            "color": col,
        })

    return json.dumps({"nodes": nodes, "edges": edges}, indent=2, ensure_ascii=False) + "\n"


# ───────────────────────── Executable Obsidian Playbooks ─────────────────────────

_STEPS_FENCE_RE = re.compile(r"```digidaw-steps\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def parse_playbook_steps(raw_text: str) -> list[str]:
    """Extract ordered Digidaw voice-command steps from a `digidaw-steps` block or `## Langkah Digidaw` section."""
    raw = (raw_text or "").lstrip("\ufeff")
    steps: list[str] = []

    m = _STEPS_FENCE_RE.search(raw)
    if m:
        for ln in m.group(1).splitlines():
            s = re.sub(r"^(?:\d+[.)]\s+|[-*]\s+)", "", ln.strip()).strip()
            if s and not s.startswith("#"):
                steps.append(s)
        return steps[:15]

    lines = raw.splitlines()
    in_sec = False
    for ln in lines:
        s = ln.strip()
        if s.startswith("## "):
            in_sec = s.lower() in ("## langkah digidaw", "## langkah-langkah digidaw")
            continue
        if in_sec:
            m_step = re.match(r"^(?:\d+[.)]|[-*])\s+(.+)$", s)
            if m_step:
                step = m_step.group(1).strip().strip("`")
                if step:
                    steps.append(step)
            if len(steps) >= 15:
                break
    return steps


def run_playbook(name: str) -> str:
    """Safely validate and run an executable playbook note from `05-Playbooks/` using Digidaw's routine engine."""
    import brain
    import habits
    import obsidian_notes as obs
    import protocols
    import routines
    import safety

    T = config.USER_TITLE
    q = (name or "").strip()
    if not q:
        return f"Playbook Obsidian mana yang ingin dijalankan, {T}?"
    v = obs.vault_path()
    if not v or not v.is_dir():
        return f"Vault Obsidian belum ditemukan, {T}."

    target = obs._find_note(v, q, category="playbook")
    if not target or obs._category_of(v, target) != "playbook" or not target.is_file():
        return f"Playbook '{q}' tidak ditemukan di folder 05-Playbooks Obsidian, {T}."

    raw = target.read_text(encoding="utf-8", errors="ignore")
    steps_raw = parse_playbook_steps(raw)
    if not steps_raw:
        return (
            f"Playbook '{target.stem}' belum punya blok `digidaw-steps`, {T}. "
            f"Tambahkan blok ```digidaw-steps berisi perintah Digidaw di dalamnya."
        )

    parsed_steps: list[dict] = []
    for phrase in steps_raw:
        if not routines.understood(phrase):
            return (
                f"Langkah '{phrase}' di playbook '{target.stem}' tidak diizinkan atau belum dikenali sebagai perintah aman, {T}."
            )
        parsed_steps.append({"say": phrase})

    key = f"playbook {target.stem}"
    proto_map = {key: {"steps": parsed_steps, "custom": True, "lamp_added": True}}
    return protocols._run_steps(key, proto_map, brain, habits, safety)


# ───────────────────────── Weekly Review Generator ─────────────────────────

def generate_weekly_review(vault: Path | None = None) -> dict:
    """Generate/update `01-Daily/Weekly-YYYY-Www.md` aggregating the past 7 days of notes, tasks, and Digidaw usage."""
    import obsidian_notes as obs

    v = vault or obs.vault_path(allow_missing=True)
    if not v:
        return {"ok": False, "error": "Vault Obsidian belum ditemukan."}
    obs.ensure_vault_structure(v)

    today = datetime.date.today()
    iso_year, iso_week, _ = today.isocalendar()
    week_title = f"Weekly-{iso_year}-W{iso_week:02d}"
    week_start = today - datetime.timedelta(days=6)
    cutoff_ts = time.time() - 7 * 86400

    daily_links: list[str] = []
    for off in range(6, -1, -1):
        d_iso = (today - datetime.timedelta(days=off)).isoformat()
        if (v / "01-Daily" / f"{d_iso}.md").is_file():
            daily_links.append(f"- [[01-Daily/{d_iso}|{d_iso}]]")

    updated_skills: list[str] = []
    updated_projects: list[str] = []
    for p in obs.iter_vault_notes(v):
        if p.stem.lower().endswith("moc"):
            continue
        try:
            if p.stat().st_mtime < cutoff_ts:
                continue
        except OSError:
            continue
        cat = obs._category_of(v, p)
        if cat == "skill":
            updated_skills.append(f"- [[{p.stem}]]")
        elif cat == "proyek":
            updated_projects.append(f"- [[{p.stem}]]")

    board = obs.task_board()
    done_week = [
        t for t in board["tasks"]
        if t["done"] and t["completed"] and t["completed"] >= week_start.isoformat()
    ]
    overdue = [t for t in board["tasks"] if not t["done"] and t["due"] and t["due"] < today.isoformat()]
    open_tasks = [t for t in board["tasks"] if not t["done"]]

    usage = tool_usage_7d(7)
    top_tools = sorted(usage.items(), key=lambda x: x[1], reverse=True)[:8]
    total_tool_calls = sum(usage.values())

    lines = [
        "---",
        "type: weekly-review",
        f"week: {iso_year}-W{iso_week:02d}",
        "tags:",
        "  - daily",
        "  - weekly-review",
        f"updated: {today.isoformat()}",
        "---",
        "",
        f"# Review Mingguan — {iso_year} Minggu ke-{iso_week:02d}",
        "",
        f"Periode `{week_start.isoformat()}` s.d. `{today.isoformat()}` · Kembali ke [[Home]] · [[Otak Digidaw]].",
        "",
        f"## Daily Notes Minggu Ini ({len(daily_links)})",
        *(daily_links or ["- *(Belum ada Daily Note minggu ini.)*"]),
        "",
        f"## Skill yang Dilatih ({len(updated_skills)})",
        *(updated_skills or ["- *(Belum ada catatan skill diperbarui minggu ini.)*"]),
        "",
        f"## Proyek Aktif ({len(updated_projects)})",
        *(updated_projects or ["- *(Belum ada catatan proyek diperbarui minggu ini.)*"]),
        "",
        f"## Progres Tugas Obsidian ({len(done_week)} selesai minggu ini · {len(open_tasks)} aktif · {len(overdue)} terlambat)",
        *(
            [f"- [x] {t['text']} *(di [[{t['title']}]], ✅ {t['completed']})*" for t in done_week[:15]]
            or ["- *(Belum ada tugas selesai minggu ini.)*"]
        ),
        "",
        "### Fokus / Tugas Terlambat",
        *(
            [f"- [ ] {t['text']} *(di [[{t['title']}]], 📅 {t['due']})*" for t in overdue[:10]]
            or ["- *(Tidak ada tugas terlambat — mantap!)*"]
        ),
        "",
        f"## Aktivitas Otak Digidaw ({total_tool_calls} eksekusi skill)",
        *(
            [f"- `{name}` — **{cnt}×** (*[[{domain_for_tool(name)}]]*)" for name, cnt in top_tools]
            or ["- *(Belum ada log pemakaian skill minggu ini.)*"]
        ),
        "",
        "## Refleksi Mingguan",
        "- Pencapaian terbaik minggu ini: ",
        "- Hal yang ingin ditingkatkan minggu depan: ",
        "",
    ]

    rel = Path("01-Daily") / f"{week_title}.md"
    target = obs._safe_vault_file(v, rel)
    if not target:
        return {"ok": False, "error": "Path review mingguan tidak valid."}
    with obs._lock:
        obs._atomic_write(target, "\n".join(lines))
    obs._sync_rag_quietly()
    return {
        "ok": True,
        "title": week_title,
        "rel": rel.as_posix(),
        "done_week": len(done_week),
        "open_tasks": len(open_tasks),
        "overdue": len(overdue),
        "daily_count": len(daily_links),
    }


# ───────────────────────── Full Brain Mirror Sync ─────────────────────────

def sync_brain_to_vault(vault: Path | None = None) -> dict:
    """Export a live, richly interlinked snapshot of Digidaw's entire brain into `07-Otak-Digidaw/`
    including the native Obsidian Canvas (`Peta Otak Digidaw.canvas`) and Two-Way Instruction templates.
    Never exports secrets, API keys, tokens, PINs, or private chat payloads."""
    import obsidian_notes as obs

    v = vault or obs.vault_path(allow_missing=True)
    if not v:
        return {"ok": False, "error": "Vault Obsidian belum ditemukan.", "files_written": 0, "skills": 0}
    obs.ensure_vault_structure(v)
    ensure_instruction_notes(v)
    sync_custom_aliases(force=False)

    today_iso = datetime.date.today().isoformat()
    brain_dir = Path(BRAIN_FOLDER)

    total_skills, skills_by_domain = _collect_skills()
    usage_7d = tool_usage_7d(7)
    top_used = sorted(usage_7d.items(), key=lambda x: x[1], reverse=True)[:10]

    facts: list[str] = []
    try:
        import memory
        facts = [str(f).strip() for f in memory.all_facts() if str(f).strip()]
    except Exception:
        facts = []

    rag_stats = {"documents": 0, "notes": 0, "obsidian": 0, "memories": 0, "chunks": 0}
    try:
        import local_rag
        rag_stats = local_rag.index_stats()
    except Exception:
        pass

    fav_apps: list[str] = []
    fav_sites: list[str] = []
    fav_songs: list[str] = []
    learned_aliases: dict[str, str] = {}
    exp_count = 0
    try:
        import habits
        fav_apps = habits.favourites("apps", 8)
        fav_sites = habits.favourites("sites", 8)
        fav_songs = habits.favourites("songs", 8)
        learned_aliases = habits.learned_aliases()
    except Exception:
        pass
    try:
        import experience
        exp_count = int(experience.count())
    except Exception:
        pass

    routines_map: dict = {}
    step_words_fn = lambda s: str(s.get("say") or s) if isinstance(s, dict) else str(s)
    try:
        import protocols
        routines_map = protocols.load() or {}
        step_words_fn = protocols.step_words
    except Exception:
        pass

    automations_list: list[dict] = []
    try:
        import automations
        automations_list = automations.snapshot() or []
    except Exception:
        pass

    ws_sessions: list[dict] = []
    try:
        import workspace_sessions
        ws_sessions = workspace_sessions.snapshot() or []
    except Exception:
        pass

    upcoming_events: list[tuple] = []
    when_text_fn = lambda d: str(d)
    try:
        import agenda
        agenda._ensure_loaded()
        upcoming_events = agenda.upcoming(days=30)[:25]
        when_text_fn = agenda.when_text
    except Exception:
        pass

    active_alarms: list[dict] = []
    try:
        import alarms
        with alarms._lock:
            active_alarms = [dict(i) for i in alarms._items]
        if not active_alarms:
            active_alarms = [dict(i) for i in alarms._load()]
    except Exception:
        pass

    classes: list[dict] = []
    hari_names = ["Setiap Hari", "Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
    try:
        import jadwal_kuliah
        classes = jadwal_kuliah.entries() or []
    except Exception:
        pass

    projects: list[dict] = []
    try:
        import agent_monitor
        projects = agent_monitor._discover_projects()[:20]
    except Exception:
        pass

    diag_counts: dict = {}
    recent_incidents: list[dict] = []
    try:
        import diag
        diag_counts = diag.counts() or {}
        recent_incidents = diag.recent(limit=15) or []
    except Exception:
        pass

    safe_cfg = [
        ("Mode Otak (`BRAIN_MODE`)", getattr(config, "BRAIN_MODE", "hybrid")),
        ("Model Lokal (`LOCAL_MODEL`)", getattr(config, "LOCAL_MODEL", "")),
        ("Mesin Suara (`TTS_ENGINE`)", getattr(config, "TTS_ENGINE", "edge")),
        ("Suara Neural (`EDGE_VOICE_ID`)", getattr(config, "EDGE_VOICE_ID", "")),
        ("STT Privasi Lokal (`STT_PRIVACY_MODE`)", getattr(config, "STT_PRIVACY_MODE", True)),
        ("STT Offline Whisper (`OFFLINE_STT`)", getattr(config, "OFFLINE_STT", True)),
        ("Mode Tanpa Suara (`SILENT_EXECUTION_MODE`)", getattr(config, "SILENT_EXECUTION_MODE", False)),
        ("Volume Alarm 100% (`ALARM_FULL_VOLUME`)", getattr(config, "ALARM_FULL_VOLUME", True)),
        ("Mode Gestur (`GESTURE_CURSOR_MODE`)", getattr(config, "GESTURE_CURSOR_MODE", "absolute")),
        ("Siaga Awal Boot (`BOOT_STANDBY`)", getattr(config, "BOOT_STANDBY", True)),
        ("HUD Desktop (`HUD_ENABLED`)", getattr(config, "HUD_ENABLED", True)),
        ("HUD Mobile (`MOBILE_HUD`)", getattr(config, "MOBILE_HUD", False)),
    ]

    files_to_write: dict[Path, str] = {}

    domain_links = "\n".join(
        f"- [[{d['slug']}]] — **{len(skills_by_domain[d['slug']])}** skill ({d['summary']})"
        for d in SKILL_DOMAINS
    )
    active_inc = int(diag_counts.get("active", 0) or 0)
    hub_md = (
        _frontmatter("hub", ["digidaw", "moc"], today_iso)
        + "# Otak Digidaw — Peta Isi & Kemampuan\n\n"
        + "Cerminan langsung seluruh isi otak **[[Digidaw]]**: seluruh skill/tool aktif, arsitektur AI hybrid, "
        + "memori jangka panjang, kebiasaan belajar, rutinitas & otomasi, jadwal, proyek koding, dan diagnostik kesehatan diri.\n"
        + "Kembali ke [[Home]] · Papan Visual [[Peta Otak Digidaw.canvas]] · [[Semua Catatan Digidaw]] · [[Perintah Obsidian Digidaw]].\n\n"
        + "## Otak Dua Arah (Bisa Anda Edit Langsung)\n"
        + "- [[Instruksi Pribadi]] — Tulis aturan & preferensi pribadi yang otomatis dipatuhi otak AI Digidaw\n"
        + "- [[Kamus Koreksi Suara]] — Tambah daftar kata yang sering salah dengar agar langsung dipelajari Digidaw\n\n"
        + "## Ringkasan Isi Otak Saat Ini\n"
        + "| Komponen Otak | Jumlah | Catatan |\n| --- | ---: | --- |\n"
        + f"| **Total Skill / Tool Aktif** | **{total_skills}** | [[Daftar Skill Digidaw]] |\n"
        + f"| **Memori Jangka Panjang** | {len(facts)} | [[Memori Digidaw]] |\n"
        + f"| **Koreksi Suara & Pengalaman** | {len(learned_aliases)} alias / {exp_count} pola | [[Kebiasaan & Koreksi Suara]] |\n"
        + f"| **Rutinitas / Otomasi / Workspace** | {len(routines_map)} / {len(automations_list)} / {len(ws_sessions)} | [[Rutinitas, Otomasi & Ruang Kerja]] |\n"
        + f"| **Agenda / Alarm / Kuliah** | {len(upcoming_events)} / {len(active_alarms)} / {len(classes)} | [[Agenda, Alarm & Jadwal Kuliah]] |\n"
        + f"| **Proyek Koding Terpantau** | {len(projects)} | [[Proyek & Agen Koding]] |\n"
        + f"| **Insiden Kesehatan Aktif** | {active_inc} | [[Kesehatan & Diagnostik Digidaw]] |\n\n"
        + "## Lobus Otak Digidaw\n"
        + "- [[Arsitektur & Koneksi AI]] — Pipeline suara, Otak Hybrid 3-Lapis (Fast Router, Ollama, Gemini), dan konfigurasi aktif\n"
        + "- [[Daftar Skill Digidaw]] — Katalog lengkap seluruh skill yang dimiliki Digidaw + Top 10 teraktif\n"
        + "- [[Memori Digidaw]] — Fakta jangka panjang & status indeks RAG offline\n"
        + "- [[Kebiasaan & Koreksi Suara]] — Aplikasi/situs/lagu favorit dan koreksi ucapan yang dipelajari\n"
        + "- [[Rutinitas, Otomasi & Ruang Kerja]] — Protokol, aturan IF-THEN, dan layout sesi Hyprland\n"
        + "- [[Agenda, Alarm & Jadwal Kuliah]] — Jadwal aktif, alarm, dan daftar mata kuliah\n"
        + "- [[Proyek & Agen Koding]] — Proyek workspace yang dipantau kokpit developer\n"
        + "- [[Kesehatan & Diagnostik Digidaw]] — Status kesehatan diri & riwayat pemulihan otomatis\n\n"
        + "## 6 Klaster Skill Digidaw\n"
        + domain_links + "\n"
    )
    files_to_write[brain_dir / f"{BRAIN_HUB}.md"] = hub_md

    cfg_rows = "\n".join(f"| {k} | `{v}` |" for k, v in safe_cfg)
    arch_md = (
        _frontmatter("architecture", ["arsitektur", "ai"], today_iso)
        + "# Arsitektur & Koneksi AI Digidaw\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Daftar Skill Digidaw]], [[AI & LLM]], [[Python]], [[Linux & Hyprland]], dan [[Digidaw]].\n\n"
        + "## 5 Lapis Arsitektur Utama\n"
        + "1. **Input & Antarmuka:** PipeWire Mic, WebRTC VAD, AEC, Wake-Word & Voiceprint, Gesture Mode v3 Kamera, Point-to-Speak, HUD Desktop & Mobile PWA.\n"
        + "2. **Pipeline Suara & Orkestrasi:** Dual STT (Google Speech + Offline Whisper), Event Bus & Safety (termasuk Mode Tanpa Suara), Dual TTS (Edge `ArdiNeural` + Offline Piper).\n"
        + "3. **Otak Hybrid 3-Lapis:** Fast Router (`<1 ms`) → Otak Lokal Offline (`Ollama Qwen`, Auto VRAM) → Otak Cloud (`Gemini`) + [[Instruksi Pribadi]].\n"
        + "4. **Memori, RAG & Obsidian Second Brain:** Memori semantik (`memory.py`), Offline SQLite FTS5 RAG (`local_rag.py`), Obsidian Vault + Papan Tugas + Jaringan Otak (`hud/graph.html`).\n"
        + "5. **Eksekutor, Agen & Self-Healing:** Hyprland Window/Workspace, AT-SPI2 Fast Click, Screen/Web Agent, Coding Cockpit, Arch Storage Cleaner, Playbook SOP, Smart Home, dan Self-Health.\n\n"
        + "## Konfigurasi Aktif (Non-Rahasia)\n"
        + "| Pengaturan | Nilai Aktif |\n| --- | --- |\n"
        + cfg_rows + "\n\n"
        + "> Kunci API, token sesi, dan PIN tidak pernah diekspor ke Vault Obsidian.\n"
    )
    files_to_write[brain_dir / "Arsitektur & Koneksi AI.md"] = arch_md

    dom_rows = "\n".join(
        f"| [[{d['slug']}]] | **{len(skills_by_domain[d['slug']])}** | {d['summary']} |"
        for d in SKILL_DOMAINS
    )
    top_rows = "\n".join(
        f"| `{name}` | **{cnt}×** | [[{domain_for_tool(name)}]] |"
        for name, cnt in top_used
    )
    skills_hub_md = (
        _frontmatter("skills-index", ["skill-digidaw", "moc"], today_iso)
        + f"# Daftar Skill Digidaw ({total_skills} Skill Aktif)\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Arsitektur & Koneksi AI]] dan [[Perintah Obsidian Digidaw]].\n\n"
        + "## Klaster Kemampuan\n"
        + "| Klaster Skill | Jumlah | Cakupan |\n| --- | ---: | --- |\n"
        + dom_rows + "\n\n"
        + "## Top Skill Paling Sering Dipakai (7 Hari Terakhir)\n"
        + ("| Skill | Pemakaian | Klaster |\n| --- | ---: | --- |\n" + top_rows if top_rows else "*(Belum ada catatan pemakaian skill minggu ini.)*")
        + "\n"
    )
    files_to_write[brain_dir / "Daftar Skill Digidaw.md"] = skills_hub_md

    for d in SKILL_DOMAINS:
        items = skills_by_domain[d["slug"]]
        rows = "\n".join(
            f"| `{it['name']}` | `{it['module']}` | `{it['params'] or '—'}` | {_md_escape(it['desc'])} |"
            for it in items
        )
        links_line = " · ".join(d["links"])
        dom_md = (
            _frontmatter("skill-domain", ["skill-digidaw", d["tag"]], today_iso)
            + f"# {d['slug']} ({len(items)} Skill)\n\n"
            + f"{d['summary']}\n\n"
            + f"Terkait: {links_line}.\n\n"
            + "## Daftar Lengkap Tool / Skill\n"
            + "| Nama Skill | Modul | Parameter | Fungsi |\n| --- | --- | --- | --- |\n"
            + (rows or "| — | — | — | Belum ada skill di kategori ini. |")
            + "\n"
        )
        files_to_write[brain_dir / f"{d['slug']}.md"] = dom_md

    fact_lines = [f"- {obs._auto_wikilink(v, f, self_stem='Memori Digidaw')}" for f in facts]
    mem_md = (
        _frontmatter("memory", ["memori", "rag"], today_iso)
        + f"# Memori Digidaw ({len(facts)} Fakta)\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Skill Memori, RAG & Obsidian]] dan [[Kebiasaan & Koreksi Suara]].\n\n"
        + "## Fakta Jangka Panjang yang Diingat\n"
        + ("\n".join(fact_lines) if fact_lines else "- *(Belum ada fakta jangka panjang tersimpan.)*")
        + "\n\n## Status Indeks Pengetahuan Lokal (Offline RAG)\n"
        + f"- Dokumen terindeks: **{rag_stats.get('documents', 0)}**\n"
        + f"- Catatan Digidaw: **{rag_stats.get('notes', 0)}**\n"
        + f"- Catatan Obsidian: **{rag_stats.get('obsidian', 0)}**\n"
        + f"- Total potongan teks (chunks): **{rag_stats.get('chunks', 0)}**\n"
    )
    files_to_write[brain_dir / "Memori Digidaw.md"] = mem_md

    alias_rows = "\n".join(
        f"| `{_md_escape(k)}` | `{_md_escape(val)}` |"
        for k, val in sorted(learned_aliases.items())[:40]
    )
    habits_md = (
        _frontmatter("habits", ["kebiasaan", "belajar"], today_iso)
        + "# Kebiasaan & Koreksi Suara\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Memori Digidaw]], [[Kamus Koreksi Suara]], dan [[Arsitektur & Koneksi AI]].\n\n"
        + "## Preferensi yang Dipelajari\n"
        + f"- **Aplikasi sering dipakai:** {', '.join(fav_apps) if fav_apps else '*(belum tercatat)*'}\n"
        + f"- **Situs sering dibuka:** {', '.join(fav_sites) if fav_sites else '*(belum tercatat)*'}\n"
        + f"- **Musik / lagu favorit:** {', '.join(fav_songs) if fav_songs else '*(belum tercatat)*'}\n"
        + f"- **Pola perintah berpengalaman (`experience.py`):** **{exp_count}** pola tersimpan\n\n"
        + f"## Koreksi Ucapan Dipelajari ({len(learned_aliases)})\n"
        + ("| Terdengar | Maksud Sebenarnya |\n| --- | --- |\n" + alias_rows if alias_rows else "*(Belum ada koreksi ucapan kustom.)*")
        + "\n"
    )
    files_to_write[brain_dir / "Kebiasaan & Koreksi Suara.md"] = habits_md

    prot_lines: list[str] = []
    for key, pdata in sorted(routines_map.items()):
        steps = pdata.get("steps") or []
        step_txt = " → ".join(step_words_fn(s) for s in steps[:8]) if steps else "(tanpa langkah)"
        kind_lbl = "kustom" if pdata.get("custom") else "bawaan"
        prot_lines.append(f"- **mode {key}** *({kind_lbl})*: {step_txt}")

    auto_lines = [
        f"- **{'[aktif]' if a.get('enabled', True) else '[nonaktif]'}** {a.get('description') or a.get('trigger') or a.get('id')}"
        for a in automations_list[:20]
    ]
    ws_lines = [
        f"- **{w.get('name') or w.get('slug')}** — {', '.join(w.get('apps') or []) or str(w.get('window_count', 0)) + ' jendela'}"
        for w in ws_sessions[:20]
    ]
    auto_md = (
        _frontmatter("automations", ["rutinitas", "otomasi"], today_iso)
        + "# Rutinitas, Otomasi & Ruang Kerja\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Skill Media, Smart Home & Otomasi]], [[Skill Desktop, Jendela & Gestur]], dan [[Hyprland Setup]].\n\n"
        + f"## Rutinitas / Protokol ({len(routines_map)})\n"
        + ("\n".join(prot_lines) if prot_lines else "- *(Belum ada rutinitas tersimpan.)*")
        + f"\n\n## Aturan Otomatis IF-THEN ({len(automations_list)})\n"
        + ("\n".join(auto_lines) if auto_lines else "- *(Belum ada aturan otomatis.)*")
        + f"\n\n## Sesi Ruang Kerja Hyprland ({len(ws_sessions)})\n"
        + ("\n".join(ws_lines) if ws_lines else "- *(Belum ada sesi ruang kerja tersimpan.)*")
        + "\n"
    )
    files_to_write[brain_dir / "Rutinitas, Otomasi & Ruang Kerja.md"] = auto_md

    ev_lines = [
        f"- **{d.isoformat()}** ({when_text_fn(d)}){' ' + e['time'] if e.get('time') else ''} — {e.get('title', '')}"
        for d, e in upcoming_events
    ]
    al_lines = [
        f"- **[{item.get('kind') or 'alarm'}]** {item.get('time') or ''} — {item.get('label') or '(tanpa label)'}".strip()
        for item in active_alarms[:20]
    ]
    cls_lines: list[str] = []
    for c in classes[:30]:
        day_idx = int(c.get("day", 0) or 0)
        day_lbl = hari_names[day_idx] if 0 <= day_idx < len(hari_names) else str(day_idx)
        cls_lines.append(f"- **{day_lbl} {c.get('time', '')}** — {c.get('name', '')}")

    sched_md = (
        _frontmatter("schedule", ["agenda", "alarm", "kuliah"], today_iso)
        + "# Agenda, Alarm & Jadwal Kuliah\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Skill Harian, Jadwal & Komunikasi]] dan [[Kuliah MOC]].\n\n"
        + f"## Agenda 30 Hari ke Depan ({len(upcoming_events)})\n"
        + ("\n".join(ev_lines) if ev_lines else "- *(Belum ada agenda mendatang.)*")
        + f"\n\n## Alarm, Timer & Pengingat Aktif ({len(active_alarms)})\n"
        + ("\n".join(al_lines) if al_lines else "- *(Tidak ada alarm atau timer aktif.)*")
        + f"\n\n## Jadwal Kuliah Mingguan ({len(classes)})\n"
        + ("\n".join(cls_lines) if cls_lines else "- *(File jadwal mingguan kosong atau belum diisi.)*")
        + "\n"
    )
    files_to_write[brain_dir / "Agenda, Alarm & Jadwal Kuliah.md"] = sched_md

    proj_note_stems = {
        p.stem.lower(): p.stem
        for p in obs.iter_vault_notes(v)
        if obs._category_of(v, p) == "proyek" and not p.stem.lower().endswith("moc")
    }
    proj_rows: list[str] = []
    for p in projects:
        pname = str(p.get("name") or "")
        linked_name = f"[[{proj_note_stems[pname.lower()]}]]" if pname.lower() in proj_note_stems else f"**{pname}**"
        proj_rows.append(f"| {linked_name} | `{_md_escape(p.get('agent') or '—')}` | `{_md_escape(p.get('path') or '')}` |")
    proj_md = (
        _frontmatter("projects", ["proyek", "dev"], today_iso)
        + f"# Proyek & Agen Koding ({len(projects)} Proyek)\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Skill Dev, Proyek & Sysadmin]], [[Proyek MOC]], [[Digidaw]], dan [[Python]].\n\n"
        + "## Proyek di Kokpit Developer\n"
        + ("| Proyek | Agen Terakhir | Lokasi |\n| --- | --- | --- |\n" + "\n".join(proj_rows) if proj_rows else "*(Belum ada proyek koding terdeteksi.)*")
        + "\n"
    )
    files_to_write[brain_dir / "Proyek & Agen Koding.md"] = proj_md

    inc_lines = [
        f"- **[{'terselesaikan' if inc.get('resolved') else 'AKTIF (' + str(inc.get('severity', 'warning')) + ')'}]** `{inc.get('key', '')}` — {inc.get('what', '')}"
        for inc in recent_incidents
    ]
    health_md = (
        _frontmatter("health", ["kesehatan", "diagnostik"], today_iso)
        + "# Kesehatan & Diagnostik Digidaw\n\n"
        + "Bagian dari [[Otak Digidaw]] · Terhubung ke [[Arsitektur & Koneksi AI]] dan [[Skill Media, Smart Home & Otomasi]].\n\n"
        + "## Ringkasan Kesehatan\n"
        + f"- Insiden aktif: **{active_inc}**\n"
        + f"- Total insiden tercatat: **{int(diag_counts.get('total', len(recent_incidents)) or len(recent_incidents))}**\n"
        + f"- Total skill terdaftar: **{total_skills}**\n\n"
        + "## Riwayat Insiden Terakhir\n"
        + ("\n".join(inc_lines) if inc_lines else "- *(Tidak ada insiden tercatat — semua subsistem sehat.)*")
        + "\n"
    )
    files_to_write[brain_dir / "Kesehatan & Diagnostik Digidaw.md"] = health_md

    # Native Obsidian JSON Canvas
    files_to_write[brain_dir / BRAIN_CANVAS] = build_brain_canvas_json()

    written = 0
    with obs._lock:
        for rel, body in files_to_write.items():
            if _write_if_changed(obs, v, rel, body):
                written += 1

    return {
        "ok": True,
        "vault": str(v),
        "folder": BRAIN_FOLDER,
        "hub": f"{BRAIN_FOLDER}/{BRAIN_HUB}",
        "canvas": f"{BRAIN_FOLDER}/{BRAIN_CANVAS}",
        "total_files": len(files_to_write),
        "files_written": written,
        "skills": total_skills,
        "memories": len(facts),
        "projects": len(projects),
        "routines": len(routines_map),
    }


# ───────────────────────── Debounced Event Auto-Sync ─────────────────────────

_SYNC_EVENT_TYPES = frozenset({
    "memory", "agenda", "alarms", "routines", "workspace_sessions", "settings", "notes",
})


def schedule_auto_sync(delay: float = 20.0) -> None:
    """Coalesce bursts of Digidaw brain state changes into one lightweight background Obsidian sync."""
    global _sync_timer
    if os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return

    def _run():
        try:
            import obsidian_notes as obs
            if obs.vault_path():
                sync_brain_to_vault()
        except Exception:
            pass

    with _sync_lock:
        if _sync_timer is not None:
            _sync_timer.cancel()
        _sync_timer = threading.Timer(max(2.0, float(delay)), _run)
        _sync_timer.daemon = True
        _sync_timer.name = "obsidian-brain-autosync"
        _sync_timer.start()


def start_auto_sync() -> None:
    """Start a lightweight background watcher that keeps `07-Otak-Digidaw/` & custom aliases fresh automatically."""
    global _auto_started
    if _auto_started or os.environ.get("SDL_AUDIODRIVER") == "dummy":
        return
    _auto_started = True

    def _watch():
        import events
        q = events.subscribe()
        try:
            while True:
                ev = q.get()
                if isinstance(ev, dict) and ev.get("type") in _SYNC_EVENT_TYPES:
                    schedule_auto_sync(delay=20.0)
        except Exception:
            pass
        finally:
            events.unsubscribe(q)

    threading.Thread(target=_watch, daemon=True, name="obsidian-brain-watch").start()
    schedule_auto_sync(delay=25.0)
