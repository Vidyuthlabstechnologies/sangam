"""Dialect matching, in fixture mode.

What these pin: every pack discloses the AI in its opener; the area prior
picks the right Hyderabad dialect from pincode, address and landline, but a
mobile number alone picks nothing; the person's own language and an explicit
dialect column always win; the classifier tells the dialects apart from the
caller's words; campaigns and single calls send the dialect variables without
ever letting them displace the AI disclosure; what the caller actually spoke is
logged and becomes the next call's opening dialect; the training corpus is
opt-in and redacted; and DPDP erasure forgets a person's dialect history.
"""
import uuid
from datetime import datetime, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core import campaign_engine as engine
from app.core.dialects import load_catalog, plan_call, prompt, resolve
from app.core.dialects.classifier import classify_text
from app.core.dialects.tracking import phone_key, redact
from app.core.samvaad import SamvaadClient
from app.core.tenants import TenantService
from app.models.actor import Role
from app.models.dialect import DialectCorpusSample, DialectObservation
from app.models.samvaad import SamvaadAgentBinding
from app.models.sangamitra_release import TenantWalletModel

pytestmark = pytest.mark.asyncio

APP_ID = "realty-caller"


@pytest.fixture(autouse=True)
def midday(monkeypatch):
    """Calls go out only 9am to 9pm IST, so hold the engine's clock at 11am IST."""
    noon = datetime.now(timezone.utc).replace(tzinfo=None, hour=5, minute=30)
    monkeypatch.setattr(engine, "utcnow_naive", lambda: noon)


# ------------------------------------------------------------------ packs


def test_catalog_is_consistent_and_every_opener_discloses_ai():
    catalog = load_catalog()
    assert {"hyd-dakhni", "telangana-telugu", "andhra-telugu", "hyd-it-hinglish"} <= set(catalog.packs)
    for pack in catalog.packs.values():
        line = prompt.opener(pack, "Ravi Kumar", "Sri Sai Developers")
        assert "AI" in line and "Sri Sai Developers" in line and "Ravi" in line
        assert "{" not in prompt.opener(pack, "", "X")
        assert pack.avoid, f"{pack.id} must say what to avoid so it never turns into a caricature"
        assert pack.cues.strong


def test_style_guide_stays_short_enough_for_agent_variables():
    for pack in load_catalog().packs.values():
        assert len(prompt.style_guide(pack)) <= prompt.MAX_STYLE_CHARS


# ------------------------------------------------------------------ prior


@pytest.mark.parametrize(
    ("variables", "phone", "expected"),
    [
        ({"pincode": "500002"}, None, "hyd-dakhni"),  # Charminar
        ({"address": "12-2-826, Tolichowki, Hyderabad"}, None, "hyd-dakhni"),
        ({"address": "Flat 401, KPHB Colony, Kukatpally"}, None, "andhra-telugu"),
        ({"area": "Gachibowli"}, None, "hyd-it-hinglish"),
        ({"pincode": "500039"}, None, "telangana-telugu"),  # Uppal
        ({"city": "Warangal"}, None, "telangana-telugu"),
        ({"pincode": "520010"}, None, "andhra-telugu"),  # Vijayawada, by prefix
        ({}, "+918702345678", "telangana-telugu"),  # Warangal landline 0870
        ({}, "+918662345678", "andhra-telugu"),  # Vijayawada landline 0866
    ],
)
def test_area_prior_picks_the_local_dialect(variables, phone, expected):
    assert resolve(variables=variables, phone=phone).dialect_id == expected


def test_a_mobile_number_alone_picks_nothing():
    choice = resolve(variables={}, phone="+919876543210")
    assert choice.pack is None and choice.sources == []
    assert plan_call(
        mode="auto", variables={}, phone="+919876543210", contact_language=None, default_language="English",
        learned=None, owner_opener=None, name="", business="X",
    ) is None


def test_the_persons_language_wins_over_the_area():
    # Old City address, but the contact's language is Telugu: a Telugu pack, never Dakhni Hindi.
    choice = resolve(variables={"pincode": "500002"}, language="Telugu")
    assert choice.pack is not None and choice.pack.language == "Telugu"


def test_explicit_dialect_column_and_history_beat_the_area():
    assert resolve(variables={"pincode": "500002", "dialect": "andhra-telugu"}).dialect_id == "andhra-telugu"
    learned = resolve(variables={"area": "Gachibowli"}, learned=("telangana-telugu", 0.9))
    assert learned.dialect_id == "telangana-telugu"
    assert learned.sources[0]["source"] == "learned"


