"""API key check and response headers."""

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from app.config import Settings, get_settings

_header = APIKeyHeader(name="X-API-Key", auto_error=False)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def current_user(
    settings: Annotated[Settings, Depends(get_settings)],
    key: Annotated[str | None, Security(_header)] = None,
) -> str:
    """Return the name behind the API key. Without configured keys everyone is "local"."""
    owners = settings.key_owners
    if not owners:
        return "local"
    for known, name in owners.items():
        if key and hmac.compare_digest(known.encode(), key.encode()):
            return name
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A valid API key is required.")


async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


CurrentUser = Annotated[str, Depends(current_user)]
