"""FastAPI application factory & Uvicorn loopback runner for Kryptos Core."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError

from . import __version__
from .browser_access import STARTUP_CODE_TTL_SEC, ui_url
from .config import HEAVY_BASE, HOST, OLLAMA_BASE, PORT
from .paths import resolve_app_paths
from .routes import (
    auth,
    batch,
    benchmark,
    code_audit,
    compare,
    control,
    keys,
    legacy_proxy,
    mcp,
    models,
    openai_v1,
    prompts,
    rag,
    table,
    telemetry,
    tuning,
    ui,
)
from .routes.cancellation import ClientDisconnectedError
from .runtime_state import (
    DEVELOPER_DEFAULT_PORT,
    find_running_gateway,
    get_active_runtime_info,
    remove_runtime_file,
    write_runtime_file,
)
from .security import GatewaySecurityMiddleware, rotate_gateway_token
from .services.batch_runner import get_batch_runner
from .services.shared_table import close_table


def _forget_everything() -> None:
    """At closing: stop the document reader and drop what is kept in memory."""
    try:
        from .rag.reader_process import stop_reader
        from .rag.store import get_rag_manager

        stop_reader()
        get_rag_manager().ghost.clear()
    except Exception:
        pass
    try:
        from .routes.mcp import get_mcp_audit_logger

        get_mcp_audit_logger().clear()
    except Exception:
        pass
    close_table()


@contextlib.asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    rotate_gateway_token()
    # Only the real program has a runtime entry: an app built by a test must not start saved jobs.
    if get_active_runtime_info().get("port"):
        await get_batch_runner().resume_interrupted_jobs()
    try:
        yield
    finally:
        _forget_everything()


def create_app() -> FastAPI:
    """Create and configure the Kryptos Core FastAPI application."""
    application = FastAPI(
        title="Kryptos Core — local AI workspace and gateway",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )

    application.include_router(ui.router)
    application.include_router(auth.router)
    application.include_router(prompts.router)
    application.include_router(telemetry.router)
    application.include_router(tuning.router)
    application.include_router(control.router)
    application.include_router(code_audit.router)
    application.include_router(rag.router)
    application.include_router(rag.chat_ephemeral_router)
    application.include_router(models.router)
    application.include_router(benchmark.router)
    application.include_router(compare.router)
    application.include_router(batch.router)
    application.include_router(keys.router)
    application.include_router(mcp.router)
    application.include_router(table.router)
    application.include_router(legacy_proxy.router)
    application.include_router(openai_v1.router)

    @application.exception_handler(RequestValidationError)
    async def _invalid_request(request: Request, exc: RequestValidationError) -> Response:
        if not request.url.path.startswith("/v1/"):
            return await request_validation_exception_handler(request, exc)
        return openai_v1.invalid_request_response(exc.errors())

    @application.exception_handler(ClientDisconnectedError)
    async def _client_left(_request: Request, _exc: ClientDisconnectedError) -> Response:
        return Response(status_code=499)  # Never read: it only closes the request without an error in the log.

    application.add_middleware(GatewaySecurityMiddleware)
    return application


app = create_app()


def run_server(host: str = HOST, port: int = PORT) -> None:
    """Launch Uvicorn strictly bound to loopback `127.0.0.1` with zero access/chat logs."""
    safe_host = host if host == "::1" else "127.0.0.1"
    paths = resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True)
    if running := find_running_gateway(paths.data_dir):
        raise SystemExit(f"Kryptos Core is already running at {running['base_url']}.")
    rotate_gateway_token()
    runtime_path = write_runtime_file(
        paths.data_dir, host=safe_host, port=port, developer_gateway_pinned=(port == DEVELOPER_DEFAULT_PORT)
    )
    print(f"Kryptos Core is running at http://{safe_host}:{port}")
    print(f"Open the interface (the link works once): {ui_url(f'http://{safe_host}:{port}', STARTUP_CODE_TTL_SEC)}")
    print(f"OpenAI-compatible API: http://{safe_host}:{port}/v1")
    print(f"Fast Tier (Ollama):   {OLLAMA_BASE}")
    print(f"Heavy MoE (Colibri):  {HEAVY_BASE}")
    print("Press CTRL+C to stop.")
    try:
        uvicorn.run(
            app,
            host=safe_host,
            port=port,
            log_level="warning",
            access_log=False,
            timeout_graceful_shutdown=2,  # an assistant can wait for 45 seconds at the shared table
        )
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        remove_runtime_file(runtime_path)
        _forget_everything()
