"""Teams sender against a local fake server: success, retry, no retry on 4xx, timeout,
connection failure, and the URL never in any message."""

import socket

import pytest

from fake_teams import FakeTeams
from freshness_monitor.teams import ENV_VAR, post_card, webhook_url

CARD = {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                            "content": {"type": "AdaptiveCard", "body": []}}]}


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")


def no_secret(text):
    assert "SECRET" not in text and "127.0.0.1" not in text and "workflows" not in text


def test_accepted_post_sends_the_card():
    with FakeTeams([202]) as teams:
        result = post_card(teams.url, CARD)
    assert result.ok and result.message == "posted (HTTP 202)"
    assert teams.received == [CARD]


def test_server_error_is_retried_once():
    with FakeTeams([500, 202]) as teams:
        result = post_card(teams.url, CARD)
    assert result.ok and len(teams.received) == 2


def test_two_server_errors_fail_with_the_status_code_only():
    with FakeTeams([500, 503]) as teams:
        result = post_card(teams.url, CARD)
    assert not result.ok
    assert result.message == "Teams post failed: refused with HTTP 503 (2 attempts)."
    no_secret(result.message)


def test_too_many_requests_is_retried():
    with FakeTeams([429, 202]) as teams:
        assert post_card(teams.url, CARD).ok and len(teams.received) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_client_errors_are_not_retried(status):
    with FakeTeams([status]) as teams:
        result = post_card(teams.url, CARD)
    assert not result.ok and len(teams.received) == 1
    assert result.message == f"Teams post failed: refused with HTTP {status} (1 attempt)."


def test_timeout_is_retried_then_reported():
    with FakeTeams([202], delay=1.0) as teams:
        result = post_card(teams.url, CARD, timeout=0.2)
    assert not result.ok and len(teams.received) == 2
    assert result.message == "Teams post failed: timed out after 0.2 s (2 attempts)."


def test_connection_failure_never_shows_the_url():
    with socket.socket() as s:                       # a port with nothing listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/workflows/SECRET-TOKEN-abc123/run?sig=SECRET-SIG-xyz"
    result = post_card(url, CARD, timeout=2)
    assert not result.ok
    # Windows retries a refused connection until the timeout (ConnectTimeout); Linux
    # refuses at once (ConnectionError). Either way: a failure, and no URL.
    assert result.message in ("Teams post failed: connection failed (ConnectionError) (2 attempts).",
                              "Teams post failed: timed out after 2 s (2 attempts).")
    no_secret(result.message)


def test_error_text_with_the_url_is_not_repeated():
    # requests puts the full URL into its exception text; only the type may be reported.
    import requests

    class Session:
        def post(self, url, **kwargs):
            raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    url = "https://example.invalid/workflows/SECRET-TOKEN-abc123?sig=SECRET-SIG-xyz"
    result = post_card(url, CARD, session=Session())
    assert result.message == "Teams post failed: connection failed (ConnectionError) (2 attempts)."
    assert "SECRET" not in result.message and "example.invalid" not in result.message


def test_default_timeout_and_retries():
    import inspect
    sig = inspect.signature(post_card)
    assert sig.parameters["timeout"].default == 15 and sig.parameters["retries"].default == 1


# --- where the URL comes from ---------------------------------------------------------

def test_url_from_environment_first(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(f"{ENV_VAR}=https://from-file.invalid/x\n", encoding="utf-8")
    monkeypatch.setenv(ENV_VAR, "https://from-env.invalid/x")
    assert webhook_url(env) == "https://from-env.invalid/x"


def test_url_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    env = tmp_path / ".env"
    env.write_text(f'# comment\nOTHER=1\n{ENV_VAR}="https://from-file.invalid/x"\n', encoding="utf-8")
    assert webhook_url(env) == "https://from-file.invalid/x"


@pytest.mark.parametrize("content", [None, "", f"{ENV_VAR}=\n", "OTHER=1\n"])
def test_no_url(tmp_path, monkeypatch, content):
    monkeypatch.delenv(ENV_VAR, raising=False)
    env = tmp_path / ".env"
    if content is not None:
        env.write_text(content, encoding="utf-8")
    assert webhook_url(env) is None
