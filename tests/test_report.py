"""The note and the Teams card, on the demo scenarios."""

import dataclasses
import json
from datetime import timedelta

import pytest

from conftest import NOW
from freshness_monitor import demo
from freshness_monitor.checks import ERROR, OK, CheckResult, Detail
from freshness_monitor.config import Config, load_config
from freshness_monitor.report import (CAUSE_ERROR, CAUSE_ROWS, CAUSE_STALE, CAUSE_TESTS,
                                      check_first, render_card, render_markdown, write_outputs)
from freshness_monitor.runner import run_checks
from freshness_monitor.state import load_state, save_state

JARGON = ("BASELINE", "ATTENTION", "INFO", "baseline", "row_counts", "dbt_tests")


@pytest.fixture
def paths(tmp_path):
    return demo.DemoPaths(tmp_path / "demo")


def scenario(name, paths, now=NOW):
    _, results = demo.run_scenario(name, paths, now)
    return results, load_config(paths.config)


def card_text(card) -> str:
    return json.dumps(card, ensure_ascii=False)


def verdict_lines(markdown):
    head = markdown.split("## What to check first")[0]
    return [line for line in head.splitlines() if line.startswith("- **")]


# --- rule 1: first lines answer "can it be trusted today?" ----------------------------

def test_fresh_note_says_ok_and_nothing_to_check(paths):
    results, config = scenario("fresh", paths)
    md = render_markdown(results, config, NOW)
    assert md.splitlines()[0] == "# Morning data check · Tue 01 Dec 2026 08:00 AEDT"
    assert verdict_lines(md) == ["- **Demo Homewares (synthetic):** OK, can be trusted today"]
    assert "Nothing. Every check is OK or a first check." in md


def test_one_verdict_line_per_client(paths):
    results, config = scenario("failed-test", paths)
    demo_client = config.clients[0]
    second = dataclasses.replace(demo_client, id="second", name="Second Co")
    third = dataclasses.replace(demo_client, id="third", name="Third Co")
    results += [CheckResult("second", "Second Co", "freshness", (Detail("dbt build", OK, "fine"),)),
                CheckResult("third", "Third Co", "freshness", (Detail("dbt build", ERROR, "boom"),))]
    md = render_markdown(results, Config(clients=(demo_client, second, third)), NOW)
    assert verdict_lines(md) == [
        "- **Demo Homewares (synthetic):** needs attention",
        "- **Second Co:** OK, can be trusted today",
        "- **Third Co:** error, do not trust it until this is fixed"]


def test_first_run_is_not_called_ok(paths):
    results, config = scenario("row-drop", paths)          # first run: counts recorded only
    md = render_markdown(results, config, NOW)
    assert verdict_lines(md) == ["- **Demo Homewares (synthetic):** first check, nothing to "
                                 "compare yet (row counts are compared from tomorrow)"]


# --- rule 2: ordered by likely root cause ---------------------------------------------

def everything_wrong(paths):
    """Baselines from a clean build, then stale exports + a missing export + failed
    critical test + 30% fewer orders, plus an error, all on one day."""
    demo.run_scenario("fresh", paths, NOW)
    demo.build(paths, NOW + timedelta(days=1), orders_fraction=0.7, include_refunds=False,
               exports_age=timedelta(days=3), critical_status="fail")
    config = load_config(paths.config)
    results, new_state = run_checks(config, load_state(paths.state), NOW + timedelta(days=1))
    save_state(paths.state, new_state)
    results.append(CheckResult("demo", "Demo Homewares (synthetic)", "monitor",
                               (Detail("monitor", ERROR, "Something broke: SECRET-ERROR-TEXT"),)))
    return results, config


def test_check_first_order_is_error_then_stale_then_tests_then_rows(paths):
    results, config = everything_wrong(paths)
    items = check_first(results, config)
    assert [i.cause for i in items] == sorted(i.cause for i in items)
    assert [(i.cause, i.detail.subject) for i in items] == [
        (CAUSE_ERROR, "monitor"),
        (CAUSE_STALE, "Shop exports"),
        (CAUSE_STALE, "data/exports/refunds.csv"),
        (CAUSE_TESTS, demo.CRITICAL),
        (CAUSE_ROWS, "main.fct_orders"),
    ]


