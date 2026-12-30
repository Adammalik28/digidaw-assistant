"""
Saving Digidaw's data so it survives a crash or a power cut half-way through a write.

A file is never overwritten in place: the new content goes to a temporary file next to it, is flushed to the disk,
and then renamed over the old one (a rename is all-or-nothing). Important files (alarms, agenda, memory, settings,
protocols, habits) also keep the previous good copy as <name>.bak, and load_json() falls back to it when the file
itself is damaged. Personal data is written readable for this user only (0600).

Deliberately small and dependency-free: config.py uses it too.
"""
import atexit
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

PRIVATE = 0o600
ROOT_DIR = Path(__file__).resolve().parent
_RUNTIME_ENV = os.environ.get("DIGIDAW_RUNTIME_DIR", "").strip()
DB_PATH = (Path(_RUNTIME_ENV).resolve() / "data" / "digidaw.db") if _RUNTIME_ENV else (ROOT_DIR / "data" / "digidaw.db")
WAL_CHECKPOINT_EVERY = 50

_db_lock = threading.RLock()
_db_conn = None
_db_open_path: Path | None = None
_db_writes = 0
_file_locks_guard = threading.Lock()
_file_locks: dict[str, threading.RLock] = {}
_KNOWN_SYNC_FILES = {"agenda.json", "habits.json", "alarms.json", "settings.json", "protocols.json", "memory.json", "memory_semantic.json"}


def _lock_for(path) -> threading.RLock:
    key = str(Path(path).resolve())
    with _file_locks_guard:
        lock = _file_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _file_locks[key] = lock
        return lock


def _should_default_private(path: Path) -> bool:
    try:
        resolved = path.resolve()
        return resolved.name in _KNOWN_SYNC_FILES or resolved.parent.name in ("logs", "data")
    except Exception:
        return False


def _is_root_entity(path) -> bool:
    try:
        p = Path(path).resolve()
        root = Path(_RUNTIME_ENV).resolve() if _RUNTIME_ENV else ROOT_DIR
        return p.parent == root and p.name in _KNOWN_SYNC_FILES
    except Exception:
        return False


def get_db() -> sqlite3.Connection:
    """Return a thread-safe connection to the Digidaw SQLite database with WAL mode."""
    global _db_conn, _db_open_path
    with _db_lock:
        target_path = Path(DB_PATH).resolve()
        if _db_conn is not None and _db_open_path != target_path:
            close_db()
        if _db_conn is None:
            target_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            # SQLite derives its WAL and shared-memory permissions from the database
            # when it opens the file. Restrict it before enabling WAL, including on upgrades.
            try:
                target_path.touch(mode=PRIVATE, exist_ok=False)
            except FileExistsError:
                target_path.chmod(PRIVATE)
            for suffix in ("-wal", "-shm"):
                try:
                    Path(f"{target_path}{suffix}").chmod(PRIVATE)
                except FileNotFoundError:
                    pass
            conn = sqlite3.connect(str(target_path), check_same_thread=False, timeout=10.0)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS kv_store (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    )
                """)
                conn.commit()
            except sqlite3.Error:
                conn.close()
                raise
            # Publish only a usable connection, so a later save can retry setup.
            _db_conn = conn
            _db_open_path = target_path
            wal_file = Path(f"{target_path}-wal")
            if wal_file.exists():
                try:
                    if wal_file.stat().st_size > 262144:
                        _db_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except (OSError, sqlite3.Error):
                    pass
        return _db_conn


def checkpoint(mode: str = "PASSIVE"):
    """Checkpoint the SQLite WAL so digidaw.db-wal stays small on disk."""
    with _db_lock:
        if _db_conn is None:
            return
        try:
            _db_conn.execute(f"PRAGMA wal_checkpoint({mode})")
        except sqlite3.Error:
            pass


def close_db():
    """Flush WAL and close the SQLite connection cleanly at process exit."""
    global _db_conn, _db_open_path
    with _db_lock:
        if _db_conn is not None:
            try:
                _db_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            try:
                _db_conn.close()
            except sqlite3.Error:
                pass
            _db_conn = None
            _db_open_path = None


atexit.register(close_db)


def db_set(key: str, value):
    """Store value (any JSON-serializable structure) under key transactionally."""
    try:
        raw = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        print(f"[Storage DB Error] db_set '{key}': {e}")
        return
    _db_set_json(key, raw)


def _db_set_json(key: str, raw: str):
    """Mirror a serialized snapshot without reading the caller's mutable data again."""
    global _db_writes
    try:
        with _db_lock:
            # The connection is shared: roll back failed writes before releasing the lock.
            with get_db() as conn:
                conn.execute(
                    "INSERT INTO kv_store (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, raw, time.time()),
                )
            _db_writes += 1
            if _db_writes % WAL_CHECKPOINT_EVERY == 0:
                try:
                    conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except sqlite3.Error:
                    pass
    except Exception as e:
        print(f"[Storage DB Error] db_set '{key}': {e}")


