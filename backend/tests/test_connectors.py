"""App connectors through Composio, in fixture mode (no key, nothing real is touched)."""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.core.connectors import catalog, runtime, service
from app.core.connectors.composio_client import ComposioError, client as composio
from app.core.connectors.fixtures import FIXTURE_ORDER_PHONE
from app.models.connector import ConnectorAccount, ConnectorExecution
from tests.identity_tokens import login

TOMORROW = (datetime.now(catalog.IST).date() + timedelta(days=1)).isoformat()


async def _owner(client, name="owner"):
    token, actor_id = await login(client, name=f"{name}-{uuid.uuid4().hex[:6]}")
    return {"Authorization": f"Bearer {token}"}, actor_id


async def _connect(client, headers, slug):
    r = await client.post(f"/connectors/{slug}/connect", headers=headers)
    assert r.status_code == 200, r.text
    url = r.json()["redirect_url"]
    attempt = re.search(r"attempt=([^&]+)", url).group(1)
    cb = await client.get(f"/connectors/callback?attempt={attempt}")
    assert cb.status_code == 200
    return attempt, cb


async def _enable(client, headers, agent_id, actions):
    r = await client.put(f"/connectors/agents/{agent_id}/actions", json={"actions": actions}, headers=headers)
    assert r.status_code == 200, r.text
    return {i["key"]: i for i in r.json()}


@pytest.mark.asyncio
async def test_lists_first_wave_apps_not_connected(client):
    headers, _ = await _owner(client)
    r = await client.get("/connectors", headers=headers)
    assert r.status_code == 200
    slugs = {c["slug"] for c in r.json()}
    assert slugs == {"googlecalendar", "googlesheets", "whatsapp", "zoho", "hubspot", "shopify"}
    assert all(c["status"] == "not_connected" and c["live"] is False for c in r.json())
    assert all(isinstance(c["actions"], list) and c["actions"] for c in r.json())


@pytest.mark.asyncio
async def test_requires_sign_in(client):
    assert (await client.get("/connectors")).status_code in (401, 403)
    assert (await client.post("/connectors/googlecalendar/connect")).status_code in (401, 403)


@pytest.mark.asyncio
async def test_connect_flow_verifies_on_server_and_token_is_single_use(client):
    headers, _ = await _owner(client)
    attempt, cb = await _connect(client, headers, "googlecalendar")
    assert "is connected" in cb.text
    assert "sangamitra://connectors?slug=googlecalendar&amp;status=active" in cb.text
    listing = {c["slug"]: c for c in (await client.get("/connectors", headers=headers)).json()}
    assert listing["googlecalendar"]["connected"] is True
    # The same browser token can't be replayed.
    again = await client.get(f"/connectors/callback?attempt={attempt}")
    assert "try connecting again" in again.text
    assert "try connecting again" in (await client.get("/connectors/callback?attempt=forged")).text


@pytest.mark.asyncio
async def test_unknown_app_and_disconnect(client):
    headers, _ = await _owner(client)
    assert (await client.post("/connectors/notanapp/connect", headers=headers)).status_code == 404
    await _connect(client, headers, "hubspot")
    assert (await client.delete("/connectors/hubspot", headers=headers)).status_code == 204
    listing = {c["slug"]: c for c in (await client.get("/connectors", headers=headers)).json()}
    assert listing["hubspot"]["status"] == "not_connected"


