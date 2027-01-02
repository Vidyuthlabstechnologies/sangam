"""Public base URL for callbacks that leave this server.

Webhook and connector callback URLs are handed to Samvaad and Composio. They
must name this API, never a Host header a client can forge.
"""
from __future__ import annotations

from fastapi import HTTPException, Request

from app.config import settings


def public_api_base(request: Request) -> str:
    """https origin of this API, with no trailing slash.

    Production uses PUBLIC_BASE_URL only. Development may fall back to the
    request URL so a local server still works without that setting.
    """
    base = (settings.public_base_url or "").strip().rstrip("/")
    production = settings.environment.strip().lower() == "production"
    if base:
        if production and not base.startswith("https://"):
            raise HTTPException(status_code=503, detail="PUBLIC_BASE_URL must be https")
        return base
    if production:
        raise HTTPException(status_code=503, detail="PUBLIC_BASE_URL is not configured")
    return str(request.base_url).rstrip("/")
