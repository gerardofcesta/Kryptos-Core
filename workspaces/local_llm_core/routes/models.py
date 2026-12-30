"""Model manager & Hardware Wizard routes (`/api/models/*`, `/api/system/hardware-wizard`)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StrictBool

from ..services.hardware_wizard import detect_hardware_specs, recommend_hardware_profile
from ..services.model_manager import (
    discover_local_models,
    get_airgapped_inventory,
    get_annotated_model_catalog,
    pin_model_sha256,
    prepare_model_download,
    stream_resumable_model_download,
    verify_model_sha256,
)

router = APIRouter(tags=["models"])


class ModelVerifyRequest(BaseModel):
    """Payload for offline SHA-256 verification of a model artifact."""

    path: str = Field(min_length=1, max_length=320)
    expected_sha256: str | None = Field(default=None, max_length=128)


class ModelPinShaRequest(BaseModel):
    """Payload for computing and pinning SHA-256 into `manifest.sha256.json`."""

    path: str = Field(min_length=1, max_length=320)
    expected_sha256: str | None = Field(default=None, max_length=128)


class ModelDownloadPrepareRequest(BaseModel):
    """Payload for pre-flight download consent preparation."""

    model_id: str | None = Field(default=None, max_length=160)
    custom_url: str | None = Field(default=None, max_length=512)
    ollama_tag: str | None = Field(default=None, max_length=160)


class ModelDownloadStartRequest(BaseModel):
    """Payload to start an explicitly authorized resumable download."""

    download_token: str = Field(min_length=8, max_length=128)
    confirm_authorize: StrictBool = False
    confirm_overwrite: StrictBool = False


@router.get("/api/models/inventory")
async def models_inventory() -> JSONResponse:
    """Return the GGUF, Colibri and Modelfile inventory of `KRYPTOS_MODELS_DIR`."""
    data = await asyncio.to_thread(get_airgapped_inventory)
    return JSONResponse(status_code=200, content=data)


@router.post("/api/models/verify")
async def models_verify(req: ModelVerifyRequest) -> JSONResponse:
    """Verify the SHA-256 checksum of a model file in `KRYPTOS_MODELS_DIR`."""
    try:
        res = await asyncio.to_thread(
            verify_model_sha256,
            req.path,
            req.expected_sha256,
        )
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    status_code = 404 if res.get("status") == "MISSING" else 200
    return JSONResponse(status_code=status_code, content=res)


@router.post("/api/models/pin-sha256")
async def models_pin_sha256(req: ModelPinShaRequest) -> JSONResponse:
    """Compute SHA-256 offline and pin it into `<models_dir>/manifest.sha256.json`."""
    try:
        res = await asyncio.to_thread(
            pin_model_sha256,
            req.path,
            req.expected_sha256,
        )
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    if res.get("status") == "MISSING":
        return JSONResponse(status_code=404, content=res)
    if res.get("status") == "MISMATCH":
        return JSONResponse(status_code=409, content=res)
    return JSONResponse(status_code=200, content=res)


@router.get("/api/models/catalog")
async def models_catalog() -> JSONResponse:
    """Return curated model catalog annotated with live `fits_hardware` badges."""
    data = await asyncio.to_thread(get_annotated_model_catalog)
    return JSONResponse(status_code=200, content=data)


@router.post("/api/models/download/prepare")
async def models_download_prepare(req: ModelDownloadPrepareRequest) -> JSONResponse:
    """Prepare download metadata, Hardware-Fit, free disk, and resume offset without downloading."""
    try:
        data = await prepare_model_download(
            model_id=req.model_id,
            custom_url=req.custom_url,
            ollama_tag=req.ollama_tag,
        )
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except LookupError as exc:
        return JSONResponse(status_code=404, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=502, content={"ok": False, "error": str(exc)})
    return JSONResponse(status_code=200, content=data)


@router.post("/api/models/download/start")
async def models_download_start(req: ModelDownloadStartRequest):
    """Start resumable Range download ONLY after explicit user authorization (`confirm_authorize=true`)."""
    if req.confirm_authorize is not True:
        return JSONResponse(
            status_code=403,
            content={
                "ok": False,
                "code": "confirmation_required",
                "error": "Explicit authorization is required before the download starts.",
            },
        )
    return StreamingResponse(
        stream_resumable_model_download(
            req.download_token,
            confirm_authorize=True,
            confirm_overwrite=req.confirm_overwrite,
        ),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/models/discover-local")
async def models_discover_local() -> JSONResponse:
    """Read-only Zero-Copy scan of existing Ollama, HuggingFace, and LM Studio caches."""
    data = await asyncio.to_thread(discover_local_models)
    return JSONResponse(status_code=200, content=data)


@router.get("/api/system/hardware-wizard")
async def hardware_wizard_recommendation(
    vram_gb: float | None = Query(default=None, ge=0.0, le=512.0),
    ram_gb: float | None = Query(default=None, ge=1.0, le=2048.0),
    unified_memory: bool | None = Query(default=None),
) -> JSONResponse:
    """Return the hardware profile and the recommended settings."""
    if vram_gb is not None and ram_gb is not None:
        rec = recommend_hardware_profile(vram_gb=vram_gb, ram_gb=ram_gb, unified_memory=bool(unified_memory))
        return JSONResponse(status_code=200, content={"ok": True, **rec})

    detected = await asyncio.to_thread(detect_hardware_specs)
    rec = recommend_hardware_profile(
        vram_gb=detected["vram_gb"] if vram_gb is None else vram_gb,
        ram_gb=detected["ram_gb"] if ram_gb is None else ram_gb,
        gpu_name=detected["gpu_name"],
        free_disk_gb=detected["free_disk_gb"],
        unified_memory=detected["unified_memory"] if unified_memory is None else unified_memory,
        vram_known=detected["vram_known"] or vram_gb is not None,
    )
    return JSONResponse(status_code=200, content={"ok": True, "detected": detected, **rec})