@pytest.mark.asyncio
async def test_businesses_never_see_or_use_each_others_connections(client, db_session):
    headers_a, tenant_a = await _owner(client, "alice")
    headers_b, tenant_b = await _owner(client, "bob")
    await _connect(client, headers_a, "googlecalendar")
    await _enable(client, headers_a, "*", [{"key": "calendar_book_slot"}])

    # B can't name A's business.
    assert (await client.get(f"/connectors?tenant_id={tenant_a}", headers=headers_b)).status_code == 404
    assert (await client.delete(f"/connectors/googlecalendar?tenant_id={tenant_a}", headers=headers_b)).status_code == 404
    listing_b = {c["slug"]: c for c in (await client.get("/connectors", headers=headers_b)).json()}
    assert listing_b["googlecalendar"]["connected"] is False

    # B's agents get no tools from A's connection, even with the same agent id.
    assert await runtime.connector_tool_schemas(db_session, tenant_b, "*") == []
    res = await runtime.run_connector_tool(
        db_session, tenant_b, "*", "call-b", "calendar_book_slot", {"date": TOMORROW, "time": "11:00"}
    )
    assert res["status"] == "not_allowed"
    # Composio identities differ per business and are not the tenant id.
    ua = await service.composio_user_id(db_session, tenant_a)
    ub = await service.composio_user_id(db_session, tenant_b)
    assert ua != ub and tenant_a not in ua


@pytest.mark.asyncio
async def test_account_of_another_user_is_refused(client, db_session, monkeypatch):
    headers, tenant = await _owner(client)
    r = await client.post("/connectors/zoho/connect", headers=headers)
    attempt = re.search(r"attempt=([^&]+)", r.json()["redirect_url"]).group(1)

    async def foreign(account_id):
        return {"id": account_id, "status": "ACTIVE", "user_id": "sg_someone_else", "toolkit": {"slug": "zoho"}}

    monkeypatch.setattr(composio, "get_account", foreign)
    cb = await client.get(f"/connectors/callback?attempt={attempt}")
    assert "try connecting again" in cb.text
    listing = {c["slug"]: c for c in (await client.get("/connectors", headers=headers)).json()}
    assert listing["zoho"]["status"] == "failed"


@pytest.mark.asyncio
async def test_actions_need_settings_and_a_connection(client, db_session):
    headers, tenant = await _owner(client)
    bad = await client.put(
        "/connectors/agents/*/actions", json={"actions": [{"key": "sheet_add_lead"}]}, headers=headers
    )
    assert bad.status_code == 422 and "spreadsheet_id" in bad.text
    unknown = await client.put(
        "/connectors/agents/*/actions",
        json={"actions": [{"key": "sheet_lookup", "settings": {"spreadsheet_id": "x", "evil": "1"}}]},
        headers=headers,
    )
    assert unknown.status_code == 422
    items = await _enable(client, headers, "*", [{"key": "sheet_lookup", "settings": {"spreadsheet_id": "abc123"}}])
    assert items["sheet_lookup"]["enabled"] and not items["sheet_lookup"]["available"]  # not connected yet
    await _connect(client, headers, "googlesheets")
    got = {i["key"]: i for i in (await client.get("/connectors/agents/*/actions", headers=headers)).json()}
    assert got["sheet_lookup"]["available"] is True
    assert (await client.get("/connectors/agents/bad id/actions", headers=headers)).status_code == 422


@pytest.mark.asyncio
async def test_tool_schemas_carry_filler_and_follow_agent_choice(client, db_session):
    headers, tenant = await _owner(client)
    await _connect(client, headers, "googlecalendar")
    agent = str(uuid.uuid4())
    await _enable(client, headers, "*", [{"key": "calendar_find_free_slots"}, {"key": "calendar_book_slot"}])
    await _enable(client, headers, agent, [{"key": "calendar_book_slot", "enabled": False}])

    default_tools = await runtime.connector_tool_schemas(db_session, tenant, "*", "hi-IN")
    names = {t["function"]["name"] for t in default_tools}
    assert names == {"calendar_find_free_slots", "calendar_book_slot"}
    t = default_tools[0]
    assert t["type"] == "function" and t["x_sangam"]["filler"] == catalog.FILLERS["hi"]
    assert t["x_sangam"]["timeout_s"] == settings.connectors_live_timeout_seconds
    assert t["function"]["parameters"]["additionalProperties"] is False

    agent_tools = await runtime.connector_tool_schemas(db_session, tenant, agent, "te")
    assert {x["function"]["name"] for x in agent_tools} == {"calendar_find_free_slots"}  # inherited default
    assert await runtime.connector_tool_schemas(db_session, tenant, "*", enabled_slugs=["zoho"]) == []
    refused = await runtime.run_connector_tool(
        db_session, tenant, "*", "c-sl", "calendar_find_free_slots", {"date": TOMORROW}, enabled_slugs=[]
    )
    assert refused["status"] == "not_allowed"
    assert runtime.is_connector_tool("calendar_book_slot")
    assert not runtime.is_connector_tool("sheet_add_lead")  # after-call only
    assert not runtime.is_connector_tool("transfer_to_human")


