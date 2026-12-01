"""The morning note, in two forms built from the same results:

  1. The full markdown note (local only, reports/YYYY-MM-DD.md): every detail, including
     error texts and every info-query value.
  2. The Teams Adaptive Card (reports/YYYY-MM-DD.teams.json; dry run until a personal
     webhook is given). It carries statuses, counts, times and file names only: no error
     texts (they can quote data), and no info-query value unless that query has
     share = true in the config (correction 15).

Wording comes from fixed templates (no language model) and avoids internal words: the
founder never sees "BASELINE", "INFO" or "ATTENTION" (correction 16).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from freshness_monitor.checks import (ATTENTION, BASELINE, ERROR, INFO, MELBOURNE, OK,
                                      CheckResult, Detail, melbourne)
from freshness_monitor.config import Config
from freshness_monitor.runner import client_status

# One line per client answering "can this dashboard be trusted today?" (correction 13).
VERDICT = {
    OK: "OK, can be trusted today",
    ATTENTION: "needs attention",
    ERROR: "error, do not trust it until this is fixed",
    BASELINE: "first check, nothing to compare yet (row counts are compared from tomorrow)",
    INFO: "no checks ran",
}
LABEL = {OK: "OK", ATTENTION: "Needs attention", ERROR: "Error",
         BASELINE: "First check, nothing to compare yet", INFO: "For information"}
CHECK_TITLE = {"freshness": "Fresh data", "row_counts": "Row counts", "dbt_tests": "dbt tests",
               "info": "For information", "monitor": "Monitor"}

# "What to check first", ordered by likely root cause (correction 14).
CAUSE_ERROR, CAUSE_STALE, CAUSE_TESTS, CAUSE_ROWS = 0, 1, 2, 3


@dataclass(frozen=True)
class Item:
    cause: int
    order: tuple            # tie-break: critical tests before other dbt results, then position
    client_id: str
    client_name: str
    check: str
    detail: Detail


def _cause(result: CheckResult, detail: Detail, critical: tuple[str, ...]) -> tuple[int, int] | None:
    if detail.status == ERROR:
        return CAUSE_ERROR, 0
    if detail.status != ATTENTION:
        return None
    if result.check == "freshness":
        return CAUSE_STALE, 0                    # stale dbt build, stale or missing exports
    if result.check == "row_counts" and detail.message.startswith("Expected file missing"):
        return CAUSE_STALE, 1                    # an export that did not arrive
    if result.check == "dbt_tests":
        return CAUSE_TESTS, 0 if detail.subject in critical else 1
    return CAUSE_ROWS, 0                         # row drops, a table gone


def check_first(results: list[CheckResult], config: Config) -> list[Item]:
    clients = {c.id: (i, c) for i, c in enumerate(config.clients)}
    items = []
    for position, result in enumerate(results):
        index, client = clients.get(result.client_id, (len(clients), None))
        critical = client.critical_tests if client else ()
        for n, detail in enumerate(result.details):
            cause = _cause(result, detail, critical)
            if cause is not None:
                items.append(Item(cause[0], (cause[1], index, position, n), result.client_id,
                                  result.client_name, result.check, detail))
    return sorted(items, key=lambda i: (i.cause, i.order))


def cause_notes(items: list[Item]) -> list[str]:
    """If a client's exports or build are stale or missing, its test failures and row
    drops may be caused by that: say so, once per client."""
    notes = []
    for client_id in dict.fromkeys(i.client_id for i in items):
        mine = [i for i in items if i.client_id == client_id]
        if not any(i.cause == CAUSE_STALE for i in mine):
            continue
        effects = [word for cause, word in ((CAUSE_TESTS, "test failures"), (CAUSE_ROWS, "row drops"))
                   if any(i.cause == cause for i in mine)]
        if effects:
            notes.append(f"{mine[0].client_name}: the data is stale or missing, so the "
                         f"{' and '.join(effects)} listed may be caused by that. Fix the data "
                         "first, then check again.")
    return notes


def _clients_in_order(results: list[CheckResult], config: Config) -> list[tuple[str, str]]:
    seen = dict.fromkeys((r.client_id, r.client_name) for r in results)
    order = {c.id: i for i, c in enumerate(config.clients)}
    return sorted(seen, key=lambda c: order.get(c[0], len(order)))


def _counts(result: CheckResult) -> str:
    details = [d for d in result.details if d.status != INFO]
    ok = sum(d.status == OK for d in details)
    first = sum(d.status == BASELINE for d in details)
    if first == len(details):
        return f"first check for all {first}, nothing to compare yet"
    parts = [f"{ok} of {len(details)} OK"]
    if first:
        parts.append(f"{first} first check, nothing to compare yet")
    other = len(details) - ok - first
    if other:
        parts.append(f"{other} to look at")
    return ", ".join(parts)


# --- markdown (local, full) -----------------------------------------------------------

def render_markdown(results: list[CheckResult], config: Config, now: datetime) -> str:
    lines = [f"# Morning data check · {melbourne(now)}", "", "**Can each dashboard be trusted today?**", ""]
    clients = _clients_in_order(results, config)
    for client_id, name in clients:
        lines.append(f"- **{name}:** {VERDICT[client_status(results, client_id)]}")

    items = check_first(results, config)
    lines += ["", "## What to check first", ""]
    if items:
        lines += [f"{n}. **{i.client_name}** · {i.detail.subject}: {i.detail.message}"
                  for n, i in enumerate(items, start=1)]
        for note in cause_notes(items):
            lines += ["", f"> {note}"]
    else:
        lines.append("Nothing. Every check is OK or a first check.")

    for client_id, name in clients:
        mine = [r for r in results if r.client_id == client_id]
        lines += ["", f"## {name}: {VERDICT[client_status(results, client_id)]}"]
        for r in mine:
            title = CHECK_TITLE.get(r.check, r.check)
            if r.check == "info":
                lines += ["", f"**{title}**", ""]
                lines += [f"- {d.subject}: {d.message}" for d in r.details] or ["- (none)"]
                continue
            counts = _counts(r)
            heading = (counts[0].upper() + counts[1:] if counts.startswith("first check for all")
                       else f"{LABEL[r.status]} ({counts})")
            lines += ["", f"**{title}** · {heading}", ""]
            # A first-check line already says so in its message; no prefix to repeat it.
            lines += [f"- {d.subject}: {d.message}" if d.status == BASELINE
                      else f"- {LABEL[d.status]} · {d.subject}: {d.message}" for d in r.details]
    lines += ["", f"_Written {melbourne(now)} by data-freshness-monitor. Times are Melbourne time._", ""]
    return "\n".join(lines)


# --- Adaptive Card (Teams, restricted) ------------------------------------------------

def _card_text(item: Item) -> str:
    """Errors are not quoted: their text can come from the warehouse and quote data."""
    if item.detail.status == ERROR:
        return f"{item.client_name} · {item.detail.subject}: could not be checked. Details are in today's local note."
    return f"{item.client_name} · {item.detail.subject}: {item.detail.message}"


def _text(text: str, **style) -> dict:
    return {"type": "TextBlock", "text": text, "wrap": True, **style}


def render_card(results: list[CheckResult], config: Config, now: datetime,
                max_items: int = 6) -> dict:
    """Teams Workflows payload: a message with one Adaptive Card (version 1.4)."""
    body = [_text(f"Morning data check · {melbourne(now)}", weight="Bolder", size="Medium"),
            _text("Can each dashboard be trusted today?", weight="Bolder", spacing="Medium")]
    clients = _clients_in_order(results, config)
    body.append({"type": "FactSet", "facts": [
        {"title": name, "value": VERDICT[client_status(results, client_id)]}
        for client_id, name in clients]})

    items = check_first(results, config)
    if items:
        body.append(_text("What to check first", weight="Bolder", spacing="Medium"))
        body += [_text(f"{n}. {_card_text(i)}") for n, i in enumerate(items[:max_items], start=1)]
        if len(items) > max_items:
            body.append(_text(f"…and {len(items) - max_items} more in today's local note.", isSubtle=True))
        body += [_text(note, isSubtle=True) for note in cause_notes(items)]

    by_id = {c.id: c for c in config.clients}
    for client_id, name in clients:
        facts = [{"title": CHECK_TITLE.get(r.check, r.check), "value": _counts(r)}
                 for r in results if r.client_id == client_id and r.check != "info"]
        client = by_id.get(client_id)
        shared = {q.label for q in client.info_queries if q.share} if client else set()
        for r in results:
            if r.client_id == client_id and r.check == "info":
                for d in r.details:
                    if d.subject in shared:      # only queries marked share = true
                        value = "not available" if d.message.startswith(("Could not", "Information not")) else d.message
                        facts.append({"title": d.subject, "value": value})
        body.append(_text(name, weight="Bolder", spacing="Medium"))
        body.append({"type": "FactSet", "facts": facts})

    body.append(_text("Full details: today's note in reports/ on the monitor laptop. Times are Melbourne time.",
                      isSubtle=True, size="Small", spacing="Medium"))
    return {"type": "message", "attachments": [{
        "contentType": "application/vnd.microsoft.card.adaptive",
        "contentUrl": None,
        "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "type": "AdaptiveCard", "version": "1.4", "body": body}}]}


# --- files ----------------------------------------------------------------------------

def write_outputs(report_dir: Path, results: list[CheckResult], config: Config,
                  now: datetime) -> tuple[Path, Path]:
    """reports/YYYY-MM-DD.md and reports/YYYY-MM-DD.teams.json (Melbourne date)."""
    day = now.astimezone(MELBOURNE).date().isoformat()
    report_dir.mkdir(parents=True, exist_ok=True)
    note = report_dir / f"{day}.md"
    card = report_dir / f"{day}.teams.json"
    note.write_text(render_markdown(results, config, now), encoding="utf-8")
    card.write_text(json.dumps(render_card(results, config, now), indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return note, card
