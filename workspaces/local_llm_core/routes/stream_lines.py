"""Read SSE and NDJSON answers line by line: engines may split a line, or a UTF-8 character, between two chunks."""

from __future__ import annotations

import json
from typing import Any


class LineSplitter:
    """Turn chunks of any size into complete lines, each with its line ending."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def feed(self, chunk: bytes) -> list[bytes]:
        head, newline, tail = chunk.rpartition(b"\n")
        if not newline:
            self._parts.append(chunk)
            return []
        lines = b"".join((*self._parts, head, newline)).splitlines(keepends=True)
        self._parts = [tail]
        return lines

    def rest(self) -> bytes:
        """Return what follows the last line ending, once the answer is over."""
        rest = b"".join(self._parts)
        self._parts = []
        return rest


def parse_event(line: bytes) -> dict[str, Any] | None:
    """Return the JSON object carried by an SSE `data:` line or by an NDJSON line, else None."""
    text = line.removeprefix(b"data:").strip()
    if not text.startswith(b"{"):
        return None
    try:
        event = json.loads(text)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None
