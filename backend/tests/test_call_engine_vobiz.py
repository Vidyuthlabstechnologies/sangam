"""Call engine on Vobiz. No test reaches Vobiz or Sarvam."""

from __future__ import annotations

import json

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from call_engine import plivo, server, vobiz
from call_engine.backend_client import BackendClient, BackendError
from call_engine.costs import CallUsage, Rates, price

SECRET = "test-call-engine-secret"
ADMIN = {"X-Call-Engine-Secret": SECRET}
MAIN_TOKEN = "main-token"
PUBLIC = "https://engine.example.in"
CUSTOMER_NUMBER = "+918064000001"
CUSTOMER = vobiz.Account("SA_CUSTOMER", "sub-token")
RUNTIME = {
    "agent_id": "agent-1",
    "system_prompt": "You answer for a clinic. Say you are an AI.",
    "opening_line": "Namaste, I am an AI assistant.",
    "language": "hi-IN",
    "handover_number": "+919876500000",
    "record_calls": True,
}


def _settings(**kw) -> server.Settings:
    values = dict(
        vobiz_auth_id="MA_MAIN", vobiz_auth_token=MAIN_TOKEN, sarvam_api_key="sk",
        public_url=PUBLIC, secret=SECRET, backend_url="https://api.example.in", default_carrier="vobiz",
    )
    values.update(kw)
    return server.Settings(**values)


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class Backend:
    """The main backend's internal routes, as the engine calls them."""

    def __init__(self, number: dict | None = None, line: dict | None = None):
        self.number = number or {
            "status": "ready", "caller_id": CUSTOMER_NUMBER,
            "auth_id": CUSTOMER.auth_id, "auth_token": CUSTOMER.auth_token,
        }
        self.line = line
        self.registered: list[dict] = []

    def client(self) -> BackendClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/internal/phone-number":
                return httpx.Response(200, json=self.number)
            if path.startswith("/internal/lines/by-number/"):
                return httpx.Response(200, json=self.line) if self.line else httpx.Response(404)
            if path == "/internal/calls":
                self.registered.append(json.loads(request.content))
                return httpx.Response(200, json={"call_id": f"call-{len(self.registered)}", "runtime": RUNTIME})
            return httpx.Response(200, json={})

        return BackendClient("https://api.example.in", SECRET, transport=httpx.MockTransport(handler))


@pytest.fixture
def vobiz_api(monkeypatch):
    """Record what the engine asks Vobiz to do."""
    monkeypatch.setattr(server, "within_call_window", lambda now=None: True)
    seen: dict = {"started": [], "transferred": []}

    async def start_call(**kw):
        seen["started"].append(kw)
        return "request-1"

    async def transfer_call(**kw):
        seen["transferred"].append(kw)

    monkeypatch.setattr(vobiz, "start_call", start_call)
    monkeypatch.setattr(vobiz, "transfer_call", transfer_call)
    return seen


def _signed(path: str, token: str = MAIN_TOKEN, header: str = "X-Vobiz-Signature-MA-V3") -> dict[str, str]:
    return {header: vobiz.signature(token, PUBLIC + path, "n-1"), "X-Vobiz-Signature-V3-Nonce": "n-1"}


def _path(url: str) -> str:
    return url.removeprefix(PUBLIC)


