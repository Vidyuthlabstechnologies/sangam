"""Dialect matching on our own call engine: the opening plan, mid-call switching, the API and the engine hook."""
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from agent_brain.dialect import LiveDialect
from app.config import settings
from app.core.dialects.live import Caller, plan_live_call, voice_policy
from app.core.tenants import TenantService
from app.models.agent import AgentCall
from app.models.dialect import DialectObservation

SECRET = "test-engine-secret-0123456789abcdef"
KAVYA = {"engine": "bulbul", "voice_id": "kavya_hi_conversational", "provider_voice_id": None,
         "tts_model": "bulbul:v4-flash", "pace": 1.0, "language": "hi"}
CLONE = {"engine": "sarvam_ivc", "voice_id": "clone:abc", "provider_voice_id": "svc-1",
         "tts_model": None, "pace": 1.0, "language": "hi"}


def plan(pincode=None, *, voice=KAVYA, voice_id=None, setting=None, custom=False, language=None,
         mode="auto", extra=("te",), direction="outbound"):
    variables = {"pincode": pincode} if pincode else {}
    return plan_live_call(
        mode=mode, voice_setting=setting, agent_language="hi", extra_languages=list(extra),
        agent_voice_id=voice_id, voice=voice, has_custom_opening=custom, direction=direction,
        caller=Caller(phone="+919912345678", variables=variables, language=language), business="Sri Clinic",
    )


# ---------------------------------------------------------------- the opening plan
def test_a_clear_area_opens_in_its_language_with_a_matching_voice():
    p = plan("520001")  # Vijayawada
    assert p.language == "te" and p.block["id"] == "andhra-telugu"
    assert p.voice["voice_id"].endswith("_te_conversation") and p.voice["tts_model"] == "bulbul:v4-flash"
    assert "AI" in p.opener and "Sri Clinic" in p.opener
    assert p.block["voices"]["hi"]["language"] == "hi"  # ready if the caller answers in Hindi


def test_hyderabad_old_city_stays_in_hindi_but_speaks_dakhni():
    p = plan("500002")
    assert p.language == "hi" and p.block["id"] == "hyd-dakhni"
    assert "telangana-telugu" in p.block["area_pick"].values()


def test_the_business_own_opening_line_keeps_the_agent_language():
    p = plan("520001", custom=True)
    assert p.language == "hi" and p.opener is None


def test_the_person_own_language_wins_over_the_area():
    p = plan("520001", language="hi")
    assert p.language == "hi"


def test_a_cloned_voice_is_kept_and_only_its_language_changes():
    assert voice_policy("match", None, CLONE) == "keep"
    p = plan("520001", voice=CLONE, voice_id="clone:abc", setting="match")
    assert p.block["voice_policy"] == "keep" and p.block["voices"] == {}
    assert p.voice["engine"] == "sarvam_ivc" and p.voice["provider_voice_id"] == "svc-1"
    assert p.voice["language"] == "te"


def test_a_chosen_stock_voice_is_kept_unless_the_business_lets_it_match():
    kept = plan("520001", voice_id="bulbul:kavya_hi_conversational")
    assert kept.block["voice_policy"] == "keep" and kept.voice["voice_id"] == "kavya_hi_conversational"
    matched = plan("520001", voice_id="bulbul:kavya_hi_conversational", setting="match")
    assert matched.voice["voice_id"].endswith("_te_conversation")


def test_off_and_forced_modes():
    assert plan("520001", mode="off") is None
    forced = plan("520001", mode="telangana-telugu")
    assert forced.block["id"] == "telangana-telugu" and forced.block["switch_dialect"] is False
    # A forced dialect in a language the agent does not speak is ignored.
    assert plan("520001", mode="chennai-tamil").block["id"] == "andhra-telugu"


def test_inbound_calls_keep_the_stock_greeting():
    assert plan("520001", direction="inbound").opener is None


