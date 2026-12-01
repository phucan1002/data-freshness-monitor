"""The morning command:

    python -m freshness_monitor run [--config config/clients.toml] [--send]

Runs every client, saves the state atomically, writes the note and the Teams card to
reports/, and posts the card only with BOTH --send and TEAMS_WEBHOOK_URL (otherwise a
dry run, said in one line). With --send it posts at most once per Melbourne date and not
before 07:00 Melbourne, so the scheduler's extra and missed-start runs never post twice
or early.

Exit codes, so the scheduler can tell them apart:
    0  every client OK (or a first check, nothing to compare yet)
    1  something needs attention
    2  error: a check could not be done, the config or state is unusable, or the post failed
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, time
from pathlib import Path

from freshness_monitor.checks import ATTENTION, ERROR, MELBOURNE, melbourne
from freshness_monitor.config import ConfigError, load_config
from freshness_monitor.report import VERDICT, check_first, render_card, write_outputs
from freshness_monitor.runner import client_status, run_checks
from freshness_monitor.state import StateError, load_state, save_state
from freshness_monitor.teams import ENV_VAR, post_card, webhook_url

REPO = Path(__file__).resolve().parents[1]
SEND_FROM = time(7, 0)          # Melbourne local time

EXIT_OK, EXIT_ATTENTION, EXIT_ERROR = 0, 1, 2


def _exit_code(results) -> int:
    statuses = {client_status(results, r.client_id) for r in results}
    if ERROR in statuses:
        return EXIT_ERROR
    if ATTENTION in statuses:
        return EXIT_ATTENTION
    return EXIT_OK


def _send_decision(send: bool, url: str | None, state: dict, now: datetime) -> str | None:
    """None if the card should be posted now, else the one-line reason it is not."""
    if not send:
        return "Dry run: not posted (no --send)."
    if not url:
        return f"Dry run: not posted (--send given, but {ENV_VAR} is not set)."
    local = now.astimezone(MELBOURNE)
    sent = state.get("sent", {})
    if sent.get("date") == local.date().isoformat():
        return (f"Not posted: today's note ({local.date().isoformat()}, Melbourne) was already "
                f"sent at {melbourne(datetime.fromisoformat(sent['at']))}.")
    if local.time() < SEND_FROM:
        return (f"Not posted: it is {local:%H:%M} in Melbourne; the note is sent from "
                f"{SEND_FROM:%H:%M}.")
    return None


def run(args: argparse.Namespace) -> int:
    now = datetime.fromisoformat(args.now).astimezone(UTC) if args.now else datetime.now(UTC)
    try:
        config = load_config(args.config)
        state = load_state(args.state)
    except (ConfigError, StateError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return EXIT_ERROR

    results, new_state = run_checks(config, state, now)
    note, card_path = write_outputs(args.reports, results, config, now)

    print(f"Morning data check · {melbourne(now)}")
    for client in config.clients:
        print(f"  {client.name}: {VERDICT[client_status(results, client.id)]}")
    items = check_first(results, config)
    if items:
        print(f"  Check first: {items[0].client_name} · {items[0].detail.subject}")
    print(f"Note: {_shown(note)}   Teams card: {_shown(card_path)}")

    code = _exit_code(results)
    url = webhook_url(args.env_file) if args.send else None
    reason = _send_decision(args.send, url, state, now)
    if reason:
        print(reason)
    else:
        result = post_card(url, render_card(results, config, now))
        print(f"Teams: {result.message}" if result.ok else result.message)
        if result.ok:
            new_state["sent"] = {"date": now.astimezone(MELBOURNE).date().isoformat(),
                                 "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
        else:
            code = EXIT_ERROR
    save_state(args.state, new_state)
    print(f"Exit code {code}: " + {EXIT_OK: "all OK", EXIT_ATTENTION: "something needs attention",
                                   EXIT_ERROR: "error"}[code])
    return code


def _shown(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO).as_posix()
    except ValueError:
        return path.as_posix()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m freshness_monitor")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="check every client, write the note and card, optionally post")
    r.add_argument("--config", type=Path, default=REPO / "config" / "clients.toml")
    r.add_argument("--send", action="store_true",
                   help=f"post the card to Teams (also needs {ENV_VAR}); otherwise a dry run")
    r.add_argument("--state", type=Path, default=REPO / "state" / "baselines.json", help=argparse.SUPPRESS)
    r.add_argument("--reports", type=Path, default=REPO / "reports", help=argparse.SUPPRESS)
    r.add_argument("--env-file", type=Path, default=REPO / ".env", help=argparse.SUPPRESS)
    r.add_argument("--now", help=argparse.SUPPRESS)   # ISO time with offset, for tests
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
