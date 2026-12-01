"""Freshness check on synthetic clients: fresh, stale, empty group, broken run results,
mixed groups, UTC comparison with Melbourne display."""

from datetime import UTC, datetime

import pytest

from conftest import NOW
from freshness_monitor.checks import (ATTENTION, ERROR, OK, check_freshness, duration,
                                      limit_text, melbourne)


def details(result):
    return {d.subject: d for d in result.details}


# --- fresh / stale --------------------------------------------------------------------

def test_all_fresh(synthetic):
    result = check_freshness(synthetic.all_fresh().client, NOW)
    assert result.status == OK
    d = details(result)
    assert set(d) == {"dbt build", "Nightly exports", "Month-close ledger"}
    assert all(x.status == OK for x in result.details)
    assert "2 h ago (limit 24 h)" in d["dbt build"].message
    assert "(limit 24 h; 2 files)" in d["Nightly exports"].message
    assert "10 days ago (limit 35 days; 1 file)" in d["Month-close ledger"].message


def test_stale_build(synthetic):
    synthetic.all_fresh().run_results(hours_old=30)
    d = details(check_freshness(synthetic.client, NOW))
    assert d["dbt build"].status == ATTENTION
    assert "1 day 6 h ago: older than the limit of 24 h" in d["dbt build"].message
    assert d["Nightly exports"].status == OK


def test_one_stale_file_makes_the_group_stale_and_is_named(synthetic):
    synthetic.all_fresh()
    synthetic.file("exports/products.csv", hours_old=50)  # the only stale one of three
    d = details(check_freshness(synthetic.client, NOW))["Nightly exports"]
    assert d.status == ATTENTION
    assert "Oldest file exports/products.csv" in d.message
    assert "2 days 2 h ago: older than the limit of 24 h (3 files)" in d.message


def test_fresh_group_names_its_oldest_file(synthetic):
    synthetic.all_fresh()
    synthetic.file("exports/stock.csv", hours_old=20)
    d = details(check_freshness(synthetic.client, NOW))["Nightly exports"]
    assert d.status == OK and "Oldest file exports/stock.csv" in d.message


def test_limit_is_inclusive(synthetic):
    # Exactly at the limit is still fresh; one minute past it is not.
    synthetic.all_fresh().run_results(hours_old=24)
    assert details(check_freshness(synthetic.client, NOW))["dbt build"].status == OK
    synthetic.run_results(hours_old=24 + 1 / 60)
    assert details(check_freshness(synthetic.client, NOW))["dbt build"].status == ATTENTION


# --- mixed groups ---------------------------------------------------------------------

def test_month_close_group_has_its_own_limit(synthetic):
    # 20 days old: stale for a nightly export, fine for a month-close ledger.
    synthetic.all_fresh()
    synthetic.file("ledger/pnl.csv", hours_old=24 * 20)
    result = check_freshness(synthetic.client, NOW)
    assert result.status == OK
    assert details(result)["Month-close ledger"].status == OK


def test_only_the_stale_group_needs_attention(synthetic):
    synthetic.all_fresh()
    synthetic.file("ledger/pnl.csv", hours_old=24 * 40)
    d = details(check_freshness(synthetic.client, NOW))
    assert d["Month-close ledger"].status == ATTENTION
    assert "40 days ago: older than the limit of 35 days" in d["Month-close ledger"].message
    assert d["Nightly exports"].status == OK and d["dbt build"].status == OK


# --- empty groups ---------------------------------------------------------------------

def test_empty_folder_is_not_fresh(synthetic):
    synthetic.run_results(hours_old=1)
    synthetic.file("ledger/pnl.csv", hours_old=1)          # exports/ exists but is empty
    d = details(check_freshness(synthetic.client, NOW))["Nightly exports"]
    assert d.status == ATTENTION
    assert d.message == "Expected files missing: nothing matches exports/*.csv."


def test_missing_folder_is_not_fresh(synthetic):
    synthetic.all_fresh()
    for f in (synthetic.root / "ledger").iterdir():
        f.unlink()
    (synthetic.root / "ledger").rmdir()
    d = details(check_freshness(synthetic.client, NOW))["Month-close ledger"]
    assert d.status == ATTENTION and "Expected files missing" in d.message