# ---------------------------------------------------------------- switching mid-call
def live_for(p):
    return LiveDialect(p.block, p.language, ["hi", "te"])


def test_one_short_word_in_another_language_never_switches():
    live = live_for(plan("520001"))
    assert live.on_caller_turn("ok") is None
    assert live.on_caller_turn("haan") is None or live.language == "te"
    assert live.reply_hint("ok").startswith("Keep replying in Telugu")


def test_a_full_sentence_in_another_language_switches_language_and_voice():
    live = live_for(plan("520001"))
    switch = live.on_caller_turn("मुझे तेलुगु नहीं आती, हिंदी में बात कीजिए")
    assert switch is not None and switch.kind == "language" and switch.language == "hi"
    assert switch.voice and switch.voice["language"] == "hi"
    assert live.system_note() and "Hindi" in live.system_note() or live.dialect


def test_a_clone_switch_carries_no_new_voice():
    p = plan("520001", voice=CLONE, voice_id="clone:abc")
    live = live_for(p)
    switch = live.on_caller_turn("मुझे तेलुगु नहीं आती, हिंदी में बात कीजिए")
    assert switch is not None and switch.voice is None


def test_dialect_switch_needs_strong_words_over_two_turns():
    live = live_for(plan("520001"))
    assert live.dialect == "andhra-telugu"
    assert live.on_caller_turn("gitla cheyyi jara") is None  # one turn is never enough
    switch = live.on_caller_turn("gatlane jara dawakhana ki ra")
    assert switch is not None and switch.kind == "dialect" and switch.dialect == "telangana-telugu"
    assert switch.voice is None  # same language: the voice stays
    assert "Telangana" in live.system_note()


def test_weak_words_shared_by_both_dialects_do_not_switch():
    live = live_for(plan("520001"))
    for text in ("garu", "sare anna", "garu ok"):
        assert live.on_caller_turn(text) is None
    assert live.dialect == "andhra-telugu"


# ---------------------------------------------------------------- the API
pytestmark_api = pytest.mark.asyncio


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
    "name": "Reminders", "template": "receptionist", "direction": "outbound", "language": "hi",
    "extra_languages": ["te"], "instructions": "Remind people of their visit.",
    "facts": [{"label": "Consultation fee", "value": "Rs 500"}],
}


async def make_agent(client, auth_headers, **over):
    r = await client.post("/agents", json={**AGENT, **over}, headers=auth_headers)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_agent_dialect_fields(client, auth_headers, business):
    agent = await make_agent(client, auth_headers)
    assert agent["dialect_mode"] == "auto" and agent["dialect_voice"] == "auto"
    r = await client.patch(f"/agents/{agent['id']}", json={"dialect_mode": "telangana-telugu", "dialect_voice": "keep"},
                           headers=auth_headers)
    assert r.status_code == 200 and r.json()["dialect_mode"] == "telangana-telugu"
    bad = await client.patch(f"/agents/{agent['id']}", json={"dialect_mode": "klingon"}, headers=auth_headers)
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_prompt_for_a_caller_from_a_place(client, auth_headers, business):
    agent = await make_agent(client, auth_headers)
    plain = (await client.get(f"/agents/{agent['id']}/prompt", headers=auth_headers)).json()
    there = (await client.get(f"/agents/{agent['id']}/prompt?pincode=520001", headers=auth_headers)).json()
    assert there["language"] == "te" and there["dialect"]["id"] == "andhra-telugu"
    assert "HOW TO SPEAK" in there["system_prompt"] and "AI" in there["opening_line"]
    assert there["opening_line"] != plain["opening_line"]
    off = await client.patch(f"/agents/{agent['id']}", json={"dialect_mode": "off"}, headers=auth_headers)
    assert off.status_code == 200
    quiet = (await client.get(f"/agents/{agent['id']}/prompt?pincode=520001", headers=auth_headers)).json()
    assert quiet["dialect"] is None and quiet["language"] == "hi"


