"""Hand the gateway key to the interface, only in exchange for a single-use code."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from ..browser_access import LAUNCH_CODE_TTL_SEC, mint_code, redeem_code
from ..security import NO_STORE_HEADER, get_gateway_token

router = APIRouter(tags=["auth"])

_NO_STORE = {"Cache-Control": NO_STORE_HEADER, "Pragma": "no-cache"}


@router.post("/api/auth/browser-session")
async def open_browser_session(payload: dict[str, Any] = Body(...)) -> JSONResponse:
    """Exchange a single-use code for the gateway key. The only route that works without the key."""
    if not redeem_code(payload.get("code")):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "error": "Link already used or expired."},
            headers=_NO_STORE,
        )
    return JSONResponse(status_code=200, content={"ok": True, "token": get_gateway_token()}, headers=_NO_STORE)


@router.post("/api/auth/browser-code")
async def create_browser_code() -> JSONResponse:
    """Create a single-use code. The middleware has already required the gateway key."""
    return JSONResponse(
        status_code=200,
        content={"ok": True, "code": mint_code(), "expires_in": int(LAUNCH_CODE_TTL_SEC)},
        headers=_NO_STORE,
    )
