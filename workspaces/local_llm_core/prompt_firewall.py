"""Deterministic local PII & Secret Prompt Firewall (opt-in).

Always on for the shared table and for the vectors of the document search. When switched on, applied to `/v1/chat/completions`, `/v1/embeddings`, `/mcp` tool arguments, the Ollama-style proxy routes and, when
enabled through the environment, batch jobs, the benchmark, the model comparison and the tuning advisor.
Recognized: PEM private keys, common API tokens, IBANs, standard Italian Codice Fiscale and email addresses. Names, amounts, VAT numbers and
other countries' tax IDs are not recognized.

Every pattern starts only where a word starts and never gives back what it has read (`++`), so the time grows with
the length of the text, whatever the text is.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

# Receives the kind and the text found, returns what to write in its place.
Marker = Callable[[str, str], str]

_KINDS = ("private_key", "api_token", "iban", "codice_fiscale", "email")

# The second form is a key cut before its last line: the lines that look like key data are masked.
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r"(?:(?:(?!-----)[\s\S])*+-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r"|(?:(?:\s|\\[nr])*+[A-Za-z0-9+/=]{16,}+)*+)"
)

_API_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:proj-|svcacct-|test_|live_)?[A-Za-z0-9_-]{16,}"
    r"|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|hf_[A-Za-z0-9]{30,}"
    r"|kryptos_[A-Za-z0-9_-]{40,}"
    r"|AIza[A-Za-z0-9_-]{35}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{16,}"
    r"|(?<![_-])eyJ[A-Za-z0-9_-]{10,}+\.eyJ[A-Za-z0-9_-]{10,}+\.[A-Za-z0-9_-]{10,}+"
    r")(?![A-Za-z0-9])"
)

_IBAN_START_RE = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=IBAN)|(?<=iban)|(?<=Iban))[A-Za-z]{2}[0-9]{2}")
# Text copied from PDFs splits an IBAN with spaces, hyphens, dots, line breaks and zero-width characters.
_IBAN_SEPARATORS = frozenset(" \t\r\n.-\u00a0\u2007\u2009\u200b\u2010\u2011\u202f\u2060\ufeff")
_IBAN_MAX_SEPARATORS = 4
_IBAN_LENGTHS = {
    "AD": 24, "AE": 23, "AL": 28, "AT": 20, "AZ": 28, "BA": 20, "BE": 16, "BG": 22, "BH": 22, "BI": 27, "BR": 29,
    "BY": 28, "CH": 21, "CR": 22, "CY": 28, "CZ": 24, "DE": 22, "DJ": 27, "DK": 18, "DO": 28, "EE": 20, "EG": 29,
    "ES": 24, "FI": 18, "FK": 18, "FO": 18, "FR": 27, "GB": 22, "GE": 22, "GI": 23, "GL": 18, "GR": 27, "GT": 28,
    "HR": 21, "HU": 28, "IE": 22, "IL": 23, "IQ": 23, "IS": 26, "IT": 27, "JO": 30, "KW": 30, "KZ": 20, "LB": 28,
    "LC": 32, "LI": 21, "LT": 20, "LU": 20, "LV": 21, "LY": 25, "MC": 27, "MD": 24, "ME": 22, "MK": 19, "MN": 20,
    "MR": 27, "MT": 31, "MU": 30, "NI": 28, "NL": 18, "NO": 15, "OM": 23, "PK": 24, "PL": 28, "PS": 29, "PT": 25,
    "QA": 29, "RO": 24, "RS": 22, "RU": 33, "SA": 24, "SC": 31, "SD": 18, "SE": 24, "SI": 19, "SK": 24, "SM": 27,
    "SO": 23, "ST": 25, "SV": 28, "TL": 23, "TN": 24, "TR": 26, "UA": 29, "VA": 22, "VG": 24, "XK": 20,
}  # fmt: skip

_CODICE_FISCALE_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{3}[ -]?[A-Z]{3}[ -]?[0-9]{2}[ABCDEHLMPRST][0-9]{2}[ -]?[A-Z][0-9]{3}[ -]?[A-Z](?![A-Za-z0-9])",
    re.IGNORECASE | re.ASCII,
)

_EMAIL_RE = re.compile(r"(?<![\w.%+-])[\w.%+-]++@[\w.-]+\.[^\W\d_]{2,}(?!\w)")

# Images and other files: the whole value is base64. No pattern above can be recognized inside it, only mistaken.
_BINARY_RE = re.compile(r"(?:data:[\w.+-]+/[\w.+-]+(?:;charset=[\w-]+)?;base64,)?[A-Za-z0-9+/]*+={0,2}")
_BINARY_MIN_CHARS = 256

_ON = frozenset({"1", "true", "yes", "on", "active"})
_OFF = frozenset({"0", "false", "no", "off"})


def is_prompt_firewall_enabled(header_val: str | None = None) -> bool:
    """
    Determine whether deterministic PII/Secret prompt redaction is active.

    The environment (`KRYPTOS_PROMPT_FIREWALL` or `LOCAL_LLM_PROMPT_FIREWALL`) sets the default, which is off. The
    `X-Prompt-Firewall` header changes it for one request. When the default is on, only a clear 0, false, no or off
    turns it off: an unknown word must not let the data through.
    """
    env_val = (os.environ.get("KRYPTOS_PROMPT_FIREWALL") or os.environ.get("LOCAL_LLM_PROMPT_FIREWALL") or "").strip().lower()
    env_on = bool(env_val) and env_val not in _OFF
    header = (header_val or "").strip().lower()
    if not header:
        return env_on
    return header not in _OFF if env_on else header in _ON


def _iban_end(text: str, start: int) -> int | None:
    """Return the end of the IBAN starting at `start`, or None when the text there is not one."""
    length = _IBAN_LENGTHS.get(text[start : start + 2].upper())
    if length is None:
        return None
    chars: list[str] = []
    plain = True  # Capital letters and single spaces only.
    pos = start
    while len(chars) < length:
        first_separator = pos
        while pos < len(text) and pos - first_separator < _IBAN_MAX_SEPARATORS and text[pos] in _IBAN_SEPARATORS:
            pos += 1
        if pos >= len(text) or not (text[pos].isascii() and text[pos].isalnum()):
            return None
        plain = plain and text[first_separator:pos] in ("", " ") and not text[pos].islower()
        chars.append(text[pos].upper())
        pos += 1
    if pos < len(text) and text[pos].isalnum():
        return None
    account = chars[4:]
    if 3 * sum(ch.isdigit() for ch in account) < len(account):
        return None  # Words, not an account number.
    # An IBAN with a typing mistake is still personal data, but only the plain form is certain enough without the check.
    valid = int("".join(str(int(ch, 36)) for ch in account + chars[:4])) % 97 == 1
    return pos if valid or plain else None


def _mask_ibans(text: str, mark: Marker) -> str:
    out: list[str] = []
    done = 0
    for match in _IBAN_START_RE.finditer(text):
        start = match.start()
        end = _iban_end(text, start) if start >= done else None
        if end is not None:
            out += [text[done:start], mark("iban", text[start:end])]
            done = end
    return "".join(out) + text[done:]


def mask_text(text: str, mark: Marker) -> str:
    """Replace private keys, API tokens, IBANs, Codice Fiscale and emails with what `mark` returns for each."""
    if (len(text) >= _BINARY_MIN_CHARS or text.startswith("data:")) and _BINARY_RE.fullmatch(text):
        return text
    return _mask_words(text, mark)


def _mask_words(text: str, mark: Marker) -> str:
    text = _PRIVATE_KEY_RE.sub(lambda m: mark("private_key", m[0]), text)
    text = _API_TOKEN_RE.sub(lambda m: mark("api_token", m[0]), text)
    text = _mask_ibans(text, mark)
    text = _CODICE_FISCALE_RE.sub(lambda m: mark("codice_fiscale", m[0]), text)
    return _EMAIL_RE.sub(lambda m: mark("email", m[0]), text)


def mask_structure(obj: Any, mark: Marker) -> Any:
    """Return a copy of a JSON value with every string masked, names of the fields included."""
    if isinstance(obj, str):
        return mask_text(obj, mark)
    if isinstance(obj, list):
        return [mask_structure(item, mark) for item in obj]
    if isinstance(obj, dict):
        masked: dict[Any, Any] = {}
        for key, value in obj.items():
            new_key = mask_structure(key, mark)
            while new_key in masked:  # Two names masked the same way must not become one field.
                new_key += "_"
            masked[new_key] = mask_structure(value, mark)
        return masked
    return obj


def _redact[T](obj: T, mask: Callable[[T, Marker], T]) -> tuple[T, dict[str, int]]:
    counts = dict.fromkeys(_KINDS, 0)

    def mark(kind: str, _found: str) -> str:
        counts[kind] += 1
        return f"[REDACTED:{kind.upper()}]"

    return mask(obj, mark), counts


def redact_text(text: str, *, never_a_file: bool = False) -> tuple[str, dict[str, int]]:
    """
    Deterministically mask private keys, API tokens, IBANs, Codice Fiscale, and emails.

    With `never_a_file` a text that looks like an encoded file is searched too: use it where files cannot occur.
    """
    return _redact(text, _mask_words if never_a_file else mask_text)


def redact_structure(obj: Any) -> tuple[Any, dict[str, int]]:
    """Recursively redact strings inside dicts/lists without mutating input in place."""
    return _redact(obj, mask_structure)


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Redact chat completion messages (string or multimodal list contents)."""
    return redact_structure(messages)


def redact_body(body: dict[str, Any], keep: tuple[str, ...] = ("model",)) -> tuple[dict[str, Any], int]:
    """Redact a whole request except the fields in `keep`, and return how many values were masked."""
    masked, counts = redact_structure({key: value for key, value in body.items() if key not in keep})
    return {**{key: body[key] for key in keep if key in body}, **masked}, sum(counts.values())
