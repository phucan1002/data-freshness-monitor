"""Runner: one client's unexpected failure never stops the others."""

from conftest import NOW
from freshness_monitor import runner
from freshness_monitor.checks import ERROR
from freshness_monitor.config import Config
from freshness_monitor.state import empty_state


def test_one_client_crashing_does_not_stop_the_others(synthetic, monkeypatch):
    synthetic.all_fresh()
    synthetic.warehouse()
    good = synthetic.client
    broken = type(good)(**{**good.__dict__, "id": "broken", "name": "Broken Co"})
    real = runner.check_freshness

    def maybe_crash(client, now):
        if client.id == "broken":
            raise RuntimeError("boom")
        return real(client, now)

    monkeypatch.setattr(runner, "check_freshness", maybe_crash)
    state = empty_state()
    results, new_state = runner.run_checks(Config(clients=(broken, good)), state, NOW)
    assert runner.client_status(results, "broken") == ERROR
    assert "unexpected error (RuntimeError: boom)" in results[0].details[0].message
    assert {r.check for r in results if r.client_id == "demo"} == {"freshness", "row_counts",
                                                                     "dbt_tests", "info"}
    assert "demo" in new_state["clients"] and "broken" not in new_state["clients"]
    assert state == empty_state()   # input not modified
