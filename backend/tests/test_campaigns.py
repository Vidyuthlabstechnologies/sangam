"""Bulk AI calling campaigns, in fixture mode.

What these pin: CSV contacts are normalised and DND/do-not-call numbers are
never dialled; a live campaign needs consent and calling hours (no credit); it keeps
exactly `concurrency` calls live and refills a line when a webhook frees one;
it stops dialling the moment the goal is met; opt-outs land on the do-not-call
list; simulations reach their target with scripted multilingual transcripts and
never touch the calling platform; and one business cannot see another's campaign.
"""
from datetime import datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.core import campaign_engine as engine
from app.config import settings
from app.core.tenants import TenantService
from app.core.samvaad import SamvaadClient
from app.models.campaign import CallCampaign, CampaignContact, CampaignStatus, DoNotCallEntry
from app.models.samvaad import SamvaadAgentBinding
from app.models.sangamitra_release import utcnow_naive
from tests.identity_tokens import login

pytestmark = pytest.mark.asyncio

APP_ID = "realty-caller"


@pytest_asyncio.fixture
async def tenant(current_actor, db_session):
    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(
        tid, owner_actor_id=current_actor.id, business_name="Sri Sai Developers"
    )
    db_session.add(SamvaadAgentBinding(
        tenant_id=tid, app_id=APP_ID, app_version=3, label="Sales",
        connection_id="conn-exotel-001", agent_phone_number="+918047168000",
    ))
    await db_session.commit()
    return tid


class Clock:
    """Moves the engine's notion of now; calls and windows follow it."""

    def __init__(self, monkeypatch):
        # 11:00 IST on a weekday: inside calling hours.
        self.now = datetime(2026, 11, 16, 5, 30)
        monkeypatch.setattr(engine, "utcnow_naive", lambda: self.now)

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def placed(monkeypatch):
    """Every outbound call the engine asks Samvaad to place, with its webhook URL."""
    calls: list[dict] = []
    real = SamvaadClient.create_outbound_call

    async def spy(self, **kwargs):
        attempt_id = await real(self, **kwargs)
        calls.append({**kwargs, "attempt_id": attempt_id})
        return attempt_id

    monkeypatch.setattr(SamvaadClient, "create_outbound_call", spy)
    return calls


def _csv(n: int, start: int = 0) -> str:
    lines = ["name,phone,language,plot_size"]
    for i in range(start, start + n):
        lines.append(f"Customer {i},98765{i:05d},te,200 sq yd")
    return "\n".join(lines)


