"""Local RAG API routes (`/api/rag/*` and `/api/chat/ephemeral-docs*`)."""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..access_policy import PERMISSIONS_SCOPE_KEY
from ..prompt_firewall import is_prompt_firewall_enabled, redact_structure
from ..rag.context import chat_citation, context_block, context_message
from ..rag.documents import DocumentError, DocumentLimits, check_file_size, clean_filename
from ..rag.store import get_rag_manager

router = APIRouter(prefix="/api/rag", tags=["rag"])
chat_ephemeral_router = APIRouter(tags=["chat-ephemeral-rag"])


class EphemeralDocItem(BaseModel):
    """Single dropped document for RAM-only Drop-to-Chat Ghost RAG."""

    # Not limited here: one bad name must not refuse the other files. `clean_filename` shortens it.
    filename: str
    content: str | None = None
    content_base64: str | None = None


class EphemeralDocsUploadRequest(BaseModel):
    """Payload for `POST /api/chat/ephemeral-docs` (single file or batch `files`)."""

    filename: str | None = Field(default=None, max_length=260)
    content: str | None = None
    content_base64: str | None = None
    files: list[EphemeralDocItem] | None = None
    target_tokens: int = Field(default=600, ge=50, le=2000)


class EphemeralDocsQueryRequest(BaseModel):
    """Payload for `POST /api/chat/ephemeral-docs/query`."""

    query: str = Field(min_length=1)
    top_k: int = Field(default=4, ge=1, le=20)
    semantic: bool = True


class RagIngestRequest(BaseModel):
    """JSON payload for `/api/rag/ingest` (text or base64 document buffer)."""

    filename: str = Field(min_length=1, max_length=260)
    content: str | None = None
    content_base64: str | None = None
    mode: Literal["ghost", "vault"] = "ghost"
    collection: str = Field(default="default", min_length=1, max_length=64)
    ttl_seconds: float | None = Field(default=None, ge=0.05, le=86400.0)
    target_tokens: int = Field(default=350, ge=50, le=2000)


class RagQueryRequest(BaseModel):
    """JSON payload for `/api/rag/query`."""

    query: str = Field(min_length=1)
    mode: Literal["ghost", "vault"] = "ghost"
    collection: str = Field(default="default", min_length=1, max_length=64)
    top_k: int = Field(default=5, ge=1, le=50)
    semantic: bool = True


class RagClearRequest(BaseModel):
    """JSON payload for `/api/rag/clear`."""

    mode: Literal["ghost", "vault", "all"] = "ghost"
    collection: str | None = Field(default=None, max_length=64)


def _document_bytes(content: str | None, content_base64: str | None) -> bytes:
    limits = DocumentLimits.from_env()
    if content_base64 is not None:
        check_file_size(len(content_base64) * 3 // 4 - 2, limits)
        try:
            return base64.b64decode(content_base64, validate=True)
        except ValueError as exc:
            raise DocumentError("invalid_base64", f"Invalid base64 in content_base64: {exc}") from exc
    if content is not None:
        check_file_size(len(content), limits)
        return content.encode("utf-8")
    raise DocumentError("missing_content", "Provide 'content' or 'content_base64'.")


def _refusal(exc: DocumentError) -> dict[str, object]:
    return {"ok": False, "code": exc.code, "error": str(exc)}


@router.post("/ingest")
async def rag_ingest(req: RagIngestRequest) -> JSONResponse:
    """Index one document in Ghost (RAM-only) or Vault RAG."""
    t0 = time.perf_counter()
    try:
        result = await asyncio.to_thread(
            get_rag_manager().ingest,
            _document_bytes(req.content, req.content_base64),
            req.filename,
            mode=req.mode,
            collection=req.collection,
            ttl_seconds=req.ttl_seconds,
            target_tokens=req.target_tokens,
        )
    except DocumentError as exc:
        return JSONResponse(status_code=exc.http_status, content=_refusal(exc))
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    if req.mode == "ghost":
        get_rag_manager().semantic.documents_added()
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return JSONResponse(status_code=200, content={"ok": True, **result, "duration_ms": duration_ms})


@router.post("/index/stop")
async def rag_index_stop() -> JSONResponse:
    """Stop preparing the search by meaning until the next upload; the word search keeps working."""
    return JSONResponse(status_code=200, content={"ok": True, "semantic": get_rag_manager().semantic.stop().to_dict()})


@router.post("/query")
async def rag_query(req: RagQueryRequest, request: Request) -> JSONResponse:
    """Retrieve top-k chunks with citations from Ghost or Vault RAG, masked when the filter is on."""
    t0 = time.perf_counter()
    try:
        found = await get_rag_manager().find(
            req.query, mode=req.mode, collection=req.collection, top_k=req.top_k, semantic=req.semantic
        )
    except DocumentError as exc:
        return JSONResponse(status_code=exc.http_status, content=_refusal(exc))
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    passages = {
        **found.to_dict(),
        "results": [hit.to_dict() for hit in found.hits],
        "context_message": context_message(found.hits),
    }
    masked = is_prompt_firewall_enabled(request.headers.get("x-prompt-firewall"))
    if masked:
        passages, _ = await asyncio.to_thread(redact_structure, passages)
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "mode": req.mode,
            "collection": req.collection,
            "query": req.query,
            "count": len(found.hits),
            **passages,
            "text_masked": masked,
            "duration_ms": duration_ms,
        },
    )


