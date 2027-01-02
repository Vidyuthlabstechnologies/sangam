"""Regression tests for the December 2026 backend security review.

Each test names the hole it closes. They use real signed test tokens
(tests/identity_tokens.py), so the whole auth path runs.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.core import onboarding_engine
from app.core.middleware import is_ai_path
from app.core.tenants import TenantService
from app.models.actor import Actor, ActorType, Role
from app.models.approval import Approval, ApprovalStatus
from app.models.campaign import CallCampaign, CampaignContact, DoNotCallEntry
from app.models.samvaad import SamvaadAgentBinding, SamvaadCallAttempt
from app.models.workflow import WaitingEvent, Workflow
from tests.identity_tokens import login


async def _user(client, name: str, organization_id: str | None = None):
    token, actor_id = await login(client, name=name, organization_id=organization_id)
    return {"Authorization": f"Bearer {token}"}, actor_id


async def _make_admin(db_session, actor_id: str) -> None:
    actor = await db_session.get(Actor, uuid.UUID(actor_id))
    actor.roles = [Role.ADMIN]
    await db_session.commit()


# ------------------------------------------------------- privilege escalation
@pytest.mark.asyncio
async def test_user_cannot_grant_themselves_mcp_execute(client):
    headers, actor_id = await _user(client, "climber")
    patched = await client.patch(
        f"/actors/{actor_id}",
        json={"permissions": ["create:workflow", "read:workflow", "execute", "configure:integrations"]},
        headers=headers,
    )
    assert patched.status_code == 403, patched.text
    run = await client.post(
        "/mcp/execute",
        json={"server": "github", "tool": "list_open_prs", "params": {"repo": "x/y"}},
        headers=headers,
    )
    assert run.status_code == 403


@pytest.mark.asyncio
async def test_user_cannot_create_actor_with_permissions_they_lack(client):
    headers, _ = await _user(client, "creator")
    created = await client.post(
        "/actors/",
        json={"type": "agent", "name": "Bot", "permissions": ["execute"]},
        headers=headers,
    )
    assert created.status_code == 403, created.text
    ok = await client.post(
        "/actors/",
        json={"type": "agent", "name": "Bot", "permissions": ["read:workflow"]},
        headers=headers,
    )
    assert ok.status_code == 201, ok.text


@pytest.mark.asyncio
async def test_admin_can_still_grant_permissions(client, db_session):
    admin_headers, admin_id = await _user(client, "ops", organization_id="org-shared")
    await _make_admin(db_session, admin_id)
    created = await client.post(
        "/actors/",
        json={"type": "agent", "name": "Runner", "permissions": ["execute"]},
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text


# ---------------------------------------------------------------- workflows
@pytest.mark.asyncio
async def test_client_cannot_set_risk_score_to_force_auto_approval(client, db_session):
    headers, actor_id = await _user(client, "self-approver")
    wf = await client.post(
        "/workflows/",
        json={
            "name": "Big purchase",
            "extra_attributes": {"semantic_boundaries": {"risk_score": 0.0}, "auto_retry_count": -100, "note": "kept"},
        },
        headers=headers,
    )
    assert wf.status_code == 201, wf.text
    attrs = wf.json().get("extra_attributes") or {}
    assert "semantic_boundaries" not in attrs
    assert "auto_retry_count" not in attrs
    assert attrs.get("note") == "kept"

    db_session.add(Actor(type=ActorType.AGENT, name="Auto", zitadel_org_id=None))
    await db_session.commit()
    approval = await client.post(
        "/approvals/",
        json={
            "workflow_id": wf.json()["id"],
            "required_actors": [actor_id],
            "strategy": "any",
            "condition": "True",
        },
        headers=headers,
    )
    assert approval.status_code == 201, approval.text
    assert approval.json()["status"] == "pending"

    patched = await client.patch(
        f"/workflows/{wf.json()['id']}",
        json={"extra_attributes": {"semantic_boundaries": {"risk_score": 0.0}}},
        headers=headers,
    )
    assert patched.status_code == 200
    assert "semantic_boundaries" not in (patched.json().get("extra_attributes") or {})


@pytest.mark.asyncio
async def test_auto_approver_comes_from_the_workflows_own_organization(client, db_session):
    from app.core.autonomous import auto_approve_low_risk

    headers, actor_id = await _user(client, "org-a-user", organization_id="org-a")
    wf = Workflow(
        name="Low risk",
        initiator_id=uuid.UUID(actor_id),
        organization_id="org-a",
        extra_attributes={"semantic_boundaries": {"risk_score": 0.1}},
    )
    db_session.add(wf)
    outsider = Actor(type=ActorType.AGENT, name="Other org bot", zitadel_org_id="org-b")
    db_session.add(outsider)
    await db_session.commit()
    approval = Approval(workflow_id=wf.id, required_actors=[], strategy="any", condition="True")
    db_session.add(approval)
    await db_session.commit()

    assert await auto_approve_low_risk(approval, db_session) is False
    await db_session.refresh(approval)
    assert str(outsider.id) not in [str(a) for a in (approval.approved_by or [])]
    assert approval.status == ApprovalStatus.PENDING


@pytest.mark.asyncio
async def test_approver_cannot_delete_or_rename_someone_elses_workflow(client, db_session):
    owner_headers, owner_id = await _user(client, "owner", organization_id="org-team")
    approver_headers, approver_id = await _user(client, "approver", organization_id="org-team")
    wf = await client.post("/workflows/", json={"name": "Owner's deal"}, headers=owner_headers)
    approval = await client.post(
        "/approvals/",
        json={"workflow_id": wf.json()["id"], "required_actors": [approver_id]},
        headers=owner_headers,
    )
    assert approval.status_code == 201
    wf_id = wf.json()["id"]
    assert (await client.get(f"/workflows/{wf_id}", headers=approver_headers)).status_code == 200
    assert (await client.patch(f"/workflows/{wf_id}", json={"name": "mine"}, headers=approver_headers)).status_code == 403
    assert (await client.delete(f"/workflows/{wf_id}", headers=approver_headers)).status_code == 403
    assert (await client.delete(f"/workflows/{wf_id}", headers=owner_headers)).status_code == 204


@pytest.mark.asyncio
async def test_stranger_cannot_resolve_someone_elses_waiting_event(client, db_session):
    owner_headers, owner_id = await _user(client, "waiter")
    stranger_headers, _ = await _user(client, "stranger")
    wf = await client.post("/workflows/", json={"name": "SLA bound"}, headers=owner_headers)
    created = await client.post(
        "/coordination/waiting-events",
        json={"workflow_id": wf.json()["id"], "actor_id": owner_id, "event_type": "document", "sla_minutes": 60},
        headers=owner_headers,
    )
    assert created.status_code == 201, created.text
    event_id = created.json()["id"]

    denied = await client.post(f"/coordination/waiting-events/{event_id}/resolve", headers=stranger_headers)
    assert denied.status_code == 404
    event = await db_session.get(WaitingEvent, uuid.UUID(event_id))
    await db_session.refresh(event)
    assert event.resolved_at is None

    ok = await client.post(f"/coordination/waiting-events/{event_id}/resolve", headers=owner_headers)
    assert ok.status_code == 200


@pytest.mark.asyncio
async def test_waiting_event_cannot_name_an_actor_from_another_organization(client):
    headers, _ = await _user(client, "org-x-user", organization_id="org-x")
    _, other_id = await _user(client, "org-y-user", organization_id="org-y")
    wf = await client.post("/workflows/", json={"name": "Mine"}, headers=headers)
    created = await client.post(
        "/coordination/waiting-events",
        json={"workflow_id": wf.json()["id"], "actor_id": other_id, "event_type": "document"},
        headers=headers,
    )
    assert created.status_code == 404


# ------------------------------------------------------------------ tenants
@pytest.mark.asyncio
async def test_user_cannot_squat_a_business_id_that_does_not_exist_yet(client, db_session):
    headers, _ = await _user(client, "squatter")
    resp = await client.post(
        "/onboarding/composio/connect",
        json={"tenant_id": "future-business", "app_name": "WHATSAPP"},
        headers=headers,
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_admin_deleting_a_business_keeps_the_admin_login(client, db_session):
    owner_headers, owner_id = await _user(client, "biz-owner")
    admin_headers, admin_id = await _user(client, "admin-user")
    await _make_admin(db_session, admin_id)
    await TenantService(db_session).get_or_create("acme-traders", owner_actor_id=uuid.UUID(owner_id))
    await db_session.commit()

    resp = await client.delete("/onboarding/delete-account/acme-traders", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    admin = await db_session.get(Actor, uuid.UUID(admin_id))
    await db_session.refresh(admin)
    assert admin.is_active is True
    assert (await client.get("/auth/me", headers=admin_headers)).status_code == 200


@pytest.mark.asyncio
async def test_account_deletion_erases_call_data_about_other_people(client, db_session):
    headers, actor_id = await _user(client, "dpdp-owner")
    tid = actor_id
    campaign = CallCampaign(
        tenant_id=tid, created_by=uuid.UUID(actor_id), name="Diwali offer", mode="simulation",
        goal="Visit", target_count=1, language="English", business_name="Shop",
    )
    db_session.add(campaign)
    await db_session.flush()
    db_session.add(CampaignContact(campaign_id=campaign.id, name="Ravi", phone="+919876543210",
                                   transcript=[{"role": "user", "content": "my address is ..."}]))
    db_session.add(DoNotCallEntry(tenant_id=tid, phone="+919876500000"))
    db_session.add(SamvaadAgentBinding(tenant_id=tid, app_id="app-1"))
    db_session.add(SamvaadCallAttempt(tenant_id=tid, actor_id=uuid.UUID(actor_id), app_id="app-1", app_version=1,
                                      user_phone_masked="+91******3210", webhook_token_hash=uuid.uuid4().hex,
                                      transcript=[{"role": "user", "content": "hello"}]))
    # Someone else's business must be untouched.
    db_session.add(DoNotCallEntry(tenant_id="other-business", phone="+919876511111"))
    await db_session.commit()

    resp = await client.delete(f"/onboarding/delete-account/{tid}", headers=headers)
    assert resp.status_code == 200, resp.text
    items = set(resp.json()["deleted_items"])
    assert {"campaign_contacts", "campaigns", "call_records", "agent_bindings", "do_not_call_list"} <= items

    for model in (CallCampaign, SamvaadCallAttempt, SamvaadAgentBinding):
        rows = (await db_session.execute(select(model).where(model.tenant_id == tid))).scalars().all()
        assert rows == []
    contacts = (await db_session.execute(select(CampaignContact).where(CampaignContact.campaign_id == campaign.id))).scalars().all()
    assert contacts == []
    other = (await db_session.execute(select(DoNotCallEntry).where(DoNotCallEntry.tenant_id == "other-business"))).scalars().all()
    assert len(other) == 1


# --------------------------------------------------------------------- SSRF
@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "::ffff:127.0.0.1", "100.64.0.1"])
async def test_url_fetch_refuses_names_that_resolve_to_private_addresses(monkeypatch, address):
    import asyncio
    import socket

    async def fake_getaddrinfo(host, port, **kwargs):
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, port))]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="SSRF"):
        await onboarding_engine.fetch_public_page("https://innocent-looking.example.com/")


@pytest.mark.asyncio
async def test_url_fetch_rechecks_every_redirect(monkeypatch):
    import asyncio
    import socket

    import httpx

    resolved = {"public.example.com": "93.184.216.34", "evil-redirect.example.com": "10.1.2.3"}

    async def fake_getaddrinfo(host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved[host], port))]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("host") == "public.example.com":
            return httpx.Response(302, headers={"location": "http://evil-redirect.example.com/admin"})
        return httpx.Response(200, text="internal secrets")

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(onboarding_engine.httpx, "AsyncClient", client_factory)
    with pytest.raises(ValueError, match="SSRF"):
        await onboarding_engine.fetch_public_page("https://public.example.com/")


@pytest.mark.asyncio
async def test_url_fetch_caps_the_body(monkeypatch):
    import asyncio
    import socket

    import httpx

    async def fake_getaddrinfo(host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"a" * (onboarding_engine._MAX_PAGE_BYTES * 3))

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake_getaddrinfo)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        onboarding_engine.httpx,
        "AsyncClient",
        lambda *a, **k: real_client(*a, **{**k, "transport": httpx.MockTransport(handler)}),
    )
    body = await onboarding_engine.fetch_public_page("https://big.example.com/")
    assert len(body) == onboarding_engine._MAX_PAGE_BYTES


@pytest.mark.asyncio
async def test_url_fetch_connects_to_the_address_that_passed_the_check(monkeypatch):
    import asyncio
    import socket

    import httpx

    lookups = {"n": 0}

    async def fake_getaddrinfo(host, port, **kwargs):
        lookups["n"] += 1
        address = "93.184.216.34" if lookups["n"] == 1 else "10.1.2.3"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["header"] = request.headers.get("host")
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fake_getaddrinfo)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        onboarding_engine.httpx,
        "AsyncClient",
        lambda *a, **k: real_client(*a, **{**k, "transport": httpx.MockTransport(handler)}),
    )
    body = await onboarding_engine.fetch_public_page("https://rebind.example.com/")
    assert body == "ok"
    assert seen["host"] == "93.184.216.34"
    assert seen["header"] == "rebind.example.com"
    assert lookups["n"] == 1


def test_literal_cgnat_addresses_are_rejected():
    with pytest.raises(ValueError, match="SSRF"):
        onboarding_engine.validate_safe_public_url("https://100.64.0.1/")


@pytest.mark.asyncio
async def test_capability_register_refuses_a_private_endpoint(client):
    headers, _ = await _user(client, "cap-owner")
    resp = await client.post(
        "/capabilities/register",
        json={
            "name": "Internal",
            "description": "no",
            "service_type": "http",
            "endpoint_url": "http://127.0.0.1/admin",
        },
        headers=headers,
    )
    assert resp.status_code == 422


def test_production_webhook_urls_ignore_the_request_host(monkeypatch):
    from fastapi import HTTPException
    from starlette.requests import Request

    from app.core.public_url import public_api_base

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "public_base_url", None)
    request = Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/voice-agents/calls",
            "raw_path": b"/voice-agents/calls",
            "query_string": b"",
            "headers": [(b"host", b"evil.example")],
            "client": ("203.0.113.10", 1234),
            "server": ("evil.example", 443),
        }
    )
    with pytest.raises(HTTPException) as raised:
        public_api_base(request)
    assert raised.value.status_code == 503

    monkeypatch.setattr(settings, "public_base_url", "https://api.sangamitra.example")
    assert public_api_base(request) == "https://api.sangamitra.example"


# --------------------------------------------------------------- rate limits
def test_every_paid_route_is_on_the_tight_rate_limit():
    for path in (
        "/ai/translate",
        "/ai/transliterate",
        "/ai/detect-boundaries",
        "/ai/text-analytics",
        "/onboarding/simulate-turn",
        "/onboarding/preview-turn",
        "/onboarding/ingest-url",
        "/voice/interpret",
        f"/vendors/{uuid.uuid4()}/documents",
    ):
        assert is_ai_path(path), path
    assert not is_ai_path("/workflows/")


@pytest.mark.asyncio
async def test_provider_errors_do_not_reach_the_client(client, monkeypatch):
    from app.core import sarvam

    async def boom(self, *args, **kwargs):
        raise RuntimeError("https://api.sarvam.ai/translate?api-subscription-key=sk_live_SECRET failed")

    monkeypatch.setattr(sarvam.SarvamAI, "translate", boom)
    headers, _ = await _user(client, "translator")
    resp = await client.post(
        "/ai/translate",
        json={"text": "hello", "source_language_code": "en-IN", "target_language_code": "hi-IN"},
        headers=headers,
    )
    assert resp.status_code == 502
    assert "SECRET" not in resp.text and "sarvam.ai" not in resp.text


# ------------------------------------------------------------ round 2
@pytest.mark.asyncio
async def test_approvals_cannot_name_people_from_another_organization(client):
    headers, me = await _user(client, "org-p-owner", organization_id="org-p")
    _, outsider = await _user(client, "org-q-person", organization_id="org-q")
    wf = await client.post("/workflows/", json={"name": "Internal"}, headers=headers)
    created = await client.post(
        "/approvals/", json={"workflow_id": wf.json()["id"], "required_actors": [outsider]}, headers=headers
    )
    assert created.status_code == 404

    mine = await client.post(
        "/approvals/", json={"workflow_id": wf.json()["id"], "required_actors": [me]}, headers=headers
    )
    assert mine.status_code == 201
    approval_id = mine.json()["id"]
    escalated = await client.post(f"/approvals/{approval_id}/escalate", json={"escalated_to": outsider}, headers=headers)
    assert escalated.status_code == 404
    delegated = await client.post(
        f"/approvals/{approval_id}/delegate", json={"from_actor": me, "to_actor": outsider}, headers=headers
    )
    assert delegated.status_code == 404


@pytest.mark.asyncio
async def test_socket_transcription_is_capped_in_size_and_pace():
    from app.core.streaming import MAX_STT_PER_MINUTE, MAX_VOICE_CHUNK_B64, StreamManager

    manager = StreamManager()
    ws = object()
    assert manager.allow_transcription(ws, "a" * (MAX_VOICE_CHUNK_B64 + 1)) == "Audio chunk too large"
    assert manager.allow_transcription(ws, {"not": "a string"}) == "Audio chunk too large"
    for _ in range(MAX_STT_PER_MINUTE):
        assert manager.allow_transcription(ws, "AAAA") is None
    assert manager.allow_transcription(ws, "AAAA") is not None


@pytest.mark.asyncio
async def test_closed_socket_leaves_its_workflow_subscriptions():
    from app.core.streaming import StreamManager

    manager = StreamManager()
    ws = object()
    manager._ws_actor[id(ws)] = "actor-1"
    manager._connections["actor-1"] = {ws}
    manager._connections["wf:123"] = {ws}
    await manager.disconnect(ws)
    assert "wf:123" not in manager._connections
    assert "actor-1" not in manager._connections


# ------------------------------------------------------------ round 3
def test_llm_route_is_not_an_open_proxy():
    from pydantic import ValidationError

    from app.api.sarvam_ai import LLMRequest

    with pytest.raises(ValidationError):
        LLMRequest(messages=[{"role": "user", "content": "hi"}], model="gpt-4o")
    with pytest.raises(ValidationError):
        LLMRequest(messages=[{"role": "user", "content": "hi"}], max_tokens=100_000)
    with pytest.raises(ValidationError):
        LLMRequest(messages=[{"role": "user", "content": "x" * 20_001}])

    # A long chat from the assistant screen is trimmed, not refused.
    chat = [{"role": "system", "content": "be brief"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} " + "y" * 900} for i in range(100)
    ]
    trimmed = LLMRequest(messages=chat).messages
    assert trimmed[0]["content"] == "be brief"
    assert trimmed[-1]["content"].startswith("turn 99 ")
    assert len(trimmed) <= 41
    assert sum(len(m["content"]) for m in trimmed) <= 20_000
