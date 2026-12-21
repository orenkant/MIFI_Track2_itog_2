import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "release_check", Path(__file__).parents[1] / "scripts" / "release_check.py"
)
release_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_check)


class FakeApi(BaseHTTPRequestHandler):
    """Gateway-заглушка: canary отвечает 500 на каждый второй predict."""

    calls = 0

    def log_message(self, *args):
        pass

    def reply(self, code, body=b"{}"):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        track = self.headers.get("x-canary")
        revision = "new" if track == "always" else "old"
        self.reply(200, json.dumps({"revision": revision}).encode())

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("x-canary") == "always":
            FakeApi.calls += 1
            self.reply(500 if FakeApi.calls % 2 else 200)
        else:
            self.reply(200)


@pytest.fixture(scope="module")
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_p95():
    assert release_check.p95(list(range(1, 101))) == 96
    assert release_check.p95([5]) == 5


def test_measure_stable(base_url):
    err, lat = release_check.measure(base_url, "", "never", 20, 2)
    assert err == 0
    assert lat > 0


def test_measure_canary_errors(base_url):
    err, _ = release_check.measure(base_url, "", "always", 20, 1)
    assert err == pytest.approx(0.5)


def test_wait_ready_revision(base_url):
    ok, seen = release_check.wait_ready(base_url, "always", "new", timeout=5)
    assert ok and seen == "new"
    ok, seen = release_check.wait_ready(base_url, None, "new", timeout=1)
    assert not ok and seen == "old"
