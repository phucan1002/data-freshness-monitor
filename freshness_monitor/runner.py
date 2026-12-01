"""Run every check for every client. No file I/O of its own: the caller loads the state,
passes it in, and saves the returned state (the demo and the morning command do this
with their own paths).
"""

from __future__ import annotations

import copy
from datetime import datetime

from freshness_monitor.checks import (ERROR, INFO, SEVERITY, CheckResult, Detail,
                                      check_dbt_tests, check_freshness, check_row_counts,
                                      collect_info)
from freshness_monitor.config import Config
from freshness_monitor.state import client_baselines


def run_checks(config: Config, state: dict, now: datetime) -> tuple[list[CheckResult], dict]:
    """All checks for all clients. One client's unexpected failure becomes an ERROR result
    for that client and the others are still checked. The input state is not modified;
    the returned state holds the updated baselines (unchanged for a client that failed)."""
    new_state = copy.deepcopy(state)
    results: list[CheckResult] = []
    for client in config.clients:
        try:
            client_results = [check_freshness(client, now)]
            row_counts, baselines = check_row_counts(client, client_baselines(state, client.id), now)
            client_results += [row_counts, check_dbt_tests(client), collect_info(client)]
        except Exception as error:  # never let one client stop the morning note
            results.append(CheckResult(client.id, client.name, "monitor", (Detail(
                "monitor", ERROR,
                f"The checks for this client stopped with an unexpected error "
                f"({type(error).__name__}: {error}). Its data is untrusted until this is fixed."),)))
            continue
        results += client_results
        new_state["clients"][client.id] = baselines
    return results, new_state


def client_status(results: list[CheckResult], client_id: str) -> str:
    """Worst status across one client's results (INFO ignored)."""
    statuses = [r.status for r in results if r.client_id == client_id and r.status != INFO]
    return max(statuses, key=SEVERITY.__getitem__) if statuses else INFO
