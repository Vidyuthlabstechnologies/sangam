"""Incoming-call lines, the Plivo number pool, the engine's line lookup, and call history.

What these pin: only admins stock or read the pool; POST /lines takes a free
pool number (409 with a clear message when none is free) and returns the
forwarding codes for it; the agent must be the business's own and must answer
calls; DELETE retires the number; another business's
line is a 404; the engine lookup needs the call-engine secret (503 unset, 401
wrong), accepts Plivo's digits, and marks the line active; call history is
tenant-scoped, newest first, cursor-paged by 30, masks numbers in the list and
shows them in full in the detail, and the recording route redirects to the
stored URL or 404s.
"""
import random
import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.config import settings
from app.core.campaign_engine import mask_phone
from app.core.tenants import TenantService
from app.models.actor import Actor, ActorType, Role
from app.models.agent import Agent, AgentCall, AgentToolCall
from app.models.phone_line import PhoneLine, PlivoNumber

pytestmark = pytest.mark.asyncio

ENGINE_SECRET = "line-lookup-secret"


def _number() -> str:
    return "+9180" + "".join(random.choice("0123456789") for _ in range(8))


def _mobile() -> str:
    return "+919" + "".join(random.choice("0123456789") for _ in range(9))


@pytest_asyncio.fixture
async def tid(current_actor):
    return str(current_actor.id)


@pytest_asyncio.fixture
async def agent(db_session, tid):
    row = Agent(tenant_id=tid, status="live", name="Front desk", direction="inbound", instructions="Answer calls.")
    db_session.add(row)
    await db_session.commit()
    return row


@pytest_asyncio.fixture
async def pool_number(db_session):
    number = _number()
    db_session.add(PlivoNumber(number=number, created_at=datetime(2000, 1, 1)))  # oldest, so picked first
    await db_session.commit()
    return number


@pytest_asyncio.fixture
async def other_tenant(db_session):
    owner = Actor(id=uuid.uuid4(), type=ActorType.HUMAN, name="Other owner", roles=[], permissions=[])
    db_session.add(owner)
    await db_session.commit()
    other = f"other-biz-{uuid.uuid4().hex[:8]}"
    await TenantService(db_session).get_or_create(other, owner_actor_id=owner.id, business_name="Other")
    other_agent = Agent(tenant_id=other, name="Theirs", direction="both", instructions="x")
    db_session.add(other_agent)
    await db_session.commit()
    return other, other_agent


# ----------------------------------------------------------------- the pool
async def test_pool_is_admin_only(client, auth_headers, current_actor, db_session):
    assert (await client.get("/admin/plivo-numbers", headers=auth_headers)).status_code == 403
    r = await client.post("/admin/plivo-numbers", json={"numbers": [_number()]}, headers=auth_headers)
    assert r.status_code == 403

    current_actor.roles = [Role.ADMIN]
    await db_session.commit()
    a, b = _number(), _number()
    r = await client.post(
        "/admin/plivo-numbers", json={"numbers": [a, b.lstrip("+"), a]}, headers=auth_headers
    )
    assert r.status_code == 201, r.text
    assert r.json() == {"added": [a, b], "already_present": []}
    r = await client.post("/admin/plivo-numbers", json={"numbers": [a]}, headers=auth_headers)
    assert r.json() == {"added": [], "already_present": [a]}
    r = await client.post("/admin/plivo-numbers", json={"numbers": ["12ab"]}, headers=auth_headers)
    assert r.status_code == 422

    listed = {n["number"]: n for n in (await client.get("/admin/plivo-numbers", headers=auth_headers)).json()}
    assert listed[a]["assigned_line_id"] is None and b in listed

    assert (await client.delete(f"/admin/plivo-numbers/{b}", headers=auth_headers)).status_code == 204
    assert await db_session.get(PlivoNumber, b) is None


