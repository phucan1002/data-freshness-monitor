# Decisions

## Corrections

Corrections made to AI-agent output during the build, and why.

| # | What the agent did | What was wrong | What I changed |
|---|---|---|---|
| 1 | Applied one freshness rule to every input file: `raw_files = ["data/raw/*.csv", "data/client_records/*.csv"]`, all held to `max_age_hours = 24` | The Xero P&L (`data/client_records/`) is the client's own record, updated at month close, not nightly. One 24h rule would flag Southbank stale every day and teach the founder to ignore alerts | Files are now in **file groups**, each with its own max age (`max_age_hours` or `max_age_days`, not both; without either, the client's `max_age_hours`). Southbank: raw system exports 24 hours, Xero P&L 35 days. The loader rejects an age that isn't a positive number, both units in one group, duplicate group labels, a pattern in two groups (every file has exactly one rule) and a client with no groups; tested in `tests/test_config.py` |
| 2 | Planned freshness as "oldest file modified time" per group | It didn't say what happens when a pattern matches no files. Taking the oldest of nothing either crashes or, worse, is skipped, and an empty folder looks fresh | A group whose patterns match zero files needs attention: "Expected files missing: nothing matches …". A folder named like a file doesn't count. Tests: empty folder, missing folder, folder named `*.csv` |
| 3 | Planned "errors become ERROR results" in general terms | It didn't spell out the ways `run_results.json` can be broken, and a check that crashes or falls back to "fresh" would hide exactly the failure the monitor exists to catch | Missing, unreadable, not valid JSON, no `generated_at`, or an unreadable `generated_at` is an ERROR for that client with a plain-English reason; the file groups are still checked and reported. Never a crash, never "fresh". Tested for each case |
| 4 | Planned the oldest file per group, without naming it in the result | "A file is stale" without saying which one sends the founder looking through every export | The oldest file decides (one stale file makes the group stale) and its path, relative to the client's root, is named in the result, with the number of files in the group |
| 5 | The plan didn't say which time zone times are compared or shown in | Mixing local times would be wrong twice a year (daylight saving) and when the laptop (UTC+7) and the client (Melbourne) differ | All comparisons are in UTC with timezone-aware datetimes (`now` must be aware; dbt's `generated_at` is UTC). Times are shown in Australia/Melbourne with the abbreviation (AEDT/AEST). Tests: the same instant with different offsets gives the same age; display in summer and winter |

## Design decisions

| Date | Decision | Why |
|---|---|---|
| 2026-12-01 | **Freshness = last dbt build within 24h AND each file group within its own max age** (changed by correction 1; first version: every file within 24h). Max business date per source is reported, not checked | Southbank's sources have no load timestamp (CSVs read in place, no `loaded_at` column), so dbt source freshness has nothing to measure without changing the client repo. Its data ends 30 Jun 2026, so a max-business-date check would fail every day. Build time alone would miss a build that ran on old exports |
| 2026-12-01 | **Read-only: the monitor never runs dbt** | A monitor that rebuilds would quietly repair a broken client pipeline and report it as fine |
| 2026-12-01 | **07:00 Melbourne, gated in the app; Task Scheduler "run as soon as possible after a missed start"** | The laptop is on UTC+7, where 07:00 Melbourne is 03:00 (AEDT) or 04:00 (AEST), when the laptop is usually asleep or off. Task Scheduler has no Melbourne time zone, so it triggers at both times and at logon with `-StartWhenAvailable`, so a missed run happens on wake. The app sends only after 07:00 Melbourne and at most once per Melbourne date |
| 2026-12-01 | **Never post to my employer's Teams tenant. Default is dry run** until I provide a personal webhook: the Adaptive Card payload is written to `reports/` and nothing is posted | This is a personal portfolio project; posting it into an employer's tenant would put a side project's traffic (and client-style figures) into a system I don't own. An unset webhook means dry run, not an error, so there is never a reason to "just try" another URL |
| 2026-12-01 | **Teams Workflows webhook with an Adaptive Card** | Microsoft is retiring the Office 365 connector incoming webhooks in favour of Workflows |
| 2026-12-01 | **Note wording from templates, no language model** | The note must state facts only, the same way every day, and be testable |
