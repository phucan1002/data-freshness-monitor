"""Post the Adaptive Card to a Teams Workflows webhook.

The webhook URL is a secret (CLAUDE.md rule 2). It is read from the environment variable
TEAMS_WEBHOOK_URL (or the gitignored .env) and is never printed, logged or written
anywhere. Errors from `requests` include the URL in their text, so they are reported by
type only, and a refused post by its HTTP status code only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import requests

ENV_VAR = "TEAMS_WEBHOOK_URL"
TIMEOUT_SECONDS = 15
RETRIES = 1                     # one retry after a timeout, a connection error, 429 or 5xx


@dataclass(frozen=True)
class SendResult:
    ok: bool
    message: str                # safe to print: never contains the URL


def webhook_url(env_file: Path | None = None) -> str | None:
    """TEAMS_WEBHOOK_URL from the environment, else from a .env file (KEY=VALUE lines)."""
    url = os.environ.get(ENV_VAR, "").strip()
    if url:
        return url
    if env_file is not None and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == ENV_VAR and value.strip().strip('"').strip("'"):
                return value.strip().strip('"').strip("'")
    return None


def post_card(url: str, payload: dict, *, timeout: float = TIMEOUT_SECONDS,
              retries: int = RETRIES, session: requests.Session | None = None) -> SendResult:
    """POST the payload as JSON. 2xx is success (Workflows answers 202 Accepted).
    A 4xx is not retried: the URL or payload is wrong and retrying won't fix it."""
    http = session or requests.Session()
    attempts = retries + 1
    last = "not attempted"
    for attempt in range(1, attempts + 1):
        try:
            response = http.post(url, json=payload, timeout=timeout)
        except requests.Timeout:
            last = f"timed out after {timeout:g} s"
        except requests.RequestException as error:
            last = f"connection failed ({type(error).__name__})"
        else:
            if 200 <= response.status_code < 300:
                return SendResult(True, f"posted (HTTP {response.status_code})")
            last = f"refused with HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                break
    tries = "1 attempt" if attempt == 1 else f"{attempt} attempts"
    return SendResult(False, f"Teams post failed: {last} ({tries}).")
