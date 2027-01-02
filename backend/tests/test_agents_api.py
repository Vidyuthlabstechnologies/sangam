"""Agent builder routes and the call engine's internal routes, in fixture mode."""
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import settings
from app.core.tenants import TenantService
from app.main import app
from app.models.agent import AgentCall, AgentToolCall
from app.models.campaign import DoNotCallEntry

pytestmark = pytest.mark.asyncio

SECRET = "test-engine-secret-0123456789abcdef"


@pytest_asyncio.fixture
async def business(current_actor, db_session):
    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(tid, owner_actor_id=current_actor.id, business_name="Sri Clinic")
    await db_session.commit()
    return tid


@pytest.fixture
def engine_headers(monkeypatch):
    monkeypatch.setattr(settings, "call_engine_secret", SECRET)
    return {"X-Call-Engine-Secret": SECRET}


AGENT = {
    "name": "Front desk",
    "template": "receptionist",
    "direction": "inbound",
    "language": "en",
    "instructions": "Answer questions and book visits.",
    "facts": [{"label": "Consultation fee", "value": "Rs 500"}],
    "transfer_number": "9812345678",
    "knowledge": "Parking\nFree parking in the basement.",
}


async def make_agent(client, auth_headers, **over):
    r = await client.post("/agents", json={**AGENT, **over}, headers=auth_headers)
    assert r.status_code == 201, r.text
    return r.json()


async def test_templates(client, auth_headers):
    r = await client.get("/agents/templates", headers=auth_headers)
    assert r.status_code == 200
    assert {t["id"] for t in r.json()} >= {"receptionist", "lead_qualifier", "collections"}


async def test_create_edit_publish_archive(client, auth_headers, business):
    agent = await make_agent(client, auth_headers)
    assert agent["transfer_number"] == "+919812345678"
    assert agent["status"] == "draft" and agent["version"] == 1
    assert agent["tenant_id"] == business

    r = await client.patch(f"/agents/{agent['id']}", json={"voice_id": "kavya_hi_conversational"}, headers=auth_headers)
    assert r.json()["version"] == 2

    r = await client.post(f"/agents/{agent['id']}/publish", headers=auth_headers)
    assert r.json()["status"] == "live"

    r = await client.get("/agents", headers=auth_headers)
    assert [a["id"] for a in r.json()] == [agent["id"]]

    assert (await client.delete(f"/agents/{agent['id']}", headers=auth_headers)).status_code == 204
    assert (await client.get(f"/agents/{agent['id']}", headers=auth_headers)).status_code == 404
    assert (await client.get("/agents", headers=auth_headers)).json() == []


async def test_validation(client, auth_headers, business):
    r = await client.post("/agents", json={**AGENT, "language": "xx"}, headers=auth_headers)
    assert r.status_code == 422
    r = await client.post("/agents", json={**AGENT, "transfer_number": "hello"}, headers=auth_headers)
    assert r.status_code == 422
    r = await client.post("/agents", json={**AGENT, "template": "nope"}, headers=auth_headers)
    assert r.status_code == 422


async def test_other_businesses_cannot_see_my_agent(client, auth_headers, business, db_session):
    from app.api.dependencies import get_current_actor
    from app.models.actor import Actor, ActorType

    agent = await make_agent(client, auth_headers)
    stranger = Actor(id=uuid.uuid4(), type=ActorType.HUMAN, name="Other", email="o@example.test",
                     roles=[], permissions=[])
    db_session.add(stranger)
    await db_session.commit()
    app.dependency_overrides[get_current_actor] = lambda: stranger
    assert (await client.get(f"/agents/{agent['id']}", headers=auth_headers)).status_code == 404
    assert (await client.patch(f"/agents/{agent['id']}", json={"name": "x"}, headers=auth_headers)).status_code == 404
    r = await client.post(f"/agents/{agent['id']}/test/chat", json={"text": "hi"}, headers=auth_headers)
    assert r.status_code == 404
    assert (await client.get("/agents", headers=auth_headers)).json() == []
    r = await client.get(f"/agents?tenant_id={business}", headers=auth_headers)
    assert r.status_code == 404


