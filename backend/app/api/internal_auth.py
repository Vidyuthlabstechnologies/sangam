"""Authentication for /internal/... routes, which only our call engine calls.

The engine sends CALL_ENGINE_SECRET in X-Call-Engine-Secret (docs/contracts/
AGENT_API.md). With no secret configured the routes answer 503, so a backend
without the engine never serves them; a wrong or missing header is 401.
Use as a router or route dependency: Depends(require_call_engine_secret).
"""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from app.config import settings


async def require_call_engine_secret(
    x_call_engine_secret: str | None = Header(default=None),
) -> None:
    expected = (settings.call_engine_secret or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="Call engine is not configured")
    given = (x_call_engine_secret or "").strip()
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid call engine secret")
