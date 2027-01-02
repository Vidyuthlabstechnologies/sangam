"""Production API and the real inbound dispatcher, using fake carrier replies."""

import pytest

from agent_brain.guard import guard_reply
from app.config import settings
from app.core import agent_service, business_setup, onboarding_engine, vobiz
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
KYC = {"email": "hello@example.org", "kind": "individual", "consent": True}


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


async def test_preview_before_plan_and_kyc_disabled_by_default(client, monkeypatch):
    monkeypatch.setattr(settings, "require_approved_plan", True)
    await approve(client)
    assert (
        await client.post(BASE + "/verify", headers=owner(), json=KYC)
    ).status_code == 503
    assert (await client.post(BASE + "/activate", headers=owner())).status_code == 503


def carrier(monkeypatch):
    calls = []
    state = {"kyc_status": "pending", "blocked": True}
    for key, value in {
        "vobiz_enabled": True,
        "vobiz_auth_id": "MA_demo",
        "vobiz_auth_token": "fake",
        "vobiz_return_url": "https://example.org/return",
        "call_engine_secret": "devonly",
        "vobiz_routed_numbers": "+918012345678,+918012345679",
    }.items():
        monkeypatch.setattr(settings, key, value)

    async def exchange(method, path, data=None):
        calls.append((method, path))
        if path.endswith("/sub-accounts/"):
            assert data["kyc_mode"] == "customer_use"
            return {"sub_account": {"kyc_mode": "customer_use", "auth_id": "SA_demo"}}
        if path.endswith("kyc-sessions"):
            return {
                "account_auth_id": "SA_demo",
                "widget_url": "https://kyc.vobiz.ai/verify?token=dummy",
            }
        if path.endswith("kyc/status"):
            return {"auth_id": "SA_demo", "kyc_status": state["kyc_status"]}
        if path.endswith("/SA_demo"):
            return {
                "auth_id": "SA_demo",
                "kyc_calls_blocked": state["blocked"],
                "kyc_mode": "customer_use",
            }
        if path.endswith("/assign-subaccount"):
            if state.get("timeout"):
                from fastapi import HTTPException

                raise HTTPException(502, "Unknown carrier result")
            assert data == {"sub_account_id": "SA_demo"} and "%2B918012345678" in path
            return {}
        raise AssertionError(path)

    monkeypatch.setattr(vobiz, "_request", exchange)
    return calls, state


async def test_kyc_assignment_and_real_inbound_event_path(client, monkeypatch):
    calls, state = carrier(monkeypatch)
    desk = await approve(client)
    verify = await client.post(BASE + "/verify", headers=owner(), json=KYC)
    assert verify.status_code == 200 and "kyc.vobiz.ai" in verify.json()["url"]
    headers = {"X-Call-Engine-Secret": "devonly"}

    async def run():
        response = await client.post(BASE + "/activate", headers=owner())
        assert response.status_code == 200, response.text
        return response.json()

    assert (await run())["number"] is None
    state["kyc_status"] = "verified"
    assert (await run())["number"] is None
    state["blocked"] = False
    assert (await run())["state"] == "test_call"
    number = (await run())["number"]
    assert (
        number == "+918012345678"
        and sum(p.endswith("assign-subaccount") for _, p in calls) == 1
    )
    lookup = await client.get(
        f"/internal/lines/by-number/{number[1:]}", headers=headers
    )
    assert lookup.status_code == 200 and lookup.json()["enabled"], lookup.text
    data = {
        "agent_id": desk["agent_id"],
        "channel": "phone",
        "direction": "inbound",
        "to_number": number,
    }
    for change in [{"direction": "outbound"}, {"to_number": "+918012345679"}]:
        r = await client.post(
            "/internal/calls", json={**data, **change}, headers=headers
        )
        assert r.status_code == 409, r.text
    started = await client.post("/internal/calls", json=data, headers=headers)
    assert started.status_code == 200, started.text
    assert started.json()["runtime"]["approved_answers_only"]
    events = [
        {"type": "answered"},
        {"type": "turn", "role": "caller", "text": "Is there a lift?"},
        {"type": "needs_answer", "question": "Is there a lift?"},
        {"type": "turn", "role": "agent", "text": "I need to confirm that."},
    ]
    result = await client.post(
        f"/internal/calls/{started.json()['call_id']}/events",
        json={"events": events},
        headers=headers,
    )
    assert result.status_code == 200, result.text
    status = (await client.get(BASE, headers=owner())).json()
    assert (
        status["state"] == "live"
        and status["questions"][0]["question"] == "Is there a lift?"
    )


async def test_timeout_keeps_number_in_quarantine(client, monkeypatch):
    calls, state = carrier(monkeypatch)
    await approve(client)
    await client.post(BASE + "/verify", headers=owner(), json=KYC)
    state.update(kyc_status="verified", blocked=False, timeout=True)
    assert (await client.post(BASE + "/activate", headers=owner())).status_code == 502
    assert (await client.post(BASE + "/activate", headers=owner())).status_code == 409
    assert sum(p.endswith("assign-subaccount") for _, p in calls) == 1
    assert (await client.get(BASE, headers=owner())).json()["number"] is None


async def test_model_cannot_validate_itself_or_use_alternate_publish(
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
    for path in ("publish", "versions/1/publish"):
        assert (
            await client.post(f"/agents/{agent}/{path}", headers=owner())
        ).status_code == 422
    monkeypatch.setattr(settings, "call_engine_secret", "devonly")
    assert (
        await client.post(
            "/internal/calls",
            json={"agent_id": agent},
            headers={"X-Call-Engine-Secret": "devonly"},
        )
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


async def test_extraction_cannot_make_up_values_or_move_them_between_services():
    description = "Home visit: ₹900\nConsultation fee is ₹500. Parking is not free."
    for label, value, expected in [
        ("Home visit", "₹900", True),
        ("Consultation fee", "₹500", True),
        ("Consultation fee", "₹900", False),
        ("Parking", "free", False),
        ("Delivery", "same day", False),
    ]:
        assert (
            agent_service._grounded({"label": label, "value": value}, description)
            == expected
        )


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
