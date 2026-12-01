"""Row counts vs the last accepted count: baseline on first run, a flagged drop keeps the
old baseline (so the next day is still flagged), missing tables are errors, read-only."""

import os
from datetime import timedelta

import duckdb
import pytest

from conftest import NOW
from freshness_monitor.checks import ATTENTION, BASELINE, ERROR, INFO, OK, check_row_counts
from freshness_monitor.warehouses import DuckDBWarehouse

DAY = timedelta(days=1)


def by_subject(result):
    return {d.subject: d for d in result.details}


@pytest.fixture
def client(synthetic):
    synthetic.warehouse(orders=100, customers=20)
    synthetic.file("exports/orders.csv", hours_old=1, rows=50)
    synthetic.file("ledger/pnl.csv", hours_old=1, rows=10)
    return synthetic


def run(synthetic, baselines, now=NOW):
    return check_row_counts(synthetic.client, baselines, now)


# --- rule 1: first run is a baseline, never OK ----------------------------------------

def test_first_run_records_a_baseline_and_is_not_ok(client):
    result, baselines = run(client, {})
    assert result.status == BASELINE
    assert all(d.status == BASELINE for d in result.details)
    d = by_subject(result)["main.fct_orders"]
    assert d.message == "100 rows. First check, nothing to compare yet; compared from the next run."
    assert baselines["tables"]["main.fct_orders"]["count"] == 100
    assert baselines["tables"]["main.dim_customer"]["count"] == 20
    assert baselines["files"] == {"exports/orders.csv": {"count": 50, "recorded_at": "2026-11-30T21:00:00Z"},
                                  "ledger/pnl.csv": {"count": 10, "recorded_at": "2026-11-30T21:00:00Z"}}


def test_new_table_added_later_gets_its_own_baseline(client):
    _, baselines = run(client, {})
    del baselines["tables"]["main.dim_customer"]
    result, _ = run(client, baselines, NOW + DAY)
    d = by_subject(result)
    assert d["main.fct_orders"].status == OK and d["main.dim_customer"].status == BASELINE


# --- comparisons ----------------------------------------------------------------------

def test_same_counts_next_day_are_ok(client):
    _, baselines = run(client, {})
    result, after = run(client, baselines, NOW + DAY)
    assert result.status == OK
    assert by_subject(result)["main.fct_orders"].message == "100 rows (+0.0% vs 100)."
    assert after["tables"]["main.fct_orders"]["recorded_at"] == "2026-12-01T21:00:00Z"


@pytest.mark.parametrize("orders, status", [(81, OK), (80, OK), (79, ATTENTION), (150, OK)])
def test_drop_limit_is_20_percent(client, orders, status):
    _, baselines = run(client, {})
    client.warehouse(orders=orders)
    result, _ = run(client, baselines, NOW + DAY)
    assert by_subject(result)["main.fct_orders"].status == status


def test_drop_to_zero_is_flagged(client):
    _, baselines = run(client, {})
    client.warehouse(orders=0)
    d = by_subject(run(client, baselines, NOW + DAY)[0])["main.fct_orders"]
    assert d.status == ATTENTION and "down 100.0% from 100" in d.message


def test_previous_zero_is_not_divided_by(client):
    client.warehouse(orders=0)
    _, baselines = run(client, {})
    client.warehouse(orders=5)
    assert by_subject(run(client, baselines, NOW + DAY)[0])["main.fct_orders"].status == OK


# --- rule 2: a flagged drop keeps the old baseline ------------------------------------

def test_flagged_drop_keeps_the_old_baseline_and_next_day_is_still_flagged(client):
    _, day1 = run(client, {})                                  # baseline 100

    client.warehouse(orders=70)                                # day 2: -30%
    result2, day2 = run(client, day1, NOW + DAY)
    d2 = by_subject(result2)["main.fct_orders"]
    assert d2.status == ATTENTION
    assert "70 rows, down 30.0% from 100" in d2.message and "next run is still compared with 100" in d2.message
    assert day2["tables"]["main.fct_orders"] == day1["tables"]["main.fct_orders"]

    result3, day3 = run(client, day2, NOW + 2 * DAY)           # day 3: still 70
    assert by_subject(result3)["main.fct_orders"].status == ATTENTION
    assert "from 100" in by_subject(result3)["main.fct_orders"].message
    assert day3["tables"]["main.fct_orders"]["count"] == 100

    client.warehouse(orders=98)                                # day 4: recovered
    result4, day4 = run(client, day3, NOW + 3 * DAY)
    assert by_subject(result4)["main.fct_orders"].status == OK
    assert day4["tables"]["main.fct_orders"]["count"] == 98