# ---------------------------------------------------------------- lines
async def test_create_line_takes_a_pool_number_and_returns_codes(
    client, auth_headers, agent, pool_number, db_session, tid
):
    business = _mobile()
    r = await client.post(
        "/lines",
        json={"business_number": business[3:], "agent_id": agent.id, "label": "Reception"},
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    line = r.json()
    assert line["business_number"] == business
    assert line["forward_to_number"] == pool_number
    assert line["status"] == "waiting_for_forwarding"
    assert line["enabled"] is True and line["last_call_at"] is None and line["label"] == "Reception"
    assert line["forwarding_codes"] == {
        "all": f"**21*{pool_number}#",
        "busy": f"**67*{pool_number}#",
        "no_answer": f"**61*{pool_number}#",
        "unreachable": f"**62*{pool_number}#",
        "cancel": "##002#",
    }
    await db_session.refresh(await db_session.get(PlivoNumber, pool_number))
    assert (await db_session.get(PlivoNumber, pool_number)).assigned_line_id == line["id"]

    listed = (await client.get("/lines", headers=auth_headers)).json()
    assert [x["id"] for x in listed if x["id"] == line["id"]] == [line["id"]]

    # The same business number twice is refused.
    r = await client.post(
        "/lines", json={"business_number": business, "agent_id": agent.id, "label": ""}, headers=auth_headers
    )
    assert r.status_code == 409


async def test_no_free_number_is_a_clear_409(client, auth_headers, agent, db_session):
    await db_session.execute(delete(PlivoNumber).where(PlivoNumber.assigned_line_id.is_(None)))
    await db_session.commit()
    r = await client.post(
        "/lines", json={"business_number": _mobile(), "agent_id": agent.id, "label": ""}, headers=auth_headers
    )
    assert r.status_code == 409
    assert "ask the admin to add a plivo number" in r.json()["detail"].lower()


async def test_agent_must_be_own_and_answer_calls(
    client, auth_headers, pool_number, other_tenant, db_session, tid
):
    _, their_agent = other_tenant
    r = await client.post(
        "/lines", json={"business_number": _mobile(), "agent_id": their_agent.id, "label": ""}, headers=auth_headers
    )
    assert r.status_code == 422
    dialler = Agent(tenant_id=tid, status="live", name="Dialler", direction="outbound", instructions="x")
    db_session.add(dialler)
    await db_session.commit()
    r = await client.post(
        "/lines", json={"business_number": _mobile(), "agent_id": dialler.id, "label": ""}, headers=auth_headers
    )
    assert r.status_code == 422
    r = await client.post(
        "/lines", json={"business_number": "12345", "agent_id": dialler.id, "label": ""}, headers=auth_headers
    )
    assert r.status_code == 422
    # Nothing was taken from the pool.
    assert (await db_session.get(PlivoNumber, pool_number)).assigned_line_id is None


async def test_patch_and_delete_retire_the_number(client, auth_headers, agent, pool_number, db_session, tid):
    line = (await client.post(
        "/lines", json={"business_number": _mobile(), "agent_id": agent.id, "label": "Old"}, headers=auth_headers
    )).json()
    second = Agent(tenant_id=tid, status="live", name="Evening desk", direction="both", instructions="x")
    db_session.add(second)
    await db_session.commit()

    r = await client.patch(
        f"/lines/{line['id']}", json={"label": "Shop", "enabled": False, "agent_id": second.id}, headers=auth_headers
    )
    assert r.status_code == 200, r.text
    assert (r.json()["label"], r.json()["enabled"], r.json()["agent_id"]) == ("Shop", False, second.id)

    assert (await client.delete(f"/lines/{line['id']}", headers=auth_headers)).status_code == 204
    assert line["id"] not in [x["id"] for x in (await client.get("/lines", headers=auth_headers)).json()]
    assert (await client.patch(f"/lines/{line['id']}", json={"label": "x"}, headers=auth_headers)).status_code == 404
    freed = line["forward_to_number"]
    number = await db_session.get(PlivoNumber, freed)
    await db_session.refresh(number)
    assert number.assigned_line_id == line["id"]

    # Old forwarding could still be active. Do not give it to the next business.
    await db_session.execute(delete(PlivoNumber).where(PlivoNumber.assigned_line_id.is_(None)))
    await db_session.commit()
    again = await client.post(
        "/lines", json={"business_number": _mobile(), "agent_id": agent.id, "label": ""}, headers=auth_headers
    )
    assert again.status_code == 409, again.text


async def test_another_business_line_is_404(client, auth_headers, other_tenant, db_session):
    other, their_agent = other_tenant
    line = PhoneLine(tenant_id=other, business_number=_mobile(), forward_to_number=_number(), agent_id=their_agent.id)
    db_session.add(line)
    await db_session.commit()
    assert (await client.patch(f"/lines/{line.id}", json={"label": "x"}, headers=auth_headers)).status_code == 404
    assert (await client.delete(f"/lines/{line.id}", headers=auth_headers)).status_code == 404
    assert (await client.get(f"/lines?tenant_id={other}", headers=auth_headers)).status_code == 404


# -------------------------------------------------------- engine lookup
async def test_lookup_needs_the_engine_secret(client, monkeypatch):
    monkeypatch.setattr(settings, "call_engine_secret", None)
    assert (await client.get("/internal/lines/by-number/918000000000")).status_code == 503
    monkeypatch.setattr(settings, "call_engine_secret", ENGINE_SECRET)
    r = await client.get("/internal/lines/by-number/918000000000", headers={"X-Call-Engine-Secret": "wrong"})
    assert r.status_code == 401
    assert (await client.get("/internal/lines/by-number/918000000000")).status_code == 401


async def test_lookup_finds_the_line_and_marks_it_active(client, auth_headers, agent, pool_number, monkeypatch, db_session):
    monkeypatch.setattr(settings, "call_engine_secret", ENGINE_SECRET)
    headers = {"X-Call-Engine-Secret": ENGINE_SECRET}
    line = (await client.post(
        "/lines", json={"business_number": _mobile(), "agent_id": agent.id, "label": ""}, headers=auth_headers
    )).json()

    # Other tests can leave free pool numbers behind, so use the one assigned.
    assigned = line["forward_to_number"]
    r = await client.get(f"/internal/lines/by-number/{assigned.lstrip('+')}", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"line_id": line["id"], "tenant_id": agent.tenant_id, "agent_id": agent.id, "enabled": True}
    shown = next(x for x in (await client.get("/lines", headers=auth_headers)).json() if x["id"] == line["id"])
    assert shown["status"] == "active" and shown["last_call_at"] is not None

    # Disabled line: still found, enabled false.
    await client.patch(f"/lines/{line['id']}", json={"enabled": False}, headers=auth_headers)
    r = await client.get(f"/internal/lines/by-number/{assigned}", headers=headers)
    assert r.json()["enabled"] is False

    # Archived agent: enabled false and the line shows an error.
    await client.patch(f"/lines/{line['id']}", json={"enabled": True}, headers=auth_headers)
    agent.status = "archived"
    await db_session.commit()
    r = await client.get(f"/internal/lines/by-number/{assigned}", headers=headers)
    assert r.json()["enabled"] is False
    row = await db_session.get(PhoneLine, line["id"])
    await db_session.refresh(row)
    assert row.status == "error"

    assert (await client.get("/internal/lines/by-number/910000000000", headers=headers)).status_code == 404
    assert (await client.get("/internal/lines/by-number/abc", headers=headers)).status_code == 404


# -------------------------------------------------------------- calls
def _call(tid, agent_id, created_at, **kw) -> AgentCall:
    from_number = kw.pop("from_number", _mobile())
    to_number = kw.pop("to_number", _number())
    return AgentCall(
        tenant_id=tid, agent_id=agent_id, direction=kw.pop("direction", "inbound"),
        from_number=from_number, from_number_masked=mask_phone(from_number),
        to_number=to_number, to_number_masked=mask_phone(to_number),
        status=kw.pop("status", "completed"), created_at=created_at, **kw,
    )


async def test_call_history_pages_and_masks(client, auth_headers, agent, other_tenant, db_session, tid):
    other, their_agent = other_tenant
    base = datetime(2026, 12, 1, 10, 0)
    calls = [_call(tid, agent.id, base + timedelta(minutes=i), duration_seconds=61.4) for i in range(33)]
    # Two calls at the same instant: the id breaks the tie, none is skipped.
    calls.append(_call(tid, agent.id, base + timedelta(minutes=5)))
    calls.append(_call(tid, agent.id, base + timedelta(hours=5), direction="outbound"))
    calls.append(_call(tid, agent.id, base + timedelta(hours=6), direction="test", channel="text_test"))
    calls.append(_call(other, their_agent.id, base + timedelta(hours=7)))
    db_session.add_all(calls)
    await db_session.commit()

    first = (await client.get("/calls", headers=auth_headers)).json()
    assert len(first["items"]) == 30 and first["next_cursor"]
    top = first["items"][0]
    assert top["direction"] == "outbound"
    assert top["agent_name"] == "Front desk"
    assert "*" in top["from_number"] and "*" in top["to_number"]
    assert set(top) >= {
        "id", "direction", "from_number", "to_number", "agent_id", "agent_name", "started_at",
        "duration_seconds", "outcome", "summary", "has_recording", "language",
    }
    second = (await client.get(f"/calls?cursor={first['next_cursor']}", headers=auth_headers)).json()
    assert second["next_cursor"] is None
    ids = [c["id"] for c in first["items"] + second["items"]]
    mine = {c.id for c in calls if c.tenant_id == tid and c.direction != "test"}
    assert len(ids) == len(set(ids)) and set(ids) >= mine
    assert not {c.id for c in calls if c.tenant_id == other or c.direction == "test"} & set(ids)

    inbound = (await client.get("/calls?direction=inbound", headers=auth_headers)).json()
    assert all(c["direction"] == "inbound" for c in inbound["items"])
    tests = (await client.get("/calls?direction=test", headers=auth_headers)).json()
    assert [c["id"] for c in tests["items"]] == [calls[-2].id]
    none = (await client.get(f"/calls?agent_id={uuid.uuid4()}", headers=auth_headers)).json()
    assert none == {"items": [], "next_cursor": None}
    assert (await client.get("/calls?cursor=%%%", headers=auth_headers)).status_code == 422


async def test_call_detail_and_recording(client, auth_headers, agent, other_tenant, db_session, tid):
    caller = _mobile()
    call = _call(
        tid, agent.id, datetime(2026, 12, 20, 9, 0), from_number=caller, duration_seconds=95.6,
        status="transferred", language="hi",
        recording_url="https://media.plivo.com/v1/Account/MA/Recording/abc.mp3",
        transcript=[
            {"role": "agent", "text": "Namaste, main AI sahayak hoon.", "at": 0.4},
            {"role": "caller", "text": "Appointment chahiye.", "at": 3.1},
            {"role": "caller", "text": ""},
        ],
        outcome={"summary": "Booked a 4 pm visit.", "outcome": "booked", "callback_requested": True,
                 "callback_time": "Monday 4 pm", "fields": {"name": "Ravi"}, "transferred": True},
    )
    db_session.add(call)
    await db_session.flush()
    db_session.add_all([
        AgentToolCall(call_id=call.id, tenant_id=tid, agent_id=agent.id, name="googlecalendar_create_event",
                      args_hash="a", status="done"),
        AgentToolCall(call_id=call.id, tenant_id=tid, agent_id=agent.id, name="record_outcome",
                      args_hash="b", status="done"),
        AgentToolCall(call_id=call.id, tenant_id=tid, agent_id=agent.id, name="transfer_to_human",
                      args_hash="c", status="done"),
    ])
    await db_session.commit()

    r = await client.get(f"/calls/{call.id}", headers=auth_headers)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["from_number"] == caller  # full number for the business
    assert d["outcome"] == "transferred" and d["result"] == "booked"
    assert d["summary"] == "Booked a 4 pm visit." and d["duration_seconds"] == 96 and d["has_recording"] is True
    assert d["transcript"] == [
        {"role": "agent", "text": "Namaste, main AI sahayak hoon.", "at_seconds": 0.4},
        {"role": "caller", "text": "Appointment chahiye.", "at_seconds": 3.1},
    ]
    assert d["extracted"] == {"name": "Ravi"}
    assert d["actions"] == [
        "googlecalendar create event", "Transferred to a person", "Callback requested for Monday 4 pm",
    ]

    r = await client.get(f"/calls/{call.id}/recording", headers=auth_headers, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == call.recording_url

    bare = _call(tid, agent.id, datetime(2026, 12, 20, 9, 5), status="in_progress")
    other, their_agent = other_tenant
    theirs = _call(other, their_agent.id, datetime(2026, 12, 20, 9, 6), recording_url="https://x.test/r.mp3")
    db_session.add_all([bare, theirs])
    await db_session.commit()
    detail = (await client.get(f"/calls/{bare.id}", headers=auth_headers)).json()
    assert detail["outcome"] == "in_progress" and detail["transcript"] == [] and detail["actions"] == []
    assert (await client.get(f"/calls/{bare.id}/recording", headers=auth_headers)).status_code == 404
    assert (await client.get(f"/calls/{theirs.id}", headers=auth_headers)).status_code == 404
    assert (await client.get(f"/calls/{theirs.id}/recording", headers=auth_headers)).status_code == 404
    assert (await client.get(f"/calls/{uuid.uuid4()}", headers=auth_headers)).status_code == 404


async def test_routes_need_sign_in(client):
    for path in ("/lines", "/calls", "/admin/plivo-numbers"):
        assert (await client.get(path)).status_code in (401, 403)
