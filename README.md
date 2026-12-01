# data-freshness-monitor

Every morning it checks each client dashboard's data and sends the founder a short note:

> **Can each client's dashboard be trusted today, and if not, what should be checked first?**

Portfolio project. **All data is synthetic:** the first client is
[margin-dashboard](https://github.com/phucan1002/margin-dashboard) (a fictional homewares brand),
and the demo client below is generated from a fixed seed.

![The Teams card for a bad morning (synthetic demo client)](docs/screenshots/card.png)

## How it works

`python -m freshness_monitor run` reads `config/clients.toml` and runs four checks for each client:

| Check | What it looks at | Needs attention when |
|---|---|---|
| **Fresh data** | The last dbt build (`target/run_results.json`) and each group of input files | The build or the oldest file in a group is older than that group's limit. Nightly exports get 24 h; a month-close ledger gets 35 days. A group with no files is never fresh |
| **Row counts** | Each configured table and input file, compared with the **last accepted** count | A table or file is more than 20% smaller, or is missing today. A flagged drop keeps the old count, so one bad day never becomes the new normal. The first count says "first check, nothing to compare yet", never OK |
| **dbt tests** | The client's last dbt run | A critical (reconciliation) test is missing, skipped or anything but an explicit `pass`, or any other test or model failed |
| **For information** | Small queries such as "sales up to" | Never: they are shown, not judged |

Then it writes two outputs:

- **The full note** (`reports/YYYY-MM-DD.md`, kept on the monitor laptop). It starts with one line per client ("OK, can be trusted today", "needs attention", "error, do not trust it until this is fixed" or "first check, nothing to compare yet"). Next comes **What to check first**, ordered by likely root cause: errors, then stale or missing data, then failed tests, then row drops. If the data is stale, the note says the test failures and row drops may be caused by that.
- **The Teams card** (`reports/YYYY-MM-DD.teams.json`): an Adaptive Card for a Teams Workflows webhook, with statuses, counts, times and file names only.

Exit codes for the scheduler: **0** all OK (or a first check), **1** needs attention, **2** error (including a failed post).

<details><summary>The full local note for the same morning</summary>

![The local markdown note (synthetic demo client)](docs/screenshots/note.png)

</details>

### Adding a client

A client is a block in `config/clients.toml`: where its warehouse and dbt project are, its file groups and their age limits, the tables to count, the critical tests and any information queries. Nothing else changes. The loader is strict: an unknown key, a bad threshold or a table name that isn't a plain identifier stops the run with a message naming the client and the key.

## Try it: the demo client

A synthetic client is generated into `demo/` (gitignored). It has its own config and state, and never touches `config/`, `state/` or a client repo.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

python -m freshness_monitor.demo reset           # rebuild demo/ from scratch
python -m freshness_monitor.demo fresh           # everything fine
python -m freshness_monitor.demo stale-exports   # shop exports 3 days old
python -m freshness_monitor.demo row-drop        # run twice: first count, then 30% fewer orders
python -m freshness_monitor.demo missing-file    # the refunds export did not arrive
python -m freshness_monitor.demo failed-test     # the reconciliation test failed
python -m freshness_monitor.demo missing-test    # the reconciliation test is not in the run
python -m freshness_monitor.demo bad-morning     # stale exports + failed test + 30% fewer orders
```

Each command prints what it changed and the result. The note and the card go to `demo/reports/`.

To check the real clients: `python -m freshness_monitor run`. Tests: `python -m pytest`, which uses synthetic clients in temp folders and a local fake webhook. Screenshots: `python scripts/take_screenshots.py` renders the card and note as local HTML (no external site) from the demo client.

## Running every morning

`scripts/register_task.ps1` (run it yourself) registers a Windows Task Scheduler task:

- **When:** daily at 03:00 and 04:00 laptop time, and at logon. 07:00 Melbourne is 03:00 (summer) or 04:00 (winter) in UTC+7.
- **Missed runs:** "run as soon as possible after a missed start", so a run missed while the laptop was asleep happens on wake.
- **Account:** "run only when user is logged on", so no password is stored.
- **Logs:** each run's output and exit code go to `logs/`.

`scripts/unregister_task.ps1` removes the task. With `--send`, the app posts only after 07:00 Melbourne and at most once per Melbourne date, so the extra and missed-start runs never post twice.

## Security choices

- **Client repos are read-only.** Warehouses are opened with `read_only=True`, the monitor never runs dbt, and a test confirms a write is refused and the file is unchanged. A broken client pipeline shows up in the note instead of being quietly repaired.
- **The webhook URL is a secret.** It comes only from the environment variable `TEAMS_WEBHOOK_URL` (or a gitignored `.env`). It is never printed, logged or written to reports. A failed post reports the HTTP status code only, because the HTTP library puts the full URL in its error text.
- **Posting needs both `--send` and the URL.** Anything else is a dry run that writes the card to `reports/` and says so in one line. The webhook must be personal, never an employer's Teams tenant.
- **The card shares less than the note.** No error texts, which can quote data, and no information-query values unless that query has `share = true` in the config (default false). Values can be money or pay. A test checks that a `SECRET-PAY` value never reaches the card without `share = true`.
- **Atomic state.** `state/baselines.json` is written to a temp file and swapped in. An unreadable state file stops the run and is never overwritten.
- **Secret scanning.** gitleaks runs as a pre-commit hook (`pre-commit install`).

## Known gaps

- **The full note is only on the monitor laptop** (`reports/`, gitignored). The card points to it, but the founder can't open it from Teams. A shared, access-controlled location would fix that.
- **No real Teams webhook yet.** Every run so far is a dry run, and the sender is tested only against a local fake server.
- **One machine.** The checks run on a laptop that must be on (or wake) in the morning. Only DuckDB warehouses are supported; Azure SQL would need a new warehouse type in code.

## Built with Claude Code

Built step by step with Claude Code, with a checkpoint and review after each step.
[docs/DECISIONS.md](docs/DECISIONS.md) logs every correction I made to the agent's work (what it did, what was wrong, what I changed) and the design decisions. Examples:

- one freshness rule for every file;
- treating a flagged drop as the new normal;
- "not failed" counted as "passed";
- a card that would have posted pay figures.

[CLAUDE.md](CLAUDE.md) holds the rules the agent worked under.
