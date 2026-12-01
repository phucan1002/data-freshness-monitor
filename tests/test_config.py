"""Config loader: the real config loads, a second client needs config only, and every
kind of mistake fails with a message naming the client and key."""

from pathlib import Path

import pytest

from freshness_monitor.config import ConfigError, load_config

REPO = Path(__file__).resolve().parents[1]

CLIENT_A = """
[[client]]
id = "acme"
name = "Acme (synthetic)"
warehouse = "duckdb"
root = "{root}"
warehouse_path = "warehouse.duckdb"
dbt_project_dir = "."
tables = ["main.fct_orders"]
critical_tests = ["assert_reconciles"]

[[client.file_groups]]
label = "Exports"
paths = ["raw/*.csv"]
"""

CLIENT_B = """
[[client]]
id = "bluebird"
name = "Bluebird (synthetic)"
warehouse = "duckdb"
root = "{root}"
warehouse_path = "dw/bluebird.duckdb"
dbt_project_dir = "dbt"
tables = ["fct_sales", "analytics.dim_store"]
critical_tests = []
row_drop_pct = 10

[[client.file_groups]]
label = "Nightly exports"
paths = ["exports/*.csv"]
max_age_hours = 12

[[client.file_groups]]
label = "Month-close ledger"
paths = ["ledger/*.csv", "ledger/*.xlsx"]
max_age_days = 35
"""


def client_a_with(line: str) -> str:
    """CLIENT_A with an extra client-level key. It must go before [[client.file_groups]]:
    in TOML, a key after that header belongs to the group, not the client."""
    head, tail = CLIENT_A.split("[[client.file_groups]]")
    return f"{head}{line}\n\n[[client.file_groups]]{tail}"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "clients.toml"
    path.write_text(text.replace("{root}", tmp_path.as_posix()), encoding="utf-8")
    return path


def error_for(tmp_path: Path, text: str) -> str:
    with pytest.raises(ConfigError) as info:
        load_config(write(tmp_path, text))
    return str(info.value)


# --- the real config ------------------------------------------------------------------

def test_real_config_loads_southbank():
    config = load_config(REPO / "config" / "clients.toml")
    southbank = config.client("southbank")
    root = southbank.root                 # the only machine path, kept in the config
    assert root.name == "margin-dashboard" and root.is_absolute()
    assert southbank.name == "Southbank Homewares"
    assert southbank.warehouse_path == root / "data" / "warehouse.duckdb"
    assert southbank.run_results_path == root / "target" / "run_results.json"
    assert len(southbank.tables) == 11
    assert southbank.critical_tests == ("assert_xero_reconciles", "assert_payroll_reconciles")
    assert (southbank.max_age_hours, southbank.row_drop_pct) == (24, 20)
    assert len(southbank.info_queries) == 3
    # Raw exports nightly (24h); the client's Xero P&L only at month close (35 days).
    groups = {g.label: g for g in southbank.file_groups}
    assert groups["Raw system exports"].max_age_hours == 24
    assert groups["Raw system exports"].patterns == (str(root / "data" / "raw" / "*.csv"),)
    assert groups["Xero P&L (client records)"].max_age_hours == 35 * 24
    assert groups["Xero P&L (client records)"].patterns == (
        str(root / "data" / "client_records" / "*.csv"),)


# --- a second client by config only ---------------------------------------------------

def test_second_client_is_config_only(tmp_path):
    config = load_config(write(tmp_path, CLIENT_A + CLIENT_B))
    assert [c.id for c in config.clients] == ["acme", "bluebird"]
    bluebird = config.client("bluebird")
    assert bluebird.warehouse_path == tmp_path / "dw" / "bluebird.duckdb"
    assert bluebird.run_results_path == tmp_path / "dbt" / "target" / "run_results.json"
    assert [(g.label, g.max_age_hours) for g in bluebird.file_groups] == [
        ("Nightly exports", 12), ("Month-close ledger", 35 * 24)]
    assert bluebird.file_patterns == (str(tmp_path / "exports" / "*.csv"),
                                      str(tmp_path / "ledger" / "*.csv"),
                                      str(tmp_path / "ledger" / "*.xlsx"))
    assert bluebird.critical_tests == ()


def test_defaults_apply_and_client_can_override(tmp_path):
    config = load_config(write(tmp_path, "[defaults]\nmax_age_hours = 36\n" + CLIENT_A + CLIENT_B))
    assert (config.client("acme").max_age_hours, config.client("acme").row_drop_pct) == (36, 20)
    # A group without its own age inherits the client's (here the default, 36h).
    assert config.client("acme").file_groups[0].max_age_hours == 36
    assert config.client("bluebird").row_drop_pct == 10


def test_unknown_client_id():
    config = load_config(REPO / "config" / "clients.toml")
    with pytest.raises(ConfigError, match="No client with id 'nope'"):
        config.client("nope")


# --- environment variables ------------------------------------------------------------

