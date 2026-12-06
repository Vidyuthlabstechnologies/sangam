"""India launch rules beyond dialling order: AI disclosure, TRAI purpose,
do-not-call management with DPDP erasure, transcript retention, CSV export,
and the editable business profile."""
from datetime import datetime, timedelta

import pytest

from app.core import compliance
from app.core.tenants import TenantService
from app.models.campaign import CallCampaign, CampaignContact, DoNotCallEntry
from app.models.sangamitra_release import utcnow_naive

pytestmark = pytest.mark.asyncio


def test_opener_always_says_it_is_an_ai():
    assert compliance.disclosed_opener(None, "Clinic") is None
    assert compliance.disclosed_opener("Namaste Ravi ji", "Sharma Clinic") == "AI assistant from Sharma Clinic. Namaste Ravi ji"
    # Already disclosed, in any script, is left alone.
    line = "ನಮಸ್ಕಾರ, ನಾನು Sharma Clinic ನ AI ಸಹಾಯಕ"
    assert compliance.disclosed_opener(line, "Sharma Clinic") == line
    # "Said" is not "AI".
    assert compliance.disclosed_opener("I said hello", "X").startswith("AI assistant from X.")


async def test_business_profile_can_be_edited_and_validated(client, auth_headers):
    r = await client.patch(
        "/onboarding/business/me",
        json={"business_name": "Sharma Clinic", "gstin": "29abcde1234f1z5", "caller_id": "1600 123 456",
              "dlt_entity_id": "1201159183749281", "retention_days": 180},
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["business_name"] == "Sharma Clinic"
    assert body["gstin"] == "29ABCDE1234F1Z5"
    assert body["caller_id"] == "1600123456"
    assert body["retention_days"] == 180
    for bad in ({"gstin": "12345"}, {"caller_id": "9876543210"}, {"retention_days": 1}, {"dlt_entity_id": "abc"}):
        assert (await client.patch("/onboarding/business/me", json=bad, headers=auth_headers)).status_code == 422


async def test_promotional_campaign_needs_dlt_profile(client, auth_headers, current_actor, db_session, monkeypatch):
    from app.models.samvaad import SamvaadAgentBinding

    tid = str(current_actor.id)
    await TenantService(db_session).get_or_create(tid, owner_actor_id=current_actor.id, business_name="Shop")
    db_session.add(SamvaadAgentBinding(tenant_id=tid, app_id="sales", app_version=1, label="Sales",
                                       connection_id="c1", agent_phone_number="+918047168000"))
    await db_session.commit()
    r = await client.post("/campaigns", json={
        "name": "Diwali offer", "goal": "visit booked", "target_count": 1, "app_id": "sales",
        "purpose": "promotional", "consent_confirmed": True}, headers=auth_headers)
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["purpose"] == "promotional"
    await client.post(f"/campaigns/{cid}/contacts", json={"csv": "phone,name\n9876543210,Ravi\n"}, headers=auth_headers)
    blocked = await client.post(f"/campaigns/{cid}/start", headers=auth_headers)
    assert blocked.status_code == 409
    assert "DLT" in blocked.json()["detail"]


async def test_do_not_call_list_and_erasure(client, auth_headers, current_actor, db_session):
    tid = str(current_actor.id)
    campaign = CallCampaign(tenant_id=tid, created_by=current_actor.id, name="c", mode="simulation",
                            goal="g", target_count=1)
    db_session.add(campaign)
    await db_session.flush()
    db_session.add(CampaignContact(campaign_id=campaign.id, phone="+919876543210", name="Ravi",
                                   transcript=[{"role": "user", "content": "my address is ..."}],
                                   variables={"city": "Tumakuru"}, status="connected"))
    await db_session.commit()

    r = await client.post("/campaigns/do-not-call", json={"phone": "98765 43210", "erase": True}, headers=auth_headers)
    assert r.status_code == 201, r.text
    assert r.json()["calls_erased"] == 1
    contact = (await db_session.execute(
        CampaignContact.__table__.select().where(CampaignContact.campaign_id == campaign.id))).one()
    assert contact.transcript is None and contact.variables is None and contact.name == ""

    listed = (await client.get("/campaigns/do-not-call", headers=auth_headers)).json()
    assert [e["phone"] for e in listed] == ["+91******3210"]
    # An erasure request cannot be undone by the business.
    assert (await client.delete(f"/campaigns/do-not-call/{listed[0]['id']}", headers=auth_headers)).status_code == 409

    manual = await client.post("/campaigns/do-not-call", json={"phone": "+919000000001"}, headers=auth_headers)
    assert manual.status_code == 201
    entry = [e for e in (await client.get("/campaigns/do-not-call", headers=auth_headers)).json() if e["reason"] == "manual"][0]
    assert (await client.delete(f"/campaigns/do-not-call/{entry['id']}", headers=auth_headers)).status_code == 204


async def test_other_business_cannot_touch_my_do_not_call_entry(client, auth_headers, db_session):
    other = DoNotCallEntry(tenant_id="someone-else", phone="+919000000002", reason="manual")
    db_session.add(other)
    await db_session.commit()
    assert (await client.delete(f"/campaigns/do-not-call/{other.id}", headers=auth_headers)).status_code in (403, 404)


async def test_old_transcripts_are_purged(current_actor, db_session):
    tid = str(current_actor.id)
    tenant = await TenantService(db_session).get_or_create(tid, owner_actor_id=current_actor.id)
    tenant.retention_days = 30
    campaign = CallCampaign(tenant_id=tid, created_by=current_actor.id, name="c", mode="simulation",
                            goal="g", target_count=1)
    db_session.add(campaign)
    await db_session.flush()
    now = utcnow_naive()
    old = CampaignContact(campaign_id=campaign.id, phone="+919876543210", position=0, status="connected",
                          transcript=[{"role": "user", "content": "x"}], completed_at=now - timedelta(days=45))
    fresh = CampaignContact(campaign_id=campaign.id, phone="+919876543211", position=1, status="connected",
                            transcript=[{"role": "user", "content": "y"}], completed_at=now - timedelta(days=10))
    db_session.add_all([old, fresh])
    await db_session.commit()
    assert await compliance.purge_expired(db_session) == 1
    await db_session.refresh(old)
    await db_session.refresh(fresh)
    assert old.transcript is None
    assert fresh.transcript is not None


async def test_results_export_is_safe_csv(client, auth_headers, current_actor, db_session):
    tid = str(current_actor.id)
    campaign = CallCampaign(tenant_id=tid, created_by=current_actor.id, name="Diwali offer", mode="simulation",
                            goal="g", target_count=1)
    db_session.add(campaign)
    await db_session.flush()
    db_session.add(CampaignContact(campaign_id=campaign.id, phone="+919876543210", name="=HYPERLINK(\"x\")",
                                   status="connected", succeeded=True, summary="Booked a visit",
                                   dialed_at=datetime(2026, 12, 5, 6, 30)))
    await db_session.commit()
    r = await client.get(f"/campaigns/{campaign.id}/export.csv", headers=auth_headers)
    assert r.status_code == 200
    assert "Diwali-offer-results.csv" in r.headers["content-disposition"]
    text = r.content.decode("utf-8-sig")
    assert "'=HYPERLINK" in text
    assert "9876543210" not in text and "+91******3210" in text
    assert "2026-12-05 12:00" in text  # IST
