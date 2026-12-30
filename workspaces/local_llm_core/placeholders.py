"""Numbered placeholders for one request: `[IBAN_1]` goes to the model, the value can come back in its answer."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any

from .prompt_firewall import is_prompt_firewall_enabled, mask_structure

# Private keys and API tokens are not here: they are masked for good and never kept.
_RESTORABLE = ("iban", "codice_fiscale", "email")
_PLACEHOLDER_RE = re.compile(rf"\[(?:{'|'.join(_RESTORABLE).upper()})_[0-9]+\]")


def _placeholders_in(obj: Any) -> set[str]:
    if isinstance(obj, str):
        return set(_PLACEHOLDER_RE.findall(obj))
    if isinstance(obj, dict):
        obj = [*obj.keys(), *obj.values()]
    return set().union(*map(_placeholders_in, obj)) if isinstance(obj, list) else set()


class Placeholders:
    """Masks one request and, when `restore` is on, keeps its values in memory until the answer is complete."""

    def __init__(self, *, restore: bool) -> None:
        self.restore = restore
        self.masked = 0
        self.restored = 0
        self._assigned: dict[tuple[str, str], str] = {}
        self._values: dict[str, str] = {}
        self._last: dict[str, int] = dict.fromkeys(_RESTORABLE, 0)
        self._foreign: set[str] = set()

    def mask(self, body: dict[str, Any], keep: tuple[str, ...]) -> dict[str, Any]:
        """Return a copy of `body` with everything masked, except the fields in `keep`."""
        if self.restore:
            # A placeholder that the client wrote as plain text must not come back as somebody's IBAN.
            self._foreign = _placeholders_in(body)
        rest = {key: value for key, value in body.items() if key not in keep}
        return {**{key: body[key] for key in keep if key in body}, **mask_structure(rest, self._mark)}

    def _mark(self, kind: str, found: str) -> str:
        self.masked += 1
        if kind not in _RESTORABLE:
            return f"[REDACTED:{kind.upper()}]"
        same = found.casefold() if kind == "email" else "".join(filter(str.isalnum, found)).upper()
        if (kind, same) not in self._assigned:
            placeholder = ""
            while not placeholder or placeholder in self._foreign:
                self._last[kind] += 1
                placeholder = f"[{kind.upper()}_{self._last[kind]}]"
            self._assigned[kind, same] = placeholder
            if self.restore:
                # Without line breaks the value is safe as it is inside JSON text, such as the arguments of a tool.
                self._values[placeholder] = " ".join(found.split())
        return self._assigned[kind, same]

    def restore_text(self, text: str) -> str:
        """Put the values of this request back; any other placeholder stays as it is."""

        def value(match: re.Match[str]) -> str:
            if match[0] not in self._values:
                return match[0]
            self.restored += 1
            return self._values[match[0]]

        return _PLACEHOLDER_RE.sub(value, text) if self._values else text

    def restore_structure(self, obj: Any) -> Any:
        """Return a copy of a JSON value with the values put back in every string."""
        if isinstance(obj, str):
            return self.restore_text(obj)
        if isinstance(obj, list):
            return [self.restore_structure(item) for item in obj]
        if isinstance(obj, dict):
            return {self.restore_text(key): self.restore_structure(value) for key, value in obj.items()}
        return obj

    def cut_point(self, text: str) -> int:
        """Return where the unfinished placeholder at the end of `text` starts, or the length of `text`."""
        start = text.rfind("[")
        tail = text[start:]
        if start >= 0 and "]" not in tail and any(placeholder.startswith(tail) for placeholder in self._values):
            return start
        return len(text)

    def headers(self, *, streaming: bool = False) -> dict[str, str]:
        """Describe what was done. A stream reports the restored values at its end: here they are not known yet."""
        headers = {"X-Prompt-Firewall": "active", "X-Prompt-Firewall-Redactions": str(self.masked)}
        if self.restore and not streaming:
            headers["X-Prompt-Firewall-Restored"] = str(self.restored)
        return headers


async def mask_request(
    headers: Mapping[str, str], body: dict[str, Any], keep: tuple[str, ...] = ("model",)
) -> tuple[dict[str, Any], Placeholders | None]:
    """Mask a request to a chat model when the firewall is on, following the headers sent by the client."""
    if not is_prompt_firewall_enabled(headers.get("x-prompt-firewall")):
        return body, None
    wanted = headers.get("x-prompt-firewall-restore", "").strip().lower()
    placeholders = Placeholders(restore=wanted in ("1", "true", "yes", "on"))
    return await asyncio.to_thread(placeholders.mask, body, keep), placeholders
