"""Comparison of installed models (`/api/benchmark/compare`)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StrictBool

from ..engine.coordinator import GatewayEngineError, get_gateway_coordinator
from ..services.batch_runner import get_batch_runner
from ..services.compare_tests import BUILTIN_TESTS, custom_test
from ..services.model_compare import CompareError, ModelComparison

router = APIRouter(tags=["benchmark"])

_STATUS = {"backend_offline": 503, "model_not_found": 404}
_running: ModelComparison | None = None


class OwnQuestion(BaseModel):
    """A question of the user, kept in memory for the length of the comparison."""

    question: str = Field(min_length=1, max_length=8000)
    expected: str = Field(min_length=1, max_length=200, pattern=r"\S")


class CompareRequest(BaseModel):
    """Request payload for `POST /api/benchmark/compare`."""

    models: list[str] = Field(min_length=1, max_length=6)
    tests: list[Literal["speed", "json", "citation", "not_found", "extraction", "instructions"]] = Field(
        default=["speed", "json", "citation", "not_found", "extraction", "instructions"], max_length=6
    )
    languages: list[Literal["it", "en"]] = Field(default=["it", "en"], min_length=1, max_length=2)
    questions: list[OwnQuestion] = Field(default=[], max_length=20)
    num_ctx: int = Field(default=4096, ge=2048, le=32768)
    unload_others: StrictBool = False


def comparison_running() -> bool:
    return _running is not None and _running.active


def _refusal(status: int, code: str, error: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "code": code, "error": error})


@router.post("/api/benchmark/compare")
async def compare_models(req: CompareRequest) -> Response:
    """Measure the chosen models one at a time and stream the progress; closing the stream stops it."""
    global _running
    coord = get_gateway_coordinator()
    try:
        specs = [coord.resolve_model(name) for name in req.models]
    except GatewayEngineError as exc:
        return _refusal(exc.status_code, exc.code, exc.message)
    if any(spec.backend_name != "ollama" for spec in specs):
        return _refusal(422, "unsupported_engine", "Only models installed in Ollama can be compared.")
    tests = [test for test in BUILTIN_TESTS if test.kind in req.tests and test.language in req.languages]
    tests += [custom_test(number, own.question, own.expected) for number, own in enumerate(req.questions, start=1)]
    if not tests and "speed" not in req.tests:
        return _refusal(422, "nothing_to_measure", "Choose at least one test or add a question.")
    if any(job["status"] in ("running", "paused_watchdog") for job in get_batch_runner().list_jobs()["jobs"]):
        return _refusal(409, "batch_running", "An overnight job is using the engine: pause it, then compare.")
    if comparison_running():
        return _refusal(409, "already_running", "A comparison is already running.")

    _running = run = ModelComparison(
        coord.ollama.base_url,
        [spec.concrete_model for spec in specs],
        tests,
        measure_speed="speed" in req.tests,
        num_ctx=req.num_ctx,
        unload_others=req.unload_others,
    )
    try:
        await run.check()
    except CompareError as exc:
        run.cancel()
        return _refusal(_STATUS[exc.code], exc.code, str(exc))

    async def stream() -> AsyncIterator[bytes]:
        # Closed here and not by the garbage collector: a page that goes away must stop the run at once.
        async with contextlib.aclosing(run.events()) as events:
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode() if event else b": waiting\n\n"

    return StreamingResponse(
        stream(), media_type="text/event-stream; charset=utf-8", headers={"Cache-Control": "no-store"}
    )


@router.post("/api/benchmark/compare/cancel")
async def cancel_comparison() -> JSONResponse:
    """Stop the running comparison; the stream closes with what was measured until then."""
    if _running is None or not _running.active:
        return _refusal(404, "not_running", "No comparison is running.")
    _running.cancel()
    return JSONResponse(status_code=200, content={"ok": True})


@router.get("/api/benchmark/compare/tests")
async def list_quality_tests() -> JSONResponse:
    """The questions the models receive, so that the user can read them first."""
    tests = [{"id": t.id, "kind": t.kind, "language": t.language, "prompt": t.prompt} for t in BUILTIN_TESTS]
    return JSONResponse(status_code=200, content={"ok": True, "tests": tests})