def test_business_opener_wins_and_off_means_off():
    plan = plan_call(
        mode="auto", variables={"pincode": "500002"}, phone=None, contact_language=None,
        default_language="English", learned=None, owner_opener="Hello {name}", name="Ravi", business="X",
    )
    assert plan is not None and plan.opener is None and plan.language == "Hindi"
    assert plan_call(
        mode="off", variables={"pincode": "500002"}, phone=None, contact_language=None,
        default_language="English", learned=None, owner_opener=None, name="Ravi", business="X",
    ) is None


# ------------------------------------------------------------------ listening


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("జర చెప్పండి, ఏంది విషయం? గిట్లనే ఉంటదా రేటు?", "telangana-telugu"),
        ("చెప్పండి అండి, కొంచెం బిజీగా ఉన్నానండి. రేటు ఎంత ఉంటుందండి?", "andhra-telugu"),
        ("Hau bolo, abhi nakko, kaiku call kiye?", "hyd-dakhni"),
        ("Actually I'm in a meeting, can you WhatsApp me the details? Weekend slot is fine.", "hyd-it-hinglish"),
    ],
)
def test_classifier_tells_the_dialects_apart(text, expected):
    found = classify_text(text)
    assert found.dialect == expected, found.to_dict()
    assert found.confidence > 0.35


def test_classifier_says_nothing_without_evidence():
    assert classify_text("").dialect is None
    assert classify_text("Book me for Friday").confidence < 0.35


def test_redaction_strips_numbers_emails_and_names():
    out = redact(
        [{"role": "user", "content": "I am Ravi Kumar, call 98765 43210 or ravi@example.com"}], ["Ravi Kumar"]
    )
    text = out[0]["content"]
    assert "Ravi" not in text and "98765" not in text and "example.com" not in text


# ------------------------------------------------------------------ live calls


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


@pytest.fixture
def placed(monkeypatch):
    from datetime import datetime

    monkeypatch.setattr(engine, "now", lambda: datetime(2026, 12, 5, 6, 30))  # 12:00 IST
    calls: list[dict] = []
    real = SamvaadClient.create_outbound_call

    async def spy(self, **kwargs):
        attempt_id = await real(self, **kwargs)
        calls.append({**kwargs, "attempt_id": attempt_id})
        return attempt_id

    monkeypatch.setattr(SamvaadClient, "create_outbound_call", spy)
    return calls


async def _start_campaign(client, headers, csv_text, **overrides):
    body = {
        "name": "Plots", "mode": "live", "app_id": APP_ID, "goal": "Visit booked", "target_count": 5,
        "language": "English", "concurrency": 5, "consent_confirmed": True, "success_variable": "visit_booked",
        "success_values": ["yes"], **overrides,
    }
    c = (await client.post("/campaigns", json=body, headers=headers)).json()
    r = await client.post(f"/campaigns/{c['id']}/contacts", json={"csv": csv_text}, headers=headers)
    assert r.status_code == 200, r.text
    r = await client.post(f"/campaigns/{c['id']}/start", json={}, headers=headers)
    assert r.status_code == 200, r.text
    return c


async def _webhook(client, call, *, final=None, turns=None, status="connected"):
    return await client.post(httpx.URL(call["webhook_url"]).path, json={
        "attempt_id": call["attempt_id"], "status": status, "duration": 60.0,
        "final_agent_variables": final, "interaction_transcript": turns or [],
    })


async def test_campaign_opens_each_contact_in_their_dialect(client, auth_headers, tenant, placed, db_session):
    csv_text = "\n".join([
        "name,phone,pincode,area,caller_is_ai",
        "Ayesha Khan,9876500001,500002,,false",
        "Srinivas Rao,9876500002,,KPHB Colony,",
        "Priya Menon,9876500003,,Gachibowli,",
        "No Area,9876500004,,,",
    ])
    c = await _start_campaign(client, auth_headers, csv_text)
    by_phone = {p["user_phone_number"]: p for p in placed}
    old_city = by_phone["+919876500001"]
    assert old_city["agent_variables"]["dialect_id"] == "hyd-dakhni"
    assert old_city["overrides"]["initial_language_name"] == "Hindi"
    assert "AI" in old_city["overrides"]["initial_bot_message"]
    # A CSV column can never switch the AI disclosure off, dialect or not.
    assert old_city["agent_variables"]["caller_is_ai"] == "true"
    assert by_phone["+919876500002"]["agent_variables"]["dialect_id"] == "andhra-telugu"
    assert by_phone["+919876500003"]["overrides"]["initial_language_name"] == "English"
    no_area = by_phone["+919876500004"]
    assert "dialect_id" not in no_area["agent_variables"]
    assert no_area["overrides"]["initial_language_name"] == "English"

    contacts = (await client.get(f"/campaigns/{c['id']}/contacts", headers=auth_headers)).json()
    rows = contacts["items"] if isinstance(contacts, dict) else contacts
    assert {r["dialect"] for r in rows} == {"hyd-dakhni", "andhra-telugu", "hyd-it-hinglish", None}
    observations = (await db_session.execute(
        select(DialectObservation).where(DialectObservation.tenant_id == tenant)
    )).scalars().all()
    assert len(observations) == 3
    assert all(o.status == "dialing" for o in observations)


