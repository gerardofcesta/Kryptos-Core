"""Limits applied to request bodies before any route reads them."""

from __future__ import annotations

import asyncio
import re

from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive

from .config import MAX_DOCUMENT_BYTES, MAX_REQUEST_BODY_BYTES

MAX_JSON_DEPTH = 100
_CHECK_IN_THREAD_BYTES = 256 * 1024  # larger bodies take long enough to delay the other requests
_MAX_CODE_EXCHANGE_BYTES = 4 * 1024
# Base64 adds a third; the extra megabyte is for the file name and the other fields.
_MAX_DOCUMENT_BODY_BYTES = MAX_DOCUMENT_BYTES * 4 // 3 + 1024 * 1024

_LIMIT_BY_PATH = {
    "/api/auth/browser-session": _MAX_CODE_EXCHANGE_BYTES,
    "/api/rag/ingest": _MAX_DOCUMENT_BODY_BYTES,
    "/api/chat/ephemeral-docs": _MAX_DOCUMENT_BODY_BYTES,
}

# Possessive, and an unfinished string runs to the end: the time stays proportional to the size of the body.
_JSON_STRING_RE = re.compile(rb'"[^"\\]*+(?:\\.?[^"\\]*+)*+"?', re.DOTALL)
_BRACES_TO_BRACKETS = bytes.maketrans(b"{}", b"[]")
_NOT_BRACKETS = bytes(b for b in range(256) if b not in b"[]{}")


class RequestRefused(Exception):
    """The body must not reach the application."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def body_limit(path: str) -> int:
    return _LIMIT_BY_PATH.get(path, MAX_REQUEST_BODY_BYTES)


def _too_large(limit: int) -> RequestRefused:
    size = f"{limit // (1024 * 1024)} MB" if limit >= 1024 * 1024 else f"{limit // 1024} KB"
    return RequestRefused(413, "body_too_large", f"Request too large: the limit here is {size}.")


def is_json_too_deep(body: bytes, max_depth: int = MAX_JSON_DEPTH) -> bool:
    """
    Tell whether `body` nests more than `max_depth` arrays or objects, without parsing it.

    Each pass removes the innermost pairs, so whatever is left after `max_depth` passes was nested deeper.
    """
    if body.count(b"[") + body.count(b"{") <= max_depth:
        return False
    brackets = _JSON_STRING_RE.sub(b"", body).translate(_BRACES_TO_BRACKETS, _NOT_BRACKETS)
    too_deep = b"[" * (max_depth + 1)
    for _ in range(max_depth):
        if too_deep in brackets:
            return True
        shorter = brackets.replace(b"[]", b"")
        if len(shorter) == len(brackets):
            break  # unbalanced: the JSON parser refuses it
        brackets = shorter
    return b"[]" in brackets or too_deep in brackets


async def read_body(receive: Receive, declared_length: str | None, limit: int) -> bytes:
    """Read the whole body, stopping as soon as it passes `limit` whatever `Content-Length` says."""
    if declared_length is not None and declared_length.strip().isdecimal() and int(declared_length) > limit:
        raise _too_large(limit)
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ClientDisconnect()
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            raise _too_large(limit)
        chunks.append(chunk)
        if not message.get("more_body", False):
            return b"".join(chunks)


async def check_json_body(body: bytes) -> None:
    if len(body) > _CHECK_IN_THREAD_BYTES:
        await asyncio.to_thread(_check_json_body, body)
    else:
        _check_json_body(body)


def _check_json_body(body: bytes) -> None:
    # A NUL byte is never valid in UTF-8 JSON, but `json.loads` would accept it as UTF-16, where the depth
    # check cannot tell brackets from other characters.
    if b"\x00" in body:
        raise RequestRefused(400, "invalid_json", "Request body is not valid UTF-8 JSON.")
    if is_json_too_deep(body):
        raise RequestRefused(400, "json_too_deep", f"JSON nested more than {MAX_JSON_DEPTH} levels.")


def replay_body(body: bytes, receive: Receive) -> Receive:
    """Give an already read body back to the application, then keep reporting disconnections."""
    sent = False

    async def _receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return _receive
