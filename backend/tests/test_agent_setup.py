"""Setting an agent up by voice, and drafting, publishing and rolling back versions."""
from __future__ import annotations

import io
import wave

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.core import spoken_input
from app.core.middleware import is_ai_path
from app.db.base import Base
from app.db.session import get_session
from app.main import app
from tests.identity_tokens import mint_firebase_token

DESCRIPTION = "We are Sri Dental Clinic in Madhapur.\nConsultation fee: Rs 500\nOpen 10 am to 8 pm."


@pytest_asyncio.fixture
async def client(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/setup.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_session, None)
    await engine.dispose()


def owner(sub: str = "owner-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {mint_firebase_token(uid=sub)}"}


def wav(seconds: float, rate: int = 8000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x01" * int(seconds * rate))
    return out.getvalue()


async def set_up(client, headers=None, **form):
    form.setdefault("text", DESCRIPTION)
    r = await client.post("/agents/setup", data=form, headers=headers or owner())
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_one_step_setup_goes_live_with_a_first_version(client):
    out = await set_up(client)
    assert out["published"] is True
    assert out["agent"]["status"] == "live" and out["agent"]["version"] == 1
    assert {c["id"] for c in out["checks"]} == {
        "instructions", "says_it_is_ai", "only_your_numbers", "test_conversation"}
    assert out["timings_ms"]["total"] >= 0
    assert {"label": "Consultation fee", "value": "Rs 500"} in out["agent"]["facts"]
    history = (await client.get(f"/agents/{out['agent']['id']}/versions", headers=owner())).json()
    assert [(v["number"], v["live"]) for v in history] == [(1, True)]


@pytest.mark.asyncio
async def test_setup_from_a_recording(client):
    r = await client.post("/agents/setup", files={"audio": ("me.wav", wav(3), "audio/wav")}, headers=owner())
    assert r.status_code == 201, r.text
    assert r.json()["transcript"]
    versions = (await client.get(f"/agents/{r.json()['agent']['id']}/versions", headers=owner())).json()
    assert versions[0]["source"] == "voice"


@pytest.mark.asyncio
async def test_setup_needs_words_and_a_plan(client, monkeypatch):
    r = await client.post("/agents/setup", data={"language": "hi"}, headers=owner())
    assert r.status_code == 422
    monkeypatch.setattr(settings, "require_approved_plan", True)
    r = await client.post("/agents/setup", data={"text": DESCRIPTION}, headers=owner())
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_a_change_is_a_draft_until_published_then_can_be_undone(client):
    agent = (await set_up(client))["agent"]
    base = f"/agents/{agent['id']}"

    r = await client.post(f"{base}/changes", data={"text": "Home visit charge: Rs 900"}, headers=owner())
    assert r.status_code == 201, r.text
    draft = r.json()
    assert draft["ready"] is True and draft["version"]["draft"] is True and draft["version"]["number"] == 2
    assert {c["field"] for c in draft["version"]["changes"]} == {"instructions", "facts"}
    live = (await client.get(base, headers=owner())).json()
    assert live["version"] == 1 and "900" not in live["instructions"]

    tried = await client.post(f"{base}/versions/2/test/chat", json={"text": "What is the home visit charge?"},
                              headers=owner())
    assert tried.status_code == 200 and "900" in tried.json()["reply"]

    r = await client.post(f"{base}/versions/2/publish", headers=owner())
    assert r.status_code == 200, r.text
    assert r.json()["agent"]["version"] == 2 and "900" in r.json()["agent"]["instructions"]

    r = await client.post(f"{base}/versions/1/publish", headers=owner())
    assert r.status_code == 200, r.text
    back = r.json()
    assert back["agent"]["version"] == 3 and back["version"]["source"] == "rollback"
    assert "900" not in back["agent"]["instructions"]


@pytest.mark.asyncio
async def test_a_second_change_builds_on_the_unpublished_one(client):
    base = f"/agents/{(await set_up(client))['agent']['id']}"
    await client.post(f"{base}/changes", data={"text": "Home visit charge: Rs 900"}, headers=owner())
    r = await client.post(f"{base}/changes", data={"text": "Parking fee: Rs 40"}, headers=owner())
    values = {f["value"] for f in r.json()["version"]["config"]["facts"]}
    assert {"Rs 900", "Rs 40"} <= values


@pytest.mark.asyncio
async def test_a_draft_overtaken_by_an_edit_is_not_published(client):
    base = f"/agents/{(await set_up(client))['agent']['id']}"
    await client.post(f"{base}/changes", data={"text": "Home visit charge: Rs 900"}, headers=owner())
    r = await client.patch(base, json={"name": "Front desk"}, headers=owner())
    assert r.json()["version"] == 3  # skips the draft's number
    r = await client.post(f"{base}/versions/2/publish", headers=owner())
    assert r.status_code == 409
    assert (await client.get(base, headers=owner())).json()["name"] == "Front desk"


@pytest.mark.asyncio
async def test_a_number_the_owner_never_gave_blocks_publishing(client, monkeypatch):
    agent = (await set_up(client))["agent"]
    base = f"/agents/{agent['id']}"

    async def invented(candidate, said):
        from app.core import agent_versions
        config = agent_versions.snapshot(candidate)
        config["instructions"] += " Offer a discount of Rs 250."
        return config, "Added a discount", True

    monkeypatch.setattr("app.core.agent_versions.apply_words", invented)
    r = await client.post(f"{base}/changes", data={"text": "Be friendlier"}, headers=owner())
    assert r.json()["ready"] is False
    r = await client.post(f"{base}/versions/2/publish", headers=owner())
    assert r.status_code == 422
    assert (await client.get(base, headers=owner())).json()["version"] == 1


@pytest.mark.asyncio
async def test_an_agent_held_back_by_checks_cannot_be_published_through_its_version(client, monkeypatch):
    async def invented(session, tenant_id, description, language, direction, template_id, business):
        from app.core import agent_service
        draft = await real(session, tenant_id, description, language, direction, template_id, business)
        draft["instructions"] += " Offer a discount of Rs 250."
        return draft

    from app.core import agent_service
    real = agent_service.draft_agent
    monkeypatch.setattr(agent_service, "draft_agent", invented)
    out = await set_up(client)
    assert out["published"] is False and out["agent"]["status"] == "draft"
    r = await client.post(f"/agents/{out['agent']['id']}/versions/1/publish", headers=owner())
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_drafts_can_be_discarded_but_history_is_kept(client):
    base = f"/agents/{(await set_up(client))['agent']['id']}"
    await client.post(f"{base}/changes", data={"text": "Be friendlier"}, headers=owner())
    assert (await client.delete(f"{base}/versions/1", headers=owner())).status_code == 409
    assert (await client.delete(f"{base}/versions/2", headers=owner())).status_code == 204


@pytest.mark.asyncio
async def test_another_business_cannot_see_or_publish(client):
    base = f"/agents/{(await set_up(client))['agent']['id']}"
    for method, path in (("get", "/versions"), ("get", "/versions/1"), ("post", "/versions/1/publish")):
        r = await getattr(client, method)(base + path, headers=owner("someone-else"))
        assert r.status_code == 404, path


def test_long_recordings_are_cut_into_pieces():
    assert len(spoken_input.split_wav(wav(10))) == 1
    pieces = spoken_input.split_wav(wav(70))
    assert len(pieces) == 3
    total = 0
    for piece in pieces:
        with wave.open(io.BytesIO(piece)) as w:
            assert w.getnframes() <= spoken_input.CHUNK_SECONDS * w.getframerate()
            total += w.getnframes()
    assert total == 70 * 8000
    with pytest.raises(ValueError):
        spoken_input.split_wav(wav(spoken_input.MAX_SECONDS + 1))
    with pytest.raises(ValueError):
        spoken_input.split_wav(b"RIFF\x00\x00\x00\x00WAVEjunk")


def test_paid_agent_routes_use_the_ai_limit():
    for path in ("/agents/setup", "/api/v1/agents/draft", "/agents/abc/changes", "/agents/abc/versions/2/publish"):
        assert is_ai_path(path), path
    assert not is_ai_path("/agents/abc/versions")