async def _live_campaign(client, headers, **overrides):
    body = {
        "name": "Villa plots", "mode": "live", "app_id": APP_ID, "goal": "Site visit booked",
        "target_count": 2, "language": "Telugu", "concurrency": 3, "consent_confirmed": True,
        "success_variable": "visit_booked", "success_values": ["yes"], **overrides,
    }
    r = await client.post("/campaigns", json=body, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def _webhook(client, call, *, status="connected", duration=60.0, final=None):
    path = httpx.URL(call["webhook_url"]).path
    return await client.post(path, json={
        "attempt_id": call["attempt_id"], "status": status, "duration": duration,
        "interaction_id": "20261116/x", "final_agent_variables": final,
        "interaction_transcript": [
            {"role": "agent", "en_text": "Would you like to visit the site?"},
            {"role": "user", "en_text": "Yes, Saturday."},
        ],
    })


# ------------------------------------------------------------------ parsing


def test_csv_normalises_indian_numbers_and_keeps_extra_columns():
    text = (
        "Name,Mobile,Lang,DND,Plot Size\n"
        "Ravi,98765 43210,te,,200\n"
        "Asha,+91-91234-56789,hindi,no,\n"
        "Old,09123456780,,yes,\n"
        "Bad,12345,,,\n"
        "Intl,+14155550100,en,,\n"
    )
    good, bad = engine.parse_contacts_csv(text)
    assert [g["phone"] for g in good] == ["+919876543210", "+919123456789", "+919123456780", "+14155550100"]
    assert good[0]["language"] == "Telugu" and good[1]["language"] == "Hindi"
    assert good[0]["variables"] == {"plot_size": "200"}
    assert [g["dnd"] for g in good] == [False, False, True, False]
    assert bad == [{"line": 5, "reason": "phone number not recognised"}]


def test_csv_without_phone_column_is_rejected():
    with pytest.raises(Exception) as exc:
        engine.parse_contacts_csv("name,email\nA,a@b.c\n")
    assert "phone" in str(exc.value.detail)


async def test_upload_dedupes_and_suppresses_dnd(client, auth_headers, tenant, db_session):
    db_session.add(DoNotCallEntry(tenant_id=tenant, phone="+919876500001", reason="opted_out"))
    await db_session.commit()
    c = await _live_campaign(client, auth_headers)
    text = _csv(3) + "\nDup,9876500000,te,\nDnd,9000000001,te,\n"
    r = await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": text}, headers=auth_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    # 3 + Dnd row added; 1 duplicate; 1 on the do-not-call list.
    assert body["duplicates"] == 1
    assert body["suppressed"] == 1
    assert body["added"] == 3
    assert body["campaign"]["counts"] == {"pending": 3, "suppressed": 1}


# ------------------------------------------------------------------ live


async def test_live_campaign_needs_an_outbound_agent(client, auth_headers, tenant):
    r = await client.post("/campaigns", json={
        "name": "x", "mode": "live", "app_id": "not-mine", "goal": "g", "target_count": 1,
    }, headers=auth_headers)
    assert r.status_code == 404


async def test_calling_hours_must_stay_inside_trai_window(client, auth_headers, tenant):
    r = await client.post("/campaigns", json={
        "name": "x", "mode": "live", "app_id": APP_ID, "goal": "g", "target_count": 1,
        "window_start_hour": 8,
    }, headers=auth_headers)
    assert r.status_code == 422


async def test_live_start_requires_consent(client, auth_headers, tenant):
    c = await _live_campaign(client, auth_headers, consent_confirmed=False)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(2)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert r.status_code == 409
    assert "DND" in r.json()["detail"]


async def test_live_campaign_waits_outside_calling_hours(client, auth_headers, tenant, monkeypatch, placed):
    clock = Clock(monkeypatch)
    clock.now = datetime(2026, 11, 16, 16, 0)  # 21:30 IST
    c = await _live_campaign(client, auth_headers)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(4)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["status"] == "running"
    assert "calling hours" in r.json()["hold_reason"]
    assert placed == []


async def test_live_campaign_dials_in_parallel_refills_and_stops_at_target(
    client, auth_headers, tenant, monkeypatch, placed, db_session
):
    Clock(monkeypatch)
    c = await _live_campaign(client, auth_headers)  # target 2 bookings, 3 lines
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(8)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["counts"] == {"dialing": 3, "pending": 5}
    assert len(placed) == 3
    first = placed[0]
    assert first["agent_variables"]["plot_size"] == "200 sq yd"
    assert first["overrides"]["initial_language_name"] == "Telugu"
    assert first["user_phone_number"] == "+919876500000"

    # One booking: its line is refilled with the next contact.
    r = await _webhook(client, placed[0], final={"visit_booked": "Yes", "summary": "Booked Sat 11am"})
    assert r.status_code == 200, r.text
    assert len(placed) == 4
    # No answer: not a success, line refilled.
    await _webhook(client, placed[1], status="no_answer", duration=0)
    assert len(placed) == 5

    live = (await client.get(f"/campaigns/{c['id']}/live", headers=auth_headers)).json()
    assert live["campaign"]["success_count"] == 1
    assert live["progress"] == 0.5
    assert live["simulated"] is False
    assert len(live["active"]) == 3
    assert live["recent"][0]["summary"] in ("Did not pick up.", "Booked Sat 11am")
    assert all("*" in a["phone"] for a in live["active"])  # never the full number

    # Second booking meets the goal: queue is skipped, nobody else is dialled.
    await _webhook(client, placed[2], final={"visit_booked": "yes"})
    live = (await client.get(f"/campaigns/{c['id']}/live", headers=auth_headers)).json()
    assert live["campaign"]["status"] == "target_reached"
    assert live["campaign"]["counts"]["skipped"] == 3
    assert len(placed) == 5
    # Webhook retries do not double count.
    await _webhook(client, placed[2], final={"visit_booked": "yes"})
    live = (await client.get(f"/campaigns/{c['id']}/live", headers=auth_headers)).json()
    assert live["campaign"]["success_count"] == 2

    detail = (await client.get(
        f"/campaigns/{c['id']}/contacts/{live['recent'][0]['id']}", headers=auth_headers
    )).json()
    assert detail["transcript"][1]["content"] == "Yes, Saturday."


async def test_opt_out_lands_on_do_not_call_list(client, auth_headers, tenant, monkeypatch, placed, db_session):
    Clock(monkeypatch)
    c = await _live_campaign(client, auth_headers, concurrency=1)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(2)}, headers=auth_headers)
    await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    await _webhook(client, placed[0], final={"opt_out": "true"})
    dnc = (await db_session.execute(select(DoNotCallEntry.phone).where(DoNotCallEntry.tenant_id == tenant))).scalars().all()
    assert "+919876500000" in dnc

    # A later campaign never dials them.
    c2 = await _live_campaign(client, auth_headers)
    r = await client.post(f"/campaigns/{c2['id']}/contacts", json={"csv": _csv(1)}, headers=auth_headers)
    assert r.json()["suppressed"] == 1


