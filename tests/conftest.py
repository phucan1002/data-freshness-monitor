"""Synthetic clients in temp folders. No client data is ever copied into the tests."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from freshness_monitor.config import load_config

# A fixed "now" so every age is exact: 08:00 Melbourne (AEDT, UTC+11) on 1 Dec 2026.
NOW = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)

CONFIG = """
[[client]]
id = "demo"
name = "Demo Co (synthetic)"
warehouse = "duckdb"
root = "{root}"
warehouse_path = "warehouse.duckdb"
dbt_project_dir = "."
tables = ["main.fct_orders"]
critical_tests = ["assert_reconciles"]

[[client.file_groups]]
label = "Nightly exports"
paths = ["exports/*.csv"]
max_age_hours = 24

[[client.file_groups]]
label = "Month-close ledger"
paths = ["ledger/*.csv"]
max_age_days = 35
"""


class SyntheticClient:
    """Builds files for one synthetic client and loads it through the real config loader."""

    def __init__(self, root: Path):
        self.root = root
        (root / "exports").mkdir()
        (root / "ledger").mkdir()
        (root / "clients.toml").write_text(CONFIG.replace("{root}", root.as_posix()),
                                           encoding="utf-8")

    @property
    def client(self):
        return load_config(self.root / "clients.toml").client("demo")

    def file(self, relative: str, hours_old: float, rows: int = 3) -> Path:
        """A CSV with a header and `rows` data rows, modified `hours_old` before NOW."""
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("id,amount\n" + "".join(f"{i},1.00\n" for i in range(rows)),
                        encoding="utf-8")
        stamp = (NOW - timedelta(hours=hours_old)).timestamp()
        os.utime(path, (stamp, stamp))
        return path

    def run_results(self, hours_old: float | None = 1, *, raw: str | None = None,
                    generated_at: str | None = None) -> Path:
        """target/run_results.json built `hours_old` before NOW (dbt's UTC 'Z' format),
        or with raw text / a given generated_at to simulate broken files."""
        path = self.root / "target" / "run_results.json"
        path.parent.mkdir(exist_ok=True)
        if raw is None:
            if generated_at is None:
                moment = NOW - timedelta(hours=hours_old)
                generated_at = moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            raw = json.dumps({"metadata": {"generated_at": generated_at},
                              "args": {"which": "build"}, "results": []})
        path.write_text(raw, encoding="utf-8")
        return path

    def all_fresh(self) -> "SyntheticClient":
        self.run_results(hours_old=2)
        self.file("exports/orders.csv", hours_old=3)
        self.file("exports/refunds.csv", hours_old=3)
        self.file("ledger/pnl.csv", hours_old=24 * 10)
        return self


@pytest.fixture
def synthetic(tmp_path) -> SyntheticClient:
    return SyntheticClient(tmp_path)