@router.get("/documents/{doc_id}/pages/{page}")
async def rag_document_page(
    request: Request,
    doc_id: str,
    page: int,
    mode: Literal["ghost", "vault"] = "ghost",
    collection: str = "default",
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    """Return the text of one page, masked when the filter is on. Plain text files are a single page 1."""
    manager = get_rag_manager()
    store = manager.ghost if mode == "ghost" else manager.vault
    masked = is_prompt_firewall_enabled(request.headers.get("x-prompt-firewall"))
    try:
        found = await asyncio.to_thread(
            store.page, doc_id, page, collection=collection, offset=offset, masked=masked
        )
    except DocumentError as exc:
        return JSONResponse(status_code=exc.http_status, content=_refusal(exc))
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    if found is None:
        message = "This page is not in memory: the document was cleared or expired, or the page has no text."
        return JSONResponse(status_code=404, content={"ok": False, "code": "page_not_found", "error": message})
    return JSONResponse(status_code=200, content={"ok": True, **found, "text_masked": masked})


@router.post("/clear")
@router.delete("/clear")
async def rag_clear(req: RagClearRequest | None = None) -> JSONResponse:
    """Explicitly wipe Ghost RAM buffers and/or remove Vault RAG collections."""
    body = req or RagClearRequest()
    try:
        mgr = get_rag_manager()
        res = await asyncio.to_thread(mgr.clear, mode=body.mode, collection=body.collection)
    except DocumentError as exc:
        return JSONResponse(status_code=exc.http_status, content=_refusal(exc))
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    return JSONResponse(status_code=200, content={"ok": True, **res})


@router.get("/status")
async def rag_status() -> JSONResponse:
    """Return RAG collection counts without exposing document contents."""
    try:
        status = await asyncio.to_thread(get_rag_manager().status)
    except DocumentError as exc:
        return JSONResponse(status_code=exc.http_status, content=_refusal(exc))
    except PermissionError as exc:
        return JSONResponse(status_code=403, content={"ok": False, "error": str(exc)})
    return JSONResponse(status_code=200, content={"ok": True, **status})


@chat_ephemeral_router.post("/api/chat/ephemeral-docs")
async def chat_ephemeral_docs_upload(req: EphemeralDocsUploadRequest) -> JSONResponse:
    """Index dropped documents in the RAM-only `session_docs` collection: a refused file never stops the others."""
    items: list[EphemeralDocItem] = []
    if req.files:
        items.extend(req.files)
    elif req.filename:
        items.append(
            EphemeralDocItem(
                filename=req.filename,
                content=req.content,
                content_base64=req.content_base64,
            )
        )
    else:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "Provide 'files' or 'filename' + 'content'/'content_base64'."},
        )

    mgr = get_rag_manager()
    ingested: list[dict[str, object]] = []
    rejected: list[dict[str, object]] = []
    status_code = 200
    for item in items:
        try:
            ingested.append(
                await asyncio.to_thread(
                    mgr.ingest,
                    _document_bytes(item.content, item.content_base64),
                    item.filename,
                    mode="ghost",
                    collection="session_docs",
                    target_tokens=req.target_tokens,
                )
            )
        except DocumentError as exc:
            rejected.append({"filename": clean_filename(item.filename), "code": exc.code, "error": str(exc)})
            status_code = exc.http_status
    if ingested:
        status_code = 200
        get_rag_manager().semantic.documents_added()

    return JSONResponse(
        status_code=status_code,
        content={
            "ok": bool(ingested),
            "mode": "ghost",
            "collection": "session_docs",
            "disk_writes": 0,
            "ingested": ingested,
            "rejected": rejected,
            "documents": await asyncio.to_thread(mgr.ghost.list_documents, "session_docs"),
            **({} if ingested else {"error": " ".join(f"{r['filename']}: {r['error']}" for r in rejected)}),
        },
    )


@chat_ephemeral_router.get("/api/chat/ephemeral-docs")
async def chat_ephemeral_docs_list() -> JSONResponse:
    """List currently attached RAM-only Drop-to-Chat documents."""
    docs = await asyncio.to_thread(get_rag_manager().ghost.list_documents, "session_docs")
    return JSONResponse(
        status_code=200,
        content={"ok": True, "mode": "ghost", "collection": "session_docs", "documents": docs, "count": len(docs)},
    )


@chat_ephemeral_router.delete("/api/chat/ephemeral-docs")
async def chat_ephemeral_docs_clear() -> JSONResponse:
    """Wipe all Drop-to-Chat Ghost RAG buffers from RAM."""
    mgr = get_rag_manager()
    res = await asyncio.to_thread(mgr.clear, mode="ghost", collection="session_docs")
    return JSONResponse(status_code=200, content={"ok": True, "wiped_chunks": res["cleared_chunks"]})


@chat_ephemeral_router.post("/api/chat/ephemeral-docs/query")
async def chat_ephemeral_docs_query(req: EphemeralDocsQueryRequest, request: Request) -> JSONResponse:
    """
    Retrieve the best passages of the chat documents, with a message ready for the model.

    The interface receives the text as it is: the filter masks the whole conversation when it goes through
    `/v1/chat/completions`. A connected program may send it anywhere, so for a program it is masked here.
    """
    t0 = time.perf_counter()
    found = await get_rag_manager().find(
        req.query, collection="session_docs", top_k=req.top_k, semantic=req.semantic
    )
    passages = {
        **found.to_dict(),
        "results": [{**hit.to_dict(), "citation": chat_citation(hit)} for hit in found.hits],
        "context_message": context_message(found.hits),
        "context_block": context_block(found.hits),
    }
    from_program = PERMISSIONS_SCOPE_KEY in request.scope
    masked = from_program and is_prompt_firewall_enabled(request.headers.get("x-prompt-firewall"))
    if masked:
        passages, _ = await asyncio.to_thread(redact_structure, passages)
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "mode": "ghost",
            "collection": "session_docs",
            "count": len(found.hits),
            **passages,
            "text_masked": masked,
            "duration_ms": duration_ms,
        },
    )