# ---- the Vobiz API -------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_calls_use_the_sub_account_keys_and_paths():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "DELETE":
            return httpx.Response(404)  # already over
        return httpx.Response(201, json={"request_uuid": "r-1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        uuid = await vobiz.start_call(
            account=CUSTOMER, from_number=CUSTOMER_NUMBER, to_number="+919876543210",
            answer_url="https://e/a", hangup_url="https://e/h", time_limit=600, client=client,
        )
        await vobiz.transfer_call(account=CUSTOMER, call_uuid="cu", aleg_url="https://e/t", client=client)
        await vobiz.hangup_call(account=CUSTOMER, call_uuid="cu", client=client)
    assert uuid == "r-1"
    assert [(r.method, str(r.url)) for r in seen] == [
        ("POST", "https://api.vobiz.ai/api/v1/Account/SA_CUSTOMER/Call/"),
        ("POST", "https://api.vobiz.ai/api/v1/Account/SA_CUSTOMER/Call/cu/"),
        ("DELETE", "https://api.vobiz.ai/api/v1/Account/SA_CUSTOMER/Call/cu/"),
    ]
    assert all(r.headers["X-Auth-Token"] == "sub-token" for r in seen)
    body = json.loads(seen[0].content)
    assert body["from"] == "918064000001" and body["to"] == "+919876543210"
    assert "sub-token" not in repr(CUSTOMER)


def test_signatures():
    url = f"{PUBLIC}/vobiz/inbound"
    for header, nonce_header, version in vobiz._SIGNED_HEADERS:
        headers = {header: vobiz.signature(MAIN_TOKEN, url, "n", version), nonce_header: "n"}
        assert vobiz.signature_ok(MAIN_TOKEN, url, headers)
        assert not vobiz.signature_ok("another-token", url, headers)
        assert not vobiz.signature_ok(MAIN_TOKEN, f"{PUBLIC}/vobiz/other", headers)
        assert not vobiz.signature_ok("", url, headers)
    assert not vobiz.signature_ok(MAIN_TOKEN, url, {})


def test_dial_xml_uses_e164():
    xml = vobiz.dial_xml("+919876500000", "918064000001", "https://e/done")
    assert 'callerId="+918064000001"' in xml and "<Number>+919876500000</Number>" in xml


def test_vobiz_minutes_are_billed_in_whole_minutes():
    usage = CallUsage(call_seconds=61, carrier="vobiz")
    assert price(usage, Rates()).phone == 0.84
    usage.billed_phone_seconds = 120
    assert price(usage, Rates()).phone == 0.84


# ---- outbound calls ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_business_calls_from_its_own_number(vobiz_api):
    backend = Backend()
    app = server.create_app(_settings(default_carrier="plivo"), backend=backend.client())
    async with _client(app) as c:
        # Plivo is the default and is not set up; the business's Vobiz number wins.
        r = await c.post("/calls", headers=ADMIN, json={"to": "+919876543210", "agent_id": "agent-1", "tenant_id": "t1"})
        assert r.status_code == 202, r.text
        assert r.json()["carrier"] == "vobiz"
        started = vobiz_api["started"][0]
        assert started["account"] == CUSTOMER and started["from_number"] == CUSTOMER_NUMBER
        assert backend.registered[0]["from_number"] == CUSTOMER_NUMBER

        answer = await c.post(_path(started["answer_url"]), data={"CallUUID": "cu-1"})
        assert "/vobiz/ws?call=" in answer.text and "/vobiz/recording?call=" in answer.text

        move = await c.post(f"/calls/{r.json()['call_id']}/transfer", headers=ADMIN, json={})
        assert move.status_code == 202, move.text
        moved = vobiz_api["transferred"][0]
        assert moved["account"] == CUSTOMER and moved["call_uuid"] == "cu-1"

        dial = await c.post(_path(moved["aleg_url"]))
        assert 'callerId="+918064000001"' in dial.text and "/vobiz/transfer/done?call=" in dial.text

        done = await c.post(_path(started["hangup_url"]), data={"BillDuration": "60", "HangupCause": "NORMAL_CLEARING"})
        assert done.status_code == 200
        view = (await c.get(f"/calls/{r.json()['call_id']}", headers=ADMIN)).json()
        assert view["carrier"] == "vobiz" and view["cost_inr"]["phone"] == 0.42
        assert "sub-token" not in json.dumps(view)


@pytest.mark.asyncio
async def test_no_call_before_the_identity_check(vobiz_api):
    backend = Backend(number={"status": "blocked", "reason": "identity check not finished"})
    app = server.create_app(_settings(vobiz_from_number="918000000000"), backend=backend.client())
    async with _client(app) as c:
        r = await c.post("/calls", headers=ADMIN, json={"to": "+919876543210", "agent_id": "a", "tenant_id": "t1"})
    assert r.status_code == 409 and "identity check" in r.json()["detail"]
    assert not vobiz_api["started"] and not backend.registered


@pytest.mark.asyncio
async def test_a_business_without_a_number_uses_ours_only_when_set(vobiz_api):
    body = {"to": "+919876543210", "agent_id": "a", "tenant_id": "t1"}
    backend = Backend(number={"status": "none"})
    async with _client(server.create_app(_settings(), backend=backend.client())) as c:
        assert (await c.post("/calls", headers=ADMIN, json=body)).status_code == 409
    app = server.create_app(_settings(vobiz_from_number="918000000000"), backend=backend.client())
    async with _client(app) as c:
        assert (await c.post("/calls", headers=ADMIN, json=body)).status_code == 202
    assert vobiz_api["started"][0]["account"] == vobiz.Account("MA_MAIN", MAIN_TOKEN)


@pytest.mark.asyncio
async def test_no_call_when_the_number_cannot_be_told(vobiz_api, monkeypatch):
    async def broken(self, tenant_id):
        raise BackendError(502, "unreachable")

    monkeypatch.setattr(BackendClient, "phone_number", broken)
    app = server.create_app(_settings(vobiz_from_number="918000000000"), backend=Backend().client())
    async with _client(app) as c:
        r = await c.post("/calls", headers=ADMIN, json={"to": "+919876543210", "agent_id": "a", "tenant_id": "t1"})
    assert r.status_code == 502 and not vobiz_api["started"]


# ---- incoming calls ------------------------------------------------------------


@pytest.mark.asyncio
async def test_incoming_call_needs_vobiz_signature(vobiz_api):
    backend = Backend(line={"line_id": "l1", "tenant_id": "t1", "agent_id": "agent-1", "enabled": True})
    app = server.create_app(_settings(), backend=backend.client())
    form = {"From": "919876543210", "To": "918064000001", "CallUUID": "in-1"}
    async with _client(app) as c:
        assert (await c.post("/vobiz/inbound", data=form)).status_code == 403
        bad = _signed("/vobiz/inbound", token="not-ours")
        assert (await c.post("/vobiz/inbound", data=form, headers=bad)).status_code == 403

        r = await c.post("/vobiz/inbound", data=form, headers=_signed("/vobiz/inbound"))
        assert r.status_code == 200 and "/vobiz/ws?call=" in r.text
        rec = next(iter(app.state.calls.values()))
        assert rec.carrier == "vobiz" and rec.account == CUSTOMER and rec.caller_id == CUSTOMER_NUMBER

        ended = {"CallUUID": "in-1", "BillDuration": "120"}
        r = await c.post("/vobiz/inbound/hangup", data=ended, headers=_signed("/vobiz/inbound/hangup"))
        assert r.status_code == 200
    assert rec.status == "completed" and rec.usage.billed_phone_seconds == 120


@pytest.mark.asyncio
async def test_health_reports_what_vobiz_still_needs():
    async with _client(server.create_app(server.Settings())) as c:
        vobiz_health = (await c.get("/health")).json()["vobiz"]
    assert "VOBIZ_AUTH_TOKEN" in vobiz_health["missing"] and not vobiz_health["ready"]


def test_serializer_ends_the_call_on_vobiz(monkeypatch):
    import asyncio

    from pipecat.frames.frames import EndFrame

    from call_engine.vobiz_serializer import VobizFrameSerializer

    ended = []

    async def hangup_call(**kw):
        ended.append(kw)

    monkeypatch.setattr(vobiz, "hangup_call", hangup_call)
    serializer = VobizFrameSerializer("s-1", "cu-1", CUSTOMER)
    asyncio.run(serializer.serialize(EndFrame()))
    assert ended[0]["account"] == CUSTOMER and ended[0]["call_uuid"] == "cu-1"
    assert plivo.PLIVO_API not in ended[0]["api_base"]