def test_environment_variable_in_root(tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_ROOT", str(tmp_path))
    config = load_config(write(tmp_path, CLIENT_A.replace("{root}", "${ACME_ROOT}")))
    assert config.client("acme").warehouse_path == tmp_path / "warehouse.duckdb"


def test_unset_environment_variable_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("ACME_ROOT_NOT_SET", raising=False)
    message = error_for(tmp_path, CLIENT_A.replace("{root}", "${ACME_ROOT_NOT_SET}"))
    assert "client 'acme'.root" in message and "${ACME_ROOT_NOT_SET} is not set" in message


# --- mistakes -------------------------------------------------------------------------

def test_typo_in_key_is_rejected(tmp_path):
    message = error_for(tmp_path, client_a_with("row_drop_percent = 5"))
    assert "client 'acme':" in message and "row_drop_percent" in message


def test_missing_required_key(tmp_path):
    message = error_for(tmp_path, CLIENT_A.replace('tables = ["main.fct_orders"]\n', ""))
    assert "client 'acme'" in message and "missing" in message and "tables" in message


def test_unsupported_warehouse(tmp_path):
    message = error_for(tmp_path, CLIENT_A.replace('"duckdb"', '"snowflake"'))
    assert "'snowflake' is not supported" in message


@pytest.mark.parametrize("table", ["main.fct; DROP TABLE x", "a.b.c", "fct orders", '"quoted"', ""])
def test_table_names_must_be_plain_identifiers(tmp_path, table):
    message = error_for(tmp_path, CLIENT_A.replace('"main.fct_orders"', f"'{table}'"))
    assert "client 'acme'.tables" in message


@pytest.mark.parametrize("value", ["0", "-5", "100", "150", "true", '"20"'])
def test_row_drop_pct_must_be_between_0_and_100(tmp_path, value):
    message = error_for(tmp_path, client_a_with(f"row_drop_pct = {value}"))
    assert "client 'acme'.row_drop_pct" in message


def test_bad_default_threshold(tmp_path):
    message = error_for(tmp_path, "[defaults]\nmax_age_hours = 0\n" + CLIENT_A)
    assert "defaults.max_age_hours" in message


def test_duplicate_client_ids(tmp_path):
    message = error_for(tmp_path, CLIENT_A + CLIENT_A)
    assert "duplicated: ['acme']" in message


def test_relative_root_is_rejected(tmp_path):
    text = CLIENT_A.replace('root = "{root}"', 'root = "relative/folder"')
    assert "must be an absolute path" in error_for(tmp_path, text)


def test_bad_client_id(tmp_path):
    message = error_for(tmp_path, CLIENT_A.replace('"acme"', '"Acme Co"'))
    assert "client 'Acme Co'.id" in message and "lowercase" in message


def test_info_query_needs_label_and_sql(tmp_path):
    text = CLIENT_A + '[[client.info_queries]]\nlabel = "Orders up to"\n'
    assert "info_queries[0]" in error_for(tmp_path, text)


def test_info_query_share_defaults_to_false(tmp_path):
    text = (CLIENT_A + '[[client.info_queries]]\nlabel = "A"\nsql = "SELECT 1"\n'
            '[[client.info_queries]]\nlabel = "B"\nsql = "SELECT 2"\nshare = true\n')
    queries = load_config(write(tmp_path, text)).client("acme").info_queries
    assert [(q.label, q.share) for q in queries] == [("A", False), ("B", True)]


@pytest.mark.parametrize("value", ['"yes"', "1", '"true"'])
def test_info_query_share_must_be_a_boolean(tmp_path, value):
    text = CLIENT_A + f'[[client.info_queries]]\nlabel = "A"\nsql = "SELECT 1"\nshare = {value}\n'
    assert "info_queries[0].share: must be true or false" in error_for(tmp_path, text)


def test_info_query_labels_are_unique(tmp_path):
    text = CLIENT_A + '[[client.info_queries]]\nlabel = "A"\nsql = "SELECT 1"\n' * 2
    assert "label 'A' is used by another info query" in error_for(tmp_path, text)


def test_no_clients(tmp_path):
    assert "missing required key(s) ['client']" in error_for(tmp_path, "[defaults]\n")


def test_invalid_toml(tmp_path):
    assert "not valid TOML" in error_for(tmp_path, "[[client]\nid = ")


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config(tmp_path / "nope.toml")


# --- file groups ----------------------------------------------------------------------

def group(label="Ledger", paths='"ledger/*.csv"', extra=()):
    """A [[client.file_groups]] block; extra is a list of 'key = value' lines."""
    lines = ["", "[[client.file_groups]]", f'label = "{label}"', f"paths = [{paths}]", *extra]
    return "\n".join(lines) + "\n"


def test_group_age_in_days_or_hours(tmp_path):
    config = load_config(write(tmp_path, CLIENT_A + group(extra=["max_age_days = 1.5"])))
    assert config.client("acme").file_groups[1].max_age_hours == 36


def test_group_age_hours_and_days_together_is_rejected(tmp_path):
    message = error_for(tmp_path, CLIENT_A + group(extra=["max_age_hours = 24",
                                                          "max_age_days = 35"]))
    assert "file_groups 'Ledger'" in message and "not both" in message


@pytest.mark.parametrize("line", ["max_age_days = 0", "max_age_hours = -1",
                                  'max_age_days = "35"'])
def test_group_age_must_be_positive_number(tmp_path, line):
    message = error_for(tmp_path, CLIENT_A + group(extra=[line]))
    assert "file_groups 'Ledger'.max_age" in message


def test_group_typo_in_key(tmp_path):
    message = error_for(tmp_path, CLIENT_A + group(extra=["max_age_day = 35"]))
    assert "file_groups[1]" in message and "max_age_day" in message


def test_group_needs_paths(tmp_path):
    message = error_for(tmp_path, CLIENT_A + group(paths=""))
    assert "file_groups 'Ledger'.paths" in message


def test_group_labels_are_unique(tmp_path):
    message = error_for(tmp_path, CLIENT_A + group(label="Exports"))
    assert "file_groups 'Exports'" in message and "more than one group" in message


def test_pattern_in_two_groups_is_rejected(tmp_path):
    # A file must have exactly one freshness rule.
    message = error_for(tmp_path, CLIENT_A + group(paths='"raw/*.csv"'))
    assert "already in another group" in message


def test_client_needs_at_least_one_group(tmp_path):
    text = CLIENT_A.split("[[client.file_groups]]")[0] + "file_groups = []\n"
    assert "define at least one [[client.file_groups]]" in error_for(tmp_path, text)
