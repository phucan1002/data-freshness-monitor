# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project

Portfolio project 2: **data-freshness-monitor**. Every morning it checks each client
dashboard's data and sends a short progress note to the founder, posted to a Teams channel.

### The question each note answers

> **Can each client's dashboard be trusted today, and if not, what should be checked first?**

Every change should serve this question. If a piece of work doesn't move it forward, flag it.

### Clients

| Client | Repo | Warehouse |
|---|---|---|
| Southbank Homewares | `D:\Projects\margin-dashboard` | DuckDB (`data/warehouse.duckdb`) |

Clients are defined in `config/clients.toml` only. **Adding a client must need a config
change only, never a code change.** If a new client seems to need code, stop and say why.

### Checks

1. **Freshness:** the last dbt build (`target/run_results.json` `generated_at`) is within
   24 hours, AND each **file group** is within its own max age (oldest file modified
   time). Groups exist because sources arrive at different rhythms: Southbank's raw
   exports nightly (24 hours), its Xero P&L, the client's own record, only at month close
   (35 days). One rule for every file would flag stale every day and teach the founder to
   ignore alerts. Each source's max business date is reported as information only
   (Southbank's data ends 30 Jun 2026).
2. **Row counts:** each configured table compared with the previous run. A drop of more
   than 20% needs attention. The first run records a baseline.
3. **dbt tests:** results from the client's last run. Any failure or error needs
   attention; the configured critical tests (reconciliation) are listed first, and a
   critical test missing from the run also needs attention.

### Output

- A plain-English note: what needs attention, what to check first, what is OK.
  The wording comes from fixed templates, not a language model, so it can be tested.
- Saved as markdown in `reports/YYYY-MM-DD.md` (Melbourne date).
- Sent to the founder, posted to a Teams channel through a Teams **Workflows** webhook
  as an Adaptive Card. **Default is dry run** (see rule 3).
- Runs at 07:00 Melbourne time. The laptop is on UTC+7, so the app gates itself on
  Melbourne local time (including daylight saving) and sends at most one note per
  Melbourne date.
- **Scheduling:** 07:00 Melbourne is 03:00 (AEDT) or 04:00 (AEST) on the laptop, when it
  is usually asleep or off. The Task Scheduler task must use **"Run task as soon as
  possible after a scheduled start is missed"** (`-StartWhenAvailable`), so a missed
  run happens when the laptop wakes; the app's own gate still stops it from sending
  before 07:00 Melbourne or twice on the same Melbourne date.

## Rules

1. **Client repos are read-only.** Never run dbt, write files or change anything in a
   client repo. Open warehouses read-only (`duckdb.connect(path, read_only=True)`).
   A broken client pipeline must show up in the note, not be quietly repaired.
2. **Never commit secrets.** The Teams webhook URL is a secret: it comes only from the
   environment variable `TEAMS_WEBHOOK_URL` (or the gitignored `.env`). Never put it in
   code, config, tests, logs, error messages or commits, and never print it. On a failed
   post, report the HTTP status only.
3. **Never post to my employer's Teams tenant.** Until I give a personal webhook, the
   default is **dry run**: write the Adaptive Card payload to `reports/` and do not post.
   Posting must be switched on explicitly; a missing or unset webhook always means dry
   run, never an error that tempts a workaround.
4. **Synthetic data only.** Tests build their own small synthetic clients in a temp
   folder. Never copy client data into this repo. Never edit a client's data to test a
   check (e.g. a row-count drop); do that with synthetic fixtures.
5. **Reports are not committed** (`reports/` is gitignored): they can contain client figures.
6. **Log every correction** in `docs/DECISIONS.md`: what the agent did, what was wrong,
   what I changed.
7. **Ask me when a rule is unclear** (thresholds, what counts as fresh, who gets the
   note). State the options and ask. Don't guess and move on.
8. **Small changes.** One module, check or fix at a time, each with its tests, then stop
   for a checkpoint. Don't refactor beyond what was asked.
9. **Explain the code you write:** what it does and why, especially any threshold or
   time zone logic.
10. Don't commit unless I ask.

## Stack

- Python 3.14, venv at `.venv` on D:
- `duckdb` (read client warehouses), `requests` (Teams), `tzdata` (time zones on Windows)
- Config in TOML (`tomllib`, standard library)
- State in `state/history.duckdb` (gitignored): previous row counts and the date of the
  last note sent
- `pytest`; gitleaks pre-commit hook

### Environment

Windows, PowerShell. My C: drive is nearly full: install everything into `.venv` on D:.
Activate the venv with:

```powershell
.\.venv\Scripts\Activate.ps1
```

Use PowerShell syntax in commands and instructions you give me (no `&&`, no `export`).