def test_stale_data_note_names_the_possible_effects(paths):
    results, config = everything_wrong(paths)
    md = render_markdown(results, config, NOW)
    note = ("> Demo Homewares (synthetic): the data is stale or missing, so the test failures "
            "and row drops listed may be caused by that. Fix the data first, then check again.")
    assert note in md
    assert note[2:] in card_text(render_card(results, config, NOW))


def test_no_cause_note_without_stale_data(paths):
    results, config = scenario("failed-test", paths)
    assert "may be caused by that" not in render_markdown(results, config, NOW)


def test_stale_exports_alone_has_no_cause_note(paths):
    results, config = scenario("stale-exports", paths)
    md = render_markdown(results, config, NOW)
    assert "1. **Demo Homewares (synthetic)** · Shop exports: Oldest file data/exports/orders.csv" in md
    assert "may be caused by that" not in md


# --- rule 3: two outputs; the card carries no values unless shared --------------------

def with_extra_config(paths, toml, now=NOW):
    """Fresh scenario, then extra TOML appended to the demo config and the checks run
    again on the same build (a scenario would rewrite the generated config)."""
    demo.run_scenario("fresh", paths, now)
    with paths.config.open("a", encoding="utf-8") as f:
        f.write(toml)
    config = load_config(paths.config)
    results, _ = run_checks(config, load_state(paths.state), now)
    return results, config


def test_card_never_contains_an_info_value_without_share(paths):
    secret = '\n[[client.info_queries]]\nlabel = "Payroll total"\nsql = "SELECT \'SECRET-PAY-98765\'"\n'
    results, config = with_extra_config(paths, secret)
    md, card = render_markdown(results, config, NOW), card_text(render_card(results, config, NOW))
    assert "SECRET-PAY-98765" in md                      # the local note has every value
    assert "SECRET-PAY-98765" not in card and "Payroll total" not in card
    assert "2026-06-30" not in card                      # "Orders up to" is not shared either
    assert '"title": "Ledger lines matched", "value": "18"' in card   # share = true

    text = paths.config.read_text(encoding="utf-8").replace(secret, secret + "share = true\n")
    paths.config.write_text(text, encoding="utf-8")
    config = load_config(paths.config)
    assert "SECRET-PAY-98765" in card_text(render_card(results, config, NOW))


def test_card_does_not_quote_error_texts(paths):
    results, config = everything_wrong(paths)
    card = card_text(render_card(results, config, NOW))
    assert "SECRET-ERROR-TEXT" not in card
    assert "monitor: could not be checked. Details are in today's local note." in card
    assert "SECRET-ERROR-TEXT" in render_markdown(results, config, NOW)


def test_shared_query_that_fails_shows_not_available(paths):
    results, config = with_extra_config(
        paths, '\n[[client.info_queries]]\nlabel = "Broken"\nsql = "SELECT nope FROM x"\nshare = true\n')
    card = card_text(render_card(results, config, NOW))
    assert '"title": "Broken", "value": "not available"' in card


def test_card_is_a_teams_workflows_message(paths):
    results, config = scenario("fresh", paths)
    card = render_card(results, config, NOW)
    attachment = card["attachments"][0]
    assert card["type"] == "message"
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert attachment["content"]["type"] == "AdaptiveCard" and attachment["content"]["version"] == "1.4"


def test_long_lists_are_shortened_in_the_card(paths):
    results, config = everything_wrong(paths)
    card = card_text(render_card(results, config, NOW, max_items=2))
    assert "…and 3 more in today's local note." in card


def test_outputs_are_named_by_melbourne_date(paths):
    results, config = scenario("fresh", paths)
    note, card = write_outputs(paths.reports, results, config, NOW)   # 21:00 UTC 30 Nov
    assert (note.name, card.name) == ("2026-12-01.md", "2026-12-01.teams.json")
    assert json.loads(card.read_text(encoding="utf-8"))["type"] == "message"


# --- rule 4: plain English ------------------------------------------------------------

@pytest.mark.parametrize("name", ["row-drop", *demo.SCENARIOS])
def test_card_has_no_internal_words(paths, name):
    results, config = scenario(name, paths)
    card = card_text(render_card(results, config, NOW))
    for word in JARGON:
        assert word not in card, (name, word)


def test_first_check_is_said_in_plain_english(paths):
    results, config = scenario("row-drop", paths)
    card = card_text(render_card(results, config, NOW))
    assert "first check, nothing to compare yet" in card
