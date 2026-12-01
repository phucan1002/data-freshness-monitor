# Decisions

## Corrections

Corrections made to AI-agent output during the build, and why.

| # | What the agent did | What was wrong | What I changed |
|---|---|---|---|
| 1 | Applied one freshness rule to every input file: `raw_files = ["data/raw/*.csv", "data/client_records/*.csv"]`, all held to `max_age_hours = 24` | The Xero P&L (`data/client_records/`) is the client's own record, updated at month close, not nightly. One 24h rule would flag Southbank stale every day and teach the founder to ignore alerts | Files are now in **file groups**, each with its own max age (`max_age_hours` or `max_age_days`, not both; without either, the client's `max_age_hours`). Southbank: raw system exports 24 hours, Xero P&L 35 days. The loader rejects an age that isn't a positive number, both units in one group, duplicate group labels, a pattern in two groups (every file has exactly one rule) and a client with no groups; tested in `tests/test_config.py` |

## Design decisions

| Date | Decision | Why |
|---|---|---|
| 2026-12-01 | **Freshness = last dbt build within 24h AND each file group within its own max age** (changed by correction 1; first version: every file within 24h). Max business date per source is reported, not checked | Southbank's sources have no load timestamp (CSVs read in place, no `loaded_at` column), so dbt source freshness has nothing to measure without changing the client repo. Its data ends 30 Jun 2026, so a max-business-date check would fail every day. Build time alone would miss a build that ran on old exports |
| 2026-12-01 | **Read-only: the monitor never runs dbt** | A monitor that rebuilds would quietly repair a broken client pipeline and report it as fine |
| 2026-12-01 | **07:00 Melbourne, gated in the app; Task Scheduler "run as soon as possible after a missed start"** | The laptop is on UTC+7, where 07:00 Melbourne is 03:00 (AEDT) or 04:00 (AEST), when the laptop is usually asleep or off. Task Scheduler has no Melbourne time zone, so it triggers at both times and at logon with `-StartWhenAvailable`, so a missed run happens on wake. The app sends only after 07:00 Melbourne and at most once per Melbourne date |
| 2026-12-01 | **Never post to my employer's Teams tenant. Default is dry run** until I provide a personal webhook: the Adaptive Card payload is written to `reports/` and nothing is posted | This is a personal portfolio project; posting it into an employer's tenant would put a side project's traffic (and client-style figures) into a system I don't own. An unset webhook means dry run, not an error, so there is never a reason to "just try" another URL |
| 2026-12-01 | **Teams Workflows webhook with an Adaptive Card** | Microsoft is retiring the Office 365 connector incoming webhooks in favour of Workflows |
| 2026-12-01 | **Note wording from templates, no language model** | The note must state facts only, the same way every day, and be testable |
