#!/usr/bin/env python3
"""End-to-end smoke test for a deployed Sangam stack. Standard library only (Python 3.11+).

Run by the launch script before and after a production deploy:

    python deploy/launch/e2e_smoke.py --backend https://api.example.com \\
        [--call-engine URL] [--web URL] [--stage staging|production] \\
        [--firebase-api-key KEY --test-email E --test-password-env VAR] \\
        [--json-out PATH] [--ai-call]

The test password is read from the environment variable named by
--test-password-env, never from argv. Tokens, passwords, the Firebase API key
and the business's metering key are never printed or written to --json-out.

Every check is a named step with pass / fail / warn / skip and its latency.
The exit code is 1 when any required step fails, else 0. A "warn" is a
non-required step that failed.

What it never does: start a live campaign, place a call, call a paid /ai/
route in production, or touch /campaigns/tick. See _signed_in_steps for how
the simulation campaign is kept off Samvaad.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

TIMEOUT_S = 30.0
FIREBASE_SIGN_IN_URL = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
# A foreign origin for the CORS check. .invalid can never resolve (RFC 2606).
FOREIGN_ORIGIN = "https://e2e-smoke.invalid"
SIM_POLL_INTERVAL_S = 2.0
SIM_POLL_TIMEOUT_S = 60.0

PASS, FAIL, WARN, SKIP = "pass", "fail", "warn", "skip"


# ---------------------------------------------------------------------------
# Secrets: everything registered here is scrubbed from every printed line.
# ---------------------------------------------------------------------------

_SECRETS: set[str] = set()


def register_secret(value: str | None) -> None:
    if value and len(value) >= 4:
        _SECRETS.add(value)


def redact(text: str) -> str:
    for secret in sorted(_SECRETS, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")
    return text


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8") or "null")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StepFailed(f"HTTP {self.status}: response is not JSON") from exc


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # urllib hook: do not follow redirects
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
_IDEMPOTENT = {"GET", "HEAD", "OPTIONS"}


def _is_connection_error(exc: BaseException) -> bool:
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, (ConnectionError, socket.timeout, TimeoutError, OSError)) and not isinstance(
        exc, urllib.error.HTTPError
    )


def _not_delivered(exc: BaseException) -> bool:
    """True when the request certainly never reached the server, so a retry cannot duplicate it."""
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, (ConnectionRefusedError, socket.gaierror))


def http(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    timeout: float = TIMEOUT_S,
) -> Response:
    """One HTTP request. Non-2xx comes back as a Response, not an exception.

    One retry on a connection error (Cloud Run cold starts): any for GET, HEAD
    and OPTIONS; for other methods only when the request was never delivered.
    Redirects are not followed, so a 3xx is reported as-is.
    """
    data = None
    hdrs = {"User-Agent": "sangam-e2e-smoke/1", "Accept": "application/json, text/html;q=0.9, */*;q=0.5"}
    hdrs.update(headers or {})
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    attempts = 2
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
        except urllib.error.HTTPError as exc:
            body = exc.read() if exc.fp is not None else b""
            return Response(exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, body)
        except (urllib.error.URLError, OSError) as exc:
            retryable = _is_connection_error(exc) and (method in _IDEMPOTENT or _not_delivered(exc))
            if attempt + 1 < attempts and retryable:
                time.sleep(2.0)
                continue
            reason = getattr(exc, "reason", exc)
            # The URL can carry an API key; name only the host.
            host = urllib.parse.urlsplit(url).netloc
            raise StepFailed(f"{method} {host}: connection failed ({type(reason).__name__}: {reason})") from exc
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# Step runner
# ---------------------------------------------------------------------------

class StepFailed(Exception):
    pass


class StepSkipped(Exception):
    pass


@dataclass
class StepResult:
    name: str
    status: str
    latency_ms: float
    detail: str = ""
    required: bool = True


@dataclass
class Runner:
    results: list[StepResult] = field(default_factory=list)
    out: Callable[[str], None] = print

    def step(self, name: str, fn: Callable[[], str | None], *, required: bool = True) -> StepResult:
        start = time.perf_counter()
        try:
            detail = fn() or ""
            status = PASS
        except StepSkipped as exc:
            detail, status = str(exc), SKIP
        except StepFailed as exc:
            detail, status = str(exc), FAIL if required else WARN
        except Exception as exc:  # noqa: BLE001 - a surprise in a step is a failure, never a crash
            detail, status = f"{type(exc).__name__}: {exc}", FAIL if required else WARN
        latency = (time.perf_counter() - start) * 1000
        result = StepResult(name, status, round(latency, 1), redact(detail)[:300], required)
        self.results.append(result)
        return result

    def skip(self, name: str, why: str, *, required: bool = True) -> StepResult:
        result = StepResult(name, SKIP, 0.0, why, required)
        self.results.append(result)
        return result

    @property
    def failed(self) -> bool:
        return any(r.status == FAIL for r in self.results)

    def table(self) -> str:
        headers = ("STEP", "RESULT", "MS", "DETAIL")
        rows = [(r.name, r.status.upper(), f"{r.latency_ms:.0f}", r.detail) for r in self.results]
        widths = [max(len(h), *(len(row[i]) for row in rows)) if rows else len(h) for i, h in enumerate(headers[:3])]
        lines = [
            f"{headers[0]:<{widths[0]}}  {headers[1]:<{widths[1]}}  {headers[2]:>{widths[2]}}  {headers[3]}",
            f"{'-' * widths[0]}  {'-' * widths[1]}  {'-' * widths[2]}  {'-' * 6}",
        ]
        for name, status, ms, detail in rows:
            lines.append(f"{name:<{widths[0]}}  {status:<{widths[1]}}  {ms:>{widths[2]}}  {detail}")
        counts = {s: sum(1 for r in self.results if r.status == s) for s in (PASS, FAIL, WARN, SKIP)}
        lines.append("")
        lines.append(
            f"{counts[PASS]} passed, {counts[FAIL]} failed, {counts[WARN]} warned, {counts[SKIP]} skipped"
            f" -> {'FAILED' if self.failed else 'OK'}"
        )
        return "\n".join(lines)

    def report(self) -> dict[str, Any]:
        return {"ok": not self.failed, "steps": [asdict(r) for r in self.results]}


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def _url(base: str, path: str) -> str:
    return base.rstrip("/") + path


def _expect(resp: Response, *codes: int, what: str) -> None:
    if resp.status not in codes:
        raise StepFailed(f"{what}: HTTP {resp.status}, expected {'/'.join(map(str, codes))}")


def _backend_steps(r: Runner, backend: str, stage: str, web: str | None) -> None:
    def health() -> str:
        # app/main.py: GET /health -> {"status": "ok", "service", "version", "timestamp"}
        resp = http("GET", _url(backend, "/health"))
        _expect(resp, 200, what="/health")
        body = resp.json()
        if not isinstance(body, dict) or body.get("status") != "ok":
            raise StepFailed("/health: status is not ok")
        return f"version {body.get('version', '?')}"

    def ready() -> str:
        # app/core/health.py collect_readiness: 200 {"status": "ok", "checks": {...}} or 503.
        resp = http("GET", _url(backend, "/ready"))
        body = resp.json() if resp.body else {}
        checks = body.get("checks", {}) if isinstance(body, dict) else {}
        summary = ", ".join(f"{k}={v}" for k, v in sorted(checks.items())) or "no checks"
        if resp.status != 200 or body.get("status") != "ok":
            raise StepFailed(f"/ready HTTP {resp.status}: {summary}")
        return summary

    r.step("backend: GET /health", health)
    r.step("backend: GET /ready", ready)

    if stage == "production":
        # app/main.py builds FastAPI with docs_url/redoc_url/openapi_url=None when
        # ENVIRONMENT=production, so each must be a 404. /api/v1/* is rewritten to /*
        # by ApiV1AliasMiddleware, so the alias is checked too.
        for path in ("/docs", "/redoc", "/openapi.json", "/api/v1/openapi.json"):
            def hidden(path: str = path) -> str:
                resp = http("GET", _url(backend, path))
                _expect(resp, 404, what=path)
                return "404"
            r.step(f"prod: {path} hidden", hidden)

        def metrics_refused() -> str:
            # app/main.py /metrics: production answers 404 without METRICS_TOKEN as a bearer.
            resp = http("GET", _url(backend, "/metrics"))
            if resp.status in (401, 403, 404):
                return f"HTTP {resp.status}"
            raise StepFailed(f"/metrics without a token answered HTTP {resp.status}")
        r.step("prod: /metrics refused without token", metrics_refused)

        def metrics_bad_token() -> str:
            resp = http("GET", _url(backend, "/metrics"), headers={"Authorization": "Bearer e2e-smoke-wrong-token"})
            if resp.status in (401, 403, 404):
                return f"HTTP {resp.status}"
            raise StepFailed(f"/metrics with a wrong token answered HTTP {resp.status}")
        r.step("prod: /metrics refused with wrong token", metrics_bad_token)
    else:
        r.skip("prod: docs/openapi/metrics hidden", f"stage is {stage}; docs are served outside production")

    def request_id() -> str:
        # app/core/middleware.py RequestIDMiddleware echoes X-Request-ID (or mints one).
        sent = f"e2e-smoke-{uuid.uuid4()}"
        resp = http("GET", _url(backend, "/health"), headers={"X-Request-ID": sent})
        got = resp.header("x-request-id")
        if got != sent:
            raise StepFailed("X-Request-ID was not echoed back")
        return "echoed"
    r.step("headers: X-Request-ID echoed", request_id)

    def cors_foreign() -> str:
        # app/main.py CORSMiddleware with allow_origins=ALLOW_ORIGINS and credentials on.
        # A foreign origin must not be granted; "*" with credentials would let any
        # site read signed-in responses.
        resp = http(
            "OPTIONS",
            _url(backend, "/campaigns"),
            headers={
                "Origin": FOREIGN_ORIGIN,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        acao = resp.header("access-control-allow-origin")
        if acao in (FOREIGN_ORIGIN, "*"):
            raise StepFailed(f"foreign origin granted (Access-Control-Allow-Origin: {acao})")
        return f"HTTP {resp.status}, not granted"
    r.step("cors: foreign origin refused", cors_foreign)

    if web:
        def cors_web() -> str:
            parts = urllib.parse.urlsplit(web)
            origin = f"{parts.scheme}://{parts.netloc}"
            resp = http(
                "OPTIONS",
                _url(backend, "/campaigns"),
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "authorization",
                },
            )
            acao = resp.header("access-control-allow-origin")
            if acao != origin:
                raise StepFailed(
                    f"web origin not in ALLOW_ORIGINS (HTTP {resp.status}); fine only if the web app proxies /api"
                )
            return "granted"
        # Not required: the web app may reach the API same-origin through a proxy.
        r.step("cors: web origin allowed", cors_web, required=False)

    def auth_enforced() -> str:
        # get_current_actor (app/api/dependencies.py) answers 401 without a bearer token.
        resp = http("GET", _url(backend, "/campaigns"))
        _expect(resp, 401, what="GET /campaigns without a token")
        return "401"
    r.step("auth: /campaigns needs a token", auth_enforced)


def firebase_sign_in(api_key: str, email: str, password: str) -> str:
    """Firebase Auth REST: email/password -> ID token. Never logs the key, email or password."""
    url = f"{FIREBASE_SIGN_IN_URL}?key={urllib.parse.quote(api_key, safe='')}"
    resp = http("POST", url, json_body={"email": email, "password": password, "returnSecureToken": True})
    body = resp.json() if resp.body else {}
    if resp.status != 200:
        # Firebase errors are codes like INVALID_LOGIN_CREDENTIALS; safe to show.
        message = (body.get("error") or {}).get("message", "") if isinstance(body, dict) else ""
        raise StepFailed(f"Firebase sign-in HTTP {resp.status} {message.split(' ')[0] if message else ''}".strip())
    token = body.get("idToken") if isinstance(body, dict) else None
    if not token:
        raise StepFailed("Firebase sign-in returned no idToken")
    register_secret(token)
    register_secret(body.get("refreshToken"))
    return token


def _signed_in_steps(
    r: Runner, backend: str, stage: str, api_key: str, email: str, password: str, ai_call: bool = False
) -> None:
    state: dict[str, Any] = {}

    def sign_in() -> str:
        state["token"] = firebase_sign_in(api_key, email, password)
        return "ID token issued"
    if r.step("auth: Firebase sign-in", sign_in).status != PASS:
        r.skip("signed-in checks", "no ID token")
        return

    def call(method: str, path: str, body: Any = None) -> Response:
        return http(method, _url(backend, path), headers={"Authorization": f"Bearer {state['token']}"}, json_body=body)

    def me() -> str:
        # app/api/auth.py GET /auth/me: the signed-in actor.
        resp = call("GET", "/auth/me")
        _expect(resp, 200, what="/auth/me")
        roles = resp.json().get("roles") or []
        return f"roles={','.join(map(str, roles)) or 'none'}"
    r.step("signed-in: GET /auth/me", me)

    def business() -> str:
        # app/api/onboarding.py GET /onboarding/business/me: get-or-create the caller's
        # business. It returns metering_key; never print it.
        resp = call("GET", "/onboarding/business/me")
        _expect(resp, 200, what="/onboarding/business/me")
        body = resp.json()
        register_secret(body.get("metering_key"))
        state["tenant_id"] = body.get("tenant_id")
        return f"status={body.get('status')}"
    r.step("signed-in: GET /onboarding/business/me", business)

    def list_campaigns() -> str:
        resp = call("GET", "/campaigns?limit=5")
        _expect(resp, 200, what="GET /campaigns")
        return f"{len(resp.json())} listed"
    r.step("signed-in: GET /campaigns", list_campaigns)

    # --- Simulation campaign -------------------------------------------------
    # Why this cannot reach Samvaad (verified in code):
    #   * POST /campaigns (app/api/campaigns.py create_campaign) stores body.mode. We send
    #     mode="simulation" explicitly; the default is "live". We also send no app_id, and
    #     CampaignIn._check rejects a live campaign without app_id with a 422, so even a
    #     mis-sent mode cannot create a campaign that dials.
    #   * We re-read the campaign and refuse to start it unless mode == "simulation".
    #   * start_campaign only checks consent/binding when mode == "live", then calls
    #     engine.advance (app/core/campaign_engine.py). advance() takes the
    #     `if campaign.mode == "simulation":` branch: _settle_simulated, then marks contacts
    #     DIALING with plan_simulated_call and returns before _dial_live, the only function
    #     that builds a SamvaadClient. _hold() returns None for simulations (no TRAI window).
    #   * The live board (GET /campaigns/{id}/live) runs the same advance().
    # The contacts are sample numbers in the +91 90000 range that /campaigns/demo uses.
    # There is no delete route for campaigns, so cleanup is POST /cancel; the cancelled
    # row stays in the test business's history, named "e2e-smoke ...".

    def create() -> str:
        name = f"e2e-smoke {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}"
        resp = call(
            "POST",
            "/campaigns",
            {
                "name": name,
                "mode": "simulation",
                "goal": "E2E smoke test (simulation, dials nobody)",
                "target_count": 3,
                "language": "English",
                "concurrency": 3,
                "sim_speed": 20.0,
                "purpose": "service",
            },
        )
        _expect(resp, 201, what="POST /campaigns")
        body = resp.json()
        state["campaign_id"] = body["id"]
        if body.get("mode") != "simulation" or body.get("app_id"):
            raise StepFailed(f"created campaign is mode={body.get('mode')!r}; refusing to go on")
        return f"id {body['id']}"
    if r.step("sim: create simulation campaign", create).status != PASS:
        if "campaign_id" in state:
            _cancel(r, call, state["campaign_id"])
        r.skip("sim: contacts/start/live board", "campaign was not created")
        return

    cid = state["campaign_id"]
    try:
        def contacts() -> str:
            csv_text = "phone,name\n+919000099001,Smoke One\n+919000099002,Smoke Two\n+919000099003,Smoke Three\n"
            resp = call("POST", f"/campaigns/{cid}/contacts", {"csv": csv_text})
            _expect(resp, 200, what="POST contacts")
            body = resp.json()
            if body.get("added", 0) < 1:
                raise StepFailed(f"no contacts added (invalid={body.get('invalid_count')})")
            return f"added {body.get('added')}"
        if r.step("sim: upload 3 fake contacts", contacts).status != PASS:
            return

        def start() -> str:
            got = call("GET", f"/campaigns/{cid}")
            _expect(got, 200, what="GET campaign")
            if got.json().get("mode") != "simulation":
                raise StepFailed("campaign is not a simulation; not starting it")
            resp = call("POST", f"/campaigns/{cid}/start")
            _expect(resp, 200, what="POST start")
            return f"status={resp.json().get('status')}"
        if r.step("sim: start (simulation only)", start).status != PASS:
            return

        def live_board() -> str:
            deadline = time.monotonic() + SIM_POLL_TIMEOUT_S
            polls = 0
            while True:
                polls += 1
                resp = call("GET", f"/campaigns/{cid}/live")
                _expect(resp, 200, what="GET live")
                body = resp.json()
                if body.get("simulated") is not True:
                    raise StepFailed("live board says this campaign is not simulated")
                counts = (body.get("campaign") or {}).get("counts") or {}
                settled = len(body.get("recent") or [])
                if settled:
                    return f"{settled} call(s) settled after {polls} poll(s); counts {counts}"
                if time.monotonic() >= deadline:
                    raise StepFailed(f"no simulated call settled in {SIM_POLL_TIMEOUT_S:.0f}s; counts {counts}")
                time.sleep(SIM_POLL_INTERVAL_S)
        r.step("sim: live board advances", live_board)
    finally:
        _cancel(r, call, cid)

    if stage == "production":
        r.skip("ai: /ai/ routes", "never called in production")
    else:
        def ai_languages() -> str:
            # app/api/sarvam_ai.py GET /ai/languages returns static lists; no upstream call.
            resp = call("GET", "/ai/languages")
            _expect(resp, 200, what="GET /ai/languages")
            return f"{len(resp.json().get('stt') or [])} STT languages"
        r.step("ai: GET /ai/languages (free)", ai_languages)

        if not ai_call:
            r.skip("ai: POST /ai/llm", "pass --ai-call to make one (staging only)", required=False)
        else:
            def ai_llm() -> str:
                # Opt-in, staging only. /ai/llm is used because SarvamAI.llm_complete
                # (app/core/sarvam.py) answers from fixtures when USE_FIXTURES=true or no
                # key is set. Several other /ai/ routes (identify-language, translate,
                # transliterate) have no fixture branch and always call Sarvam.
                resp = call(
                    "POST",
                    "/ai/llm",
                    {"messages": [{"role": "user", "content": "Reply with the word ok."}], "max_tokens": 256},
                )
                _expect(resp, 200, what="POST /ai/llm")
                return "answered" if resp.json().get("content") else "answered (empty content)"
            r.step("ai: POST /ai/llm (staging, opt-in)", ai_llm, required=False)


def _cancel(r: Runner, call: Callable[..., Response], cid: str) -> None:
    def cancel() -> str:
        resp = call("POST", f"/campaigns/{cid}/cancel")
        if resp.status == 200:
            return "cancelled"
        if resp.status == 409:
            return "already finished"
        raise StepFailed(f"cancel HTTP {resp.status}; cancel campaign {cid} by hand")
    r.step("sim: cleanup (cancel campaign)", cancel)


def _call_engine_steps(r: Runner, call_engine: str, stage: str) -> None:
    def health() -> str:
        # backend/call_engine/server.py (branch claude/project-thread-45qm31):
        # GET /health -> {"ok": true, "ready": <all keys set>, "missing": [env var names]}
        resp = http("GET", _url(call_engine, "/health"))
        _expect(resp, 200, what="call engine /health")
        body = resp.json()
        if body.get("ok") is not True:
            raise StepFailed("call engine /health: ok is not true")
        missing = body.get("missing") or []
        if not body.get("ready"):
            msg = f"not ready, missing {', '.join(map(str, missing)) or '?'}"
            if stage == "production":
                raise StepFailed(msg)
            return msg + " (allowed outside production)"
        return "ready"
    r.step("call-engine: GET /health", health)


def _web_steps(r: Runner, web: str) -> None:
    def index() -> str:
        resp = http("GET", _url(web, "/"))
        _expect(resp, 200, what="web /")
        ctype = resp.header("content-type") or ""
        text = resp.body[:4096].decode("utf-8", "replace").lower()
        if "text/html" not in ctype or ("<html" not in text and "<!doctype html" not in text):
            raise StepFailed(f"web / is not HTML (content-type {ctype or 'none'})")
        return "HTML"
    r.step("web: GET /", index)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sangam end-to-end smoke test (stdlib only).")
    p.add_argument("--backend", required=True, help="Backend base URL, e.g. https://api.example.com")
    p.add_argument("--call-engine", help="Call engine base URL")
    p.add_argument("--web", help="Web app base URL")
    p.add_argument("--stage", choices=("staging", "production"), default="staging")
    p.add_argument("--firebase-api-key", help="Firebase Web API key, for the signed-in checks")
    p.add_argument("--test-email", help="Email of a dedicated Firebase test user")
    p.add_argument("--test-password-env", help="Name of the env var holding the test user's password")
    p.add_argument("--json-out", help="Also write the results as JSON to this path")
    p.add_argument(
        "--ai-call",
        action="store_true",
        help="Staging only: make one POST /ai/llm (canned in fixture mode, one small LLM call otherwise)",
    )
    args = p.parse_args(argv)
    if args.ai_call and args.stage == "production":
        p.error("--ai-call is refused in production: /ai/ routes are paid")
    firebase = (args.firebase_api_key, args.test_email, args.test_password_env)
    if any(firebase) and not all(firebase):
        p.error("--firebase-api-key, --test-email and --test-password-env go together")
    return args


def run(args: argparse.Namespace, out: Callable[[str], None] = print) -> Runner:
    r = Runner(out=out)
    register_secret(args.firebase_api_key)
    _backend_steps(r, args.backend, args.stage, args.web)

    if args.firebase_api_key:
        password = os.environ.get(args.test_password_env or "", "")
        register_secret(password)
        if not password:
            def no_password() -> str:
                raise StepFailed(f"env var {args.test_password_env} is empty or unset")
            r.step("auth: Firebase sign-in", no_password)
        else:
            _signed_in_steps(
                r, args.backend, args.stage, args.firebase_api_key, args.test_email, password, args.ai_call
            )
    else:
        r.skip("signed-in checks", "no --firebase-api-key", required=False)

    if args.call_engine:
        _call_engine_steps(r, args.call_engine, args.stage)
    else:
        r.skip("call-engine: GET /health", "no --call-engine", required=False)

    if args.web:
        _web_steps(r, args.web)
    else:
        r.skip("web: GET /", "no --web", required=False)
    return r


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    print(f"Sangam e2e smoke: stage={args.stage} backend={urllib.parse.urlsplit(args.backend).netloc}")
    r = run(args)
    print(r.table())
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump({"stage": args.stage, **r.report()}, fh, indent=2)
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(main())
