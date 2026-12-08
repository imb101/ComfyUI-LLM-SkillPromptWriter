"""SQLite-backed storage for named, versioned prompts.

The database is a single file kept under ComfyUI's ``user`` directory so that
it survives updates/reinstalls of this custom node. SQLite ships with Python,
so there is nothing to install and nothing to configure.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

try:
    import folder_paths

    _BASE_DIR = folder_paths.get_user_directory()
except Exception:  # pragma: no cover - only if imported outside ComfyUI
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_DIR = os.path.join(_BASE_DIR, "promptlib")
DB_PATH = os.path.join(DB_DIR, "prompts.sqlite3")

# Writes come from the executor thread while reads come from the aiohttp event
# loop thread, so serialise everything through one lock.
_lock = threading.Lock()
_initialised = False

_SCHEMA = """
CREATE TABLE IF NOT EXISTS prompts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE,
    starred    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS versions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt_id  INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    version    INTEGER NOT NULL,
    text       TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    UNIQUE (prompt_id, version)
);

CREATE INDEX IF NOT EXISTS idx_versions_prompt ON versions (prompt_id, version DESC);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _like(keyword: str) -> str:
    """A LIKE pattern matching ``keyword`` anywhere, wildcards taken literally."""
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@contextmanager
def _connect():
    """Yield a connection inside a transaction, serialised across threads."""
    global _initialised
    with _lock:
        os.makedirs(DB_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            if not _initialised:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(_SCHEMA)
                # Databases created before starring existed lack the column.
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(prompts)")}
                if "starred" not in cols:
                    conn.execute("ALTER TABLE prompts ADD COLUMN starred INTEGER NOT NULL DEFAULT 0")
                conn.commit()
                _initialised = True
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:  # commits on success, rolls back on exception
                yield conn
        finally:
            conn.close()


def list_prompts(keyword: str = "") -> list[dict]:
    """Every saved prompt with its highest version number, name-sorted.

    With a ``keyword``, only prompts whose name or any version's text contains
    it (case-insensitively) are returned. ``matches`` counts how many versions
    of the prompt contain the keyword, so a name-only hit reports 0.
    """
    keyword = (keyword or "").strip()
    if not keyword:
        sql = """
            SELECT p.name            AS name,
                   p.starred         AS starred,
                   MAX(v.version)    AS latest_version,
                   MAX(v.created_at) AS updated_at,
                   0                 AS matches
              FROM prompts p
              JOIN versions v ON v.prompt_id = p.id
             GROUP BY p.id
             ORDER BY p.name COLLATE NOCASE ASC
        """
        params: tuple = ()
    else:
        pattern = _like(keyword)
        sql = r"""
            SELECT p.name                              AS name,
                   p.starred                           AS starred,
                   MAX(v.version)                      AS latest_version,
                   MAX(v.created_at)                   AS updated_at,
                   SUM(v.text LIKE ? ESCAPE '\')       AS matches
              FROM prompts p
              JOIN versions v ON v.prompt_id = p.id
             GROUP BY p.id
            HAVING matches > 0 OR p.name LIKE ? ESCAPE '\'
             ORDER BY p.name COLLATE NOCASE ASC
        """
        params = (pattern, pattern)

    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def list_prompt_names(keyword: str = "") -> list[str]:
    return [p["name"] for p in list_prompts(keyword)]


def get_versions(name: str, keyword: str = "") -> list[dict]:
    """All versions of ``name``, oldest first, each with its full text.

    With a ``keyword``, only versions whose text contains it are returned. A
    prompt that matched on its name alone has no such versions, so in that case
    the filter is dropped rather than handing back an empty list.
    """
    name = (name or "").strip()
    keyword = (keyword or "").strip()
    if not name:
        return []

    base = """
        SELECT v.version, v.text, v.created_at
          FROM versions v
          JOIN prompts p ON p.id = v.prompt_id
         WHERE p.name = ?
    """
    with _connect() as conn:
        if keyword:
            rows = conn.execute(
                base + r" AND v.text LIKE ? ESCAPE '\' ORDER BY v.version ASC",
                (name, _like(keyword)),
            ).fetchall()
            if rows:
                return [dict(row) for row in rows]
        rows = conn.execute(base + " ORDER BY v.version ASC", (name,)).fetchall()
    return [dict(row) for row in rows]


def save_prompt(name: str, text: str) -> dict | None:
    """Store ``text`` as the newest version of ``name``.

    A new version is always appended after the current highest one, so editing
    an old version can never overwrite a saved one. Re-saving text that is
    already identical to the latest version is a no-op, which keeps repeated
    workflow runs from piling up duplicates.

    Returns ``None`` when there is no name to file the prompt under.
    """
    name = (name or "").strip()
    text = text if text is not None else ""
    if not name:
        return None

    now = _now()
    with _connect() as conn:
        row = conn.execute("SELECT id FROM prompts WHERE name = ?", (name,)).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO prompts (name, created_at) VALUES (?, ?)", (name, now)
            )
            prompt_id = cur.lastrowid
            latest = None
        else:
            prompt_id = row["id"]
            latest = conn.execute(
                "SELECT version, text FROM versions"
                " WHERE prompt_id = ? ORDER BY version DESC LIMIT 1",
                (prompt_id,),
            ).fetchone()

        if latest is not None and latest["text"] == text:
            return {"name": name, "version": latest["version"], "created": False}

        version = (latest["version"] + 1) if latest is not None else 1
        conn.execute(
            "INSERT INTO versions (prompt_id, version, text, created_at)"
            " VALUES (?, ?, ?, ?)",
            (prompt_id, version, text, now),
        )
        return {"name": name, "version": version, "created": True}


def delete_prompt(name: str) -> bool:
    """Remove a prompt and every version of it."""
    name = (name or "").strip()
    if not name:
        return False
    with _connect() as conn:
        cur = conn.execute("DELETE FROM prompts WHERE name = ?", (name,))
        return cur.rowcount > 0


def set_starred(name: str, starred: bool) -> bool:
    """Star/unstar a prompt. Returns whether the prompt exists."""
    name = (name or "").strip()
    if not name:
        return False
    with _connect() as conn:
        cur = conn.execute("UPDATE prompts SET starred = ? WHERE name = ?",
                           (1 if starred else 0, name))
        return cur.rowcount > 0
