"""Read-only code audit (`/api/code-audit`)."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..services.code_audit import handle_audit_request

router = APIRouter(tags=["code-audit"])


@router.post("/api/code-audit")
@router.post("/api/orchestrator/code-audit")  # Path used up to version 3.2.
async def code_audit(request: Request) -> JSONResponse:
    """Look for secrets in a local folder."""
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse(status_code=400, content={"ok": False, "error": "The body must be a JSON object."})
    status_code, answer = await asyncio.to_thread(handle_audit_request, body)
    return JSONResponse(status_code=status_code, content=answer)
