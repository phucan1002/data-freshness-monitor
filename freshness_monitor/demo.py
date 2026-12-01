"""Synthetic demo client for recording and the README. One command per scenario:

    python -m freshness_monitor.demo reset           rebuild demo/ from scratch (no baselines)
    python -m freshness_monitor.demo fresh           everything fine
    python -m freshness_monitor.demo stale-exports   export files 3 days old
    python -m freshness_monitor.demo row-drop        1st run: baselines; 2nd run: 30% fewer orders
    python -m freshness_monitor.demo missing-file    one export file missing
    python -m freshness_monitor.demo failed-test     the reconciliation test failed
    python -m freshness_monitor.demo missing-test    the reconciliation test is not in the run
    python -m freshness_monitor.demo bad-morning     stale exports + failed test + 30% fewer orders

Everything lives in demo/ (gitignored): demo/clients.toml, demo/state/baselines.json and
the client itself in demo/client/. It never reads or writes config/clients.toml, state/
or any client repo. Data is synthetic and small, from a fixed seed.

Every scenario except the first row-drop run starts from a clean build, so scenarios can
be run in any order. If there are no baselines yet, they are recorded from a clean build
first (and said so), so the scenario then shows a real comparison.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from freshness_monitor.checks import BASELINE, OK, CheckResult, melbourne
from freshness_monitor.config import load_config
from freshness_monitor.report import write_outputs
from freshness_monitor.runner import client_status, run_checks
from freshness_monitor.state import client_baselines, load_state, save_state

REPO = Path(__file__).resolve().parents[1]
DEMO_DIR = REPO / "demo"
SEED = 20260601
ORDERS, PRODUCTS, REFUNDS = 300, 24, 30
CRITICAL = "assert_ledger_reconciles"
SCENARIOS = ("fresh", "stale-exports", "row-drop", "missing-file", "failed-test", "missing-test",
             "bad-morning")

CONFIG = """# Demo client (synthetic). Written by `python -m freshness_monitor.demo`; do not edit.
[[client]]
id = "demo"
name = "Demo Homewares (synthetic)"
warehouse = "duckdb"
root = "{root}"
warehouse_path = "warehouse.duckdb"
dbt_project_dir = "."
tables = ["main.fct_orders", "main.dim_product", "main.rpt_ledger_reconciliation"]
critical_tests = ["{critical}"]

# ---- Client-level keys must go ABOVE this line. ----
[[client.file_groups]]
label = "Shop exports"
paths = ["data/exports/*.csv"]
max_age_hours = 24

[[client.file_groups]]
label = "Ledger (month close)"
paths = ["data/ledger/*.csv"]
max_age_days = 35

[[client.info_queries]]
label = "Orders up to"
sql = "SELECT MAX(order_date) FROM main.fct_orders"

