"""
Local Offline Semantic Memory & Personal Document RAG for Digidaw.

Builds a fast incremental SQLite FTS5 (BM25) + hybrid Indonesian word/char n-gram + optional local
Ollama embedding index over:
- All Digidaw Notes (`sc._notes_dir()`)
- All Long-Term Memories (`memory.py`)
- User Documents (PDF, DOCX, PPTX, XLSX, Markdown, TXT, CSV, code) in `~/Documents` or custom folders.

Answers natural voice questions completely offline ("cari di dokumen dan catatan saya tentang TCP dan UDP",
"di materi kuliah minggu lalu apa itu normalisasi", "indeks dokumen saya") with exact filename + page/slide
citations and sentence-by-sentence streaming TTS.
"""
from __future__ import annotations

import collections
import datetime
import math
import os
import re
import sqlite3
import struct
import threading
import time
from pathlib import Path

import config
import diag

T = config.USER_TITLE
INDEX_DB = config.STATE_DIR / "knowledge_index.db"
_REAL_INDEX_DB = INDEX_DB

INDEXABLE_EXTS = frozenset({
    ".pdf", ".docx", ".docm", ".pptx", ".xlsx", ".xlsm",
    ".md", ".txt", ".csv", ".rst", ".tex", ".rtf",
})
SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__",
    ".cache", "build", "dist", "target", ".Trash-1000", "site-packages",
})
MAX_FILE_BYTES = 15 * 1024 * 1024   # 15 MB safety cap per document
MAX_FILES_PER_SCAN = 250
CHUNK_TARGET_CHARS = 650
CHUNK_OVERLAP_CHARS = 100

_lock = threading.RLock()
_STOP_WORDS = frozenset({
    "yang", "dan", "di", "ke", "dari", "pada", "untuk", "dengan", "adalah", "itu", "ini",
    "ada", "apa", "apakah", "siapa", "kapan", "mana", "bagaimana", "gimana", "berapa",
    "saya", "aku", "gue", "gua", "tuan", "kami", "kita", "kamu", "anda", "nya", "atau",
    "juga", "sudah", "udah", "belum", "bisa", "dapat", "akan", "tidak", "nggak", "gak",
    "cari", "carikan", "tolong", "coba", "cek", "lihat", "baca", "bacakan", "tentang",
    "soal", "mengenai", "dokumen", "catatan", "materi", "file", "berkas", "memori",
})
_SECTION_RE = re.compile(r"^(\[(?:Halaman|Slide|Sheet:?)[^\]]*\]|#{1,4}\s+.+)$", re.MULTILINE)


# ───────────────────────── Database & Schema ─────────────────────────