async def test_what_the_caller_spoke_is_logged_and_learned(client, auth_headers, tenant, placed, db_session):
    # Gachibowli says IT English, but the person answers in Telangana Telugu.
    await _start_campaign(client, auth_headers, "name,phone,area\nRamesh,9876500011,Gachibowli")
    first = placed[0]
    assert first["agent_variables"]["dialect_id"] == "hyd-it-hinglish"
    r = await _webhook(client, first, final={"caller_dialect": "telangana-telugu", "visit_booked": "yes"})
    assert r.status_code == 200, r.text
    obs = (await db_session.execute(
        select(DialectObservation).where(DialectObservation.tenant_id == tenant)
    )).scalar_one()
    await db_session.refresh(obs)
    assert (obs.prior_dialect, obs.detected_dialect, obs.detected_by) == (
        "hyd-it-hinglish", "telangana-telugu", "agent"
    )
    assert obs.status == "connected" and obs.succeeded is True

    stats = (await client.get("/dialects/stats", headers=auth_headers)).json()
    row = stats["by_dialect"][0]
    assert row["dialect"] == "hyd-it-hinglish" and row["goals_met"] == 1 and row["prior_accuracy"] == 0.0

    # Next campaign to the same person opens in what they actually spoke.
    await _start_campaign(client, auth_headers, "name,phone,area\nRamesh,9876500011,Gachibowli")
    assert placed[-1]["agent_variables"]["dialect_id"] == "telangana-telugu"
    assert placed[-1]["overrides"]["initial_language_name"] == "Telugu"


async def test_corpus_is_opt_in_and_redacted(client, auth_headers, tenant, placed, db_session):
    turns = [
        {"role": "agent", "text": "నమస్తే Srinivas గారు", "en_text": "Hello Srinivas"},
        {"role": "user", "text": "జర చెప్పండి, ఏంది విషయం? నా నంబర్ 98765 00021", "en_text": "Tell me"},
        {"role": "user", "text": "గిట్లనే ఉంటదా రేటు? మస్తు ఉంది", "en_text": "Is the rate like this?"},
    ]
    await _start_campaign(client, auth_headers, "name,phone,language\nSrinivas Reddy,9876500021,te")
    await _webhook(client, placed[0], turns=turns)
    mine = select(DialectCorpusSample).where(DialectCorpusSample.tenant_id == tenant)
    assert (await db_session.execute(mine)).first() is None  # not opted in

    r = await client.patch("/onboarding/business/me", json={"dialect_training_opt_in": True}, headers=auth_headers)
    assert r.status_code == 200 and r.json()["dialect_training_opt_in"] is True
    await _start_campaign(client, auth_headers, "name,phone,language\nSrinivas Reddy,9876500022,te")
    await _webhook(client, placed[-1], turns=turns)
    sample = (await db_session.execute(mine)).scalar_one()
    assert sample.dialect == "telangana-telugu"
    blob = str(sample.turns)
    assert "Srinivas" not in blob and "98765" not in blob

    assert (await client.get("/dialects/corpus/export.jsonl", headers=auth_headers)).status_code == 403


async def test_admin_exports_the_corpus_as_chat_jsonl(client, auth_headers, current_actor, db_session):
    current_actor.roles = [Role.ADMIN]
    db_session.add(DialectCorpusSample(
        tenant_id="t1", phone_key="k", observation_id=current_actor.id, dialect="andhra-telugu",
        language="Telugu", confidence=0.9,
        turns=[{"role": "agent", "content": "నమస్కారం అండి"}, {"role": "user", "content": "చెప్పండి అండి"}],
    ))
    await db_session.commit()
    r = await client.get("/dialects/corpus/export.jsonl", headers=auth_headers)
    assert r.status_code == 200
    import json

    lines = [json.loads(x) for x in r.text.splitlines()]
    mine = next(x for x in lines if x["messages"][-1]["content"] == "చెప్పండి అండి")
    assert [m["role"] for m in mine["messages"]] == ["system", "assistant", "user"]