async def test_live_campaign_calls_without_any_balance(client, auth_headers, tenant, monkeypatch, placed, db_session):
    """Billing is gone: a business with a bound agent dials with a zero balance."""
    Clock(monkeypatch)
    row = await TenantService(db_session).get(tenant)
    assert row.call_balance_paise == 0
    c = await _live_campaign(client, auth_headers, concurrency=1)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(3)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert r.status_code == 200 and r.json()["hold_reason"] is None
    await _webhook(client, placed[0], status="busy", duration=0)
    assert len(placed) == 2


async def test_tick_route_is_off_without_a_secret(client, monkeypatch):
    monkeypatch.setattr(settings, "campaign_tick_secret", None)
    assert (await client.post("/campaigns/tick")).status_code == 404


async def test_tick_rejects_a_wrong_secret(client, monkeypatch):
    monkeypatch.setattr(settings, "campaign_tick_secret", "s3cret-tick-value")
    r = await client.post("/campaigns/tick", headers={"X-Scheduler-Secret": "nope"})
    assert r.status_code == 401


async def test_tick_resumes_a_campaign_when_calling_hours_open(
    client, auth_headers, tenant, monkeypatch, placed, db_session
):
    """Nobody has the app open and no call is in flight: only the scheduler moves it."""
    # The test database is shared; park campaigns other tests left running.
    await db_session.execute(
        update(CallCampaign).where(CallCampaign.status == CampaignStatus.RUNNING).values(status=CampaignStatus.PAUSED)
    )
    await db_session.commit()
    monkeypatch.setattr(settings, "campaign_tick_secret", "s3cret-tick-value")
    clock = Clock(monkeypatch)
    clock.now = datetime(2026, 11, 16, 3, 0)  # 08:30 IST, before calling hours
    c = await _live_campaign(client, auth_headers, concurrency=2)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(4)}, headers=auth_headers)
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert "calling hours" in r.json()["hold_reason"] and placed == []

    clock.now = datetime(2026, 11, 16, 3, 45)  # 09:15 IST
    r = await client.post("/campaigns/tick", headers={"X-Scheduler-Secret": "s3cret-tick-value"})
    assert r.status_code == 200, r.text
    assert r.json() == {"running": 1, "advanced": 1, "failed": 0, "transcripts_purged": 0}
    assert len(placed) == 2
    # A second tick with both lines busy dials nobody new.
    await client.post("/campaigns/tick", headers={"X-Scheduler-Secret": "s3cret-tick-value"})
    assert len(placed) == 2


