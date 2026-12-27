"""Voice API: stock list, consent-checked cloning, preview, revoke, isolation."""
from __future__ import annotations

import io
import uuid
import wave
from datetime import timedelta

import pytest

from app.api import voices as voices_api
from app.core.voices import consent, provider
from app.core.voices.audio import silent_wav
from app.models.voice import VoiceConsentChallenge, VoiceClone


def wav(seconds: float, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * int(seconds * rate))
    return out.getvalue()


@pytest.fixture
def no_ffmpeg(monkeypatch):
    # Keep the tests independent of system packages: WAV-only path.
    monkeypatch.setattr("app.core.voices.audio.shutil.which", lambda _: None)


@pytest.fixture
def spoken(monkeypatch):
    """Make the fixture transcriber 'hear' whatever the test sets."""
    heard = {"text": ""}

    async def fake_transcribe(_wav, _lang):
        return heard["text"]

    monkeypatch.setattr(provider, "transcribe", fake_transcribe)
    return heard


async def _script(client, headers, language="te", speaker="Lakshmi"):
    r = await client.post("/voices/consent-script", json={"language": language, "speaker_name": speaker}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def _clone(client, headers, challenge_id, seconds=25.0, language="te", consent_flag="true"):
    return await client.post(
        "/voices/clone",
        data={"name": "Owner voice", "language": language, "challenge_id": challenge_id, "consent": consent_flag},
        files={"audio": ("sample.wav", wav(seconds), "audio/wav")},
        headers=headers,
    )


@pytest.mark.asyncio
async def test_lists_stock_voices_for_language(client, auth_headers):
    r = await client.get("/voices", params={"language": "te-IN"}, headers=auth_headers)
    assert r.status_code == 200
    voices = r.json()
    assert voices and all(v["language"] == "te" and v["kind"] == "stock" for v in voices)
    assert any(v["id"] == "bulbul:kavitha_te_conversation" for v in voices)
    r = await client.get("/voices", params={"language": "xx"}, headers=auth_headers)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_consent_script_has_code_words_and_business(client, auth_headers):
    s = await _script(client, auth_headers, "hi", "Ramesh")
    assert "Ramesh" in s["text"] and "कोड" in s["text"]
    assert s["min_seconds"] == 20


@pytest.mark.asyncio
async def test_clone_passes_when_consent_is_spoken(client, auth_headers, spoken, no_ffmpeg, db_session):
    s = await _script(client, auth_headers)
    spoken["text"] = s["text"] + " నమస్తే అండీ, ఎలా ఉన్నారు?"
    r = await _clone(client, auth_headers, s["challenge_id"])
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["id"].startswith("clone:") and v["status"] == "ready" and v["kind"] == "cloned"

    listed = (await client.get("/voices", params={"language": "hi"}, headers=auth_headers)).json()
    assert any(x["id"] == v["id"] for x in listed)  # a clone speaks every language

    row = await db_session.get(VoiceClone, uuid.UUID(v["id"][6:]))
    assert row.consent_transcript.startswith("నా పేరు") and len(row.sample_sha256) == 64

    # One script, one voice.
    again = await _clone(client, auth_headers, s["challenge_id"])
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_clone_refused_without_code_words(client, auth_headers, spoken, no_ffmpeg):
    s = await _script(client, auth_headers)
    # A real recording of the person, but not this consent: e.g. an old clip.
    spoken["text"] = "నా పేరు లక్ష్మి. నేను ఈ రోజు మార్కెట్‌కి వెళ్ళాను."
    r = await _clone(client, auth_headers, s["challenge_id"])
    assert r.status_code == 422
    assert "code words" in r.json()["detail"]


@pytest.mark.asyncio
async def test_clone_refused_without_attestation_or_short_audio(client, auth_headers, spoken, no_ffmpeg):
    s = await _script(client, auth_headers)
    spoken["text"] = s["text"]
    r = await _clone(client, auth_headers, s["challenge_id"], consent_flag="false")
    assert r.status_code == 422
    r = await _clone(client, auth_headers, s["challenge_id"], seconds=8)
    assert r.status_code == 422 and "20 seconds" in r.json()["detail"]


@pytest.mark.asyncio
async def test_expired_script_is_refused(client, auth_headers, spoken, no_ffmpeg, db_session):
    s = await _script(client, auth_headers)
    ch = await db_session.get(VoiceConsentChallenge, uuid.UUID(s["challenge_id"]))
    ch.expires_at = ch.created_at - timedelta(minutes=1)
    await db_session.commit()
    spoken["text"] = s["text"]
    r = await _clone(client, auth_headers, s["challenge_id"])
    assert r.status_code == 410


@pytest.mark.asyncio
async def test_preview_and_revoke(client, auth_headers, spoken, no_ffmpeg):
    r = await client.post(
        "/voices/preview",
        json={"voice_id": "bulbul:kavya_hi_conversational", "text": "नमस्ते", "language": "hi"},
        headers=auth_headers,
    )
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"

    s = await _script(client, auth_headers)
    spoken["text"] = s["text"]
    vid = (await _clone(client, auth_headers, s["challenge_id"])).json()["id"]
    r = await client.post("/voices/preview", json={"voice_id": vid, "text": "హలో", "language": "te"}, headers=auth_headers)
    assert r.status_code == 200

    assert (await client.delete(f"/voices/{vid}", headers=auth_headers)).status_code == 204
    r = await client.post("/voices/preview", json={"voice_id": vid, "text": "హలో", "language": "te"}, headers=auth_headers)
    assert r.status_code == 404
    assert (await client.delete("/voices/bulbul:kavya_hi_conversational", headers=auth_headers)).status_code == 403


@pytest.mark.asyncio
async def test_other_business_cannot_use_or_delete_a_clone(client, auth_headers, spoken, no_ffmpeg, db_session):
    s = await _script(client, auth_headers)
    spoken["text"] = s["text"]
    vid = (await _clone(client, auth_headers, s["challenge_id"])).json()["id"]
    row = await db_session.get(VoiceClone, uuid.UUID(vid[6:]))
    row.tenant_id = "someone-else"
    await db_session.commit()
    r = await client.post("/voices/preview", json={"voice_id": vid, "text": "hi", "language": "en"}, headers=auth_headers)
    assert r.status_code == 404
    assert (await client.delete(f"/voices/{vid}", headers=auth_headers)).status_code == 404
    with pytest.raises(LookupError):
        await voices_api.resolve_voice(db_session, "another-tenant", vid)
    assert (await voices_api.resolve_voice(db_session, "someone-else", vid))["engine"] == "sarvam_ivc"


def test_consent_matching_tolerates_spelling_noise():
    script = consent.make_script("hi", "सीता", "शर्मा मेडिकल्स")
    w1, w2 = script.code_words
    heard = script.text.replace("ज़", "ज").replace("ँ", "ं").replace("।", " ")
    assert consent.check_transcript(heard, script.text, script.code_words).passed
    assert not consent.check_transcript("मेरा नाम सीता है।", script.text, script.code_words).passed
    assert not consent.check_transcript("", script.text, script.code_words).passed


def test_fixture_silence_is_valid_wav():
    with wave.open(io.BytesIO(silent_wav())) as w:
        assert w.getframerate() == 24000
