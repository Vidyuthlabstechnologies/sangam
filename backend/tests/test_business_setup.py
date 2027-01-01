"""Signup details, document reading and the owner's handover choice."""
from __future__ import annotations

import io
import zipfile

import pytest
import pytest_asyncio
from sqlalchemy import select

from agent_brain.guard import guard_reply
from app.core import business_setup as setup
from app.core.middleware import is_ai_path
from app.core.sarvam import SarvamAI, SarvamLLMResult
from app.models.business_setup import BusinessSetup
from tests.test_agent_setup import client, owner, set_up  # noqa: F401

# A GSTIN with a correct check digit.
GSTIN = "36AABCM1234C1Z" + next(
    c for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" if setup.gstin_is_valid("36AABCM1234C1Z" + c)
)
JPEG = b"\xff\xd8\xff\xe0fake"
DOC_TEXT = f"""# Registration Certificate
Legal Name: SRI DENTAL CARE PRIVATE LIMITED
GSTIN: {GSTIN}
PAN: AABCM1234C
Aadhaar of signatory: 1234 5678 9012
"""


def fake_reader(monkeypatch, markdown: str, answer: str, sent: dict):
    async def extract(self, document_data, filename, language_code="hi-IN", output_format="md"):
        sent["file"], sent["data"] = filename, document_data
        from app.core.sarvam import SarvamVisionResult
        return SarvamVisionResult(job_id="j1")

    async def status(self, job_id):
        return {"status": "completed", "output": markdown}

    async def llm(self, messages, **kwargs):
        sent["prompt"] = messages[-1]["content"]
        return SarvamLLMResult(content=answer, model="test")

    monkeypatch.setattr(SarvamAI, "vision_extract", extract)
    monkeypatch.setattr(SarvamAI, "vision_job_status", status)
    monkeypatch.setattr(SarvamAI, "llm_complete", llm)


def test_gstin_check_digit_and_masks():
    assert setup.gstin_is_valid(GSTIN)
    wrong = GSTIN[:-1] + ("A" if GSTIN[-1] != "A" else "B")
    assert not setup.gstin_is_valid(wrong)
    hidden = setup.hide_aadhaar("id 1234 5678 9012 and 1234-5678-9012-3456, phone 98765 43210")
    assert "5678" not in hidden and "98765 43210" in hidden


@pytest.mark.asyncio
async def test_a_photo_fills_blanks_and_keeps_no_numbers_it_should_not(client, monkeypatch):  # noqa: F811
    sent: dict = {}
    fake_reader(monkeypatch, DOC_TEXT,
                '{"kind":"gst","legal_name":"SRI DENTAL CARE PRIVATE LIMITED","business_type":"company",'
                '"business_name":"Someone Else"}', sent)
    await client.put("/onboarding/setup", json={"details": {"business_name": "Sri Dental Clinic"}}, headers=owner())
    r = await client.post("/onboarding/documents", files={"file": ("cert.jpg", JPEG, "image/jpeg")}, headers=owner())
    assert r.status_code == 200, r.text
    got = r.json()["setup"]
    assert got["legal"]["gstin"] == GSTIN and got["legal"]["pan_masked"] == "AABXXXXX4C"
    assert got["details"]["business_name"] == "Sri Dental Clinic"  # what was typed wins
    assert "business_name" not in r.json()["filled"] and "legal_name" in r.json()["filled"]
    assert "5678" not in sent["prompt"] and "5678" not in r.text and "AABCM1234C1" in r.text
    assert sent["file"] == "pages.zip"
    assert zipfile.ZipFile(io.BytesIO(sent["data"])).namelist() == ["page1.jpg"]


@pytest.mark.asyncio
async def test_other_files_are_refused(client):  # noqa: F811
    r = await client.post("/onboarding/documents", files={"file": ("a.exe", b"MZxx", "application/x")},
                          headers=owner())
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_details_are_saved_and_say_what_is_missing(client):  # noqa: F811
    r = await client.get("/onboarding/setup", headers=owner())
    assert r.json()["missing"] == ["business_name", "what_you_sell", "registration_document", "handoff"]
    r = await client.put("/onboarding/setup", headers=owner(), json={
        "details": {"business_name": "Sri Dental", "what_you_sell": "Dental care"},
        "legal": {"gstin": GSTIN.lower(), "legal_name": "Moonlight Traders"},
    })
    assert r.json()["missing"] == ["handoff"]
    assert "differ" in r.json()["warnings"][0]
    r = await client.put("/onboarding/setup", headers=owner(), json={"details": {"what_you_sell": ""}})
    assert r.json()["missing"] == ["what_you_sell", "handoff"]
    assert r.json()["details"] == {"business_name": "Sri Dental"}
    r = await client.put("/onboarding/setup", headers=owner(), json={"handoff": {"forward_emergencies": True}})
    assert r.status_code == 422
    r = await client.put("/onboarding/setup", headers=owner(), json={"legal": {"gstin": "36AABCM1234C1Z?"}})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_the_handover_choice_shapes_the_agent(client):  # noqa: F811
    await client.put("/onboarding/setup", headers=owner(), json={
        "details": {"business_name": "Sri Dental", "opening_hours": "10 am to 8 pm"},
        "handoff": {"people": [{"name": "Dr Rao", "phone": "9812345678"}],
                    "emergency_examples": ["severe bleeding after an extraction"]},
    })
    out = await set_up(client, text="Answer our calls and take bookings.")
    agent = out["agent"]
    assert out["published"] is True, out["checks"]
    assert agent["transfer_number"] == "+919812345678" and agent["handover_mode"] == "emergency_only"
    assert "severe bleeding" in agent["handover_rules"] and "112" in agent["handover_rules"]
    assert agent["business_name"] == "Sri Dental" and "10 am to 8 pm" in agent["knowledge"]

    async def say(text: str) -> dict:
        r = await client.post(f"/agents/{agent['id']}/test/chat", json={"text": text}, headers=owner())
        return r.json()

    # Asking for a person is not an emergency: a message is taken.
    out = await say("I want to talk to a person")
    assert out["action"] is None, out


def test_emergency_numbers_are_never_swallowed_by_the_price_check():
    assert "112" in guard_reply("Please ring 112 now.").text
    assert "112" not in guard_reply("That costs Rs 112.").text


def test_reading_documents_uses_the_ai_limit():
    assert is_ai_path("/onboarding/documents")
