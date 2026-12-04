"""SQLite storage for LedgerX.

The app's own database (``ledgerx.db``) holds everything that is *not*
in the Accurate .mdb files:

- settings (database root, active .mdb, table mapping, …)
- user ledger aliases & custom groups (shared across devices)
- the discovered .mdb inventory (company / year / file)
- the cached trial-balance tree served to the UI at ``/api/data``

The .mdb files themselves are never modified — discovery and reading
are strictly read-only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_db_path() -> Path:
    """Where ledgerx.db lives.

    When frozen by PyInstaller, prefer the folder next to the EXE so the
    app is portable (copy the folder, keep your data). If that folder is
    not writable (e.g. installed under Program Files), fall back to
    %LOCALAPPDATA%\\LedgerX. In development, use the project root.
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidate = exe_dir / "ledgerx.db"
        try:
            probe = exe_dir / ".ledgerx_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            base = os.environ.get("LOCALAPPDATA") or str(Path.home())
            app_dir = Path(base) / "LedgerX"
            app_dir.mkdir(parents=True, exist_ok=True)
            return app_dir / "ledgerx.db"
    return Path(__file__).resolve().parent.parent / "ledgerx.db"


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS aliases (
    ledger_id TEXT PRIMARY KEY,
    alias TEXT NOT NULL DEFAULT '',
    grp TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discovered_dbs (
    path TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    modified_at TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trial_balance_rows (
    id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    is_group INTEGER NOT NULL DEFAULT 0,
    depth INTEGER NOT NULL DEFAULT 0,
    parent_id TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    op_dr REAL NOT NULL DEFAULT 0,
    op_cr REAL NOT NULL DEFAULT 0,
    per_dr REAL NOT NULL DEFAULT 0,
    per_cr REAL NOT NULL DEFAULT 0,
    cl_dr REAL NOT NULL DEFAULT 0,
    cl_cr REAL NOT NULL DEFAULT 0,
    has_kids INTEGER NOT NULL DEFAULT 0,
    code TEXT NOT NULL DEFAULT '',
    is_bill INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (id, path)
);

CREATE TABLE IF NOT EXISTS trial_balance_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scan_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    root TEXT NOT NULL,
    found INTEGER NOT NULL DEFAULT 0,
    errors TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_tb_path ON trial_balance_rows(path);
CREATE INDEX IF NOT EXISTS idx_tb_depth ON trial_balance_rows(depth);
CREATE INDEX IF NOT EXISTS idx_discovered_company ON discovered_dbs(company, year);
"""


class Store:
    """Thread-safe SQLite store (one connection per thread via check_same_thread=False + lock)."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    # -- low-level helpers -------------------------------------------------
    def _exec(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _query_one(self, sql: str, params: tuple = ()):
        rows = self._query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- settings ----------------------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        row = self._query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def get_json_setting(self, key: str, default):
        raw = self.get_setting(key, "")
        if not raw:
            return default
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return default

    def set_json_setting(self, key: str, value) -> None:
        self.set_setting(key, json.dumps(value))

    # -- aliases -----------------------------------------------------------
    def get_aliases(self) -> dict:
        rows = self._query("SELECT ledger_id, alias, grp FROM aliases")
        return {r["ledger_id"]: {"alias": r["alias"], "group": r["grp"]} for r in rows}

    def save_aliases(self, aliases: dict) -> int:
        """Replace the whole alias map (matches the web app's POST semantics)."""
        now = _utcnow()
        with self._lock:
            self._conn.execute("DELETE FROM aliases")
            count = 0
            for ledger_id, entry in (aliases or {}).items():
                if not isinstance(entry, dict):
                    continue
                alias = str(entry.get("alias", "") or "").strip()
                grp = str(entry.get("group", "") or "").strip()
                if not alias and not grp:
                    continue
                self._conn.execute(
                    "INSERT INTO aliases(ledger_id, alias, grp, updated_at) VALUES(?,?,?,?)",
                    (str(ledger_id), alias, grp, now),
                )
                count += 1
            self._conn.commit()
        return count

    # -- discovered databases ----------------------------------------------
    def save_discovered(self, entries: list[dict]) -> None:
        now = _utcnow()
        with self._lock:
            for e in entries:
                self._conn.execute(
                    "INSERT INTO discovered_dbs(path, name, company, year, size_bytes, modified_at, first_seen, last_seen) "
                    "VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(path) DO UPDATE SET name=excluded.name, company=excluded.company, "
                    "year=excluded.year, size_bytes=excluded.size_bytes, modified_at=excluded.modified_at, "
                    "last_seen=excluded.last_seen",
                    (
                        e["path"],
                        e.get("name", ""),
                        e.get("company", ""),
                        e.get("year", ""),
                        int(e.get("size_bytes", 0) or 0),
                        e.get("modified_at", ""),
                        now,
                        now,
                    ),
                )
            self._conn.commit()

    def list_discovered(self) -> list[dict]:
        rows = self._query(
            "SELECT path, name, company, year, size_bytes, modified_at, last_seen "
            "FROM discovered_dbs ORDER BY company, year, name"
        )
        return [dict(r) for r in rows]

    def log_scan(self, root: str, found: int, errors: list[str]) -> None:
        self._exec(
            "INSERT INTO scan_log(at, root, found, errors) VALUES(?,?,?,?)",
            (_utcnow(), root, int(found), "\n".join(errors[:50])),
        )

    # -- trial balance cache -------------------------------------------------
    def save_trial_balance(self, rows: list[dict], totals: dict, company: str, source_path: str) -> None:
        now = _utcnow()
        with self._lock:
            self._conn.execute("DELETE FROM trial_balance_rows")
            self._conn.execute("DELETE FROM trial_balance_meta")
            for r in rows:
                self._conn.execute(
                    "INSERT INTO trial_balance_rows"
                    "(id, name, is_group, depth, parent_id, path, op_dr, op_cr, per_dr, per_cr, cl_dr, cl_cr, has_kids, code, is_bill) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(r.get("id", "")),
                        str(r.get("name", "")),
                        1 if r.get("grp") or r.get("type") == "Group" else 0,
                        int(r.get("d", r.get("depth", 0)) or 0),
                        str(r.get("pid", r.get("parent_id", "")) or ""),
                        str(r.get("p", r.get("path", "")) or ""),
                        float(r.get("op_dr", r.get("odb", 0)) or 0),
                        float(r.get("op_cr", r.get("ocr", 0)) or 0),
                        float(r.get("per_dr", r.get("db", 0)) or 0),
                        float(r.get("per_cr", r.get("cr", 0)) or 0),
                        float(r.get("cl_dr", r.get("cdb", 0)) or 0),
                        float(r.get("cl_cr", r.get("ccr", 0)) or 0),
                        1 if r.get("k") or r.get("has_kids") else 0,
                        str(r.get("code", "") or ""),
                        1 if r.get("is_bill") else 0,
                    ),
                )
            meta = {
                "company": company,
                "source_path": source_path,
                "built_at": now,
                "totals": json.dumps(totals or {}),
                "row_count": str(len(rows)),
            }
            for k, v in meta.items():
                self._conn.execute(
                    "INSERT INTO trial_balance_meta(key, value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, v),
                )
            self._conn.commit()

    def load_trial_balance(self) -> dict:
        meta_rows = self._query("SELECT key, value FROM trial_balance_meta")
        meta = {r["key"]: r["value"] for r in meta_rows}
        rows = self._query(
            "SELECT id, name, is_group, depth, parent_id, path, op_dr, op_cr, per_dr, per_cr, "
            "cl_dr, cl_cr, has_kids, code, is_bill FROM trial_balance_rows "
            "ORDER BY rowid"
        )
        out_rows = []
        for r in rows:
            out_rows.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "type": "Group" if r["is_group"] else "Ledger",
                    "d": r["depth"],
                    "pid": r["parent_id"],
                    "p": r["path"],
                    "op_dr": r["op_dr"],
                    "op_cr": r["op_cr"],
                    "per_dr": r["per_dr"],
                    "per_cr": r["per_cr"],
                    "cl_dr": r["cl_dr"],
                    "cl_cr": r["cl_cr"],
                    "k": bool(r["has_kids"]),
                    "code": r["code"],
                    "is_bill": bool(r["is_bill"]),
                }
            )
        try:
            totals = json.loads(meta.get("totals", "{}") or "{}")
        except (ValueError, TypeError):
            totals = {}
        return {
            "company": meta.get("company", ""),
            "source_path": meta.get("source_path", ""),
            "built_at": meta.get("built_at", ""),
            "row_count": len(out_rows),
            "rows": out_rows,
            "totals": totals,
        }

    def trial_balance_count(self) -> int:
        row = self._query_one("SELECT COUNT(*) AS c FROM trial_balance_rows")
        return int(row["c"]) if row else 0