def test_accepted_small_drop_moves_the_baseline(client):
    _, day1 = run(client, {})
    client.warehouse(orders=85)                                # -15%: accepted
    _, day2 = run(client, day1, NOW + DAY)
    assert day2["tables"]["main.fct_orders"]["count"] == 85


def test_file_row_drop_is_flagged_too(client):
    _, day1 = run(client, {})
    client.file("exports/orders.csv", hours_old=1, rows=10)    # 50 -> 10
    result, day2 = run(client, day1, NOW + DAY)
    assert by_subject(result)["exports/orders.csv"].status == ATTENTION
    assert day2["files"]["exports/orders.csv"]["count"] == 50


def test_client_threshold_from_config_is_used(client):
    # A client with row_drop_pct = 50 accepts a 30% drop (the key must sit above the groups).
    config = client.root / "clients.toml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace('critical_tests = ["assert_reconciles"]',
                                   'critical_tests = ["assert_reconciles"]\nrow_drop_pct = 50'),
                      encoding="utf-8")
    _, day1 = run(client, {})
    client.warehouse(orders=70)
    assert by_subject(run(client, day1, NOW + DAY)[0])["main.fct_orders"].status == OK


# --- rule 4: missing table is an error, not a crash -----------------------------------

def test_configured_table_never_seen_is_an_error_for_that_table_only(client):
    client.warehouse(orders=100, customers=None)               # dim_customer never built
    result, baselines = run(client, {})
    d = by_subject(result)
    assert result.status == ERROR
    assert d["main.dim_customer"].status == ERROR
    assert d["main.dim_customer"].message == "Table main.dim_customer not found in the warehouse."
    assert d["main.fct_orders"].status == BASELINE
    assert "main.dim_customer" not in baselines["tables"]


# --- correction 12: seen before, missing today ----------------------------------------

def edit_config(client, old, new):
    path = client.root / "clients.toml"
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_table_seen_before_and_missing_today_needs_attention(client):
    _, day1 = run(client, {})
    client.warehouse(orders=100, customers=None)               # dim_customer dropped
    result, day2 = run(client, day1, NOW + DAY)
    d = by_subject(result)
    assert d["main.dim_customer"].status == ATTENTION
    assert d["main.dim_customer"].message == (
        "Expected table missing: main.dim_customer, last seen with 20 rows "
        "(last accepted count, Tue 01 Dec 2026 08:00 AEDT). Still expected; checked again next run.")
    assert d["main.fct_orders"].status == OK
    assert day2["tables"]["main.dim_customer"] == day1["tables"]["main.dim_customer"]


def test_file_missing_one_day_and_back_the_next(client):
    client.file("exports/refunds.csv", hours_old=1, rows=40)
    _, day1 = run(client, {})

    (client.root / "exports" / "refunds.csv").unlink()           # day 2: gone
    result2, day2 = run(client, day1, NOW + DAY)
    d2 = by_subject(result2)["exports/refunds.csv"]
    assert result2.status == ATTENTION and d2.status == ATTENTION
    assert d2.message.startswith("Expected file missing: exports/refunds.csv, last seen with 40 rows")
    assert day2["files"]["exports/refunds.csv"] == day1["files"]["exports/refunds.csv"]
    assert by_subject(result2)["exports/orders.csv"].status == OK  # the rest still counted

    result3, day3 = run(client, day2, NOW + 2 * DAY)              # day 3: still gone
    assert by_subject(result3)["exports/refunds.csv"].status == ATTENTION

    client.file("exports/refunds.csv", hours_old=1, rows=41)     # day 4: back
    result4, day4 = run(client, day3, NOW + 3 * DAY)
    d4 = by_subject(result4)["exports/refunds.csv"]
    assert d4.status == OK and d4.message == "41 rows (+2.5% vs 40)."
    assert day4["files"]["exports/refunds.csv"]["count"] == 41


