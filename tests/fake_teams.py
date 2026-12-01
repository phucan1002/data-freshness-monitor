"""A local fake Teams webhook (127.0.0.1 only). Never real Teams."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeTeams:
    """Answers with the given status codes in order (the last one repeats), optionally
    after a delay, and records every JSON body it receives."""

    def __init__(self, statuses=(202,), delay: float = 0.0):
        self.statuses = list(statuses)
        self.delay = delay
        self.received: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                fake.received.append(json.loads(body))
                if fake.delay:
                    time.sleep(fake.delay)
                status = fake.statuses.pop(0) if len(fake.statuses) > 1 else fake.statuses[0]
                self.send_response(status)
                self.end_headers()

            def log_message(self, *args):    # keep test output quiet
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        # Secret-looking parts, so tests can prove the URL never leaks.
        port = self.server.server_address[1]
        return f"http://127.0.0.1:{port}/workflows/SECRET-TOKEN-abc123/run?sig=SECRET-SIG-xyz"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