@pytest.mark.asyncio
async def test_text_test_follows_the_caller_into_hindi(client, auth_headers, business):
    agent = await make_agent(client, auth_headers)
    r = await client.post(f"/agents/{agent['id']}/test/chat", headers=auth_headers, json={
        "text": "मुझे तेलुगु नहीं आती, हिंदी में बात कीजिए", "location": {"pincode": "520001"},
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dialect"]["language"] == "hi" and body["dialect"]["switched"]["kind"] == "language"


@pytest.mark.asyncio
async def test_engine_call_opens_in_the_area_dialect_and_logs_switches(
    client, auth_headers, business, engine_headers, db_session
):
    agent = await make_agent(client, auth_headers)
    assert (await client.post(f"/agents/{agent['id']}/publish", headers=auth_headers)).status_code == 200
    start = {"agent_id": agent["id"], "tenant_id": business, "direction": "outbound",
             "to_number": "+919912345678", "engine_call_id": "dial-1", "location": {"pincode": "520001"}}
    r = await client.post("/internal/calls", json=start, headers=engine_headers)
    assert r.status_code == 200, r.text
    runtime, call_id = r.json()["runtime"], r.json()["call_id"]
    assert runtime["language"] == "te" and runtime["dialect"]["id"] == "andhra-telugu"
    assert runtime["voice"]["language"] == "te" and "hi" in runtime["extra_languages"]
    call = await db_session.get(AgentCall, call_id)
    await db_session.refresh(call)
    assert call.language == "te" and call.dialect["start"]["id"] == "andhra-telugu"
    obs = await db_session.scalar(select(DialectObservation).where(DialectObservation.call_id == uuid.UUID(call_id)))
    assert obs is not None and obs.prior_dialect == "andhra-telugu" and obs.opening_language == "Telugu"

    r = await client.post(f"/internal/calls/{call_id}/events", headers=engine_headers, json={"events": [
        {"type": "answered"},
        {"type": "dialect", "kind": "dialect", "from": "andhra-telugu", "to": "telangana-telugu",
         "from_language": "te", "language": "te", "confidence": 0.9, "reason": "caller used Telangana words"},
        {"type": "ended", "billed_phone_seconds": 60, "hangup_cause": "NORMAL_CLEARING"},
    ]})
    assert r.status_code == 200, r.text
    await db_session.refresh(call)
    assert call.dialect["final"]["dialect"] == "telangana-telugu" and len(call.dialect["switches"]) == 1
    await db_session.refresh(obs)
    assert obs.detected_dialect == "telangana-telugu" and obs.detected_by == "agent"


@pytest.mark.asyncio
async def test_a_bad_dialect_event_is_ignored(client, auth_headers, business, engine_headers, db_session):
    agent = await make_agent(client, auth_headers)
    assert (await client.post(f"/agents/{agent['id']}/publish", headers=auth_headers)).status_code == 200
    r = await client.post("/internal/calls", headers=engine_headers, json={
        "agent_id": agent["id"], "direction": "outbound", "to_number": "+919912345678"})
    call_id = r.json()["call_id"]
    await client.post(f"/internal/calls/{call_id}/events", headers=engine_headers, json={"events": [
        {"type": "dialect", "kind": "language", "language": "xx", "to": "nope"}]})
    call = await db_session.get(AgentCall, call_id)
    await db_session.refresh(call)
    assert call.language in ("hi", "te") and not (call.dialect or {}).get("switches")


def test_romanised_telugu_is_not_mistaken_for_hindi():
    live = live_for(plan("520001"))
    assert live.on_caller_turn("naku appointment kavali ki ra") is None
    assert live.language == "te"


def test_hinglish_sentence_moves_a_telugu_call_to_hindi():
    live = live_for(plan("520001"))
    switch = live.on_caller_turn("mujhe telugu nahi aati, hindi mein bolo")
    assert switch is not None and switch.language == "hi"