@pytest.mark.asyncio
async def test_booking_is_idempotent_and_spoken_back(client, db_session):
    headers, tenant = await _owner(client)
    await _connect(client, headers, "googlecalendar")
    await _enable(client, headers, "*", [{"key": "calendar_find_free_slots"}, {"key": "calendar_book_slot"}])

    slots = await runtime.run_connector_tool(
        db_session, tenant, "*", "call-1", "calendar_find_free_slots", {"date": TOMORROW, "part_of_day": "morning"}
    )
    assert slots["status"] == "done" and "9 AM" in slots["say"], slots

    args = {"date": TOMORROW, "time": "11:30", "caller_name": "Ravi Kumar", "purpose": "Eye test"}
    first = await runtime.run_connector_tool(db_session, tenant, "*", "call-1", "calendar_book_slot", args)
    assert first["status"] == "done" and "11:30 AM" in first["say"]
    second = await runtime.run_connector_tool(db_session, tenant, "*", "call-1", "calendar_book_slot", args)
    assert second["status"] == "done" and second["data"].get("repeat") is True
    count = (
        await db_session.execute(
            select(func.count()).select_from(ConnectorExecution).where(
                ConnectorExecution.tenant_id == tenant, ConnectorExecution.action_key == "calendar_book_slot"
            )
        )
    ).scalar_one()
    assert count == 1

    bad = await runtime.run_connector_tool(db_session, tenant, "*", "call-1", "calendar_book_slot", {"date": "tomorrow", "time": "11:00"})
    assert bad["status"] == "failed" and "date" in bad["say"]
    late = await runtime.run_connector_tool(
        db_session, tenant, "*", "call-1", "calendar_book_slot", {"date": TOMORROW, "time": "23:00"}
    )
    assert late["status"] == "failed" and "business hours" in late["say"]


@pytest.mark.asyncio
async def test_slow_app_never_holds_the_call(client, db_session, monkeypatch):
    headers, tenant = await _owner(client)
    await _connect(client, headers, "googlesheets")
    await _enable(client, headers, "*", [{"key": "sheet_lookup", "settings": {"spreadsheet_id": "abc"}}])
    monkeypatch.setattr(settings, "connectors_live_timeout_seconds", 0.2)
    real = composio.execute

    async def slow(*a, **kw):
        await asyncio.sleep(0.6)
        return await real(*a, **kw)

    monkeypatch.setattr(composio, "execute", slow)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    res = await runtime.run_connector_tool(db_session, tenant, "*", "call-slow", "sheet_lookup", {"query": "Paneer"})
    assert loop.time() - t0 < 0.5
    assert res["status"] == "pending" and "still checking" in res["say"]
    await runtime.drain_background()
    again = await runtime.run_connector_tool(db_session, tenant, "*", "call-slow", "sheet_lookup", {"query": "Paneer"})
    assert again["status"] == "done" and "Rs 450" in again["say"]


