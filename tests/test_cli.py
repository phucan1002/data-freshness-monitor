"""The morning command end to end on a synthetic demo client in a temp folder: dry run
unless --send AND the URL, once per Melbourne date, not before 07:00, exit codes, and the
URL never printed or written. Teams is always the local fake server."""

import json
from datetime import datetime, timedelta

import pytest

from fake_teams import FakeTeams
from freshness_monitor import demo
from freshness_monitor.__main__ import main
from freshness_monitor.teams import ENV_VAR

MORNING = "2026-12-01T07:30:00+11:00"          # 07:30 Melbourne (AEDT)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    paths = demo.DemoPaths(tmp_path / "demo")
    demo.write_config(paths)

    class Env:
        def build(self, when=MORNING, **variant):
            demo.build(paths, datetime.fromisoformat(when), **variant)

        def run(self, *extra, when=MORNING):
            return main(["run", "--config", str(paths.config), "--state", str(tmp_path / "state.json"),
                         "--reports", str(tmp_path / "reports"), "--env-file", str(tmp_path / "no.env"),
                         "--now", when, *extra])

        state_file = tmp_path / "state.json"
        reports = tmp_path / "reports"
        demo_paths = paths

    e = Env()
    e.build()
    return e


def everything_written(env):
    files = [env.state_file, *env.reports.iterdir()]
    return "".join(f.read_text(encoding="utf-8") for f in files)


# --- dry run --------------------------------------------------------------------------

def test_without_send_is_a_dry_run(env, capsys):
    code = env.run()
    out = capsys.readouterr().out
    assert "Dry run: not posted (no --send)." in out
    assert code == 0                                   # first check: nothing to compare yet
    assert (env.reports / "2026-12-01.md").exists() and (env.reports / "2026-12-01.teams.json").exists()
    assert json.loads(env.state_file.read_text(encoding="utf-8"))["clients"]["demo"]["tables"]


def test_send_without_url_is_a_dry_run(env, capsys):
    env.run("--send")
    assert f"Dry run: not posted (--send given, but {ENV_VAR} is not set)." in capsys.readouterr().out


def test_url_without_send_is_a_dry_run(env, capsys, monkeypatch):
    with FakeTeams([202]) as teams:
        monkeypatch.setenv(ENV_VAR, teams.url)
        env.run()
    assert teams.received == []
    assert "Dry run: not posted (no --send)." in capsys.readouterr().out


# --- sending, once per Melbourne date -------------------------------------------------

def test_send_posts_once_per_melbourne_date(env, capsys, monkeypatch):
    with FakeTeams([202]) as teams:
        monkeypatch.setenv(ENV_VAR, teams.url)
        env.run("--send")
        assert "Teams: posted (HTTP 202)" in capsys.readouterr().out
        sent = json.loads(env.state_file.read_text(encoding="utf-8"))["sent"]
        assert sent == {"date": "2026-12-01", "at": "2026-11-30T20:30:00Z"}

        # A missed-start rerun the same Melbourne morning: not posted again.
        env.run("--send", when="2026-12-01T09:15:00+11:00")
        out = capsys.readouterr().out
        assert "Not posted: today's note (2026-12-01, Melbourne) was already sent at " \
               "Tue 01 Dec 2026 07:30 AEDT." in out

        # Next Melbourne day: posted again.
        env.build(when="2026-12-02T07:30:00+11:00")
        env.run("--send", when="2026-12-02T07:30:00+11:00")
    assert len(teams.received) == 2
    assert teams.received[0]["attachments"][0]["content"]["type"] == "AdaptiveCard"


def test_not_posted_before_7_melbourne(env, capsys, monkeypatch):
    # 03:00 on the laptop (UTC+7) in winter = 06:00 AEST: too early; the 04:00 run posts.
    with FakeTeams([202]) as teams:
        monkeypatch.setenv(ENV_VAR, teams.url)
        env.build(when="2026-07-01T06:00:00+10:00")
        env.run("--send", when="2026-07-01T06:00:00+10:00")
        assert "Not posted: it is 06:00 in Melbourne; the note is sent from 07:00." in capsys.readouterr().out
        env.run("--send", when="2026-07-01T07:00:00+10:00")
    assert len(teams.received) == 1


def test_failed_post_is_exit_2_and_is_retried_next_run(env, capsys, monkeypatch):
    with FakeTeams([500]) as teams:
        monkeypatch.setenv(ENV_VAR, teams.url)
        assert env.run("--send") == 2
        assert "Teams post failed: refused with HTTP 500 (2 attempts)." in capsys.readouterr().out
        assert "sent" not in json.loads(env.state_file.read_text(encoding="utf-8"))
        teams.statuses = [202]
        env.run("--send", when="2026-12-01T08:00:00+11:00")
    assert "Teams: posted (HTTP 202)" in capsys.readouterr().out


def test_url_is_never_printed_or_written(env, capsys, monkeypatch):
    with FakeTeams([500]) as teams:
        monkeypatch.setenv(ENV_VAR, teams.url)
        env.run("--send")
        teams.statuses = [202]
        env.run("--send")
    captured = capsys.readouterr()
    for text in (captured.out, captured.err, everything_written(env)):
        assert "SECRET" not in text and "workflows" not in text


# --- exit codes -----------------------------------------------------------------------

def test_exit_codes(env):
    assert env.run() == 0                                      # first check
    assert env.run(when="2026-12-01T08:00:00+11:00") == 0      # all OK
    env.build(when="2026-12-01T09:00:00+11:00", exports_age=timedelta(days=3))
    assert env.run(when="2026-12-01T09:00:00+11:00") == 1      # stale exports
    (env.demo_paths.client / "warehouse.duckdb").unlink()
    assert env.run(when="2026-12-01T09:00:00+11:00") == 2      # warehouse missing


def test_bad_config_is_exit_2(tmp_path, capsys):
    bad = tmp_path / "clients.toml"
    bad.write_text("[[client]]\nid = 1\n", encoding="utf-8")
    assert main(["run", "--config", str(bad), "--state", str(tmp_path / "s.json"),
                 "--reports", str(tmp_path / "r")]) == 2
    assert capsys.readouterr().err.startswith("Error: ")


def test_unusable_state_is_exit_2_and_left_unchanged(env, capsys):
    env.state_file.write_text("{broken", encoding="utf-8")
    assert env.run() == 2
    assert env.state_file.read_text(encoding="utf-8") == "{broken"
    assert "left unchanged" in capsys.readouterr().err
