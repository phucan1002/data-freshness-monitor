"""The morning checks. Each check returns one CheckResult per client and never raises:
a problem reading a client's files becomes an ERROR detail with a plain-English reason,
so one client's problem never stops the others (CLAUDE.md).

Statuses, worst first:
  ERROR      - the check could not be done (file missing or unreadable); treat the data
               as untrusted until it is fixed.
  ATTENTION  - the check ran and found something the founder should look at.
  OK         - nothing to do.
"""

from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from freshness_monitor.config import Client, FileGroup

MELBOURNE = ZoneInfo("Australia/Melbourne")

OK, ATTENTION, ERROR = "OK", "ATTENTION", "ERROR"
SEVERITY = {OK: 0, ATTENTION: 1, ERROR: 2}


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
        """The worst status of the details."""
        return max((d.status for d in self.details), key=SEVERITY.__getitem__, default=OK)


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

def _last_build_time(run_results: Path) -> datetime | str:
    """generated_at of dbt's run_results.json as a UTC datetime, or a plain-English reason
    why it cannot be read. dbt writes generated_at in UTC ("...Z")."""
    if not run_results.is_file():
        return (f"dbt run results not found ({run_results.as_posix()}). dbt has not run "
                "in this project, or its target folder was cleaned.")
    try:
        data = json.loads(run_results.read_text(encoding="utf-8"))
    except OSError as error:
        return f"dbt run results could not be read ({run_results.name}): {error.strerror or error}."
    except (UnicodeDecodeError, json.JSONDecodeError):
        return (f"dbt run results are not valid JSON ({run_results.name}); the last dbt "
                "run may have been interrupted while writing it.")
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