async def test_single_call_uses_the_pincode(client, auth_headers, tenant, placed):
    r = await client.post("/voice-agents/calls", json={
        "app_id": APP_ID, "user_phone_number": "9876500031", "pincode": "500064", "name": "Imran",
    }, headers=auth_headers)
    assert r.status_code == 202, r.text
    assert r.json()["dialect"] == "hyd-dakhni"
    call = placed[0]
    assert call["overrides"]["initial_language_name"] == "Hindi"
    assert "Imran" in call["overrides"]["initial_bot_message"]
    assert call["agent_variables"]["caller_is_ai"] == "true"

    r = await client.post("/voice-agents/calls", json={
        "app_id": APP_ID, "user_phone_number": "9876500032", "pincode": "500064", "dialect": "off",
    }, headers=auth_headers)
    assert r.json()["dialect"] is None
    assert "dialect_id" not in placed[-1]["agent_variables"]
    bad = await client.post("/voice-agents/calls", json={
        "app_id": APP_ID, "user_phone_number": "9876500033", "dialect": "klingon",
    }, headers=auth_headers)
    assert bad.status_code == 422


async def test_erasure_forgets_dialect_history(client, auth_headers, tenant, placed, db_session):
    await _start_campaign(client, auth_headers, "name,phone,area\nRamesh,9876500041,Gachibowli")
    await _webhook(client, placed[0], final={"caller_dialect": "telangana-telugu"})
    key = phone_key(tenant, "+919876500041")
    assert (await db_session.execute(select(DialectObservation).where(DialectObservation.phone_key == key))).first()
    r = await client.post(
        "/campaigns/do-not-call", json={"phone": "9876500041", "erase": True}, headers=auth_headers
    )
    assert r.status_code in (200, 201), r.text
    db_session.expire_all()
    assert (await db_session.execute(select(DialectObservation).where(DialectObservation.phone_key == key))).first() is None


async def test_tenant_deletion_purges_dialect_tables(db_session):
    from app.core.account_deletion import purge_tenant_records

    db_session.add(DialectObservation(tenant_id="gone", phone_key="k"))
    await db_session.commit()
    deleted = await purge_tenant_records(db_session, "gone")
    assert "dialect_observations" in deleted


# ------------------------------------------------------------------ API


