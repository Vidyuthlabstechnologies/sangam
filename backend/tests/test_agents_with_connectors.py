"""The agent brain with the connectors module (PR 24): connector tools reach
the runtime and run through the call engine's tool route. Skipped until both
are on the same branch."""
import re
import uuid
from datetime import datetime, timedelta

import pytest

connectors = pytest.importorskip("app.core.connectors")

from app.config import settings  # noqa: E402
from tests.identity_tokens import login  # noqa: E402

pytestmark = pytest.mark.asyncio
SECRET = "test-engine-secret-0123456789abcdef"


async def test_calendar_tools_in_runtime_and_tool_route(client, monkeypatch):
    from app.core.connectors import catalog

    monkeypatch.setattr(settings, "call_engine_secret", SECRET)
    engine = {"X-Call-Engine-Secret": SECRET}
    token, _ = await login(client, name=f"owner-{uuid.uuid4().hex[:6]}")
    headers = {"Authorization": f"Bearer {token}"}

    r = await client.post("/connectors/googlecalendar/connect", headers=headers)
    attempt = re.search(r"attempt=([^&]+)", r.json()["redirect_url"]).group(1)
    assert (await client.get(f"/connectors/callback?attempt={attempt}")).status_code == 200

    r = await client.post("/agents", headers=headers, json={
        "name": "Bookings", "instructions": "Book eye tests.", "language": "en",
        "direction": "inbound", "connectors": ["googlecalendar"]})
    agent = r.json()
    r = await client.put(f"/connectors/agents/{agent['id']}/actions", headers=headers,
                         json={"actions": [{"key": "calendar_find_free_slots"}, {"key": "calendar_book_slot"}]})
    assert r.status_code == 200, r.text

    r = await client.post("/internal/calls", headers=engine,
                          json={"agent_id": agent["id"], "from_number": "+919900000001"})
    body = r.json()
    names = {t["function"]["name"] for t in body["runtime"]["tools"]}
    assert {"calendar_find_free_slots", "calendar_book_slot", "transfer_to_human"} <= names

    tomorrow = (datetime.now(catalog.IST).date() + timedelta(days=1)).isoformat()
    r = await client.post(f"/internal/calls/{body['call_id']}/tools/calendar_find_free_slots", headers=engine,
                          json={"arguments": {"date": tomorrow, "part_of_day": "morning"}})
    assert r.json()["status"] == "done" and r.json()["say"]

    r = await client.post(f"/internal/calls/{body['call_id']}/events", headers=engine, json={"events": [
        {"type": "answered"}, {"type": "ended", "hangup_cause": "NORMAL_CLEARING"}]})
    assert r.json()["status"] == "completed"
