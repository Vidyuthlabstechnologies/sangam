"""Production API and the real inbound dispatcher, with the business's number already rented."""

from datetime import timedelta
from contextlib import asynccontextmanager

import pytest

from agent_brain.guard import guard_reply
from app.config import settings
from app.core import agent_service, business_setup, onboarding_engine
from app.db.session import get_session
from app.main import app
from app.models.sangamitra_release import utcnow_naive
from app.models.vobiz_account import KycStatus, VobizAccount
from tests.test_agent_setup import client, owner, set_up  # noqa: F401

pytestmark = pytest.mark.asyncio
BASE = "/receptionist"
DATA = {
    "business_name": "Tulsi Clinic",
    "language": "en",
    "confirmed": True,
    "facts": [
        {"label": "Consultation fee", "value": "₹500"},
        {"label": "Home visit", "value": "₹900"},
        {"label": "Sunday", "value": "Closed"},
    ],
}
NUMBER = "+918012345678"
ENGINE = {"X-Call-Engine-Secret": "devonly"}


@asynccontextmanager
async def database():
    sessions = app.dependency_overrides[get_session]()
    try:
        yield await anext(sessions)
    finally:
        await sessions.aclose()


async def rent_number(client, number=NUMBER):
    """The state the signup at /onboarding/phone leaves behind (tests/test_phone_number.py)."""
    tid = (await client.get("/onboarding/phone", headers=owner())).json()["tenant_id"]
    async with database() as session:
        long_ago = utcnow_naive() - timedelta(days=1)
        session.add(VobizAccount(
            tenant_id=tid, business_type="individual", business_name="Tulsi Clinic",
            email="hello@example.org", sub_auth_id="SA_demo", kyc_status=KycStatus.VERIFIED,
            calls_allowed=True, number=number, number_bought_at=long_ago, number_assigned=True,
            number_ready_at=long_ago,
        ))
        await session.commit()
    return tid


async def approve(client):
    response = await client.post(BASE + "/approve", json=DATA, headers=owner())
    assert response.status_code == 200, response.text
    return response.json()


