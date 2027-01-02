from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.middleware import is_ai_path
from app.core.oidc import InvalidAccessToken, link_actor, verify_access_token_async
from app.core.rate_limit import shared_allow
from app.db.session import get_session
from app.models.actor import Actor

security = HTTPBearer(auto_error=False)


async def _limit_paid_ai(request: Request, session: AsyncSession, actor: Actor) -> None:
    """Cap paid AI calls per person across every instance.

    The middleware cap runs before sign-in and is counted per instance. This one
    is keyed by the verified person, so made-up tokens cannot fill the table.
    """
    if not settings.rate_limit_enabled or request.method == "GET" or not is_ai_path(request.url.path):
        return
    if not await shared_allow(session, f"ai:{actor.id}", settings.rate_limit_per_minute_ai, 60):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please slow down.",
            headers={"Retry-After": "60"},
        )


async def authenticate(credentials: HTTPAuthorizationCredentials | None, session: AsyncSession) -> Actor:
    """The person behind a bearer token, or 401."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    try:
        claims = await verify_access_token_async(credentials.credentials)
        return await link_actor(session, claims)
    except InvalidAccessToken:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )


async def get_current_actor(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    session: AsyncSession = Depends(get_session),
) -> Actor:
    actor = await authenticate(credentials, session)
    await _limit_paid_ai(request, session, actor)
    return actor
