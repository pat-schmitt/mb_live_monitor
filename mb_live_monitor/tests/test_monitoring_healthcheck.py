"""Tests for the health check ping with a local HTTP server."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mb_live_monitor.monitoring.healthcheck import ping


class _Handler(BaseHTTPRequestHandler):
    received: list[tuple[str, str, bytes]] = []
    status = 200

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        _Handler.received.append((self.command, self.path, body))
        self.send_response(_Handler.status)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")

    do_GET = _answer
    do_POST = _answer

    def log_message(self, *args):  # silence the server
        pass


@pytest.fixture
def server():
    _Handler.received = []
    _Handler.status = 200
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/ping/secret-uuid"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_ping_ok_and_fail(server):
    assert ping(server) is True
    assert ping(server, ok=False, message="run:x failed: boom") is True
    assert _Handler.received == [
        ("GET", "/ping/secret-uuid", b""),
        ("POST", "/ping/secret-uuid/fail", b"run:x failed: boom"),
    ]
    # a trailing slash does not double up
    assert ping(server + "/", ok=False) is True
    assert _Handler.received[-1][1] == "/ping/secret-uuid/fail"
    assert _Handler.received[-1][2] == b"run failed"


def test_ping_long_message_is_truncated(server):
    assert ping(server, ok=False, message="x" * 50_000)
    assert len(_Handler.received[-1][2]) == 10_000


def test_ping_failures_never_raise(server, caplog):
    _Handler.status = 500
    assert ping(server) is False
    assert "answered 500" in caplog.text
    # the secret path is not logged
    assert "secret-uuid" not in caplog.text
    assert ping("http://127.0.0.1:9/nothing-listens", timeout=1) is False
    assert ping("file:///etc/hosts") is False
    assert ping("not a url") is False
    assert ping("") is False