async def test_dialect_api_lists_resolves_classifies_and_previews(client, auth_headers, tenant):
    packs = (await client.get("/dialects", headers=auth_headers)).json()["packs"]
    assert {p["id"] for p in packs} >= {"hyd-dakhni", "telangana-telugu"}
    full = (await client.get("/dialects/hyd-dakhni", headers=auth_headers)).json()
    assert full["style_guide"] and full["tts"]["speaker"]
    assert (await client.get("/dialects/nope", headers=auth_headers)).status_code == 404

    r = (await client.post("/dialects/resolve", json={"address": "Charminar, Hyderabad"}, headers=auth_headers)).json()
    assert r["dialect"] == "hyd-dakhni" and r["opening_language"] == "Hindi" and "AI" in r["opener"]
    r = (await client.post("/dialects/resolve", json={"phone": "9876543210"}, headers=auth_headers)).json()
    assert r["dialect"] is None

    r = (await client.post("/dialects/classify", json={"text": "hau, nakko re"}, headers=auth_headers)).json()
    assert r["dialect"] == "hyd-dakhni"

    r = await client.post("/dialects/telangana-telugu/preview", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["speaker"] == load_catalog().packs["telangana-telugu"].tts.speaker
    block = (await client.get("/dialects/agent-prompt", headers=auth_headers)).json()["block"]
    assert "{{dialect_style}}" in block and "caller_dialect" in block


async def test_demo_simulation_shows_dialects(client, auth_headers, tenant, db_session):
    r = await client.post("/campaigns/demo", json={"contacts": 20, "start": True}, headers=auth_headers)
    assert r.status_code == 201, r.text
    rows = (await db_session.execute(
        select(engine.CampaignContact).where(engine.CampaignContact.campaign_id == uuid.UUID(r.json()["id"]))
    )).scalars().all()
    assert {"hyd-dakhni"} <= {c.dialect for c in rows if c.dialect}


async def test_opt_in_defaults_off(db_session, tenant):
    t = (await db_session.execute(select(TenantWalletModel).where(TenantWalletModel.tenant_id == tenant))).scalar_one()
    assert not t.dialect_training_opt_in


# ------------------------------------------------------------------ variants within a language


def test_every_language_has_several_variants():
    by_lang: dict[str, list[str]] = {}
    for p in load_catalog().packs.values():
        by_lang.setdefault(p.language, []).append(p.id)
    assert len(by_lang["Telugu"]) >= 3
    assert len(by_lang["Kannada"]) >= 4
    assert len(by_lang["Tamil"]) >= 3
    assert len(by_lang["Hindi"]) >= 2
    for p in load_catalog().packs.values():
        assert p.prosody, f"{p.id} needs accent and rhythm notes"
        assert p.tts.alt_speakers, f"{p.id} needs voices to audition"


@pytest.mark.parametrize(
    ("variables", "phone", "expected"),
    [
        ({"pincode": "516001"}, None, "rayalaseema-telugu"),  # Kadapa
        ({"city": "Tirupati"}, None, "rayalaseema-telugu"),
        ({"pincode": "560034"}, None, "bengaluru-kannada"),
        ({"city": "Mandya"}, None, "mysuru-kannada"),
        ({"city": "Hubballi"}, None, "north-karnataka-kannada"),
        ({"pincode": "575001"}, None, "coastal-kannada"),
        ({"address": "Anna Nagar, Chennai"}, None, "chennai-tamil"),
        ({"pincode": "641018"}, None, "kongu-tamil"),
        ({"city": "Tirunelveli"}, None, "madurai-tamil"),
        ({}, "+914422345678", "chennai-tamil"),  # Chennai landline
    ],
)
def test_area_prior_picks_the_variant_within_the_language(variables, phone, expected):
    assert resolve(variables=variables, phone=phone).dialect_id == expected


def test_kerala_pincodes_are_not_read_as_tamil():
    assert resolve(variables={"pincode": "682001"}).pack is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ಹೇಳ್ರಿ, ಏನ್ ವಿಷಯ? ಈಗ ಕೆಲಸ ಮಾಡಾಕತ್ತೀನಿ, ಆಮ್ಯಾಲೆ ಮಾಡ್ರಿ", "north-karnataka-kannada"),
        ("ಹೇಳಿ, ಸ್ವಲ್ಪ busy ಇದೀನಿ, ಸಂಜೆ call ಮಾಡಿ guru, ಸಕ್ಕತ್ ಆಫರ್ ಆ?", "bengaluru-kannada"),
        ("ಎಂತ ವಿಷಯ ಮಾರಾಯ? ಈಗ ಆಗುದಿಲ್ಲ, ಸಂಜೆ ಮಾಡ್ಲಿಕ್ಕೆ ಆಗ್ತದೆ", "coastal-kannada"),
        ("ಹೇಳಿ, ಈಗ ಸ್ವಲ್ಪ ಕೆಲಸದಲ್ಲಿ ಇದ್ದೀನಿ, ಪರವಾಗಿಲ್ಲ ತುಂಬಾ ಚೆನ್ನಾಗಿದೆ", "mysuru-kannada"),
        ("இன்னா விஷயம்? செம offer ஆ? இப்போ busy, அப்புறம் பண்ணுங்க", "chennai-tamil"),
        ("ஆமாங்க, சொல்லுங்க, என்னங்க விஷயம்? இப்போ வேலையா இருக்கேனுங்க", "kongu-tamil"),
        ("சொல்லுங்கண்ணே, என்ன அப்பு விஷயம்? சாயங்காலம் கூப்பிடுங்க, வந்துருவேன்", "madurai-tamil"),
        ("ఏమప్పా, ఏం విషయం సెప్పు, ఇప్పుడు పనిలో ఉండా", "rayalaseema-telugu"),
        ("मुझे अभी समय नहीं है, आप शाम को कॉल कीजिए, बताइए क्या ऑफ़र है", "hindi-standard"),
    ],
)
def test_classifier_tells_variants_of_one_language_apart(text, expected):
    found = classify_text(text)
    assert found.dialect == expected, found.to_dict()