async def test_pause_stops_new_calls(client, auth_headers, tenant, monkeypatch, placed):
    Clock(monkeypatch)
    c = await _live_campaign(client, auth_headers, concurrency=1)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(3)}, headers=auth_headers)
    await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    assert (await client.post(f"/campaigns/{c['id']}/pause", headers=auth_headers)).json()["status"] == "paused"
    await _webhook(client, placed[0], status="no_answer", duration=0)
    assert len(placed) == 1
    r = await client.post(f"/campaigns/{c['id']}/resume", headers=auth_headers)
    assert r.json()["status"] == "running"
    assert len(placed) == 2


# ------------------------------------------------------------------ simulation


async def test_demo_simulation_reaches_target_without_dialling(client, auth_headers, tenant, monkeypatch, placed):
    clock = Clock(monkeypatch)
    r = await client.post("/campaigns/demo", json={"contacts": 200, "target_count": 20, "concurrency": 80},
                          headers=auth_headers)
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["mode"] == "simulation"
    assert c["counts"] == {"dialing": 80, "pending": 120}

    # Mid-call: the board shows live conversation lines in the contact's language.
    clock.advance(30)
    live = (await client.get(f"/campaigns/{c['id']}/live", headers=auth_headers)).json()
    assert live["simulated"] is True
    lines = [a["line"]["content"] for a in live["active"] if a["line"]]
    assert lines, live["active"][:3]
    assert any(any("\u0c00" <= ch <= "\u0c7f" for ch in t) for t in lines)  # Telugu script

    for _ in range(40):
        clock.advance(20)
        live = (await client.get(f"/campaigns/{c['id']}/live", headers=auth_headers)).json()
        if live["campaign"]["status"] != "running":
            break
    assert live["campaign"]["status"] == "target_reached"
    assert live["campaign"]["success_count"] >= 20
    assert live["progress"] == 1.0
    vs = live["versus_telecaller"]
    assert vs["one_telecaller_seconds"] > vs["ai_elapsed_seconds"]
    assert vs["telecallers_to_match"] >= 2
    assert placed == []  # nothing reached the calling platform

    booked = (await client.get(f"/campaigns/{c['id']}/contacts?succeeded=true&limit=5", headers=auth_headers)).json()
    detail = (await client.get(f"/campaigns/{c['id']}/contacts/{booked[0]['id']}", headers=auth_headers)).json()
    assert detail["summary"].startswith("Interested")
    assert len(detail["transcript"]) >= 6
    assert detail["transcript"][0]["role"] == "agent"


async def test_simulation_is_deterministic_per_contact(tenant, db_session):
    from app.models.campaign import CallCampaign

    campaign = CallCampaign(tenant_id=tenant, created_by=tenant, name="s", mode="simulation", goal="g",
                            target_count=1, language="Hindi", success_values=["true"])
    contact = CampaignContact(name="Rahul Sharma", phone="+919000000001", language="Hindi")
    import uuid
    contact.id = uuid.uuid4()
    contact.attempts = 1
    now = utcnow_naive()
    assert engine.plan_simulated_call(campaign, contact, now) == engine.plan_simulated_call(campaign, contact, now)


# ------------------------------------------------------------------ isolation


async def test_other_business_cannot_see_campaign(client, auth_headers, tenant):
    c = (await client.post("/campaigns/demo", json={"contacts": 10, "start": False}, headers=auth_headers)).json()
    from app.api.dependencies import get_current_actor
    from app.main import app

    app.dependency_overrides.pop(get_current_actor, None)
    token, _ = await login(client, name="Stranger")
    h = {"Authorization": f"Bearer {token}"}
    assert (await client.get(f"/campaigns/{c['id']}/live", headers=h)).status_code == 404
    assert (await client.post(f"/campaigns/{c['id']}/start", headers=h)).status_code == 404
    assert (await client.get("/campaigns", headers=h)).json() == []