async def test_draft_from_a_description(client, auth_headers, business):
    r = await client.post(
        "/agents/draft",
        json={"description": "Dental clinic in Kukatpally.\nConsultation fee: Rs 500\nCleaning: Rs 1,200",
              "language": "te", "direction": "inbound"},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"] is None and d["template"] == "receptionist" and d["language"] == "te"
    assert {"label": "Cleaning", "value": "Rs 1,200"} in d["facts"]
    assert "Sri Clinic" in d["instructions"] and "Kukatpally" in d["knowledge"]


async def test_prompt_view(client, auth_headers, business):
    agent = await make_agent(client, auth_headers)
    r = await client.get(f"/agents/{agent['id']}/prompt", headers=auth_headers)
    body = r.json()
    assert "Rs 500" in body["system_prompt"] and "AI" in body["opening_line"]
    assert "transfer_to_human" in body["tools"]


async def test_text_test_answers_from_facts_and_hands_over(client, auth_headers, business, db_session):
    agent = await make_agent(client, auth_headers)
    r = await client.post(f"/agents/{agent['id']}/test/chat", json={"text": "What is the consultation fee?"},
                          headers=auth_headers)
    assert r.status_code == 200, r.text
    first = r.json()
    assert "Rs 500" in first["reply"] and first["action"] is None

    r = await client.post(
        f"/agents/{agent['id']}/test/chat",
        json={"text": "Let me talk to a person", "call_id": first["call_id"],
              "messages": [{"role": "caller", "text": "What is the consultation fee?"},
                           {"role": "agent", "text": first["reply"]}]},
        headers=auth_headers,
    )
    second = r.json()
    assert second["action"] == "transfer" and second["call_id"] == first["call_id"]
    assert second["tool_calls"][0]["result"]["data"]["number"] == "+919812345678"
    call = await db_session.get(AgentCall, first["call_id"])
    await db_session.refresh(call)
    assert [t["role"] for t in call.transcript] == ["caller", "agent", "caller", "agent"]
    assert call.handover["to"] == "+919812345678"


async def test_text_test_without_transfer_number_offers_callback(client, auth_headers, business):
    agent = await make_agent(client, auth_headers, transfer_number=None)
    r = await client.post(f"/agents/{agent['id']}/test/chat", json={"text": "I want a human"}, headers=auth_headers)
    body = r.json()
    assert body["action"] is None and "call you back" in body["reply"]


async def test_call_me_needs_the_engine(client, auth_headers, business, monkeypatch):
    monkeypatch.setattr(settings, "call_engine_url", None)
    agent = await make_agent(client, auth_headers)
    r = await client.post(f"/agents/{agent['id']}/call-me", json={"phone": "9812345678"}, headers=auth_headers)
    assert r.status_code == 503


# ------------------------------------------------------------ internal routes
async def test_internal_routes_need_the_secret(client, monkeypatch):
    monkeypatch.setattr(settings, "call_engine_secret", None)
    assert (await client.get(f"/internal/agents/{uuid.uuid4()}/runtime")).status_code == 503
    monkeypatch.setattr(settings, "call_engine_secret", SECRET)
    r = await client.get(f"/internal/agents/{uuid.uuid4()}/runtime", headers={"X-Call-Engine-Secret": "wrong"})
    assert r.status_code == 401
    r = await client.get(f"/internal/agents/{uuid.uuid4()}/runtime", headers={"X-Call-Engine-Secret": SECRET})
    assert r.status_code == 404


async def test_engine_call_lifecycle(client, auth_headers, business, engine_headers, db_session):
    agent = await make_agent(client, auth_headers, record_calls=True)
    assert (await client.post(f"/agents/{agent['id']}/publish", headers=auth_headers)).status_code == 200
    r = await client.get(f"/internal/agents/{agent['id']}/runtime", headers=engine_headers)
    rt = r.json()
    assert rt["record_calls"] and rt["recording_notice"] and rt["handover_number"] == "+919812345678"

    start = {"agent_id": agent["id"], "tenant_id": business, "direction": "inbound",
             "from_number": "+919900000001", "to_number": "+918012345678", "engine_call_id": "plivo-1"}
    r = await client.post("/internal/calls", json=start, headers=engine_headers)
    assert r.status_code == 200, r.text
    call_id = r.json()["call_id"]
    assert r.json()["runtime"]["direction"] == "inbound"
    again = await client.post("/internal/calls", json=start, headers=engine_headers)
    assert again.json()["call_id"] == call_id

    wrong_tenant = await client.post("/internal/calls", json={**start, "tenant_id": "someone-else",
                                                              "engine_call_id": "p2"}, headers=engine_headers)
    assert wrong_tenant.status_code == 404

    r = await client.post(f"/internal/calls/{call_id}/events", json={"events": [
        {"type": "answered"},
        {"type": "turn", "role": "agent", "text": rt["opening_line"], "at": 0.5},
        {"type": "turn", "role": "caller", "text": "Please do not call me again", "at": 4.0},
    ]}, headers=engine_headers)
    assert r.json()["status"] == "in_progress"

    args = {"summary": "Asked not to be called.", "outcome": "opted_out", "opt_out": True}
    r = await client.post(f"/internal/calls/{call_id}/tools/record_outcome", json={"arguments": args},
                          headers=engine_headers)
    assert r.json()["status"] == "done"
    # A retried tool call runs once.
    await client.post(f"/internal/calls/{call_id}/tools/record_outcome", json={"arguments": args},
                      headers=engine_headers)
    rows = (await db_session.scalars(select(AgentToolCall).where(AgentToolCall.call_id == call_id))).all()
    assert len(rows) == 1
    dnc = await db_session.scalar(select(DoNotCallEntry).where(DoNotCallEntry.tenant_id == business))
    assert dnc is not None and dnc.phone == "+919900000001"

    r = await client.post(f"/internal/calls/{call_id}/tools/transfer_to_human", json={"arguments": {"reason": "x"}},
                          headers=engine_headers)
    assert r.json()["action"] == "transfer"
    r = await client.post(f"/internal/calls/{call_id}/tools/search_knowledge", json={"arguments": {"query": "parking"}},
                          headers=engine_headers)
    assert r.json()["status"] == "done"
    r = await client.post(f"/internal/calls/{call_id}/tools/launch_rockets", json={"arguments": {}},
                          headers=engine_headers)
    assert r.json()["status"] == "not_allowed"

    r = await client.post(f"/internal/calls/{call_id}/events", json={"events": [
        {"type": "transfer", "to": "+919812345678", "result": "connected"},
        {"type": "recording", "url": "https://example.test/rec.mp3", "seconds": 61},
        {"type": "ended", "billed_phone_seconds": 90, "hangup_cause": "NORMAL_CLEARING",
         "usage": {"stt_seconds": 40}, "cost_inr": {"total": 1.62}},
    ]}, headers=engine_headers)
    assert r.json()["status"] == "transferred"
    call = await db_session.get(AgentCall, call_id)
    await db_session.refresh(call)
    assert call.cost_paise == 162 and call.recording_url and call.outcome["transferred"] is True
    assert call.outcome["opt_out"] is True and call.from_number_masked != call.from_number
    assert [t["role"] for t in call.transcript] == ["agent", "caller"]


async def test_unanswered_call_ends_as_no_answer(client, auth_headers, business, engine_headers):
    agent = await make_agent(client, auth_headers, direction="outbound")
    assert (await client.post(f"/agents/{agent['id']}/publish", headers=auth_headers)).status_code == 200
    r = await client.post("/internal/calls", json={"agent_id": agent["id"], "direction": "outbound",
                                                   "to_number": "9812345670"}, headers=engine_headers)
    call_id = r.json()["call_id"]
    r = await client.post(f"/internal/calls/{call_id}/events",
                          json={"type": "ended", "hangup_cause": "NO_ANSWER"}, headers=engine_headers)
    assert r.json()["status"] == "no_answer"


async def test_erasure_wipes_own_engine_calls(client, auth_headers, business, engine_headers, db_session):
    from app.core import compliance

    agent = await make_agent(client, auth_headers)
    assert (await client.post(f"/agents/{agent['id']}/publish", headers=auth_headers)).status_code == 200
    r = await client.post("/internal/calls", json={"agent_id": agent["id"], "from_number": "+919900000009"},
                          headers=engine_headers)
    call_id = r.json()["call_id"]
    await client.post(f"/internal/calls/{call_id}/events",
                      json={"type": "turn", "role": "caller", "text": "My name is Ravi"}, headers=engine_headers)
    assert await compliance.erase_number(db_session, business, "+919900000009") >= 1
    call = await db_session.get(AgentCall, call_id)
    await db_session.refresh(call)
    assert call.transcript == [] and call.from_number is None


async def test_restore_archived_agent(client, auth_headers, business):
    agent = await make_agent(client, auth_headers)
    await client.delete(f"/agents/{agent['id']}", headers=auth_headers)
    r = await client.get("/agents?archived=true", headers=auth_headers)
    assert [a["id"] for a in r.json()] == [agent["id"]]
    r = await client.post(f"/agents/{agent['id']}/restore", headers=auth_headers)
    assert r.status_code == 200 and r.json()["status"] == "draft"
    assert [a["id"] for a in (await client.get("/agents", headers=auth_headers)).json()] == [agent["id"]]


async def test_business_description_kept_and_redraft(client, auth_headers, business):
    words = "Sri Clinic, eye hospital in Hyderabad. Consultation Rs 500. Open 9 to 7."
    r = await client.post("/agents/draft", json={"description": words, "language": "en"}, headers=auth_headers)
    draft = r.json()
    assert draft["business_description"] == words and draft["business_name"] == "Sri Clinic"
    agent = await make_agent(client, auth_headers, business_name="Sri Clinic", business_description=words)
    assert agent["business_description"] == words

    r = await client.post(f"/agents/{agent['id']}/redraft", headers=auth_headers)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["id"] == agent["id"] and out["business_description"] == words
    assert out["knowledge"] == words and "Sri Clinic" in out["instructions"]
    # Nothing was saved.
    assert (await client.get(f"/agents/{agent['id']}", headers=auth_headers)).json()["version"] == 1


async def test_plan_limit_only_when_enforced(client, auth_headers, business, monkeypatch):
    import sys
    import types

    calls = {"enforced": False}

    class FakeBilling:
        def __init__(self, session):
            pass

        async def entitlements(self, tenant_id):
            return {"max_agents": 1, "enforced": calls["enforced"]}

    mod = types.ModuleType("app.core.billing.service")
    mod.BillingService = FakeBilling  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.core.billing", types.ModuleType("app.core.billing"))
    monkeypatch.setitem(sys.modules, "app.core.billing.service", mod)

    await make_agent(client, auth_headers)
    await make_agent(client, auth_headers)  # not enforced: allowed
    calls["enforced"] = True
    r = await client.post("/agents", json=AGENT, headers=auth_headers)
    assert r.status_code == 402 and r.json()["detail"]["code"] == "agent_limit"


async def test_voice_checked_when_voices_module_present(client, auth_headers, business, monkeypatch):
    import sys
    import types

    async def resolve_voice(session, tenant_id, voice_id):
        if voice_id != "bulbul:kavya_hi_conversational":
            raise LookupError(voice_id)
        return {"engine": "bulbul", "speaker": "kavya_hi_conversational"}

    mod = types.ModuleType("app.api.voices")
    mod.resolve_voice = resolve_voice  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.api.voices", mod)
    agent = await make_agent(client, auth_headers, voice_id="bulbul:kavya_hi_conversational")
    r = await client.patch(f"/agents/{agent['id']}", json={"voice_id": "clone:someone-elses"}, headers=auth_headers)
    assert r.status_code == 422


async def test_runtime_carries_resolved_voice(client, auth_headers, business, engine_headers, monkeypatch):
    import sys
    import types
    from dataclasses import dataclass

    @dataclass
    class Stock:
        speaker: str
        language: str

    async def resolve_voice(session, tenant_id, voice_id):
        if voice_id == "clone:mine":
            return {"engine": "sarvam_ivc", "provider_voice_id": "svc-1", "language": "en"}
        if voice_id == "bulbul:dev_en_conversational":
            return {"engine": "bulbul", "model": "bulbul:v4-flash", "speaker": "dev_en_conversational", "language": "en"}
        raise LookupError(voice_id)

    api = types.ModuleType("app.api.voices")
    api.resolve_voice = resolve_voice  # type: ignore[attr-defined]
    cat = types.ModuleType("app.core.voices.catalog")
    cat.TTS_MODEL = "bulbul:v4-flash"  # type: ignore[attr-defined]
    cat.stock_voices = lambda lang=None: [Stock("zarina_en_conversation", "en")]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.api.voices", api)
    monkeypatch.setitem(sys.modules, "app.core.voices", types.ModuleType("app.core.voices"))
    monkeypatch.setitem(sys.modules, "app.core.voices.catalog", cat)

    agent = await make_agent(client, auth_headers, voice_id="clone:mine", voice_settings={"pace": 1.2})
    v = (await client.get(f"/internal/agents/{agent['id']}/runtime", headers=engine_headers)).json()["voice"]
    assert v == {"engine": "sarvam_ivc", "voice_id": "clone:mine", "provider_voice_id": "svc-1",
                 "tts_model": "sarvam-ivc", "pace": 1.2, "language": "en"}

    agent2 = await make_agent(client, auth_headers, voice_id="bulbul:dev_en_conversational")
    v = (await client.get(f"/internal/agents/{agent2['id']}/runtime", headers=engine_headers)).json()["voice"]
    assert v["engine"] == "bulbul" and v["voice_id"] == "dev_en_conversational" and v["provider_voice_id"] is None

    # Revoked after saving: falls back to the language's stock voice.
    async def revoked(session, tenant_id, voice_id):
        raise LookupError(voice_id)
    api.resolve_voice = revoked  # type: ignore[attr-defined]
    v = (await client.get(f"/internal/agents/{agent['id']}/runtime", headers=engine_headers)).json()["voice"]
    assert v["engine"] == "bulbul" and v["voice_id"] == "zarina_en_conversation"


async def test_app_voice_test_checks_the_user(client, auth_headers, business, engine_headers, monkeypatch, db_session):
    import uuid as _uuid

    from fastapi import HTTPException

    from app.api import agents as agents_api
    from app.models.actor import Actor, ActorType

    agent = await make_agent(client, auth_headers)
    owner = (await db_session.get(Actor, _uuid.UUID(business)))
    stranger = Actor(id=_uuid.uuid4(), type=ActorType.HUMAN, name="Other", email="o@example.test",
                     roles=[], permissions=[])
    db_session.add(stranger)
    await db_session.commit()
    who = {"actor": owner}

    async def fake_actor(credentials, session):
        if credentials.credentials != "good":
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        return who["actor"]

    monkeypatch.setattr(agents_api, "get_current_actor", fake_actor)
    body = {"agent_id": agent["id"], "channel": "app_test", "direction": None, "engine_call_id": "t-1"}

    r = await client.post("/internal/calls", json=body, headers=engine_headers)
    assert r.status_code == 401
    r = await client.post("/internal/calls", json=body, headers={**engine_headers, "Authorization": "Bearer bad"})
    assert r.status_code == 401
    who["actor"] = stranger
    r = await client.post("/internal/calls", json=body, headers={**engine_headers, "Authorization": "Bearer good"})
    assert r.status_code in (403, 404)
    who["actor"] = owner
    r = await client.post("/internal/calls", json=body, headers={**engine_headers, "Authorization": "Bearer good"})
    assert r.status_code == 200, r.text
    assert r.json()["runtime"]["voice"]