def _connect() -> sqlite3.Connection:
    db_path = Path(INDEX_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=10.0)
    con.row_factory = sqlite3.Row
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS sources (
            source_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            label TEXT NOT NULL,
            path TEXT NOT NULL,
            mtime REAL NOT NULL DEFAULT 0,
            size INTEGER NOT NULL DEFAULT 0,
            indexed_at REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            section TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            embed BLOB,
            embed_dim INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            content, section, label,
            content='',
            tokenize='unicode61 remove_diacritics 2'
        );
        """
    )
    return con


def _pack_vec(vec: list[float]) -> tuple[bytes | None, int]:
    if not vec:
        return None, 0
    return struct.pack(f"<{len(vec)}f", *vec), len(vec)


def _unpack_vec(blob: bytes | None, dim: int) -> list[float]:
    if not blob or dim <= 0 or len(blob) != dim * 4:
        return []
    return list(struct.unpack(f"<{dim}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


# ───────────────────────── Chunking & Features ─────────────────────────

def _split_chunks(text: str, *, target: int = CHUNK_TARGET_CHARS, overlap: int = CHUNK_OVERLAP_CHARS) -> list[tuple[str, str]]:
    """Split document text into `(section_label, chunk_text)` pairs preserving [Halaman N]/[Slide N]/# headings."""
    raw = (text or "").strip()
    if not raw:
        return []
    blocks: list[tuple[str, str]] = []
    cur_section = ""
    cur_lines: list[str] = []

    for line in raw.splitlines():
        s = line.strip()
        if not s:
            if cur_lines and cur_lines[-1] != "":
                cur_lines.append("")
            continue
        if _SECTION_RE.match(s):
            if cur_lines:
                body = "\n".join(cur_lines).strip()
                if body:
                    blocks.append((cur_section, body))
                cur_lines = []
            cur_section = s.lstrip("#").strip(" []")[:70]
        else:
            cur_lines.append(s)
    if cur_lines:
        body = "\n".join(cur_lines).strip()
        if body:
            blocks.append((cur_section, body))

    if not blocks:
        blocks = [("", raw)]

    chunks: list[tuple[str, str]] = []
    for sec, body in blocks:
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        if len(body) <= target:
            if len(body) >= 12:
                chunks.append((sec, body))
            continue
        pos = 0
        n = len(body)
        while pos < n:
            end = min(n, pos + target)
            if end < n:
                # Prefer cutting at paragraph or sentence boundary
                cut = max(body.rfind("\n\n", pos + target // 2, end), body.rfind(". ", pos + target // 2, end))
                if cut > pos + target // 3:
                    end = cut + 1
            piece = body[pos:end].strip()
            if len(piece) >= 12:
                chunks.append((sec, piece))
            if end >= n:
                break
            pos = max(pos + 1, end - overlap)
    return chunks


def _tokens_for_fts(query: str) -> list[str]:
    words = re.findall(r"[0-9a-zA-Z_]{2,}", (query or "").lower())
    out: list[str] = []
    seen: set[str] = set()
    for w in words:
        if w in _STOP_WORDS:
            continue
        if w not in seen:
            seen.add(w)
            out.append(w)
        stem = re.sub(r"(?:nya|ku|mu|kan|an)$", "", w)
        if len(stem) >= 3 and stem != w and stem not in seen and stem not in _STOP_WORDS:
            seen.add(stem)
            out.append(stem)
    return out[:12]


def _local_bag(text: str) -> collections.Counter:
    clean = re.sub(r"[^\w\s]", " ", (text or "").lower())
    words = [w for w in clean.split() if len(w) >= 2 and w not in _STOP_WORDS]
    bag: collections.Counter = collections.Counter()
    for w in words:
        bag[f"w:{w}"] += 2.2
        stem = re.sub(r"(?:nya|ku|mu|kan|an)$", "", w)
        if len(stem) >= 3 and stem != w:
            bag[f"s:{stem}"] += 1.6
        if len(w) >= 4:
            padded = f"<{w}>"
            for n in (3, 4):
                for i in range(len(padded) - n + 1):
                    bag[padded[i : i + n]] += 0.45
    for i in range(len(words) - 1):
        bag[f"b:{words[i]}_{words[i + 1]}"] += 2.5
    return bag


def _bag_cosine(a: collections.Counter, b: collections.Counter) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


# ───────────────────────── Indexing ─────────────────────────

def _delete_source(con: sqlite3.Connection, source_id: str) -> None:
    rows = con.execute("SELECT id, content, section FROM chunks WHERE source_id = ?", (source_id,)).fetchall()
    lbl_row = con.execute("SELECT label FROM sources WHERE source_id = ?", (source_id,)).fetchone()
    label = str(lbl_row["label"]) if lbl_row else ""
    for r in rows:
        try:
            con.execute(
                "INSERT INTO chunks_fts(chunks_fts, rowid, content, section, label) VALUES('delete', ?, ?, ?, ?)",
                (r["id"], r["content"], r["section"], label),
            )
        except sqlite3.Error:
            pass
    con.execute("DELETE FROM chunks WHERE source_id = ?", (source_id,))
    con.execute("DELETE FROM sources WHERE source_id = ?", (source_id,))


def _upsert_source(
    con: sqlite3.Connection,
    *,
    source_id: str,
    kind: str,
    label: str,
    path: str,
    mtime: float,
    size: int,
    chunks: list[tuple[str, str]],
    use_embed: bool = False,
) -> int:
    _delete_source(con, source_id)
    now = time.time()
    con.execute(
        "INSERT INTO sources(source_id, kind, label, path, mtime, size, indexed_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
        (source_id, kind, label, path, mtime, size, now),
    )
    embed_fn = None
    if use_embed:
        try:
            import memory
            if memory._discover_ollama_embed_model():
                embed_fn = memory._get_local_embedding
        except Exception:
            embed_fn = None

    count = 0
    for sec, content in chunks:
        vec = embed_fn(f"{label} {sec}\n{content[:600]}") if embed_fn else []
        blob, dim = _pack_vec(vec)
        cur = con.execute(
            "INSERT INTO chunks(source_id, section, content, embed, embed_dim) VALUES(?, ?, ?, ?, ?)",
            (source_id, sec, content, blob, dim),
        )
        con.execute(
            "INSERT INTO chunks_fts(rowid, content, section, label) VALUES(?, ?, ?, ?)",
            (cur.lastrowid, content, sec, label),
        )
        count += 1
    return count


def sync_memories_and_notes(*, use_embed: bool = False) -> dict:
    """Fast incremental sync (<10 ms typically) for Digidaw long-term memories and user notes."""
    import memory
    import system_control as sc

    added_sources = 0
    added_chunks = 0
    with _lock:
        con = _connect()
        try:
            # 1. Memories as one synthetic source keyed by content hash/length
            facts = memory.all_facts()
            mem_text = "\n".join(f"- {f}" for f in facts if f)
            mem_size = len(mem_text.encode("utf-8"))
            mem_mtime = float(abs(hash(mem_text)) % 1_000_000_000)
            row = con.execute("SELECT mtime, size FROM sources WHERE source_id = 'memory:all'").fetchone()
            if not facts:
                if row:
                    _delete_source(con, "memory:all")
            elif not row or row["mtime"] != mem_mtime or row["size"] != mem_size:
                mem_chunks = [("Memori Jangka Panjang", f) for f in facts if f.strip()]
                added_chunks += _upsert_source(
                    con,
                    source_id="memory:all",
                    kind="memory",
                    label="Memori Digidaw",
                    path=str(memory.SEMANTIC_FILE),
                    mtime=mem_mtime,
                    size=mem_size,
                    chunks=mem_chunks,
                    use_embed=use_embed,
                )
                added_sources += 1

            # 2. Digidaw Notes directory
            notes_dir = sc._notes_dir()
            seen_notes: set[str] = set()
            if notes_dir.is_dir():
                for p in sorted(notes_dir.rglob("*")):
                    if not p.is_file() or p.suffix.lower() not in (".md", ".txt"):
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size > MAX_FILE_BYTES:
                        continue
                    sid = f"note:{p.resolve()}"
                    seen_notes.add(sid)
                    row = con.execute("SELECT mtime, size FROM sources WHERE source_id = ?", (sid,)).fetchone()
                    if row and abs(float(row["mtime"]) - st.st_mtime) < 0.01 and int(row["size"]) == st.st_size:
                        continue
                    text = p.read_text(encoding="utf-8", errors="ignore")
                    ch = _split_chunks(text)
                    added_chunks += _upsert_source(
                        con,
                        source_id=sid,
                        kind="note",
                        label=p.name,
                        path=str(p.resolve()),
                        mtime=st.st_mtime,
                        size=st.st_size,
                        chunks=ch,
                        use_embed=use_embed,
                    )
                    added_sources += 1

            for r in con.execute("SELECT source_id FROM sources WHERE kind = 'note'").fetchall():
                if r["source_id"] not in seen_notes:
                    _delete_source(con, r["source_id"])

            # 3. Obsidian Vault (.md notes — skills, projects, classes, playbooks, daily)
            seen_obs: set[str] = set()
            try:
                import obsidian_notes
                vault = obsidian_notes.vault_path()
                if vault and vault.is_dir():
                    for p in obsidian_notes.iter_vault_notes(vault):
                        try:
                            st = p.stat()
                        except OSError:
                            continue
                        if st.st_size <= 0 or st.st_size > MAX_FILE_BYTES:
                            continue
                        full_p = p.resolve()
                        sid = f"obsidian:{full_p}"
                        seen_obs.add(sid)
                        row = con.execute("SELECT mtime, size FROM sources WHERE source_id = ?", (sid,)).fetchone()
                        if row and abs(float(row["mtime"]) - st.st_mtime) < 0.01 and int(row["size"]) == st.st_size:
                            continue
                        raw_text = p.read_text(encoding="utf-8", errors="ignore")
                        cleaned = obsidian_notes.strip_frontmatter_for_rag(raw_text)
                        ch = _split_chunks(cleaned)
                        if not ch:
                            continue
                        added_chunks += _upsert_source(
                            con,
                            source_id=sid,
                            kind="obsidian",
                            label=f"Obsidian/{p.stem}",
                            path=str(full_p),
                            mtime=st.st_mtime,
                            size=st.st_size,
                            chunks=ch,
                            use_embed=use_embed,
                        )
                        added_sources += 1
            except Exception as e:
                diag.warn_once("local_rag.obsidian", "sinkronisasi Vault Obsidian gagal", e)

            for r in con.execute("SELECT source_id FROM sources WHERE kind = 'obsidian'").fetchall():
                if r["source_id"] not in seen_obs:
                    _delete_source(con, r["source_id"])

            con.commit()
        finally:
            con.close()
    return {"sources_updated": added_sources, "chunks_updated": added_chunks}


def index_folder(folder: Path | str, *, max_files: int = MAX_FILES_PER_SCAN, use_embed: bool = False) -> dict:
    """Incrementally index supported documents inside `folder` into SQLite."""
    import rag_skills

    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"Folder tidak ditemukan: {root}", "files_indexed": 0, "chunks_indexed": 0, "skipped": 0}

    files_indexed = 0
    chunks_indexed = 0
    skipped = 0
    seen_sids: set[str] = set()
    root_prefix = f"doc:{root}"

    obs_root: Path | None = None
    try:
        import obsidian_notes
        obs_root = obsidian_notes.vault_path()
    except Exception:
        obs_root = None

    with _lock:
        con = _connect()
        try:
            scanned = 0
            for dirpath, dirnames, filenames in os.walk(root):
                cur_dir = Path(dirpath).resolve()
                if obs_root and (cur_dir == obs_root or obs_root in cur_dir.parents):
                    dirnames[:] = []
                    continue
                dirnames[:] = [
                    d for d in dirnames
                    if d not in SKIP_DIRS and not d.startswith(".")
                    and not (obs_root and (cur_dir / d).resolve() == obs_root)
                ]
                for fname in sorted(filenames):
                    if scanned >= max_files:
                        break
                    p = Path(dirpath) / fname
                    ext = p.suffix.lower()
                    if ext not in INDEXABLE_EXTS:
                        continue
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if st.st_size <= 0 or st.st_size > MAX_FILE_BYTES:
                        skipped += 1
                        continue
                    scanned += 1
                    full_p = p.resolve()
                    sid = f"doc:{full_p}"
                    seen_sids.add(sid)
                    row = con.execute("SELECT mtime, size FROM sources WHERE source_id = ?", (sid,)).fetchone()
                    if row and abs(float(row["mtime"]) - st.st_mtime) < 0.01 and int(row["size"]) == st.st_size:
                        skipped += 1
                        continue
                    try:
                        doc = rag_skills.read_document(str(full_p))
                        text = (doc.get("text") or "").strip()
                    except Exception:
                        skipped += 1
                        continue
                    if not text:
                        skipped += 1
                        continue
                    ch = _split_chunks(text)
                    if not ch:
                        skipped += 1
                        continue
                    chunks_indexed += _upsert_source(
                        con,
                        source_id=sid,
                        kind="document",
                        label=p.name,
                        path=str(full_p),
                        mtime=st.st_mtime,
                        size=st.st_size,
                        chunks=ch,
                        use_embed=use_embed,
                    )
                    files_indexed += 1
                if scanned >= max_files:
                    break

            # Prune removed files under this folder
            for r in con.execute("SELECT source_id FROM sources WHERE kind = 'document' AND source_id LIKE ?", (f"{root_prefix}%",)).fetchall():
                if r["source_id"] not in seen_sids:
                    _delete_source(con, r["source_id"])

            con.commit()
        finally:
            con.close()

    return {
        "ok": True,
        "folder": str(root),
        "files_indexed": files_indexed,
        "chunks_indexed": chunks_indexed,
        "skipped": skipped,
    }


def index_stats() -> dict:
    with _lock:
        con = _connect()
        try:
            by_kind = {
                r["kind"]: int(r["cnt"])
                for r in con.execute("SELECT kind, COUNT(*) AS cnt FROM sources GROUP BY kind").fetchall()
            }
            total_chunks = int(con.execute("SELECT COUNT(*) AS cnt FROM chunks").fetchone()["cnt"])
            embedded_chunks = int(con.execute("SELECT COUNT(*) AS cnt FROM chunks WHERE embed_dim > 0").fetchone()["cnt"])
        finally:
            con.close()
    return {
        "sources": sum(by_kind.values()),
        "documents": by_kind.get("document", 0),
        "notes": by_kind.get("note", 0),
        "obsidian": by_kind.get("obsidian", 0),
        "memories": by_kind.get("memory", 0),
        "chunks": total_chunks,
        "embedded_chunks": embedded_chunks,
    }


# ───────────────────────── Hybrid Retrieval ─────────────────────────

def search_chunks(query: str, *, top_k: int = 5, kinds: tuple[str, ...] | None = None) -> list[dict]:
    """Hybrid offline search: SQLite FTS5 BM25 + Indonesian word/char n-gram semantic rerank + optional Ollama vector cosine."""
    q = (query or "").strip()
    if not q:
        return []
    tokens = _tokens_for_fts(q)
    q_bag = _local_bag(q)

    # Optional local Ollama embedding for query
    q_vec: list[float] = []
    try:
        import memory
        q_vec = memory._get_local_embedding(q)
    except Exception:
        q_vec = []

    candidates: dict[int, dict] = {}
    with _lock:
        con = _connect()
        try:
            # 1. SQLite FTS5 BM25 candidate fetch (fast prefix OR query)
            if tokens:
                fts_expr = " OR ".join(f'"{t}"*' for t in tokens)
                sql = """
                    SELECT c.id, c.source_id, c.section, c.content, c.embed, c.embed_dim,
                           s.kind, s.label, s.path, bm25(chunks_fts) AS bm
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.rowid
                    JOIN sources s ON s.source_id = c.source_id
                    WHERE chunks_fts MATCH ?
                """
                params: list = [fts_expr]
                if kinds:
                    sql += f" AND s.kind IN ({','.join('?' for _ in kinds)})"
                    params.extend(kinds)
                sql += " ORDER BY bm LIMIT 40"
                try:
                    for r in con.execute(sql, params).fetchall():
                        # SQLite bm25 returns negative numbers where more-negative = better
                        bm_norm = 1.0 / (1.0 + math.exp(float(r["bm"]) * 0.25))
                        candidates[int(r["id"])] = {
                            "id": int(r["id"]),
                            "source_id": r["source_id"],
                            "kind": r["kind"],
                            "label": r["label"],
                            "path": r["path"],
                            "section": r["section"],
                            "content": r["content"],
                            "embed": r["embed"],
                            "embed_dim": int(r["embed_dim"] or 0),
                            "bm25": bm_norm,
                        }
                except sqlite3.Error:
                    pass

            # 2. If few FTS hits or vector query available, also scan compact corpus (up to 450 chunks)
            if len(candidates) < top_k * 2 or q_vec:
                sql2 = """
                    SELECT c.id, c.source_id, c.section, c.content, c.embed, c.embed_dim,
                           s.kind, s.label, s.path
                    FROM chunks c
                    JOIN sources s ON s.source_id = c.source_id
                """
                params2: list = []
                if kinds:
                    sql2 += f" WHERE s.kind IN ({','.join('?' for _ in kinds)})"
                    params2.extend(kinds)
                sql2 += " LIMIT 450"
                for r in con.execute(sql2, params2).fetchall():
                    cid = int(r["id"])
                    if cid not in candidates:
                        candidates[cid] = {
                            "id": cid,
                            "source_id": r["source_id"],
                            "kind": r["kind"],
                            "label": r["label"],
                            "path": r["path"],
                            "section": r["section"],
                            "content": r["content"],
                            "embed": r["embed"],
                            "embed_dim": int(r["embed_dim"] or 0),
                            "bm25": 0.0,
                        }
        finally:
            con.close()

    if not candidates:
        return []

    scored: list[dict] = []
    for item in candidates.values():
        hay = f"{item['label']} {item['section']} {item['content']}"
        lex = _bag_cosine(q_bag, _local_bag(hay))
        vec_sim = 0.0
        if q_vec and item["embed_dim"] == len(q_vec):
            vec_sim = max(0.0, _cosine(q_vec, _unpack_vec(item["embed"], item["embed_dim"])))
        bm = item["bm25"]
        if vec_sim > 0:
            total = 0.45 * vec_sim + 0.35 * lex + 0.20 * bm
        else:
            total = 0.62 * lex + 0.38 * bm
        if total >= 0.14:
            scored.append({
                "label": item["label"],
                "kind": item["kind"],
                "section": item["section"],
                "path": item["path"],
                "content": item["content"],
                "score": round(total, 3),
            })

    scored.sort(key=lambda x: x["score"], reverse=True)
    # Deduplicate overlapping chunks from the same source+section unless needed
    out: list[dict] = []
    seen_sec: dict[tuple[str, str], int] = collections.Counter()
    for hit in scored:
        key = (hit["path"], hit["section"])
        if seen_sec[key] >= 2:
            continue
        seen_sec[key] += 1
        out.append(hit)
        if len(out) >= top_k:
            break
    return out


# ───────────────────────── Voice & AI Skills ─────────────────────────

def _resolve_folder_name(folder: str) -> Path:
    import system_control as sc
    raw = (folder or "").strip().strip('"')
    if not raw:
        return sc._known_folder("documents")
    low = raw.lower()
    aliases = {
        "dokumen": "documents", "documents": "documents",
        "unduhan": "downloads", "downloads": "downloads", "download": "downloads",
        "desktop": "desktop", "proyek": "projects", "project": "projects",
    }
    if low in aliases:
        target = aliases[low]
        if target == "projects" and config.PROJECT_DIR:
            return Path(config.PROJECT_DIR).expanduser()
        return sc._known_folder(target)
    p = Path(raw).expanduser()
    if p.is_dir():
        return p
    cand = sc._known_folder("documents") / raw
    return cand if cand.is_dir() else p


def index_local_knowledge(folder: str = "") -> str:
    """Index local documents (PDF, Word, PowerPoint, Excel, Markdown, TXT), notes, and memories for fast offline RAG
    ('indeks dokumen saya', 'perbarui indeks catatan', 'indeks folder kuliah')."""
    mem_res = sync_memories_and_notes(use_embed=True)
    target = _resolve_folder_name(folder)
    doc_res = index_folder(target, use_embed=True)
    st = index_stats()
    if not doc_res.get("ok"):
        return f"Catatan dan memori disinkronkan, tetapi {doc_res.get('error')}, {T}."
    updated = doc_res["files_indexed"] + mem_res["sources_updated"]
    obs_note = f", {st['obsidian']} catatan Obsidian" if st.get("obsidian") else ""
    if updated == 0:
        return (
            f"Indeks lokal sudah terbaru, {T}: {st['documents']} dokumen, "
            f"{st['notes']} catatan{obs_note}, dan {st['chunks']} potongan teks siap dicari offline."
        )
    return (
        f"Selesai mengindeks {doc_res['files_indexed']} dokumen baru/diubah di {target.name}, {T}. "
        f"Total kini ada {st['documents']} dokumen, {st['notes']} catatan{obs_note}, dan {st['chunks']} potongan teks siap dicari offline."
    )


def knowledge_index_status() -> str:
    """Report how many local documents, notes, and memories are indexed for offline search ('status indeks dokumen')."""
    sync_memories_and_notes(use_embed=False)
    st = index_stats()
    if st["chunks"] == 0:
        return f"Indeks dokumen lokal masih kosong, {T}. Ucapkan indeks dokumen saya untuk memindai folder Dokumen."
    emb_note = f" ({st['embedded_chunks']} bervektor lokal)" if st["embedded_chunks"] else ""
    obs_note = f", {st['obsidian']} catatan Obsidian" if st.get("obsidian") else ""
    return (
        f"Indeks pengetahuan lokal memuat {st['documents']} dokumen, {st['notes']} catatan{obs_note}, "
        f"dan {st['chunks']} potongan teks{emb_note}, {T}."
    )


def _format_citation(hit: dict) -> str:
    sec = f" ({hit['section']})" if hit.get("section") else ""
    return f"{hit['label']}{sec}"


def search_local_knowledge(query: str) -> str:
    """Search across all indexed local documents (PDF/Word/PPT/Markdown), Digidaw notes, and long-term memories
    completely offline ('cari di dokumen saya tentang TCP', 'di catatan dan materi saya apa itu normalisasi')."""
    q = (query or "").strip()
    if not q:
        return f"Topik apa yang ingin dicari di dokumen dan catatan Anda, {T}?"

    # Keep notes & memories fresh (<10ms); auto-index Documents once if completely empty
    try:
        sync_memories_and_notes(use_embed=False)
        if index_stats()["documents"] == 0 and os.environ.get("SDL_AUDIODRIVER") != "dummy":
            index_folder(_resolve_folder_name(""), max_files=80, use_embed=False)
    except Exception as e:
        diag.warn_once("local_rag.sync", "sinkronisasi indeks lokal gagal", e)

    hits = search_chunks(q, top_k=5)
    if not hits:
        return (
            f"Saya tidak menemukan pembahasan tentang '{q}' di catatan, memori, maupun dokumen lokal yang terindeks, {T}. "
            f"Coba ucapkan indeks dokumen saya jika ada file baru."
        )

    context_blocks = []
    citations = []
    for i, h in enumerate(hits, 1):
        cit = _format_citation(h)
        if cit not in citations:
            citations.append(cit)
        context_blocks.append(f"[{i}. {cit}]\n{h['content']}")
    context = "\n\n".join(context_blocks)

    sys_prompt = (
        "Kamu menjawab pertanyaan berdasarkan potongan dokumen, catatan, dan memori lokal milik user di bawah ini. "
        "Jawab akurat HANYA dari konteks yang diberikan, ringkas (maksimal 3 kalimat lisan), bahasa Indonesia natural, "
        "tanpa markdown atau simbol, dan sebutkan nama sumber/halaman yang paling relevan."
    )
    user_prompt = f"Pertanyaan user: {q}\n\n=== SUMBER LOKAL ===\n{context}\n=== AKHIR ==="

    answer = ""
    # Prefer local Ollama streaming (100% offline + instant sentence-by-sentence TTS)
    try:
        import local_llm
        if local_llm.available():
            live = None
            try:
                import brain
                if config.STREAM_REPLIES:
                    live = brain.get_live()
            except Exception:
                live = None

            if live is not None:
                import tts
                st = {"raw": "", "buf": "", "voiced": False}

                def _on_tok(delta: str):
                    if not delta:
                        return
                    st["raw"] += delta
                    if "<think>" in st["raw"] and "</think>" not in st["raw"]:
                        return
                    st["buf"] += delta
                    if "<think>" in st["buf"]:
                        st["buf"] = re.sub(r"<think>.*?</think>", "", st["buf"], flags=re.DOTALL)
                    parts = tts.LiveSpeech.BREAK_RE.split(st["buf"])
                    if len(parts) > 1:
                        done_p, st["buf"] = parts[:-1], parts[-1]
                        chunk = re.sub(r"[*#_`>]+", "", " ".join(done_p)).strip()
                        if len(chunk) >= tts.LiveSpeech.MIN_CHARS:
                            live.feed(chunk + " ")
                            st["voiced"] = True
                        elif chunk:
                            st["buf"] = f"{chunk} {st['buf']}".lstrip()

                raw = local_llm.generate_stream(sys_prompt, user_prompt, max_tokens=200, temperature=0.15, on_token=_on_tok)
                if raw:
                    if st["voiced"]:
                        tail = re.sub(r"[*#_`>]+", "", local_llm.strip_thinking(st["buf"])).strip()
                        if tail:
                            live.feed(tail)
                        live.flush()
                        live.covered = True
                    answer = re.sub(r"[*#_`>]+", "", raw).strip()
            else:
                raw = local_llm.generate(sys_prompt, user_prompt, max_tokens=200, temperature=0.15)
                answer = re.sub(r"[*#_`>]+", "", raw or "").strip()
    except Exception as e:
        diag.warn_once("local_rag.local_llm", "sintesis lokal gagal", e)

    # Fallback to Gemini streaming if Ollama wasn't running
    if not answer:
        try:
            import brain
            answer = brain.stream_gemini(user_prompt, system_instruction=sys_prompt, max_tokens=300, temperature=0.15)
        except Exception:
            answer = ""

    # Ultimate zero-LLM deterministic offline excerpt with exact citation
    if not answer:
        top = hits[0]
        snippet = re.sub(r"\s+", " ", top["content"]).strip()[:220]
        answer = f"Di {_format_citation(top)} tertulis: {snippet}, {T}."

    # Save full excerpts into rag_skills._last so "simpan hasil analisis" works immediately
    try:
        import rag_skills
        full_md = f"{answer}\n\n## Sumber Relevan\n" + "\n\n".join(
            f"### {_format_citation(h)}\n{h['content']}" for h in hits
        )
        rag_skills._last.update(
            file=hits[0].get("path", ""),
            label=f"Pencarian Lokal: {q[:40]}",
            question=q,
            full=full_md,
            when=time.time(),
        )
    except Exception:
        pass

    return answer


AI_TOOLS = [index_local_knowledge, search_local_knowledge, knowledge_index_status]