def test_dialling_pauses_when_live_calls_should_cover_the_goal():
    from app.models.campaign import CallCampaign

    c = CallCampaign(target_count=10, success_count=6)
    # 40 finished, 6 yes: 15% hit rate. 30 live calls are expected to bring ~4.5 more.
    assert engine._enough_in_flight(c, {"connected": 20, "no_answer": 20, "dialing": 30}) is not None
    # Only 10 live: ~1.5 more expected, not enough; keep dialling.
    assert engine._enough_in_flight(c, {"connected": 20, "no_answer": 20, "dialing": 10}) is None
    # Too few finished calls to know the hit rate yet.
    assert engine._enough_in_flight(c, {"connected": 5, "dialing": 30}) is None


def test_dialling_stops_short_of_overshooting_the_goal():
    """Once the hit rate is known, only enough new calls are placed to reach the goal (plus a margin)."""
    from app.core import campaign_engine as engine
    from app.models.campaign import CallCampaign, ContactStatus

    c = CallCampaign(target_count=50, success_count=10, concurrency=100)
    # 40 finished, 10 yes: 25% hit rate. 20 live are worth about 5 more.
    by_status = {ContactStatus.CONNECTED: 30, ContactStatus.NO_ANSWER: 10, ContactStatus.DIALING: 20}
    assert engine._dials_needed(c, by_status) == 168  # (50-10-5)/0.25 * 1.2
    c.success_count = 48
    assert engine._dials_needed(c, by_status) == 0  # live calls already cover the last 2
    assert engine._dials_needed(c, {ContactStatus.CONNECTED: 5}) is None  # rate not known yet


def test_long_running_live_calls_count_as_likely_yeses():
    """Failures end in seconds and yeses take minutes, so a call that has run long is probably a yes."""
    from app.core import campaign_engine as engine
    from app.models.campaign import CallCampaign, ContactStatus

    # 30 quick failures (10-20 s) and 10 yeses (150-240 s) have finished: a flat rate says 25%.
    finished = [(10.0 + i % 10, False) for i in range(30)] + [(150.0 + i * 10, True) for i in range(10)]
    # 20 calls are 2 minutes in: every finished call that lasted that long was a yes.
    expected = engine.expected_yeses_from_live(finished, [120.0] * 20)
    assert expected == 20
    # Calls 5 s in look like the whole finished pile.
    assert engine.expected_yeses_from_live(finished, [5.0] * 4) == 1
    # A call older than any finished one is judged by the longest finished calls.
    assert engine.expected_yeses_from_live(finished, [999.0]) == 1
    assert engine.expected_yeses_from_live([], [60.0]) == 0

    c = CallCampaign(target_count=50, success_count=10, concurrency=100)
    by_status = {ContactStatus.CONNECTED: 10, ContactStatus.NO_ANSWER: 30, ContactStatus.DIALING: 20}
    # Flat rate: 20 live are worth 5, so dialling continues; duration-aware: they are worth 20.
    assert engine._enough_in_flight(c, by_status) is None
    c.success_count = 31
    assert engine._enough_in_flight(c, by_status, expected_live=20.0) is not None
    c.success_count = 10
    # Projected rate (10+20)/60 = 50%; 20 more yeses needed: 40 calls, plus 20% margin.
    assert engine._dials_needed(c, by_status, expected_live=20.0) == 48


async def test_callback_request_reaches_the_call_inbox(client, auth_headers, tenant, monkeypatch, placed, db_session):
    """'Our team will call you back' must put the person in the business's inbox."""
    Clock(monkeypatch)
    c = await _live_campaign(client, auth_headers, concurrency=1)
    await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": _csv(2)}, headers=auth_headers)
    await client.post(f"/campaigns/{c['id']}/start", json={}, headers=auth_headers)
    await _webhook(client, placed[0], final={"callback_requested": "yes", "callback_time": "after 6 pm",
                                             "summary": "Busy now, asked for an evening call"})
    # Retried webhook: still one entry.
    await _webhook(client, placed[0], final={"callback_requested": "yes"})
    inbox = (await client.get("/agent-callbacks", headers=auth_headers)).json()
    items = inbox if isinstance(inbox, list) else inbox.get("items", inbox.get("callbacks", []))
    assert len(items) == 1
    entry = items[0]
    assert entry["preferred_time"] == "after 6 pm"
    assert "evening call" in (entry.get("notes") or "")
