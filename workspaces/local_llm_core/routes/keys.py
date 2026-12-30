"""Manage the keys of the connected programs. Only the full key reaches these routes (`access_policy.py`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictInt

from .. import access_keys
from ..access_policy import CHAT, MCP_TOOLS, OWN_PERMISSION, PERMISSIONS

router = APIRouter(tags=["keys"])


class CreateKeyRequest(BaseModel):
    name: str
    permissions: list[str] = [CHAT]
    expires_in_days: StrictInt | None = None
    always_filter: StrictBool = False


def _refused(exc: access_keys.AccessKeyError) -> JSONResponse:
    status = {"name_taken": 409, "too_many_keys": 409, "keys_unavailable": 503}.get(exc.code, 400)
    return JSONResponse(status_code=status, content={"ok": False, "code": exc.code, "error": str(exc)})


@router.get("/api/keys", response_model=None)
async def list_access_keys() -> dict[str, Any] | JSONResponse:
    """List the keys without their secrets, which are not stored."""
    try:
        keys = access_keys.list_keys()
    except access_keys.AccessKeyError as exc:
        return _refused(exc)
    return {
        "ok": True,
        "keys": [key.to_dict() for key in keys],
        "available_permissions": PERMISSIONS,
        "mcp_tools": [tool for tool in MCP_TOOLS if tool not in OWN_PERMISSION],
    }


@router.post("/api/keys", response_model=None, status_code=201)
def create_access_key(request: CreateKeyRequest) -> dict[str, Any] | JSONResponse:
    """Create a key. `secret` appears only in this answer."""
    try:
        key, secret = access_keys.create_key(
            request.name, request.permissions, request.expires_in_days, always_filter=request.always_filter
        )
    except access_keys.AccessKeyError as exc:
        return _refused(exc)
    return {"ok": True, "key": key.to_dict(), "secret": secret}


@router.delete("/api/keys/{key_id}", response_model=None)
async def revoke_access_key(key_id: str) -> dict[str, Any] | JSONResponse:
    """Revoke a key at once, also for the answers it is receiving."""
    try:
        found = access_keys.revoke_key(key_id)
    except access_keys.AccessKeyError as exc:
        return _refused(exc)
    if not found:
        return JSONResponse(status_code=404, content={"ok": False, "code": "not_found", "error": "No such key."})
    return {"ok": True}
