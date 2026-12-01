"""Info queries are information only: values or failures are shown, status never changes."""

import os

from freshness_monitor.checks import INFO, CheckResult, Detail, OK, ATTENTION, collect_info

QUERIES = """
[[client.info_queries]]
label = "Orders up to"
sql = "SELECT MAX(order_date) FROM main.fct_orders"

[[client.info_queries]]
label = "Broken query"
sql = "SELECT MAX(nope) FROM main.no_such_table"

[[client.info_queries]]
label = "Sneaky write"
sql = "CREATE TABLE main.sneaky AS SELECT 1"
"""


def by_subject(result):
    return {d.subject: d for d in result.details}


def test_values_and_failures_are_info_only(synthetic):
    synthetic.warehouse()
    synthetic.add_config(QUERIES)
    path = synthetic.root / "warehouse.duckdb"
    before = os.stat(path).st_mtime_ns
    result = collect_info(synthetic.client)
    d = by_subject(result)
    assert result.status == INFO
    assert all(x.status == INFO for x in result.details)
    assert d["Orders up to"].message == "2026-06-30"
    assert d["Broken query"].message.startswith("Could not run this query:")
    assert d["Sneaky write"].message.startswith("Could not run this query:")  # read-only
    assert os.stat(path).st_mtime_ns == before


def test_missing_warehouse_is_a_note(synthetic):
    synthetic.add_config(QUERIES)
    result = collect_info(synthetic.client)
    assert result.status == INFO
    assert result.details[0].message.startswith("Information not available: Warehouse file not found")


def test_no_info_queries(synthetic):
    assert collect_info(synthetic.client).details == ()


def test_info_never_changes_a_status():
    # INFO next to OK stays OK; next to ATTENTION stays ATTENTION.
    info = Detail("note", INFO, "Could not run this query: boom")
    assert CheckResult("c", "C", "x", (Detail("a", OK, "fine"), info)).status == OK
    assert CheckResult("c", "C", "x", (Detail("a", ATTENTION, "look"), info)).status == ATTENTION
