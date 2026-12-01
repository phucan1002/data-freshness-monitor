"""Demo scenarios: each gives the expected status for the expected reason, writes only
inside its own demo folder, and uses small, fixed synthetic data."""

import os
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import NOW
from freshness_monitor import demo
from freshness_monitor.checks import ATTENTION, BASELINE, INFO, OK
from freshness_monitor.config import load_config
from freshness_monitor.runner import client_status

REPO = Path(__file__).resolve().parents[1]
MARGIN_DASHBOARD = load_config(REPO / "config" / "clients.toml").client("southbank").root


@pytest.fixture
def paths(tmp_path):
    return demo.DemoPaths(tmp_path / "demo")


def problems(results):
    """{(check, subject): detail} for every detail that is not OK or INFO."""
    return {(r.check, d.subject): d for r in results for d in r.details
            if d.status not in (OK, INFO)}


def scenario(name, paths, now=NOW):
    return demo.run_scenario(name, paths, now)


def test_fresh_is_ok_and_says_baselines_were_recorded_first(paths):
    changes, results = scenario("fresh", paths)
    assert client_status(results, "demo") == OK
    assert problems(results) == {}
    assert changes[0].startswith("Nothing counted yet")
    # Second time: baselines exist, no extra first count.
    changes, results = scenario("fresh", paths, NOW + timedelta(days=1))
    assert len(changes) == 1 and client_status(results, "demo") == OK


def test_stale_exports(paths):
    _, results = scenario("stale-exports", paths)
    p = problems(results)
    assert client_status(results, "demo") == ATTENTION
    assert set(p) == {("freshness", "Shop exports")}
    assert "3 days ago: older than the limit of 24 h (3 files)" in p[("freshness", "Shop exports")].message


def test_row_drop_first_run_records_baselines_second_run_flags_the_drop(paths):
    changes, results = scenario("row-drop", paths)
    assert client_status(results, "demo") == BASELINE
    assert "Run row-drop again" in changes[0]

    _, results = scenario("row-drop", paths, NOW + timedelta(days=1))
    p = problems(results)
    assert client_status(results, "demo") == ATTENTION
    assert set(p) == {("row_counts", "main.fct_orders")}
    assert "210 rows, down 30.0% from 300" in p[("row_counts", "main.fct_orders")].message

    # Third run: still flagged against the last good count (correction 7).
    _, results = scenario("row-drop", paths, NOW + timedelta(days=2))
    assert "from 300" in problems(results)[("row_counts", "main.fct_orders")].message

    # A clean build afterwards is OK again.
    _, results = scenario("fresh", paths, NOW + timedelta(days=3))
    assert client_status(results, "demo") == OK


def test_missing_file(paths):
    _, results = scenario("missing-file", paths)
    p = problems(results)
    assert set(p) == {("row_counts", "data/exports/refunds.csv")}
    assert p[("row_counts", "data/exports/refunds.csv")].message.startswith(
        "Expected file missing: data/exports/refunds.csv, last seen with 30 rows")


def test_failed_test(paths):
    _, results = scenario("failed-test", paths)
    p = problems(results)
    assert set(p) == {("dbt_tests", demo.CRITICAL)}
    assert p[("dbt_tests", demo.CRITICAL)].message == "Critical test did not pass: status fail, 1 failing row(s)."


def test_missing_test(paths):
    _, results = scenario("missing-test", paths)
    p = problems(results)
    assert set(p) == {("dbt_tests", demo.CRITICAL)}
    assert p[("dbt_tests", demo.CRITICAL)].message == "Critical test is missing from the last dbt run."


def test_scenarios_in_any_order_start_from_a_clean_build(paths):
    for i, name in enumerate(["missing-file", "failed-test", "stale-exports", "fresh"]):
        _, results = scenario(name, paths, NOW + timedelta(days=i))
    assert client_status(results, "demo") == OK


def test_render_prints_changes_and_problems(paths):
    changes, results = scenario("failed-test", paths)
    text = demo.render("failed-test", changes, results, NOW)
    assert "What I changed:" in text and "Result for Demo Homewares (synthetic): ATTENTION" in text
    assert f"[ATTENTION] {demo.CRITICAL}: Critical test did not pass" in text


def test_unknown_scenario(paths):
    with pytest.raises(ValueError, match="Unknown scenario"):
        scenario("explode", paths)


# --- isolation, reset and data ---------------------------------------------------------

def test_writes_only_inside_its_demo_folder(paths):
    watched = [REPO / "config" / "clients.toml", MARGIN_DASHBOARD / "target" / "run_results.json",
               MARGIN_DASHBOARD / "data" / "warehouse.duckdb"]
    before = {p: os.stat(p).st_mtime_ns for p in watched if p.exists()}
    state_existed = (REPO / "state").exists()
    for name in demo.SCENARIOS:
        scenario(name, paths)
    assert {p: os.stat(p).st_mtime_ns for p in before} == before
    assert (REPO / "state").exists() == state_existed
    assert paths.state.exists() and paths.config.exists()
    config_text = paths.config.read_text(encoding="utf-8")
    assert paths.client.as_posix() in config_text and "margin-dashboard" not in config_text


def test_demo_folder_must_be_called_demo(tmp_path):
    with pytest.raises(ValueError, match="must be called 'demo'"):
        demo.DemoPaths(tmp_path / "config")


def test_reset_rebuilds_from_scratch_without_baselines(paths):
    scenario("fresh", paths)
    assert paths.state.exists()
    demo.reset(paths)
    assert not paths.state.exists()
    assert (paths.client / "warehouse.duckdb").exists() and paths.config.exists()


def test_data_is_small_and_the_same_every_time():
    first, second = demo._data(), demo._data()
    assert first == second
    orders, products, refunds = first
    assert (len(orders), len(products), len(refunds)) == (300, 24, 30)


def test_an_old_demo_config_is_replaced(paths):
    # A demo folder made by an older version must not keep its old config.
    paths.base.mkdir(parents=True)
    paths.config.write_text("# old config\n", encoding="utf-8")
    scenario("fresh", paths)
    assert "Ledger lines matched" in paths.config.read_text(encoding="utf-8")


def test_bad_morning_has_all_three_problems(paths):
    _, results = scenario("bad-morning", paths)
    assert set(problems(results)) == {("freshness", "Shop exports"),
                                      ("dbt_tests", demo.CRITICAL),
                                      ("row_counts", "main.fct_orders")}