@pytest.mark.asyncio
async def test_expired_connection_is_marked_and_caller_hears_a_way_forward(client, db_session, monkeypatch):
    headers, tenant = await _owner(client)
    await _connect(client, headers, "googlecalendar")
    await _enable(client, headers, "*", [{"key": "calendar_book_slot"}])

    async def unauthorized(*a, **kw):
        raise ComposioError("token expired", 401)

    monkeypatch.setattr(composio, "execute", unauthorized)
    res = await runtime.run_connector_tool(
        db_session, tenant, "*", "call-x", "calendar_book_slot", {"date": TOMORROW, "time": "10:00"}
    )
    assert res["status"] == "failed" and "team will follow up" in res["say"]
    db_session.expire_all()
    acct = (
        await db_session.execute(select(ConnectorAccount).where(ConnectorAccount.tenant_id == tenant))
    ).scalar_one()
    assert acct.status == "expired"
    assert await runtime.connector_tool_schemas(db_session, tenant, "*") == []


@pytest.mark.asyncio
async def test_order_status_only_for_the_callers_own_number(client, db_session, monkeypatch):
    headers, tenant = await _owner(client)
    monkeypatch.setattr(settings, "composio_auth_configs", '{"shopify": "ac_own_shopify_app"}')
    await _connect(client, headers, "shopify")
    await _enable(client, headers, "*", [{"key": "order_status"}])
    mine = await runtime.run_connector_tool(
        db_session, tenant, "*", "c1", "order_status", {"order_number": "#1042"},
        call_context={"caller_number": FIXTURE_ORDER_PHONE},
    )
    assert mine["status"] == "done" and "shipped" in mine["say"] and "cash on delivery" in mine["say"]
    other = await runtime.run_connector_tool(
        db_session, tenant, "*", "c2", "order_status", {"order_number": "1042"},
        call_context={"caller_number": "+919000000001"},
    )
    assert "Don't share" in other["say"]


@pytest.mark.asyncio
async def test_whatsapp_goes_only_to_the_caller_never_an_llm_number(client, db_session, monkeypatch):
    headers, tenant = await _owner(client)
    await _connect(client, headers, "whatsapp")
    wa = {"phone_number_id": "1234", "template_name": "shop_details"}
    await _enable(client, headers, "*", [{"key": "whatsapp_send_details", "settings": wa}])
    sent = {}

    async def capture(tool, *, arguments, **kw):
        sent.update(arguments)
        return {"successful": True, "data": {}, "log_id": None}

    monkeypatch.setattr(composio, "execute", capture)
    res = await runtime.run_connector_tool(
        db_session, tenant, "*", "c-wa", "whatsapp_send_details", {"to": "919999999999"},
        call_context={"caller_number": "98765 43210"},
    )
    assert res["status"] == "done"
    assert sent["to_number"] == "919876543210"


@pytest.mark.asyncio
async def test_after_call_actions_run_once_and_respect_opt_out(client, db_session, monkeypatch):
    headers, tenant = await _owner(client)
    for slug in ("googlesheets", "whatsapp", "zoho"):
        await _connect(client, headers, slug)
    await _enable(
        client,
        headers,
        "*",
        [
            {"key": "sheet_add_lead", "settings": {"spreadsheet_id": "sheet1", "sheet_name": "Leads"}},
            {"key": "whatsapp_send_followup", "settings": {"phone_number_id": "1", "template_name": "thanks"}},
            {"key": "crm_add_lead_zoho"},
        ],
    )
    calls = []
    real = composio.execute

    async def spy(tool, **kw):
        calls.append((tool, kw["arguments"]))
        return await real(tool, **kw)

    monkeypatch.setattr(composio, "execute", spy)
    outcome = {
        "summary": "Wants 2 kg paneer delivered Saturday",
        "outcome": "interested",
        "opt_out": False,
        "fields": {"name": "Lakshmi Devi"},
        "caller_number": "+919876543210",
        "language": "te",
    }
    res = await runtime.run_after_call_actions(db_session, tenant, "*", "call-ac", outcome)
    assert {r["action"]: r["status"] for r in res} == {
        "sheet_add_lead": "done", "whatsapp_send_followup": "done", "crm_add_lead_zoho": "done",
    }
    sheet = next(a for t, a in calls if t == "GOOGLESHEETS_SPREADSHEETS_VALUES_APPEND")
    assert sheet["spreadsheetId"] == "sheet1" and sheet["range"] == "'Leads'!A:Z"
    assert sheet["values"][0][1] == "Lakshmi Devi"
    zoho = next(a for t, a in calls if t == "ZOHO_CREATE_LEAD")
    assert zoho["Last_Name"] == "Devi" and zoho["First_Name"] == "Lakshmi"

    # Same call reported twice: nothing runs again.
    calls.clear()
    await runtime.run_after_call_actions(db_session, tenant, "*", "call-ac", outcome)
    assert calls == []

    only_sheet = await runtime.run_after_call_actions(
        db_session, tenant, "*", "call-filter", outcome, enabled_slugs=["googlesheets"]
    )
    assert [r["action"] for r in only_sheet] == ["sheet_add_lead"]

    opted = await runtime.run_after_call_actions(db_session, tenant, "*", "call-opt", {**outcome, "opt_out": True})
    by = {r["action"]: r for r in opted}
    assert by["whatsapp_send_followup"]["status"] == "skipped"
    assert by["crm_add_lead_zoho"]["status"] == "skipped"
    assert by["sheet_add_lead"]["status"] == "done"