def test_folder_named_like_a_file_is_not_counted(synthetic):
    synthetic.run_results(hours_old=1)
    synthetic.file("ledger/pnl.csv", hours_old=1)
    (synthetic.root / "exports" / "looks_like.csv").mkdir()
    d = details(check_freshness(synthetic.client, NOW))["Nightly exports"]
    assert "Expected files missing" in d.message


# --- broken run results: ERROR, never a crash, never fresh ----------------------------

@pytest.mark.parametrize("make, reason", [
    (lambda s: None, "dbt run results not found"),
    (lambda s: s.run_results(raw="{not json"), "not valid JSON"),
    (lambda s: s.run_results(raw=""), "not valid JSON"),
    (lambda s: s.run_results(raw='{"metadata": {}}'), "no generated_at time"),
    (lambda s: s.run_results(raw='{"results": []}'), "no generated_at time"),
    (lambda s: s.run_results(raw="[1, 2]"), "no generated_at time"),
    (lambda s: s.run_results(raw='{"metadata": {"generated_at": ""}}'), "no generated_at time"),
    (lambda s: s.run_results(generated_at="yesterday"), "unreadable generated_at"),
])
def test_broken_run_results_is_an_error(synthetic, make, reason):
    synthetic.file("exports/orders.csv", hours_old=1)
    synthetic.file("ledger/pnl.csv", hours_old=1)
    make(synthetic)
    result = check_freshness(synthetic.client, NOW)
    d = details(result)
    assert result.status == ERROR
    assert d["dbt build"].status == ERROR and reason in d["dbt build"].message
    # The file groups are still checked and reported.
    assert d["Nightly exports"].status == OK and d["Month-close ledger"].status == OK


def test_unreadable_bytes_are_an_error(synthetic):
    synthetic.all_fresh()
    (synthetic.root / "target" / "run_results.json").write_bytes(b"\xff\xfe\x00garbage")
    assert details(check_freshness(synthetic.client, NOW))["dbt build"].status == ERROR


def test_build_in_the_future_needs_attention(synthetic):
    synthetic.all_fresh().run_results(hours_old=-3)
    d = details(check_freshness(synthetic.client, NOW))["dbt build"]
    assert d.status == ATTENTION and "in the future" in d.message


# --- times: compare in UTC, show in Melbourne -----------------------------------------

def test_offsets_are_compared_in_utc(synthetic):
    # 23:00 UTC the day before = 10:00 the next morning in Melbourne (+11): 22 h old.
    synthetic.all_fresh().run_results(generated_at="2026-11-29T23:00:00+00:00")
    d = details(check_freshness(synthetic.client, NOW))["dbt build"]
    assert d.status == OK and "22 h ago" in d.message
    # The same instant written with a Melbourne offset gives the same age.
    synthetic.run_results(generated_at="2026-11-30T10:00:00+11:00")
    assert "22 h ago" in details(check_freshness(synthetic.client, NOW))["dbt build"].message


def test_shown_in_melbourne_time(synthetic):
    synthetic.all_fresh().run_results(generated_at="2026-11-30T13:15:30.418545Z")
    d = details(check_freshness(synthetic.client, NOW))["dbt build"]
    assert "Tue 01 Dec 2026 00:15 AEDT" in d.message


def test_melbourne_display_follows_daylight_saving():
    assert melbourne(datetime(2026, 1, 15, 0, 0, tzinfo=UTC)) == "Thu 15 Jan 2026 11:00 AEDT"
    assert melbourne(datetime(2026, 7, 15, 0, 0, tzinfo=UTC)) == "Wed 15 Jul 2026 10:00 AEST"


def test_now_must_be_timezone_aware(synthetic):
    with pytest.raises(ValueError, match="timezone-aware"):
        check_freshness(synthetic.all_fresh().client, datetime(2026, 12, 1, 8, 0))


@pytest.mark.parametrize("hours, text", [
    (0.75, "45 min"), (6, "6 h"), (6 + 1 / 3, "6 h 20 min"), (24, "1 day"),
    (51, "2 days 3 h"), (35 * 24, "35 days"),
])
def test_duration(hours, text):
    assert duration(hours) == text


@pytest.mark.parametrize("hours, text", [(24, "24 h"), (36, "36 h"), (1.5, "1.5 h"),
                                         (48, "2 days"), (35 * 24, "35 days"), (50, "50 h")])
def test_limit_text_reads_like_the_config(hours, text):
    assert limit_text(hours) == text
