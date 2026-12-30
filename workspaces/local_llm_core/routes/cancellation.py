"""Stop the engine when the client goes away before a non-streamed answer is ready."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Coroutine
from typing import Any

from fastapi import Request

_CHECK_EVERY_SEC = 0.25


class ClientDisconnectedError(Exception):
    """The client closed the connection; nobody is waiting for the answer."""


async def until_disconnected[T](request: Request, work: Coroutine[Any, Any, T]) -> T:
    """Await `work`, cancelling it (and with it the engine connection) if the client disconnects."""
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait({task}, timeout=_CHECK_EVERY_SEC))[0]:
            if await request.is_disconnected():
                raise ClientDisconnectedError
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