def db_get(key: str, default=None):
    """Retrieve value from SQLite kv_store."""
    try:
        with _db_lock:
            conn = get_db()
            cur = conn.execute("SELECT value FROM kv_store WHERE key = ?", (key,))
            row = cur.fetchone()
            if row:
                return json.loads(row[0])
    except Exception as e:
        print(f"[Storage DB Error] db_get '{key}': {e}")
    return default


def db_update(key: str, default, mutator):
    """Atomic transactional read-modify-write against ``kv_store`` under ``BEGIN IMMEDIATE``."""
    with _db_lock:
        conn = get_db()
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute("SELECT value FROM kv_store WHERE key = ?", (key,))
            row = cur.fetchone()
            current = json.loads(row[0]) if row else default
            updated = mutator(current)
            raw = json.dumps(updated, ensure_ascii=False)
            conn.execute(
                "INSERT INTO kv_store (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, raw, time.time()),
            )
            conn.commit()
            return updated
        except Exception:
            conn.rollback()
            raise


def write_atomic(path, text: str, backup: bool = False, mode: int | None = None):
    """Write text to path all-or-nothing under a per-path re-entrant lock."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for(path):
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        if mode is None:
            if _should_default_private(path):
                mode = PRIVATE
            elif path.exists():
                mode = path.stat().st_mode & 0o777
        # Never expose private settings or credentials with default permissions while writing.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode if mode is not None else 0o666)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                if mode is not None:
                    os.fchmod(f.fileno(), mode)
                os.fsync(f.fileno())
            if backup and path.exists():
                try:
                    previous = path.read_text(encoding="utf-8")
                    json.loads(previous)  # validate the same snapshot that will be published
                    write_atomic(path.with_name(path.name + ".bak"), previous, mode=mode)
                except (OSError, ValueError):
                    # The backup is best-effort: leave the last good one in place.
                    pass
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


def save_json(path, data, backup: bool = False, mode: int | None = None, **dumps):
    """Atomically persist JSON and transactionally sync root entities to SQLite under one per-file lock."""
    path = Path(path)
    dumps.setdefault("ensure_ascii", False)
    rendered = json.dumps(data, **dumps)
    with _lock_for(path):
        write_atomic(path, rendered, backup=backup, mode=mode)
        if _is_root_entity(path):
            _db_set_json(path.stem, rendered)


def load_json(path, default=None):
    """The file's JSON; a damaged or missing file falls back to its .bak copy, then to SQLite, then to `default`."""
    path = Path(path)
    with _lock_for(path):
        for candidate in (path, path.with_name(path.name + ".bak")):
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
        # A first-run lookup should not create an empty database.
        if _is_root_entity(path) and DB_PATH.is_file():
            val = db_get(path.stem)
            if val is not None:
                return val
        return default
