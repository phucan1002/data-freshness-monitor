"""The morning checks. Each check returns one CheckResult per client and never raises:
a problem reading a client's files becomes an ERROR detail with a plain-English reason,
so one client's problem never stops the others (CLAUDE.md).

Statuses, worst first:
  ERROR      - the check could not be done (file missing or unreadable); treat the data
               as untrusted until it is fixed.
  ATTENTION  - the check ran and found something the founder should look at.
  BASELINE   - first count for a table or file: recorded, nothing to compare with yet.
               Never shown as OK (docs/DECISIONS.md, correction 6).
  OK         - nothing to do.
  INFO       - information only (info queries). Never changes a client's status.
"""

from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath
from zoneinfo import ZoneInfo

from freshness_monitor.config import Client, FileGroup
from freshness_monitor.warehouses import (TableNotFound, WarehouseError, count_csv_rows,
                                          open_warehouse)

MELBOURNE = ZoneInfo("Australia/Melbourne")

OK, BASELINE, ATTENTION, ERROR, INFO = "OK", "BASELINE", "ATTENTION", "ERROR", "INFO"
SEVERITY = {OK: 0, BASELINE: 1, ATTENTION: 2, ERROR: 3}   # INFO deliberately absent


@dataclass(frozen=True)
class Detail:
    subject: str     # e.g. "dbt build", "Raw system exports"
    status: str
    message: str     # one plain-English sentence for the note


@dataclass(frozen=True)
class CheckResult:
    client_id: str
    client_name: str
    check: str
    details: tuple[Detail, ...]

    @property
    def status(self) -> str:
        """The worst status of the details. INFO details are ignored, so information can
        never make a client look better or worse (an info-only result is INFO)."""
        statuses = [d.status for d in self.details if d.status != INFO]
        if not statuses:
            return INFO if self.details else OK
        return max(statuses, key=SEVERITY.__getitem__)


# --- time helpers ---------------------------------------------------------------------
# All comparisons are in UTC (aware datetimes). Melbourne time is for display only.

def melbourne(moment: datetime) -> str:
    """'Tue 01 Dec 2026 00:15 AEDT' - the abbreviation shows daylight saving."""
    return moment.astimezone(MELBOURNE).strftime("%a %d %b %Y %H:%M %Z")


def duration(hours: float) -> str:
    """Human-readable length: '45 min', '6 h 20 min', '2 days 3 h', '35 days'."""
    minutes = round(hours * 60)
    days, rest = divmod(minutes, 24 * 60)
    h, m = divmod(rest, 60)
    if days:
        unit = "day" if days == 1 else "days"
        return f"{days} {unit} {h} h" if h else f"{days} {unit}"
    if h:
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{m} min"


def limit_text(hours: float) -> str:
    """A configured limit, the way it is written in the config: '24 h', '36 h', '35 days'."""
    if hours >= 48 and hours % 24 == 0:
        return f"{int(hours // 24)} days"
    return f"{hours:g} h"