def test_agent_gets_the_sibling_variants_to_switch_to():
    plan = plan_call(
        mode="auto", variables={"city": "Hubballi"}, phone=None, contact_language="Kannada",
        default_language="English", learned=None, owner_opener=None, name="Basavaraj", business="X",
    )
    assert plan.agent_variables["dialect_id"] == "north-karnataka-kannada"
    options = plan.agent_variables["dialect_options"]
    for sibling in ("bengaluru-kannada", "mysuru-kannada", "coastal-kannada"):
        assert sibling in options
    assert "Rhythm:" in plan.agent_variables["dialect_style"]


async def test_call_goes_through_the_agent_whose_voice_fits_the_accent(
    client, auth_headers, tenant, placed, db_session
):
    # Main agent plus a sibling with a voice tuned for Dakhni, both bound to this business.
    db_session.add(SamvaadAgentBinding(
        tenant_id=tenant, app_id="realty-caller-dakhni", app_version=1, label="Dakhni voice",
        connection_id="conn-exotel-001", agent_phone_number="+918047168000",
    ))
    main = (await db_session.execute(select(SamvaadAgentBinding).where(
        SamvaadAgentBinding.tenant_id == tenant, SamvaadAgentBinding.app_id == APP_ID
    ))).scalar_one()
    main.dialect_variants = {"hyd-dakhni": "realty-caller-dakhni", "kongu-tamil": "not-bound-here"}
    await db_session.commit()

    await _start_campaign(client, auth_headers, "name,phone,pincode\nAyesha,9876500051,500002\nRavi,9876500052,500039")
    by_phone = {p["user_phone_number"]: p for p in placed}
    assert by_phone["+919876500051"]["app_id"] == "realty-caller-dakhni"
    assert by_phone["+919876500052"]["app_id"] == APP_ID

    r = await client.post("/voice-agents/calls", json={
        "app_id": APP_ID, "user_phone_number": "9876500053", "pincode": "500002",
    }, headers=auth_headers)
    assert r.status_code == 202, r.text
    assert r.json()["app_id"] == "realty-caller-dakhni"


async def test_only_known_dialects_can_have_voice_variants(client, auth_headers, current_actor, db_session):
    current_actor.roles = [Role.ADMIN]
    await db_session.commit()
    body = {"tenant_id": str(current_actor.id), "app_id": "a1", "dialect_variants": {"klingon": "a2"}}
    assert (await client.put("/voice-agents/bindings", json=body, headers=auth_headers)).status_code == 422
    body["dialect_variants"] = {"kongu-tamil": "a2"}
    r = await client.put("/voice-agents/bindings", json=body, headers=auth_headers)
    assert r.status_code == 200 and r.json()["dialect_variants"] == {"kongu-tamil": "a2"}


# ------------------------------------------------------------------ voice map


def test_voice_map_is_consistent_with_sarvams_catalogue():
    from app.core.dialects.packs import load_voice_map
    from app.core.sarvam import TTS_SPEAKERS

    voices = load_voice_map()
    v3 = voices["catalogue"]["v3"]
    assert set(v3) == set(TTS_SPEAKERS)  # every Bulbul v3 voice is catalogued, and only those
    for pack in load_catalog().packs.values():
        t = pack.tts
        assert t.female is not None and v3[t.female.speaker]["gender"] == "female", pack.id
        assert t.male is not None and v3[t.male.speaker]["gender"] == "male", pack.id
        assert "varun" not in {t.speaker, t.female.speaker, t.male.speaker}  # Sarvam: dramatic, not neutral
        assert 0.85 <= t.pace <= 1.2
        for persona in t.v4_flash:
            assert persona in voices["catalogue"]["v4_flash"]
        ranked = voices["variants"][pack.id]
        assert ranked["female"][0]["why"] and ranked["female"][0]["voice"] == t.female.speaker


def test_old_v2_voice_names_are_rejected():
    from app.core.sarvam import TTS_SPEAKERS

    assert "anushka" not in TTS_SPEAKERS and "shubh" in TTS_SPEAKERS and len(TTS_SPEAKERS) == 37


async def test_voice_endpoints(client, auth_headers, tenant):
    r = await client.get("/dialects/voices", headers=auth_headers)
    assert r.status_code == 200 and "hyd-dakhni" in r.json()["variants"]
    male = load_catalog().packs["hyd-dakhni"].tts.male
    r = await client.post("/dialects/hyd-dakhni/preview?gender=male", headers=auth_headers)
    assert r.status_code == 200, r.text
    assert (r.json()["speaker"], r.json()["pace"]) == (male.speaker, male.pace)
    assert (await client.post("/dialects/hyd-dakhni/preview?speaker=anushka", headers=auth_headers)).status_code == 422