@pytest.mark.asyncio
async def test_test_route_and_activity(client):
    headers, _ = await _owner(client)
    await _connect(client, headers, "googlecalendar")
    await _enable(client, headers, "*", [{"key": "calendar_find_free_slots"}])
    r = await client.post(
        "/connectors/actions/calendar_find_free_slots/test", json={"arguments": {"date": TOMORROW}}, headers=headers
    )
    assert r.status_code == 200 and r.json()["status"] == "done", r.text
    assert (await client.post("/connectors/actions/sheet_add_lead/test", json={}, headers=headers)).status_code == 404
    act = (await client.get("/connectors/activity", headers=headers)).json()
    assert act and act[0]["action"] == "calendar_find_free_slots" and act[0]["simulated"] is True


@pytest.mark.asyncio
async def test_business_deletion_purges_connections(client, db_session):
    headers, tenant = await _owner(client)
    await _connect(client, headers, "googlecalendar")
    from app.core.account_deletion import purge_tenant_records

    deleted = await purge_tenant_records(db_session, tenant)
    await db_session.commit()
    assert "connector_accounts" in deleted
    assert (await service.accounts_by_slug(db_session, tenant)) == {}


def test_filler_lines_cover_call_languages():
    for code in ("en", "hi", "te", "ta", "kn", "ml", "mr", "bn", "gu", "pa", "od"):
        assert catalog.filler_for(code + "-IN")
    assert catalog.filler_for("xx") == catalog.FILLERS["en"]
    assert catalog.filler_for("or-IN") == catalog.FILLERS["od"]


def test_free_slots_ignore_busy_blocks():
    data = {
        "busy": [{"start": f"{TOMORROW}T09:00:00+05:30", "end": f"{TOMORROW}T12:00:00+05:30"}],
        "free_slots": [{"start": f"{TOMORROW}T12:07:00+05:30", "end": f"{TOMORROW}T13:00:00+05:30"}],
    }
    slots = catalog.free_slots_from(data, {"date": TOMORROW}, {"slot_minutes": 30})
    assert [s.strftime("%H:%M") for s in slots] == ["12:15"]


@pytest.mark.asyncio
async def test_web_users_return_to_the_web_app(client, monkeypatch):
    monkeypatch.setattr(settings, "app_url", "https://app.example.in/")
    headers, _ = await _owner(client)
    r = await client.post("/connectors/googlesheets/connect?return_to=web", headers=headers)
    attempt = re.search(r"attempt=([^&]+)", r.json()["redirect_url"]).group(1)
    cb = await client.get(f"/connectors/callback?attempt={attempt}")
    assert cb.status_code == 303
    assert cb.headers["location"] == "https://app.example.in/connectors?slug=googlesheets&status=active"
    assert (await client.post("/connectors/googlesheets/connect?return_to=https://evil.example", headers=headers)).status_code == 422
