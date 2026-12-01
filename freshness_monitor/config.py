"""Load and validate config/clients.toml.

Adding a client is a config change only (CLAUDE.md), so this loader is strict: an unknown
key, a missing key, a bad threshold or an unresolved ${VARIABLE} is a ConfigError with
the client and key in the message, raised before any check runs. Paths are NOT checked
for existence here: a missing warehouse is a runtime problem for one client and is
reported in the note (as ERROR) while the other clients are still checked.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_WAREHOUSES = {"duckdb"}  # Azure SQL: a later step (new code, not just config)

# Table names are put into "SELECT COUNT(*) FROM <table>", so only plain identifiers
# (optionally schema-qualified) are allowed: no quotes, spaces or SQL.
TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
CLIENT_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
UNRESOLVED_VARIABLE = re.compile(r"\$\{[^}]*\}|\$[A-Za-z_]\w*|%[^%]+%")

DEFAULTS = {"max_age_hours": 24, "row_drop_pct": 20}


class ConfigError(ValueError):
    """The config file is invalid. The message names the client and key."""


@dataclass(frozen=True)
class InfoQuery:
    """A scalar query shown in the note for information only (never OK/attention).

    Its value is always in the local markdown note. It goes into the Teams card only if
    share = true (default false): values can be money or pay (docs/DECISIONS.md, correction 15).
    """
    label: str
    sql: str
    share: bool = False


@dataclass(frozen=True)
class FileGroup:
    """Files that arrive together and share a freshness rule.

    Different sources arrive at different rhythms: raw system exports nightly, the
    client's own Xero P&L only at month close. One age limit for all files would flag the
    month-close files every day (docs/DECISIONS.md, correction 1).
    """
    label: str
    patterns: tuple[str, ...]   # glob patterns, absolute
    max_age_hours: float


@dataclass(frozen=True)
class Client:
    id: str
    name: str
    warehouse: str
    root: Path
    warehouse_path: Path
    dbt_project_dir: Path
    file_groups: tuple[FileGroup, ...]
    tables: tuple[str, ...]
    critical_tests: tuple[str, ...]
    info_queries: tuple[InfoQuery, ...]
    max_age_hours: float                # for the last dbt build
    row_drop_pct: float

    @property
    def file_patterns(self) -> tuple[str, ...]:
        """Every file pattern of every group (the files are also row-counted)."""
        return tuple(p for g in self.file_groups for p in g.patterns)

    @property
    def run_results_path(self) -> Path:
        return self.dbt_project_dir / "target" / "run_results.json"


@dataclass(frozen=True)
class Config:
    clients: tuple[Client, ...] = field(default_factory=tuple)

    def client(self, client_id: str) -> Client:
        for c in self.clients:
            if c.id == client_id:
                return c
        raise ConfigError(f"No client with id '{client_id}'. "
                          f"Known: {', '.join(c.id for c in self.clients)}")


# --- helpers -------------------------------------------------------------------------

def _expand(value: str, where: str) -> str:
    """Expand ${VAR} / %VAR% from the environment; fail if anything stays unresolved."""
    expanded = os.path.expandvars(value)
    leftover = UNRESOLVED_VARIABLE.search(expanded)
    if leftover:
        raise ConfigError(f"{where}: environment variable {leftover.group(0)} is not set")
    return expanded


def _path(root: Path, value: str, where: str) -> Path:
    p = Path(_expand(value, where))
    return p if p.is_absolute() else root / p


def _check_keys(table: dict, allowed: set[str], required: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}. Allowed: {sorted(allowed)}")
    missing = sorted(required - set(table))
    if missing:
        raise ConfigError(f"{where}: missing required key(s) {missing}")


def _string_list(value, where: str, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{where}: must be a list of non-empty strings")
    if not value and not allow_empty:
        raise ConfigError(f"{where}: must not be empty")
    if len(set(value)) != len(value):
        raise ConfigError(f"{where}: contains duplicates")
    return tuple(value)


def _threshold(value, where: str, upper: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(f"{where}: must be a number greater than 0 (got {value!r})")
    if upper is not None and value >= upper:
        raise ConfigError(f"{where}: must be less than {upper} (got {value!r})")
    return float(value)


# --- loader --------------------------------------------------------------------------

CLIENT_KEYS = {"id", "name", "warehouse", "root", "warehouse_path", "dbt_project_dir",
               "file_groups", "tables", "critical_tests", "info_queries",
               "max_age_hours", "row_drop_pct"}
CLIENT_REQUIRED = {"id", "name", "warehouse", "root", "warehouse_path", "dbt_project_dir",
                   "file_groups", "tables", "critical_tests"}
GROUP_KEYS = {"label", "paths", "max_age_hours", "max_age_days"}


def _threshold_rules(source: dict, where: str, fallback: dict) -> dict:
    return {
        "max_age_hours": _threshold(source.get("max_age_hours", fallback["max_age_hours"]),
                                    f"{where}.max_age_hours"),
        # A drop is a percentage of the previous count, so 100 or more could never trigger.
        "row_drop_pct": _threshold(source.get("row_drop_pct", fallback["row_drop_pct"]),
                                   f"{where}.row_drop_pct", upper=100),
    }


def _file_groups(raw_groups, root: Path, client_max_age: float, where: str) -> tuple[FileGroup, ...]:
    """[[client.file_groups]]: label, paths, and at most one of max_age_hours / max_age_days.

    A group without its own age uses the client's max_age_hours. A pattern may appear in
    only one group, so every file has exactly one freshness rule.
    """
    if not isinstance(raw_groups, list) or not raw_groups:
        raise ConfigError(f"{where}.file_groups: define at least one [[client.file_groups]] block")
    groups, labels, seen_patterns = [], set(), set()
    for i, g in enumerate(raw_groups):
        gwhere = f"{where}.file_groups[{i}]"
        if not isinstance(g, dict):
            raise ConfigError(f"{gwhere}: must be a table with label and paths")
        _check_keys(g, GROUP_KEYS, {"label", "paths"}, gwhere)
        if not isinstance(g["label"], str) or not g["label"].strip():
            raise ConfigError(f"{gwhere}.label: must be a non-empty string")
        gwhere = f"{where}.file_groups '{g['label']}'"
        if g["label"] in labels:
            raise ConfigError(f"{gwhere}: label used by more than one group")
        labels.add(g["label"])

        if "max_age_hours" in g and "max_age_days" in g:
            raise ConfigError(f"{gwhere}: give max_age_hours or max_age_days, not both")
        if "max_age_days" in g:
            max_age = _threshold(g["max_age_days"], f"{gwhere}.max_age_days") * 24
        elif "max_age_hours" in g:
            max_age = _threshold(g["max_age_hours"], f"{gwhere}.max_age_hours")
        else:
            max_age = client_max_age

        patterns = tuple(str(_path(root, p, f"{gwhere}.paths"))
                         for p in _string_list(g["paths"], f"{gwhere}.paths"))
        repeated = sorted(set(patterns) & seen_patterns)
        if repeated:
            raise ConfigError(f"{gwhere}.paths: already in another group {repeated}")
        seen_patterns.update(patterns)
        groups.append(FileGroup(label=g["label"], patterns=patterns, max_age_hours=max_age))
    return tuple(groups)


def _client(raw: dict, index: int, defaults: dict) -> Client:
    where = f"client[{index}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: must be a table")
    if isinstance(raw.get("id"), str):
        where = f"client '{raw['id']}'"
    _check_keys(raw, CLIENT_KEYS, CLIENT_REQUIRED, where)

    for key in ("id", "name", "warehouse", "root", "warehouse_path", "dbt_project_dir"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise ConfigError(f"{where}.{key}: must be a non-empty string")
    if not CLIENT_ID.match(raw["id"]):
        raise ConfigError(f"{where}.id: lowercase letters, digits, '-' or '_', "
                          f"starting with a letter (got {raw['id']!r})")
    if raw["warehouse"] not in SUPPORTED_WAREHOUSES:
        raise ConfigError(f"{where}.warehouse: '{raw['warehouse']}' is not supported "
                          f"(supported: {sorted(SUPPORTED_WAREHOUSES)})")

    root = Path(_expand(raw["root"], f"{where}.root"))
    if not root.is_absolute():
        raise ConfigError(f"{where}.root: must be an absolute path (got {raw['root']!r})")

    tables = _string_list(raw["tables"], f"{where}.tables")
    bad = [t for t in tables if not TABLE_NAME.match(t)]
    if bad:
        raise ConfigError(f"{where}.tables: not plain table names {bad} "
                          "(use name or schema.name)")

    info = []
    for i, q in enumerate(raw.get("info_queries", [])):
        qwhere = f"{where}.info_queries[{i}]"
        if not isinstance(q, dict):
            raise ConfigError(f"{qwhere}: must be a table with label and sql")
        _check_keys(q, {"label", "sql", "share"}, {"label", "sql"}, qwhere)
        if not all(isinstance(q[k], str) and q[k].strip() for k in ("label", "sql")):
            raise ConfigError(f"{qwhere}: label and sql must be non-empty strings")
        share = q.get("share", False)
        if not isinstance(share, bool):
            raise ConfigError(f"{qwhere}.share: must be true or false (got {share!r})")
        if any(existing.label == q["label"] for existing in info):
            raise ConfigError(f"{qwhere}: label '{q['label']}' is used by another info query")
        info.append(InfoQuery(label=q["label"], sql=q["sql"], share=share))

    thresholds = _threshold_rules(raw, where, defaults)
    return Client(
        id=raw["id"],
        name=raw["name"],
        warehouse=raw["warehouse"],
        root=root,
        warehouse_path=_path(root, raw["warehouse_path"], f"{where}.warehouse_path"),
        dbt_project_dir=_path(root, raw["dbt_project_dir"], f"{where}.dbt_project_dir"),
        file_groups=_file_groups(raw["file_groups"], root, thresholds["max_age_hours"], where),
        tables=tables,
        critical_tests=_string_list(raw["critical_tests"], f"{where}.critical_tests",
                                    allow_empty=True),
        info_queries=tuple(info),
        **thresholds,
    )


def load_config(path: str | Path) -> Config:
    path = Path(path)
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"Config file not found: {path}") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: not valid TOML: {error}") from None

    _check_keys(data, {"defaults", "client"}, {"client"}, str(path.name))
    raw_defaults = data.get("defaults", {})
    if not isinstance(raw_defaults, dict):
        raise ConfigError("defaults: must be a table")
    _check_keys(raw_defaults, set(DEFAULTS), set(), "defaults")
    defaults = _threshold_rules(raw_defaults, "defaults", DEFAULTS)

    raw_clients = data["client"]
    if not isinstance(raw_clients, list) or not raw_clients:
        raise ConfigError("client: define at least one [[client]] block")
    clients = tuple(_client(c, i, defaults) for i, c in enumerate(raw_clients))

    ids = [c.id for c in clients]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ConfigError(f"client ids must be unique; duplicated: {duplicates}")
    return Config(clients=clients)
