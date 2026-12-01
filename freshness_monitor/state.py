"""The monitor's own state: the last ACCEPTED row count per table and file, per client.

Stored as JSON in state/baselines.json (gitignored). Written atomically: the new content
goes to a temp file in the same folder, is flushed to disk, then replaces the old file
with os.replace (atomic on Windows and POSIX). A crash mid-write leaves the previous
state intact, never a half-written file.

Shape:
  {"version": 1,
   "clients": {"<client id>": {"tables": {"main.fct_sales": {"count": 10126, "recorded_at": "...Z"}},
                               "files":  {"data/raw/products.csv": {...}}}}}
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

VERSION = 1


class StateError(Exception):
    """The state file exists but cannot be used. It is never overwritten silently."""


def empty_state() -> dict:
    return {"version": VERSION, "clients": {}}


def load_state(path: Path) -> dict:
    if not path.exists():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise StateError(f"State file {path.as_posix()} cannot be read ({error}). It was "
                         "left unchanged; fix or remove it to start new baselines.") from None
    if not isinstance(data, dict) or data.get("version") != VERSION \
            or not isinstance(data.get("clients"), dict):
        raise StateError(f"State file {path.as_posix()} is not in the expected format "
                         f"(version {VERSION}). It was left unchanged.")
    return data


def client_baselines(state: dict, client_id: str) -> dict:
    """{"tables": {...}, "files": {...}} for one client (empty dicts on the first run)."""
    current = state["clients"].get(client_id, {})
    return {"tables": dict(current.get("tables", {})), "files": dict(current.get("files", {}))}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