def test_file_removed_from_config_drops_its_baseline_with_an_info_line(client):
    client.file("exports/refunds.csv", hours_old=1, rows=40)
    _, day1 = run(client, {})
    # The client stops sending refunds: narrow the pattern. The old file may still be on disk.
    edit_config(client, 'paths = ["exports/*.csv"]', 'paths = ["exports/orders.csv"]')

    result2, day2 = run(client, day1, NOW + DAY)
    d = by_subject(result2)["exports/refunds.csv"]
    assert d.status == INFO
    assert d.message == ("No longer in the config: file exports/refunds.csv. "
                         "It is no longer checked (last count 40 rows).")
    assert result2.status == OK                                  # INFO changes nothing
    assert "exports/refunds.csv" not in day2["files"]

    result3, _ = run(client, day2, NOW + 2 * DAY)                # said once, then silent
    assert "exports/refunds.csv" not in by_subject(result3)


def test_table_removed_from_config_drops_its_baseline_with_an_info_line(client):
    _, day1 = run(client, {})
    edit_config(client, 'tables = ["main.fct_orders", "main.dim_customer"]',
                'tables = ["main.fct_orders"]')
    result2, day2 = run(client, day1, NOW + DAY)
    d = by_subject(result2)["main.dim_customer"]
    assert d.status == INFO and d.message.startswith("No longer in the config: table main.dim_customer.")
    assert "main.dim_customer" not in day2["tables"]
    assert result2.status == OK


def test_missing_file_in_a_subfolder_is_not_matched_by_a_flat_pattern(client):
    # 'exports/*.csv' does not cover exports/old/x.csv (same rule as glob), so a baseline
    # left from a wider pattern is treated as removed from the config.
    baselines = {"tables": {}, "files": {"exports/old/x.csv": {"count": 5,
                                                               "recorded_at": "2026-11-29T21:00:00Z"}}}
    d = by_subject(run(client, baselines)[0])["exports/old/x.csv"]
    assert d.status == INFO


def test_missing_warehouse_is_an_error_and_files_are_still_counted(synthetic):
    synthetic.file("exports/orders.csv", hours_old=1, rows=5)
    synthetic.file("ledger/pnl.csv", hours_old=1)
    result, baselines = check_row_counts(synthetic.client, {}, NOW)
    d = by_subject(result)
    assert d["warehouse"].status == ERROR and "Warehouse file not found" in d["warehouse"].message
    assert d["exports/orders.csv"].status == BASELINE
    assert baselines["tables"] == {}


def test_warehouse_held_by_a_writer_is_an_error(client):
    # dbt writing at the same moment: DuckDB refuses a second, read-only connection.
    with duckdb.connect(str(client.root / "warehouse.duckdb")):
        result, _ = run(client, {})
    d = by_subject(result)["warehouse"]
    assert d.status == ERROR and "could not be opened read-only" in d.message


# --- rule 6: read-only ----------------------------------------------------------------

def test_warehouse_is_never_written(client):
    path = client.root / "warehouse.duckdb"
    before = (os.stat(path).st_mtime_ns, path.read_bytes())
    _, baselines = run(client, {})
    run(client, baselines, NOW + DAY)
    assert (os.stat(path).st_mtime_ns, path.read_bytes()) == before


def test_connection_is_read_only(client):
    with DuckDBWarehouse(client.root / "warehouse.duckdb") as warehouse:
        with pytest.raises(duckdb.Error, match="read-only"):
            warehouse._con.execute("CREATE TABLE sneaky (x INTEGER)")


def test_baselines_passed_in_are_not_modified(client):
    _, day1 = run(client, {})
    snapshot = {k: dict(v) for k, v in day1.items()}
    client.warehouse(orders=50)
    run(client, day1, NOW + DAY)
    assert day1 == snapshot
