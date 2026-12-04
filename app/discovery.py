"""MDB discovery — implements the handoff spec in company_database_inventory.txt.

Layout observed on the user's machine::

    <root>\\<company folder>\\<year folder>\\<file>.mdb
    e.g. C:\\Users\\runneradmin\\HTEPL\\DBF\\01-HIMSON TEXTILES...\\2526\\Accurate.Mdb

Rules from the handoff (all honoured here):

- The database root is *configurable* and independent of the install dir.
- Company / year folders are discovered dynamically (no hard-coded names).
- ``.mdb`` is matched case-insensitively.
- A year may hold several .mdb files (Accurate.Mdb, ACC…Mdb, backups) —
  we list them all and never guess which is primary.
- Some files sit directly in the root; they are reported as unassigned.
- Year labels (1819, 1920, …) are treated as opaque strings.
- Inaccessible folders are reported, junction cycles are avoided, and
  the data can be re-selected if it moves.
- Discovery never opens or modifies a database — it only stats files.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path


def parse_company_year(root: Path, file_path: Path) -> tuple[str, str]:
    """Return (company, year) for a .mdb under ``root``.

    ``<root>\\<company>\\<year>\\<file>`` → (company, year)
    ``<root>\\<company>\\<file>``        → (company, "")
    ``<root>\\<file>``                   → ("(root)", "")
    """
    try:
        rel = file_path.relative_to(root)
    except ValueError:
        return ("", "")
    parts = rel.parts
    if len(parts) >= 3:
        return (parts[0], parts[1])
    if len(parts) == 2:
        return (parts[0], "")
    return ("(root)", "")


def scan_root(
    root: str | Path,
    *,
    max_depth: int = 12,
    timeout_seconds: float = 120.0,
    follow_links: bool = False,
) -> dict:
    """Recursively find ``*.mdb`` under ``root`` without touching them.

    Returns ``{"root": ..., "entries": [...], "errors": [...], "scanned_dirs": n}``.
    Each entry: path, name, company, year, size_bytes, modified_at.
    """
    root_path = Path(root).expanduser()
    errors: list[str] = []
    entries: list[dict] = []
    started = time.monotonic()

    if not root_path.exists():
        return {
            "root": str(root_path),
            "entries": [],
            "errors": [f"Folder does not exist: {root_path}"],
            "scanned_dirs": 0,
        }
    if not root_path.is_dir():
        return {
            "root": str(root_path),
            "entries": [],
            "errors": [f"Not a folder: {root_path}"],
            "scanned_dirs": 0,
        }

    visited: set[tuple[int, int]] = set()
    scanned_dirs = 0

    def _dir_key(p: Path) -> tuple[int, int] | None:
        try:
            st = p.stat()
            return (st.st_dev, st.st_ino)
        except OSError:
            return None

    # Iterative stack walk so we control depth, cycles and timeout.
    stack: list[tuple[Path, int]] = [(root_path, 0)]
    while stack:
        if time.monotonic() - started > timeout_seconds:
            errors.append(
                f"Search stopped after {int(timeout_seconds)}s — results may be incomplete. "
                "Narrow the folder or increase the timeout."
            )
            break
        current, depth = stack.pop()
        key = _dir_key(current)
        if key is not None:
            if key in visited:
                continue  # junction / symlink cycle — skip
            visited.add(key)
        try:
            with os.scandir(current) as it:
                children = list(it)
        except PermissionError:
            errors.append(f"Access denied: {current}")
            continue
        except OSError as exc:
            errors.append(f"Cannot read folder {current}: {exc}")
            continue
        scanned_dirs += 1
        for child in children:
            try:
                if child.is_dir(follow_symlinks=follow_links):
                    if depth + 1 <= max_depth:
                        stack.append((Path(child.path), depth + 1))
                    else:
                        errors.append(f"Depth limit reached, skipped: {child.path}")
                elif child.is_file(follow_symlinks=False):
                    if child.name.lower().endswith(".mdb"):
                        p = Path(child.path)
                        try:
                            st = p.stat()
                            size = st.st_size
                            modified = datetime.fromtimestamp(
                                st.st_mtime, tz=timezone.utc
                            ).isoformat(timespec="seconds")
                        except OSError as exc:
                            errors.append(f"Cannot stat {p}: {exc}")
                            continue
                        company, year = parse_company_year(root_path, p)
                        entries.append(
                            {
                                "path": str(p),
                                "name": p.name,
                                "company": company,
                                "year": year,
                                "size_bytes": size,
                                "modified_at": modified,
                            }
                        )
            except OSError as exc:
                errors.append(f"Skipped {child.path}: {exc}")
                continue

    entries.sort(key=lambda e: (e["company"].lower(), e["year"], e["name"].lower()))
    return {
        "root": str(root_path),
        "entries": entries,
        "errors": errors,
        "scanned_dirs": scanned_dirs,
    }


def default_root_candidates() -> list[str]:
    """Likely roots to probe on first launch (Windows)."""
    candidates = [
        r"C:\Users\runneradmin\HTEPL\DBF",
        r"C:\HTEPL\DBF",
        r"D:\HTEPL\DBF",
        r"E:\HTEPL\DBF",
    ]
    home = Path.home()
    candidates.append(str(home / "HTEPL" / "DBF"))
    candidates.append(str(home / "DBF"))
    return candidates


def detect_default_root() -> str:
    for cand in default_root_candidates():
        if Path(cand).is_dir():
            return cand
    return ""
