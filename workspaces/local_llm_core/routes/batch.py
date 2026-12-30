"""FastAPI routes for Overnight Batch Job Runner & Thermal/RAM Watchdog (`/api/batch/*`)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse, Response

from ..services.batch_runner import compute_safe_chunk_chars, get_batch_runner
from .compare import comparison_running

router = APIRouter(prefix="/api/batch", tags=["batch"])


def _engine_busy() -> JSONResponse | None:
    """A job during a comparison would falsify its measurements, and could lose the model it is using."""
    if not comparison_running():
        return None
    error = "A comparison of models is using the engine: wait for it to end or stop it."
    return JSONResponse(status_code=409, content={"ok": False, "code": "comparison_running", "error": error})


@router.get("/sizing")
async def batch_chunk_sizing(
    model: str = Query(default="local-fast"),
    chunk_chars: int | None = Query(default=None, ge=200, le=500000),
) -> JSONResponse:
    """Return the largest safe context and the chunk sizes for batch jobs."""
    data = await asyncio.to_thread(compute_safe_chunk_chars, model, chunk_chars)
    return JSONResponse(status_code=200, content={"ok": True, **data})


@router.get("/jobs")
async def batch_list_jobs() -> JSONResponse:
    """List all batch jobs and current Thermal & RAM Watchdog telemetry."""
    data = await asyncio.to_thread(get_batch_runner().list_jobs)
    return JSONResponse(status_code=200, content=data)


@router.post("/jobs")
async def batch_create_job(payload: dict[str, Any] = Body(...)) -> JSONResponse:
    """Create and start a chunked resumable batch job."""
    if payload.get("auto_start", True) is not False and (busy := _engine_busy()):
        return busy
    code, data = await get_batch_runner().create_and_start_job(payload)
    return JSONResponse(status_code=code, content=data)


@router.get("/jobs/{job_id}")
async def batch_get_job(job_id: str) -> JSONResponse:
    """Get detailed chunk progress & checkpoint state for a batch job."""
    code, data = await asyncio.to_thread(get_batch_runner().get_job, job_id)
    return JSONResponse(status_code=code, content=data)


@router.post("/jobs/{job_id}/pause")
async def batch_pause_job(job_id: str) -> JSONResponse:
    """Pause an active batch job cleanly at the next chunk boundary."""
    code, data = await asyncio.to_thread(get_batch_runner().pause_job, job_id)
    return JSONResponse(status_code=code, content=data)


@router.post("/jobs/{job_id}/resume")
async def batch_resume_job(job_id: str) -> JSONResponse:
    """Resume a paused job, or retry the failed chunks of a finished one."""
    if busy := _engine_busy():
        return busy
    code, data = await get_batch_runner().resume_job(job_id)
    return JSONResponse(status_code=code, content=data)


@router.post("/jobs/{job_id}/cancel")
async def batch_cancel_job(job_id: str) -> JSONResponse:
    """Cancel an active or paused batch job."""
    # Not in a worker thread: it cancels a task of this event loop.
    code, data = get_batch_runner().cancel_job(job_id)
    return JSONResponse(status_code=code, content=data)


@router.delete("/jobs/{job_id}")
async def batch_delete_job(job_id: str) -> JSONResponse:
    """Delete a finished, cancelled or paused job together with its saved file."""
    code, data = await asyncio.to_thread(get_batch_runner().delete_job, job_id)
    return JSONResponse(status_code=code, content=data)


@router.get("/jobs/{job_id}/export")
async def batch_export_job(
    job_id: str,
    format: str = Query(default="md"),  # noqa: A002
) -> Response:
    """Export batch job output as Markdown, JSON, or CSV."""
    code, content, media_type, filename = await asyncio.to_thread(
        get_batch_runner().export_job, job_id, format
    )
    if code != 200:
        return JSONResponse(status_code=code, content=content)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/watchdog")
async def batch_get_watchdog() -> JSONResponse:
    """Return live Thermal & RAM Watchdog status and thresholds."""
    data = await asyncio.to_thread(get_batch_runner().get_watchdog_status)
    return JSONResponse(status_code=200, content=data)


@router.post("/watchdog")
async def batch_update_watchdog(payload: dict[str, Any] = Body(...)) -> JSONResponse:
    """Update Thermal & RAM Watchdog thresholds."""
    code, data = await asyncio.to_thread(get_batch_runner().update_watchdog_config, payload)
    return JSONResponse(status_code=code, content=data)
