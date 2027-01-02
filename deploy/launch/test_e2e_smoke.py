"""Unit tests for e2e_smoke's step runner, table and exit code, against a local stub server.

Run: python -m pytest deploy/launch/test_e2e_smoke.py -q
"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("e2e_smoke", Path(__file__).with_name("e2e_smoke.py"))
smoke = importlib.util.module_from_spec(_SPEC)
sys.modules["e2e_smoke"] = smoke
_SPEC.loader.exec_module(smoke)


class _Stub(BaseHTTPRequestHandler):
    # Class attributes, set per test through the fixture.
    ready_status = 200
    hide_docs = True
    cors_star = False

    def log_message(self, *args):  # keep pytest output clean
        pass

    def _send(self, code: int, body: dict | str, ctype: str = "application/json", extra: dict | None = None):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        rid = self.headers.get("X-Request-ID")
        if rid:
            self.send_header("X-Request-ID", rid)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            self._send(200, {"status": "ok", "service": "stub", "version": "9.9.9"})
        elif path == "/ready":
            ok = self.ready_status == 200
            self._send(self.ready_status, {"status": "ok" if ok else "unavailable",
                                            "checks": {"database": "ok" if ok else "unavailable"}})
        elif path in ("/docs", "/redoc", "/openapi.json", "/api/v1/openapi.json"):
            self._send(404, {"detail": "Not Found"}) if self.hide_docs else self._send(200, {"openapi": "3.1.0"})
        elif path == "/metrics":
            self._send(404, {"detail": "Not Found"})
        elif path == "/campaigns":
            self._send(401, {"detail": "Invalid or expired token"})
        elif path == "/":
            self._send(200, "<!doctype html><html><body>web</body></html>", ctype="text/html; charset=utf-8")
        else:
            self._send(404, {"detail": "Not Found"})

    def do_OPTIONS(self):
        if self.cors_star:
            self._send(200, "OK", ctype="text/plain", extra={"Access-Control-Allow-Origin": "*"})
        else:
            self._send(400, "Disallowed CORS origin", ctype="text/plain")


@pytest.fixture
def stub():
    class Handler(_Stub):
        pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Handler, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _statuses(runner):
    return {r.name: r.status for r in runner.results}


def test_healthy_staging_passes_and_exits_zero(stub, capsys):
    _, base = stub
    code = smoke.main(["--backend", base, "--web", base])
    out = capsys.readouterr().out
    assert code == 0
    assert "backend: GET /health" in out and "PASS" in out
    assert "-> OK" in out


def test_ready_503_fails_and_exits_one(stub, capsys):
    handler, base = stub
    handler.ready_status = 503
    assert smoke.main(["--backend", base]) == 1
    out = capsys.readouterr().out
    assert "database=unavailable" in out
    assert "-> FAILED" in out


def test_production_checks_docs_hidden(stub):
    handler, base = stub
    runner = smoke.run(smoke.parse_args(["--backend", base, "--stage", "production"]))
    s = _statuses(runner)
    assert s["prod: /docs hidden"] == smoke.PASS
    assert s["prod: /metrics refused without token"] == smoke.PASS
    assert not runner.failed

    handler.hide_docs = False
    runner = smoke.run(smoke.parse_args(["--backend", base, "--stage", "production"]))
    assert _statuses(runner)["prod: /openapi.json hidden"] == smoke.FAIL
    assert runner.failed


def test_cors_wildcard_is_a_failure(stub):
    handler, base = stub
    handler.cors_star = True
    runner = smoke.run(smoke.parse_args(["--backend", base]))
    assert _statuses(runner)["cors: foreign origin refused"] == smoke.FAIL


def test_unreachable_backend_fails_without_crashing(capsys):
    # Port 9 on loopback: nothing listens, connection refused (retried once).
    assert smoke.main(["--backend", "http://127.0.0.1:9"]) == 1
    assert "connection failed" in capsys.readouterr().out


def test_non_required_failure_is_a_warning_not_an_exit_code():
    runner = smoke.Runner()
    runner.step("optional", lambda: (_ for _ in ()).throw(smoke.StepFailed("nope")), required=False)
    runner.step("required", lambda: "fine")
    assert [r.status for r in runner.results] == [smoke.WARN, smoke.PASS]
    assert not runner.failed
    assert "1 passed, 0 failed, 1 warned" in runner.table()


def test_unexpected_exception_is_a_failure():
    runner = smoke.Runner()
    runner.step("boom", lambda: 1 / 0)
    assert runner.results[0].status == smoke.FAIL
    assert "ZeroDivisionError" in runner.results[0].detail


def test_secrets_are_redacted_from_details():
    smoke.register_secret("super-secret-token-value")
    runner = smoke.Runner()
    runner.step("leak", lambda: (_ for _ in ()).throw(smoke.StepFailed("got super-secret-token-value back")))
    assert "super-secret-token-value" not in runner.table()
    assert "[redacted]" in runner.results[0].detail


def test_password_env_missing_fails_sign_in(stub, monkeypatch, capsys):
    _, base = stub
    monkeypatch.delenv("SMOKE_TEST_PW", raising=False)
    code = smoke.main([
        "--backend", base, "--firebase-api-key", "AIzaFakeKey123",
        "--test-email", "smoke@example.com", "--test-password-env", "SMOKE_TEST_PW",
    ])
    out = capsys.readouterr().out
    assert code == 1
    assert "SMOKE_TEST_PW is empty or unset" in out
    assert "AIzaFakeKey123" not in out


def test_firebase_args_must_come_together():
    with pytest.raises(SystemExit):
        smoke.parse_args(["--backend", "http://x", "--firebase-api-key", "k"])


def test_json_out(stub, tmp_path):
    _, base = stub
    path = tmp_path / "smoke.json"
    assert smoke.main(["--backend", base, "--json-out", str(path)]) == 0
    data = json.loads(path.read_text())
    assert data["ok"] is True and data["stage"] == "staging"
    assert any(s["name"] == "backend: GET /ready" and s["status"] == "pass" for s in data["steps"])


def test_ai_call_refused_in_production():
    with pytest.raises(SystemExit):
        smoke.parse_args(["--backend", "http://x", "--stage", "production", "--ai-call"])