[[client.info_queries]]
label = "Ledger lines matched"
sql = "SELECT COUNT(*) FROM main.rpt_ledger_reconciliation WHERE status = 'Matched'"
share = true   # a count, safe for the Teams card
"""


# --- paths ----------------------------------------------------------------------------

class DemoPaths:
    def __init__(self, base: Path):
        if base.name != "demo":
            raise ValueError(f"The demo folder must be called 'demo' (got {base}).")
        self.base = base
        self.client = base / "client"
        self.config = base / "clients.toml"
        self.state = base / "state" / "baselines.json"
        self.reports = base / "reports"


# --- synthetic data -------------------------------------------------------------------

def _data():
    """Orders, products and refunds from a fixed seed: the same rows on every build."""
    rng = random.Random(SEED)
    products = [(f"SKU-{i:03d}", round(rng.uniform(8, 120), 2)) for i in range(1, PRODUCTS + 1)]
    orders = []
    for i in range(1, ORDERS + 1):
        sku, price = rng.choice(products)
        orders.append((i, (date(2026, 1, 1) + timedelta(days=rng.randrange(181))).isoformat(),
                       sku, rng.randint(1, 4), price))
    refunds = [(i, o[0], round(o[3] * o[4], 2)) for i, o in
               enumerate(rng.sample(orders, REFUNDS), start=1)]
    return orders, products, refunds


def _write_csv(path: Path, header: str, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [header] + [",".join(str(v) for v in r) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _touch(path: Path, moment: datetime) -> None:
    os.utime(path, (moment.timestamp(), moment.timestamp()))


def build(paths: DemoPaths, now: datetime, *, orders_fraction: float = 1.0,
          include_refunds: bool = True, exports_age: timedelta = timedelta(minutes=30),
          critical_status: str | None = "pass") -> None:
    """Rebuild demo/client/ from scratch, as if exports landed and dbt built `now`."""
    orders, products, refunds = _data()
    kept = orders[: round(len(orders) * orders_fraction)]
    shutil.rmtree(paths.client, ignore_errors=True)
    data = paths.client / "data"

    _write_csv(data / "exports" / "orders.csv", "order_id,order_date,sku,quantity,price", orders)
    _write_csv(data / "exports" / "products.csv", "sku,price", products)
    if include_refunds:
        _write_csv(data / "exports" / "refunds.csv", "refund_id,order_id,amount", refunds)
    months = [f"2026-{m:02d}" for m in range(1, 7)]
    ledger = [(m, loc, round(1000 + 37.5 * i, 2))
              for i, (m, loc) in enumerate((m, loc) for m in months for loc in ("Melbourne", "Brisbane", "Online"))]
    _write_csv(data / "ledger" / "pnl.csv", "month,location,revenue", ledger)

    for f in (data / "exports").iterdir():
        _touch(f, now - exports_age)
    _touch(data / "ledger" / "pnl.csv", now - timedelta(days=10))   # last month close

    # The warehouse is built from the files just written, like a small dbt build.
    # orders_fraction < 1 keeps only the first part of the orders (the row-drop scenario).
    with duckdb.connect(str(paths.client / "warehouse.duckdb")) as con:
        con.execute(
            "CREATE TABLE fct_orders AS SELECT order_id::INTEGER AS order_id, "
            "order_date::DATE AS order_date, sku, quantity::INTEGER AS quantity, "
            "price::DECIMAL(10,2) AS price FROM read_csv(?, header = true, all_varchar = true) "
            "ORDER BY order_id::INTEGER LIMIT ?",
            [str(data / "exports" / "orders.csv"), len(kept)])
        con.execute(
            "CREATE TABLE dim_product AS SELECT sku, price::DECIMAL(10,2) AS price "
            "FROM read_csv(?, header = true, all_varchar = true)",
            [str(data / "exports" / "products.csv")])
        con.execute(
            "CREATE TABLE rpt_ledger_reconciliation AS SELECT month, location, "
            "revenue::DECIMAL(12,2) AS revenue, 'Matched' AS status "
            "FROM read_csv(?, header = true, all_varchar = true)",
            [str(data / "ledger" / "pnl.csv")])

    results = [{"unique_id": f"model.demo.{m}", "status": "success", "failures": None}
               for m in ("stg_orders", "fct_orders", "dim_product", "rpt_ledger_reconciliation")]
    results += [{"unique_id": "test.demo.not_null_fct_orders_order_id.1a2b3c", "status": "pass", "failures": 0},
                {"unique_id": "test.demo.unique_fct_orders_order_id.4d5e6f", "status": "pass", "failures": 0}]
    if critical_status is not None:
        results.append({"unique_id": f"test.demo.{CRITICAL}", "status": critical_status,
                        "failures": 0 if critical_status == "pass" else 1})
    target = paths.client / "target"
    target.mkdir()
    (target / "run_results.json").write_text(json.dumps({
        "metadata": {"generated_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")},
        "args": {"which": "build"}, "results": results}, indent=2), encoding="utf-8")


def write_config(paths: DemoPaths) -> None:
    paths.base.mkdir(parents=True, exist_ok=True)
    paths.config.write_text(CONFIG.format(root=paths.client.as_posix(), critical=CRITICAL),
                            encoding="utf-8")


# --- scenarios ------------------------------------------------------------------------

def reset(paths: DemoPaths) -> list[str]:
    shutil.rmtree(paths.base, ignore_errors=True)
    write_config(paths)
    build(paths, datetime.now(UTC))
    return [f"Rebuilt {paths.base.name}/ from scratch: config and a clean client build. "
            "Nothing has been counted yet."]


def _check(paths: DemoPaths, now: datetime) -> list[CheckResult]:
    config = load_config(paths.config)
    results, new_state = run_checks(config, load_state(paths.state), now)
    save_state(paths.state, new_state)
    return results


def run_scenario(name: str, paths: DemoPaths, now: datetime) -> tuple[list[str], list[CheckResult]]:
    """Apply one scenario, run the checks with the demo's own state, save that state.
    Returns what was changed (plain English) and the results."""
    if name not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{name}'. Choose from: {', '.join(SCENARIOS)}")
    # Always rewritten: the config is generated ("do not edit"), so a demo folder made by
    # an older version picks up the current definition instead of silently keeping the old one.
    write_config(paths)
    changes: list[str] = []
    has_baselines = bool(client_baselines(load_state(paths.state), "demo")["tables"])

    if name == "row-drop" and not has_baselines:
        build(paths, now)
        changes.append(f"Clean build ({ORDERS} orders), counted for the first time. "
                       "Run row-drop again to see the drop.")
        return changes, _check(paths, now)

    if not has_baselines:
        build(paths, now)
        _check(paths, now)
        changes.append("Nothing counted yet, so a clean build was counted first to have "
                       "something to compare with.")

    if name == "fresh":
        build(paths, now)
        changes.append("Clean build: exports landed 30 minutes ago, dbt built just now, all tests passed.")
    elif name == "stale-exports":
        build(paths, now, exports_age=timedelta(days=3))
        changes.append("Clean build, then set the modified time of the 3 shop export files to 3 days ago "
                       "(the ledger is still within its 35-day limit).")
    elif name == "row-drop":
        build(paths, now, orders_fraction=0.7)
        changes.append(f"Rebuilt the warehouse with 30% fewer orders ({round(ORDERS * 0.7)} instead of "
                       f"{ORDERS}); the export files are unchanged.")
    elif name == "missing-file":
        build(paths, now, include_refunds=False)
        changes.append("Clean build without data/exports/refunds.csv (as if the refund export never arrived).")
    elif name == "failed-test":
        build(paths, now, critical_status="fail")
        changes.append(f"Clean build, but the critical test {CRITICAL} failed (1 failing row).")
    elif name == "missing-test":
        build(paths, now, critical_status=None)
        changes.append(f"Clean build, but {CRITICAL} is not in the dbt run results "
                       "(as if it was deselected or deleted).")
    elif name == "bad-morning":
        build(paths, now, exports_age=timedelta(days=3), critical_status="fail", orders_fraction=0.7)
        changes.append("Clean build, then three problems at once: shop exports 3 days old, "
                       f"{CRITICAL} failed, and 30% fewer orders in the warehouse "
                       "(shows the root-cause order in the note).")
    return changes, _check(paths, now)


# --- printing -------------------------------------------------------------------------

def render(name: str, changes: list[str], results: list[CheckResult], now: datetime) -> str:
    client = results[0].client_name if results else "demo"
    lines = [f"Scenario: {name}  ({melbourne(now)})", "What I changed:"]
    lines += [f"  - {c}" for c in changes]
    lines.append(f"Result for {client}: {client_status(results, 'demo')}")
    for r in results:
        ok = sum(d.status == OK for d in r.details)
        baselines = [d for d in r.details if d.status == BASELINE]
        others = [d for d in r.details if d.status not in (OK, BASELINE)]
        lines.append(f"  {r.check}: {r.status}")
        for d in others + baselines[:1]:            # every problem; one baseline as an example
            lines.append(f"    [{d.status}] {d.subject}: {d.message}")
        if len(baselines) > 1:
            lines.append(f"    ... and {len(baselines) - 1} more with a baseline recorded")
        if ok:
            lines.append(f"    {ok} of {len(r.details)} OK")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m freshness_monitor.demo",
                                     description="Synthetic demo client scenarios (writes only to demo/).")
    parser.add_argument("scenario", choices=("reset",) + SCENARIOS)
    args = parser.parse_args(argv)
    paths = DemoPaths(DEMO_DIR)
    now = datetime.now(UTC)
    if args.scenario == "reset":
        print("\n".join(reset(paths)))
        return 0
    changes, results = run_scenario(args.scenario, paths, now)
    print(render(args.scenario, changes, results, now))
    note, card = write_outputs(paths.reports, results, load_config(paths.config), now)
    print(f"Note: {note.relative_to(REPO).as_posix()}   Teams card (dry run): "
          f"{card.relative_to(REPO).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
