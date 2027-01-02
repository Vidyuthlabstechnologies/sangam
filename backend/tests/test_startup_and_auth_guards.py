"""Production must not boot without an identity provider, and a bad token must be a 401."""
import uuid

import pytest

from app.config import Settings, settings, validate_production_settings
from tests.identity_tokens import mint_access_token


def _settings(**overrides):
    return Settings(_env_file=None, **overrides)


def test_development_may_omit_the_issuer():
    validate_production_settings(_settings(environment="development"))


def test_production_refuses_a_missing_issuer():
    with pytest.raises(RuntimeError, match="ZITADEL_ISSUER"):
        validate_production_settings(_settings(environment="production", zitadel_client_id="web"))


def test_production_refuses_an_http_issuer():
    with pytest.raises(RuntimeError, match="ZITADEL_ISSUER"):
        validate_production_settings(
            _settings(
                environment="production",
                zitadel_issuer="http://localhost:8080",
                zitadel_client_id="web",
            )
        )


def test_production_refuses_fixture_mode():
    with pytest.raises(RuntimeError, match="USE_FIXTURES"):
        validate_production_settings(
            _settings(
                environment="production",
                zitadel_issuer="https://auth.example.test",
                zitadel_client_id="web",
                use_fixtures=True,
            )
        )


@pytest.mark.asyncio
async def test_production_refuses_to_seed_pilot_tenants(db_session, monkeypatch):
    from app.core.tenants import seed_demo_tenants

    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(RuntimeError, match="production"):
        await seed_demo_tenants(db_session)


_PRODUCTION_JWT = "x" * 40


def test_production_accepts_firebase():
    validate_production_settings(
        _settings(
            environment="production",
            firebase_project_id="sangamitra-ai",
            jwt_secret=_PRODUCTION_JWT,
            database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
            play_service_account_json='{"client_email":"play@example.test"}',
            vobiz_auth_id="vobiz-id",
            vobiz_auth_token="vobiz-token",
            vobiz_token_key="k" * 32,
            sarvam_api_key="sarvam-key",
            sarvam_samvaad_api_key="samvaad-key",
            samvaad_org_id="org",
            samvaad_workspace_id="workspace",
        )
    )


def test_production_refuses_no_identity_provider():
    with pytest.raises(RuntimeError, match="FIREBASE_PROJECT_ID or ZITADEL_ISSUER"):
        validate_production_settings(
            _settings(
                environment="production",
                jwt_secret="x" * 40,
                database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
            )
        )


def test_production_refuses_a_malformed_firebase_project():
    with pytest.raises(RuntimeError, match="FIREBASE_PROJECT_ID"):
        validate_production_settings(
            _settings(
                environment="production",
                firebase_project_id="https://securetoken.google.com/x",
                database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
            )
        )


def test_production_refuses_the_default_database_password():
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        validate_production_settings(
            _settings(
                environment="production",
                firebase_project_id="sangamitra-ai",
                jwt_secret=_PRODUCTION_JWT,
                database_url="postgresql+asyncpg://sangam:sangam@postgres:5432/sangam",
            )
        )


def test_production_refuses_missing_vobiz():
    with pytest.raises(RuntimeError, match="VOBIZ_AUTH_ID"):
        validate_production_settings(
            _settings(
                environment="production",
                firebase_project_id="sangamitra-ai",
                jwt_secret=_PRODUCTION_JWT,
                database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
                play_service_account_json='{"client_email":"play@example.test"}',
            )
        )


def test_production_accepts_an_https_issuer():
    validate_production_settings(
        _settings(
            environment="production",
            zitadel_issuer="https://auth.example.test",
            zitadel_project_id="project",
            jwt_secret=_PRODUCTION_JWT,
            database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
            play_service_account_json='{"client_email":"play@example.test"}',
            vobiz_auth_id="vobiz-id",
            vobiz_auth_token="vobiz-token",
            vobiz_token_key="k" * 32,
            sarvam_api_key="sarvam-key",
            sarvam_samvaad_api_key="samvaad-key",
            samvaad_org_id="org",
            samvaad_workspace_id="workspace",
        )
    )


def test_production_refuses_missing_sarvam():
    with pytest.raises(RuntimeError, match="SARVAM_API_KEY"):
        validate_production_settings(
            _settings(
                environment="production",
                firebase_project_id="sangamitra-ai",
                jwt_secret=_PRODUCTION_JWT,
                database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
                play_service_account_json='{"client_email":"play@example.test"}',
                vobiz_auth_id="vobiz-id",
                vobiz_auth_token="vobiz-token",
            )
        )


def test_production_refuses_the_default_jwt_secret():
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_production_settings(
            _settings(
                environment="production",
                firebase_project_id="sangamitra-ai",
                database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
                play_service_account_json='{"client_email":"play@example.test"}',
                vobiz_auth_id="vobiz-id",
                vobiz_auth_token="vobiz-token",
                sarvam_api_key="sarvam-key",
                sarvam_samvaad_api_key="samvaad-key",
                samvaad_org_id="org",
                samvaad_workspace_id="workspace",
            )
        )


def test_production_refuses_an_http_jwks_url():
    with pytest.raises(RuntimeError, match="FIREBASE_JWKS_URL"):
        validate_production_settings(
            _settings(
                environment="production",
                firebase_project_id="sangamitra-ai",
                jwt_secret=_PRODUCTION_JWT,
                firebase_jwks_url="http://keys.example.test/jwks",
                database_url="postgresql+asyncpg://sangam:correct-horse@postgres:5432/sangam",
                play_service_account_json='{"client_email":"play@example.test"}',
                vobiz_auth_id="vobiz-id",
                vobiz_auth_token="vobiz-token",
                sarvam_api_key="sarvam-key",
                sarvam_samvaad_api_key="samvaad-key",
                samvaad_org_id="org",
                samvaad_workspace_id="workspace",
            )
        )


@pytest.mark.asyncio
async def test_zitadel_subject_need_not_be_a_uuid(client):
    """Zitadel subjects are opaque strings. A non-UUID subject must not 500."""
    token = mint_access_token(sub="not-a-uuid", organization_id="org-a")
    resp = await client.get(
        f"/workflows/{uuid.uuid4()}", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 404

    rejected = await client.get(
        f"/workflows/{uuid.uuid4()}", headers={"Authorization": "Bearer not-a-token"}
    )
    assert rejected.status_code == 401