def _require_utc_aware(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")
    return now.astimezone(UTC)


def _age_hours(moment: datetime, now: datetime) -> float:
    return (now - moment) / timedelta(hours=1)


def _display_path(path: str, root: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return Path(path).as_posix()


# --- freshness ------------------------------------------------------------------------

def _read_run_results(run_results: Path) -> dict | list | str:
    """Parsed run_results.json, or a plain-English reason why it cannot be read."""
    if not run_results.is_file():
        return (f"dbt run results not found ({run_results.as_posix()}). dbt has not run "
                "in this project, or its target folder was cleaned.")
    try:
        return json.loads(run_results.read_text(encoding="utf-8"))
    except OSError as error:
        return f"dbt run results could not be read ({run_results.name}): {error.strerror or error}."
    except (UnicodeDecodeError, json.JSONDecodeError):
        return (f"dbt run results are not valid JSON ({run_results.name}); the last dbt "
                "run may have been interrupted while writing it.")


def _last_build_time(run_results: Path) -> datetime | str:
    """generated_at of dbt's run_results.json as a UTC datetime, or a plain-English reason
    why it cannot be read. dbt writes generated_at in UTC ("...Z")."""
    data = _read_run_results(run_results)
    if isinstance(data, str):
        return data
    metadata = data.get("metadata") if isinstance(data, dict) else None
    generated_at = metadata.get("generated_at") if isinstance(metadata, dict) else None
    if not isinstance(generated_at, str) or not generated_at.strip():
        return (f"dbt run results have no generated_at time ({run_results.name}), so the "
                "time of the last build is unknown.")
    try:
        moment = datetime.fromisoformat(generated_at)
    except ValueError:
        return (f"dbt run results have an unreadable generated_at time "
                f"({generated_at!r}), so the time of the last build is unknown.")
    # dbt documents generated_at as UTC; a value without an offset is read as UTC.
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _build_detail(client: Client, now: datetime) -> Detail:
    built = _last_build_time(client.run_results_path)
    if isinstance(built, str):
        return Detail("dbt build", ERROR, built)
    age = _age_hours(built, now)
    limit = limit_text(client.max_age_hours)
    if age < 0:
        return Detail("dbt build", ATTENTION,
                      f"Last dbt build is dated {melbourne(built)}, in the future; check the "
                      "clock on the machine that ran dbt.")
    if age > client.max_age_hours:
        return Detail("dbt build", ATTENTION,
                      f"Last dbt build was {melbourne(built)}, {duration(age)} ago: older than "
                      f"the limit of {limit}.")
    return Detail("dbt build", OK,
                  f"Last dbt build was {melbourne(built)}, {duration(age)} ago "
                  f"(limit {limit}).")


def _group_detail(group: FileGroup, root: Path, now: datetime) -> Detail:
    """The OLDEST file decides: one stale file makes the whole group stale.
    A group that matches no files is not fresh: an empty folder must never look fresh."""
    files = sorted({f for pattern in group.patterns for f in glob.glob(pattern)
                    if os.path.isfile(f)})
    limit = limit_text(group.max_age_hours)
    if not files:
        patterns = ", ".join(_display_path(p, root) for p in group.patterns)
        return Detail(group.label, ATTENTION,
                      f"Expected files missing: nothing matches {patterns}.")
    try:
        modified = {f: datetime.fromtimestamp(os.stat(f).st_mtime, tz=UTC) for f in files}
    except OSError as error:
        return Detail(group.label, ERROR,
                      f"Could not read the modified time of "
                      f"{_display_path(error.filename or '?', root)}: {error.strerror or error}.")
    oldest = min(files, key=modified.__getitem__)
    age = _age_hours(modified[oldest], now)
    count = f"{len(files)} file" + ("" if len(files) == 1 else "s")
    where = f"{_display_path(oldest, root)}, modified {melbourne(modified[oldest])}"
    if age > group.max_age_hours:
        return Detail(group.label, ATTENTION,
                      f"Oldest file {where}, {duration(age)} ago: older than the limit of "
                      f"{limit} ({count}).")
    return Detail(group.label, OK,
                  f"Oldest file {where}, {duration(max(age, 0))} ago (limit {limit}; {count}).")


def check_freshness(client: Client, now: datetime) -> CheckResult:
    """Last dbt build within the client's max age, and each file group within its own."""
    now = _require_utc_aware(now)
    details = [_build_detail(client, now)]
    details += [_group_detail(g, client.root, now) for g in client.file_groups]
    return CheckResult(client.id, client.name, "freshness", tuple(details))


# --- row counts -----------------------------------------------------------------------

def _compare(subject: str, count: int, previous: dict | None, client: Client,
             now: datetime) -> tuple[Detail, dict | None]:
    """Compare one count with the last ACCEPTED count. Returns the detail and the baseline
    to keep: the new count if accepted, the old one if the drop is over the limit.

    One bad day must never become the new normal: a flagged drop leaves the old baseline
    in place, so tomorrow is still compared with the last good count (correction 7).
    """
    accepted = {"count": count, "recorded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if previous is None:
        return (Detail(subject, BASELINE,
                       f"{count:,} rows. First check, nothing to compare yet; compared from the "
                       "next run."), accepted)
    before = previous["count"]
    when = melbourne(datetime.fromisoformat(previous["recorded_at"]))
    if before == 0:
        return Detail(subject, OK, f"{count:,} rows (previous {before:,})."), accepted
    change = (count - before) / before * 100
    if -change > client.row_drop_pct:
        return (Detail(subject, ATTENTION,
                       f"{count:,} rows, down {-change:.1f}% from {before:,} (last accepted "
                       f"count, {when}): more than the {client.row_drop_pct:g}% limit. The "
                       f"next run is still compared with {before:,}."), previous)
    return Detail(subject, OK, f"{count:,} rows ({change:+.1f}% vs {before:,})."), accepted


def _last_seen(kind: str, name: str, baseline: dict) -> Detail:
    """Something with a baseline that is gone today: attention, baseline kept (correction 12)."""
    when = melbourne(datetime.fromisoformat(baseline["recorded_at"]))
    return Detail(name, ATTENTION,
                  f"Expected {kind} missing: {name}, last seen with {baseline['count']:,} rows "
                  f"(last accepted count, {when}). Still expected; checked again next run.")


def _removed(kind: str, name: str, baseline: dict) -> Detail:
    return Detail(name, INFO,
                  f"No longer in the config: {kind} {name}. It is no longer checked (last count "
                  f"{baseline['count']:,} rows).")


def _in_config(client: Client, name: str) -> bool:
    """Does a file (path relative to the client's root) still match a configured pattern?
    full_match uses the same rules as glob ('*' stays inside one folder) and is
    case-insensitive on Windows, like the file system."""
    path = PurePath(client.root / name)
    return any(path.full_match(pattern) for pattern in client.file_patterns)


def check_row_counts(client: Client, baselines: dict, now: datetime) -> tuple[CheckResult, dict]:
    """Count each configured table and each input file; compare with the last accepted
    count. Returns the result and the updated baselines ({"tables": .., "files": ..}),
    which the caller saves. A count that could not be taken keeps its old baseline.

    Something with a baseline that is missing today needs attention and keeps its
    baseline; it stops being checked only when it is removed from the config, and its
    baseline is then dropped with an INFO line (correction 12).
    """
    now = _require_utc_aware(now)
    old_tables, old_files = baselines.get("tables", {}), baselines.get("files", {})
    new_tables, new_files = dict(old_tables), dict(old_files)
    details: list[Detail] = []

    try:
        with open_warehouse(client.warehouse, client.warehouse_path) as warehouse:
            for table in client.tables:
                try:
                    count = warehouse.count_rows(table)
                except TableNotFound as error:
                    # Seen before: it has gone. Never seen: the config names a table that
                    # does not exist (an error, not a crash).
                    details.append(_last_seen("table", table, old_tables[table])
                                   if table in old_tables else Detail(table, ERROR, str(error)))
                    continue
                except WarehouseError as error:
                    details.append(Detail(table, ERROR, str(error)))
                    continue
                detail, keep = _compare(table, count, old_tables.get(table), client, now)
                details.append(detail)
                new_tables[table] = keep
    except WarehouseError as error:
        details.append(Detail("warehouse", ERROR, str(error)))

    for table in sorted(set(old_tables) - set(client.tables)):
        details.append(_removed("table", table, old_tables[table]))
        del new_tables[table]

    files = sorted({f for p in client.file_patterns for f in glob.glob(p) if os.path.isfile(f)})
    present = set()
    for path in files:
        name = _display_path(path, client.root)
        present.add(name)
        try:
            count = count_csv_rows(path)
        except WarehouseError as error:
            details.append(Detail(name, ERROR, str(error)))
            continue
        detail, keep = _compare(name, count, old_files.get(name), client, now)
        details.append(detail)
        new_files[name] = keep

    for name in sorted(set(old_files) - present):
        if _in_config(client, name):
            details.append(_last_seen("file", name, old_files[name]))
        else:
            details.append(_removed("file", name, old_files[name]))
            del new_files[name]

    result = CheckResult(client.id, client.name, "row_counts", tuple(details))
    return result, {"tables": new_tables, "files": new_files}


# --- dbt test results -----------------------------------------------------------------

FAILED_STATUSES = {"fail", "error", "runtime error", "skipped"}


def _test_name(unique_id: str) -> str:
    """'test.southbank_analytics.assert_xero_reconciles' -> 'assert_xero_reconciles'."""
    parts = unique_id.split(".")
    return parts[2] if len(parts) >= 3 else unique_id


def check_dbt_tests(client: Client) -> CheckResult:
    """Results of the client's last dbt run. A critical test is OK only with an explicit
    'pass'; missing, skipped, warn, fail or error all need attention (correction 8)."""
    data = _read_run_results(client.run_results_path)
    if isinstance(data, str):
        return CheckResult(client.id, client.name, "dbt_tests", (Detail("dbt run", ERROR, data),))
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return CheckResult(client.id, client.name, "dbt_tests", (Detail(
            "dbt run", ERROR, "dbt run results have no list of results, so test outcomes "
            "are unknown."),))

    details: list[Detail] = []
    which = (data.get("args") or {}).get("which")
    if which not in ("build", "test"):
        details.append(Detail("dbt run", ATTENTION,
                              f"The last dbt command was '{which}', which does not run tests; "
                              "these results may not include them."))

    by_name: dict[str, list[dict]] = {}
    for r in results:
        if isinstance(r, dict) and isinstance(r.get("unique_id"), str):
            by_name.setdefault(_test_name(r["unique_id"]), []).append(r)

    for name in client.critical_tests:
        runs = [r for r in by_name.get(name, []) if r["unique_id"].startswith("test.")]
        if not runs:
            details.append(Detail(name, ATTENTION,
                                  "Critical test is missing from the last dbt run."))
            continue
        statuses = sorted({str(r.get("status")) for r in runs})
        if statuses == ["pass"]:
            details.append(Detail(name, OK, "Critical test passed."))
        else:
            failures = sum(r.get("failures") or 0 for r in runs)
            extra = f", {failures} failing row(s)" if failures else ""
            details.append(Detail(name, ATTENTION,
                                  f"Critical test did not pass: status {', '.join(statuses)}{extra}."))

    critical = set(client.critical_tests)
    problems = [r for r in results if isinstance(r, dict)
                and str(r.get("status")) in FAILED_STATUSES
                and _test_name(str(r.get("unique_id"))) not in critical]
    if problems:
        names = ", ".join(f"{_test_name(str(r.get('unique_id')))} ({r.get('status')})"
                          for r in problems[:5])
        more = f" and {len(problems) - 5} more" if len(problems) > 5 else ""
        details.append(Detail("other results", ATTENTION,
                              f"{len(problems)} other test(s) or model(s) did not succeed: "
                              f"{names}{more}."))
    else:
        warns = sum(1 for r in results if isinstance(r, dict) and r.get("status") == "warn")
        note = f" ({warns} warning(s))" if warns else ""
        details.append(Detail("other results", OK,
                              f"All {len(results)} results in the last dbt run succeeded{note}."))
    return CheckResult(client.id, client.name, "dbt_tests", tuple(details))


# --- information only -----------------------------------------------------------------

def collect_info(client: Client) -> CheckResult:
    """Info queries, shown as INFO only. A failing query (or warehouse) is a note in the
    result and never changes the client's status (correction 10)."""
    if not client.info_queries:
        return CheckResult(client.id, client.name, "info", ())
    details = []
    try:
        with open_warehouse(client.warehouse, client.warehouse_path) as warehouse:
            for q in client.info_queries:
                try:
                    details.append(Detail(q.label, INFO, f"{warehouse.scalar(q.sql)}"))
                except WarehouseError as error:
                    details.append(Detail(q.label, INFO, f"Could not run this query: {error}"))
    except WarehouseError as error:
        details.append(Detail("info", INFO, f"Information not available: {error}"))
    return CheckResult(client.id, client.name, "info", tuple(details))
