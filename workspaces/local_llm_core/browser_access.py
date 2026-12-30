"""
Single-use codes that let the interface obtain the gateway key.

The key itself never appears in a link. Whoever starts Kryptos Core receives a link with a short-lived
code after the `#`, which browsers do not send to servers and which therefore never reaches a log. The
page exchanges the code once for the key and keeps the key in memory only.
"""

from __future__ import annotations

import secrets
import threading
import time

STARTUP_CODE_TTL_SEC = 600.0
LAUNCH_CODE_TTL_SEC = 60.0
_MAX_PENDING_CODES = 32

_LOCK = threading.Lock()
_PENDING: dict[str, float] = {}


def _now() -> float:
    return time.monotonic()


def reset() -> None:
    with _LOCK:
        _PENDING.clear()


def mint_code(ttl_sec: float = LAUNCH_CODE_TTL_SEC) -> str:
    """Create a code valid once, for `ttl_sec` seconds, in this gateway process only."""
    code = secrets.token_urlsafe(32)
    with _LOCK:
        now = _now()
        for old in [c for c, expires in _PENDING.items() if expires <= now]:
            del _PENDING[old]
        while len(_PENDING) >= _MAX_PENDING_CODES:
            del _PENDING[next(iter(_PENDING))]
        _PENDING[code] = now + ttl_sec
    return code


def redeem_code(code: object) -> bool:
    """Consume `code`. Codes have 256 random bits, so a dictionary lookup leaks nothing useful."""
    if not isinstance(code, str):
        return False
    with _LOCK:
        expires = _PENDING.pop(code, None)
        return expires is not None and expires > _now()


def ui_url_for_code(base_url: str, code: str) -> str:
    return f"{base_url.rstrip('/')}/#code={code}"


def ui_url(base_url: str, ttl_sec: float = LAUNCH_CODE_TTL_SEC) -> str:
    """Link to the interface, for code running inside the gateway process."""
    return ui_url_for_code(base_url, mint_code(ttl_sec))


def request_ui_url(base_url: str, token: str) -> str:
    """Link to the interface of a gateway running in another process, whose key the caller can read."""
    import httpx

    # trust_env=False: a system proxy must never see the key.
    with httpx.Client(timeout=10.0, trust_env=False) as client:
        res = client.post(
            f"{base_url.rstrip('/')}/api/auth/browser-code",
            headers={"X-Kryptos-Token": token},
            json={},
        )
    res.raise_for_status()
    return ui_url_for_code(base_url, str(res.json()["code"]))
