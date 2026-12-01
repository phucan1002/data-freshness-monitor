"""dbt test results: only an explicit 'pass' makes a critical test OK."""

import pytest

from freshness_monitor.checks import ATTENTION, ERROR, OK, check_dbt_tests

CRITICAL = "test.demo.assert_reconciles"
GOOD = [("model.demo.fct_orders", "success"), ("test.demo.not_null_fct_orders_id.abc123", "pass"),
        (CRITICAL, "pass")]


def by_subject(result):
    return {d.subject: d for d in result.details}


def test_all_passed(synthetic):
    synthetic.run_results(results=GOOD)
    result = check_dbt_tests(synthetic.client)
    assert result.status == OK
    d = by_subject(result)
    assert d["assert_reconciles"].message == "Critical test passed."
    assert d["other results"].message == "All 3 results in the last dbt run succeeded."


@pytest.mark.parametrize("status", ["skipped", "fail", "error", "warn", "runtime error", None, "PASS"])
def test_critical_test_must_explicitly_pass(synthetic, status):
    synthetic.run_results(results=GOOD[:2] + [(CRITICAL, status)])
    d = by_subject(check_dbt_tests(synthetic.client))["assert_reconciles"]
    assert d.status == ATTENTION and d.message.startswith("Critical test did not pass")


def test_failing_rows_are_reported(synthetic):
    synthetic.run_results(results=GOOD[:2] + [{"unique_id": CRITICAL, "status": "fail", "failures": 1}])
    d = by_subject(check_dbt_tests(synthetic.client))["assert_reconciles"]
    assert d.message == "Critical test did not pass: status fail, 1 failing row(s)."


def test_missing_critical_test_needs_attention(synthetic):
    synthetic.run_results(results=GOOD[:2])
    d = by_subject(check_dbt_tests(synthetic.client))["assert_reconciles"]
    assert d.status == ATTENTION and d.message == "Critical test is missing from the last dbt run."


def test_a_model_with_the_same_name_is_not_the_test(synthetic):
    synthetic.run_results(results=GOOD[:2] + [("model.demo.assert_reconciles", "success")])
    assert by_subject(check_dbt_tests(synthetic.client))["assert_reconciles"].status == ATTENTION


def test_other_failures_are_listed(synthetic):
    synthetic.run_results(results=GOOD + [("model.demo.fct_refunds", "error"),
                                          ("model.demo.rpt_margin", "skipped")])
    d = by_subject(check_dbt_tests(synthetic.client))["other results"]
    assert d.status == ATTENTION
    assert d.message == ("2 other test(s) or model(s) did not succeed: "
                         "fct_refunds (error), rpt_margin (skipped).")


def test_long_failure_list_is_shortened(synthetic):
    synthetic.run_results(results=GOOD + [(f"test.demo.t{i}.x", "fail") for i in range(8)])
    assert "and 3 more." in by_subject(check_dbt_tests(synthetic.client))["other results"].message


def test_warnings_are_mentioned(synthetic):
    synthetic.run_results(results=GOOD + [("test.demo.accepted_values_x.y", "warn")])
    d = by_subject(check_dbt_tests(synthetic.client))["other results"]
    assert d.status == OK and "(1 warning(s))" in d.message


def test_command_without_tests_needs_attention(synthetic):
    synthetic.run_results(results=GOOD, which="run")
    d = by_subject(check_dbt_tests(synthetic.client))["dbt run"]
    assert d.status == ATTENTION and "'run', which does not run tests" in d.message


@pytest.mark.parametrize("raw, reason", [
    (None, "dbt run results not found"),
    ("{oops", "not valid JSON"),
    ('{"metadata": {"generated_at": "2026-11-30T20:00:00Z"}}', "no list of results"),
])
def test_unreadable_results_are_an_error(synthetic, raw, reason):
    if raw is not None:
        synthetic.run_results(raw=raw)
    result = check_dbt_tests(synthetic.client)
    assert result.status == ERROR and reason in result.details[0].message