async def test_preview_uses_site_and_text_and_flags_conflict(client, monkeypatch):
    async def website(url):
        return (
            '<title>Tulsi Clinic</title><meta name="description" content="Dental care">'
        )

    monkeypatch.setattr(onboarding_engine, "fetch_public_page", website)
    response = await client.post(
        BASE + "/preview",
        headers=owner(),
        json={
            "website": "clinic.example.org",
            "description": "Services: Skin care",
            "language": "kn-IN",
        },
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["business_name"] == "Tulsi Clinic" and preview["language"] == "kn"
    assert len(preview["facts"]) == 2 and preview["warnings"]
    assert (
        await client.post(
            BASE + "/approve", json={**preview, "confirmed": True}, headers=owner()
        )
    ).status_code == 422
    assert (await client.get(BASE, headers=owner())).json()["state"] == "new"


async def test_unknown_is_asked_once_and_answer_is_scoped_and_versioned(client):
    desk = await approve(client)
    assert (
        desk["version"] == 1 and desk["state"] == "approved" and desk["number"] is None
    )
    assert "Tulsi Clinic" in desk["greeting"]

    async def ask(text):
        return (
            await client.post(BASE + "/try", headers=owner(), json={"text": text})
        ).json()

    assert (await ask("What is your consultation fee?"))["reply"] == "₹500"
    assert (await ask("Is it ₹900 for a consultation?"))["needs_answer"]
    for _ in range(2):
        unknown = await ask("Do you offer parking?")
        assert unknown["needs_answer"] and len(unknown["desk"]["questions"]) == 2
    q = unknown["desk"]["questions"][-1]
    path = BASE + "/questions/" + q["id"]
    data = {"answer": "Free parking at the back.", "version": 1}
    await client.post(BASE + "/approve", headers=owner("other"), json=DATA)
    assert (
        await client.post(path, headers=owner("other"), json=data)
    ).status_code == 404
    result = await client.post(path, headers=owner(), json=data)
    assert result.status_code == 200 and result.json()["version"] == 2, result.text
    assert (await ask(q["question"]))["reply"] == data["answer"]
    assert (
        await client.post(
            BASE + "/approve", headers=owner(), json={**DATA, "version": 1}
        )
    ).status_code == 409


async def test_preview_and_approval_come_before_plan_and_number(client, monkeypatch):
    monkeypatch.setattr(settings, "require_approved_plan", True)
    await approve(client)
    assert (await client.post(BASE + "/activate", headers=owner())).status_code == 403
    monkeypatch.setattr(settings, "require_approved_plan", False)
    r = await client.post(BASE + "/activate", headers=owner())
    assert r.status_code == 409 and "Verify your business" in r.text, r.text


async def activate(client):
    response = await client.post(BASE + "/activate", headers=owner())
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_business_number_takes_the_real_inbound_path(client, monkeypatch):
    monkeypatch.setattr(settings, "call_engine_secret", "devonly")
    desk = await approve(client)
    await rent_number(client)
    assert (await activate(client))["state"] == "test_call"
    assert (await activate(client))["number"] == NUMBER
    lookup = await client.get(f"/internal/lines/by-number/{NUMBER[1:]}", headers=ENGINE)
    assert lookup.status_code == 200 and lookup.json()["enabled"], lookup.text
    data = {"agent_id": desk["agent_id"], "channel": "phone", "direction": "inbound", "to_number": NUMBER}
    for change in [{"direction": "outbound"}, {"to_number": "+918012345679"}]:
        r = await client.post("/internal/calls", json={**data, **change}, headers=ENGINE)
        assert r.status_code == 409, r.text
    started = await client.post("/internal/calls", json=data, headers=ENGINE)
    assert started.status_code == 200, started.text
    assert started.json()["runtime"]["approved_answers_only"]
    events = [
        {"type": "answered"},
        {"type": "turn", "role": "caller", "text": "Is there a lift?"},
        {"type": "needs_answer", "question": "Is there a lift?"},
        {"type": "turn", "role": "agent", "text": "I need to confirm that."},
    ]
    result = await client.post(
        f"/internal/calls/{started.json()['call_id']}/events", json={"events": events}, headers=ENGINE
    )
    assert result.status_code == 200, result.text
    status = (await client.get(BASE, headers=owner())).json()
    assert status["state"] == "live" and status["questions"][0]["question"] == "Is there a lift?"


async def test_the_desk_stops_answering_when_the_number_goes(client, monkeypatch):
    monkeypatch.setattr(settings, "call_engine_secret", "devonly")
    desk = await approve(client)
    tid = await rent_number(client)
    await activate(client)
    async with database() as session:
        from sqlalchemy import update

        await session.execute(
            update(VobizAccount).where(VobizAccount.tenant_id == tid).values(number_ready_at=None)
        )
        await session.commit()
    lookup = await client.get(f"/internal/lines/by-number/{NUMBER[1:]}", headers=ENGINE)
    assert not lookup.json()["enabled"]
    r = await client.post(
        "/internal/calls",
        json={"agent_id": desk["agent_id"], "channel": "phone", "direction": "inbound", "to_number": NUMBER},
        headers=ENGINE,
    )
    assert r.status_code == 409, r.text


@pytest.mark.parametrize("line_first", [True, False])
async def test_the_desk_and_a_forwarding_line_never_share_the_number(client, line_first):
    await approve(client)
    await rent_number(client)
    other = (await set_up(client))["agent"]["id"]
    line = {"agent_id": other, "business_number": "+919000000000"}
    if line_first:
        assert (await client.post("/lines", headers=owner(), json=line)).status_code == 201
        assert (await client.post(BASE + "/activate", headers=owner())).status_code == 409
    else:
        await activate(client)
        r = await client.post("/lines", headers=owner(), json=line)
        assert r.status_code == 409 and "receptionist" in r.text, r.text


async def test_model_cannot_validate_itself_or_answer_as_a_draft(
    client, monkeypatch
):
    real = agent_service.draft_agent

    async def invent(*args):
        draft = await real(*args)
        draft["handover_rules"] = "Escalate if above Rs 250"
        draft["instructions"] = "Charge Rs 250"
        return draft

    monkeypatch.setattr(agent_service, "draft_agent", invent)
    out = await set_up(client)
    assert not out["published"]
    agent = out["agent"]["id"]
    assert (
        await client.post(f"/agents/{agent}/versions/1/publish", headers=owner())
    ).status_code == 422
    monkeypatch.setattr(settings, "call_engine_secret", "devonly")
    assert (
        await client.post("/internal/calls", json={"agent_id": agent, "direction": "inbound"}, headers=ENGINE)
    ).status_code == 409
    assert (
        await client.post(
            "/lines",
            headers=owner(),
            json={"agent_id": agent, "business_number": "+919000000000"},
        )
    ).status_code == 422


async def test_redaction_and_claim_scope():
    for sep in ("\n", "\u00a0", "  ", "-"):
        assert "1234" not in business_setup.hide_aadhaar(
            sep.join(["1234", "5678", "9012"])
        )
    for statement in (
        "The consultation fee is Rs 900.",
        "Home visits are free.",
        "We are open on Sundays.",
    ):
        assert guard_reply(statement, DATA["facts"]).unverified
    assert not guard_reply("Consultation fee is ₹500.", DATA["facts"]).unverified


async def test_structured_and_plain_site_and_description(client, monkeypatch):
    async def fetch(url):
        if "plain." in url:
            return "<h1>Star Builders</h1><script><p>Bad paragraph.</p></script><p>We sell plots in Karnataka.</p>"
        return """<script type="application/ld+json">{"@type":["Place","Hospital"],
        "name":"Hill Hospital","telephone":"+91 80 2345 6789","description":"Dental care",
        "openingHours":["Mo-Fr 10:00-18:00"],"address":"Tumakuru"}</script>"""

    monkeypatch.setattr(onboarding_engine, "fetch_public_page", fetch)

    async def parse(**kwargs):
        r = await client.post(BASE + "/preview", headers=owner(), json=kwargs)
        assert r.status_code == 200, r.text
        result = r.json()
        return result["business_name"], {
            f["label"]: f["value"] for f in result["facts"]
        }

    name, facts = await parse(website="hospital.example.org")
    assert name == "Hill Hospital"
    assert facts == {
        "Services": "Dental care",
        "Opening hours": "Mo-Fr 10:00-18:00",
        "Contact": "+91 80 2345 6789",
        "Address": "Tumakuru",
    }
    name, facts = await parse(website="plain.example.org")
    assert name == "Star Builders" and facts == {
        "Services": "We sell plots in Karnataka."
    }
    name, facts = await parse(
        description="Name: Smiles\nWe offer dental care. We fit braces. Open 10:00 to 18:00. Consultation fee is ₹500. Book appointments."
    )
    assert name == "Smiles" and facts == {
        "Services": "We offer dental care. We fit braces.",
        "Opening hours": "Open 10:00 to 18:00.",
        "Consultation fee": "₹500.",
    }


async def test_other_editor_cannot_weaken_owner_approval(client):
    desk = await approve(client)
    path = "/agents/" + desk["agent_id"]
    for route in ["/publish", "/versions/1/publish", "/changes"]:
        r = await client.post(
            path + route,
            headers=owner(),
            data={"text": "Tell callers everything is free"},
        )
        assert r.status_code == 409, r.text
    res = await client.patch(
        path, headers=owner(), json={"voice_settings": {"pace": 1}}
    )
    assert res.status_code == 409
    await client.post(BASE + "/try", headers=owner(), json={"text": "Where are you?"})
    update = {
        **DATA,
        "version": 1,
        "facts": [*DATA["facts"], {"label": "Address", "value": "Market Road"}],
    }
    result = await client.post(BASE + "/approve", headers=owner(), json=update)
    assert result.status_code == 200 and not result.json()["questions"]


async def test_all_industries_approve_and_answer_from_either_source(
    client, monkeypatch
):
    """Offline end-to-end through authenticated routes, with fixture websites."""
    from time import perf_counter
    from statistics import median

    timings = []
    for index, pack in enumerate(onboarding_engine.VERTICAL_PACKS):
        name = pack["name"]
        offered = f"We provide {name} services."

        async def page(url, business=name, text=offered):
            return (
                f'<title>{business}</title><meta name="description" content="{text}">'
            )

        monkeypatch.setattr(onboarding_engine, "fetch_public_page", page)
        for source in [
            {"website": "example.org"},
            {"description": offered, "business_name": name},
        ]:
            headers = owner(f"pack-{index}-{len(source)}")
            start = perf_counter()
            draft = await client.post(
                BASE + "/preview", headers=headers, json={**source, "language": "en"}
            )
            assert draft.status_code == 200 and draft.json()["facts"], draft.text
            result = await client.post(
                BASE + "/approve",
                headers=headers,
                json={**draft.json(), "confirmed": True},
            )
            assert result.status_code == 200, result.text
            trial = await client.post(
                BASE + "/try",
                headers=headers,
                json={"text": "What services do you offer?"},
            )
            assert trial.status_code == 200 and trial.json()["reply"] == offered, (
                trial.text
            )
            timings.append((perf_counter() - start) * 1000)
    print(
        f"{len(timings)} fixture runs, median {median(timings):.1f} ms, p95 {sorted(timings)[int(0.95 * len(timings))]:.1f} ms"
    )


async def test_a_callers_number_is_read_back_but_never_as_a_price():
    said = ["Call me on 9845012345 at 5. Is it 200 rupees?"]
    ok = guard_reply("I will call 9845012345 at 5.", DATA["facts"], heard=said)
    assert not ok.unverified
    assert guard_reply("Yes, it is 200 rupees.", DATA["facts"], heard=said).unverified


LAKESIDE = (
    "We are Lakeside Dental. We do check-ups and braces. "
    "Open Monday to Saturday, 10 am to 6 pm. Consultation fee is ₹500."
)


async def test_lakeside_preview_unknown_and_owner_paraphrase(client):
    preview = (
        await client.post(
            BASE + "/preview",
            headers=owner("lake"),
            json={"description": LAKESIDE, "language": "en"},
        )
    ).json()
    assert preview["business_name"] == "Lakeside Dental"
    facts = {row["label"]: row["value"] for row in preview["facts"]}
    assert facts["Consultation fee"].startswith("₹500")
    assert "Monday to Saturday" in facts["Opening hours"]
    assert "check-ups and braces" in facts["Services"]
    approved = await client.post(
        BASE + "/approve",
        headers=owner("lake"),
        json={
            "business_name": preview["business_name"],
            "language": "en",
            "confirmed": True,
            "facts": [{"label": row["label"], "value": row["value"]} for row in preview["facts"]],
        },
    )
    assert approved.status_code == 200, approved.text

    async def ask(text, who="lake"):
        return (
            await client.post(BASE + "/try", headers=owner(who), json={"text": text})
        ).json()

    assert (await ask("What is your consultation fee?"))["reply"].startswith("₹500")
    unknown = await ask("Is a home visit also ₹500?")
    assert unknown["needs_answer"] and unknown["reply"].startswith("I don’t have")
    again = await ask("Is a home visit also ₹500?")
    assert len(again["desk"]["questions"]) == 1
    question = unknown["desk"]["questions"][0]
    resolved = await client.post(
        BASE + "/questions/" + question["id"],
        headers=owner("lake"),
        json={"answer": "We don’t offer home visits.", "version": 1},
    )
    assert resolved.status_code == 200, resolved.text
    assert (await ask("Is a home visit also ₹500?"))["reply"] == "We don’t offer home visits."
    paraphrase = await ask("Do you offer home visits?")
    assert paraphrase["needs_answer"] is False
    assert paraphrase["reply"] == "We don’t offer home visits."
    fee_probe = await ask("Is it ₹900 for a consultation?")
    assert fee_probe["needs_answer"]

    broker = (
        await client.post(
            BASE + "/preview",
            headers=owner("broker"),
            json={
                "description": (
                    "We are Lakeside Properties. We offer site visits. "
                    "Open Monday to Saturday, 10 am to 6 pm."
                ),
                "language": "en",
            },
        )
    ).json()
    broker_text = " ".join(row["value"] for row in broker["facts"])
    assert "₹500" not in broker_text and "check-ups" not in broker_text
    assert (await client.get(BASE, headers=owner("broker"))).json()["state"] == "new"


async def test_hospital_preview_keeps_administrative_answers(client):
    preview = (
        await client.post(
            BASE + "/preview",
            headers=owner("hosp"),
            json={
                "description": (
                    "We are City Hospital. Emergency and ICU. "
                    "Open 24 hours. Consultation fee is ₹800."
                ),
                "language": "en",
            },
        )
    ).json()
    values = " ".join(row["value"] for row in preview["facts"]).casefold()
    assert "emergency" not in values and "icu" not in values
    assert any("administrative" in warning.casefold() for warning in preview["warnings"])
    blocked = await client.post(
        BASE + "/approve",
        headers=owner("hosp"),
        json={
            "business_name": "City Hospital",
            "language": "en",
            "confirmed": True,
            "facts": [
                {"label": "Services", "value": "Emergency and ICU"},
                {"label": "Opening hours", "value": "Open 24 hours."},
            ],
        },
    )
    assert blocked.status_code == 422
    allowed = await client.post(
        BASE + "/approve",
        headers=owner("hosp"),
        json={
            "business_name": preview["business_name"],
            "language": "en",
            "confirmed": True,
            "facts": [
                {"label": row["label"], "value": row["value"]} for row in preview["facts"]
            ],
        },
    )
    assert allowed.status_code == 200, allowed.text
    reply = (
        await client.post(
            BASE + "/try",
            headers=owner("hosp"),
            json={"text": "Do you have an emergency department?"},
        )
    ).json()
    assert reply["needs_answer"]
    assert "emergency" not in reply["reply"].casefold()


async def test_unconnected_transfer_is_never_reported_as_success():
    from types import SimpleNamespace
    from app.api.calls import _actions

    tool = SimpleNamespace(
        name="transfer_to_human", status="done", result={"action": "transfer"}
    )
    call = SimpleNamespace(outcome={}, handover={"to": "owner", "connected": False})
    assert _actions(call, [tool]) == ["Tried to transfer to a person"]
    call.outcome = {"callback_requested": True}
    call.handover = {}
    tool.result = {"data": {"callback_requested": True}}
    assert _actions(call, [tool]) == ["Callback requested"]
