"""Security primitives & ASGI middleware for Kryptos Core Gateway (:8787)."""

from __future__ import annotations

import asyncio
import ctypes
import functools
import json
import logging
import os
import pathlib
import re
import secrets
import subprocess
import sys
import threading
import urllib.parse
from typing import Any

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import access_keys, access_policy
from .config import PORT
from .prompt_firewall import is_prompt_firewall_enabled
from .request_limits import RequestRefused, body_limit, check_json_body, read_body, replay_body

_LOG = logging.getLogger(__name__)
_TOKEN_LOCK = threading.Lock()
_GATEWAY_TOKEN: str | None = None

_KEY_CHECK_INTERVAL_SEC = 0.5
_PROGRAM_HEADERS = frozenset(
    {
        b"x-budget-max-tokens",
        b"x-prompt-firewall-restore",  # Gives back only values that were in this same request (`placeholders.py`).
        b"x-retention-mode",
    }
)

_HOST_HEADER_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?$")
_ALLOWED_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# Besides the files of the interface, the only route that works without the key: it requires a single-use code instead (`browser_access.py`).
BROWSER_SESSION_PATH = "/api/auth/browser-session"

# Strict CSP: zero 'unsafe-inline' in script-src or style-src; blocks all external origins.
STRICT_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "frame-ancestors 'none';"
)

_PERMISSION_DENIED = {
    "ok": False,
    "code": "permission_denied",
    "error": "This key does not have the permission for this request.",
}

NO_STORE_HEADER = "no-store, no-cache, must-revalidate, max-age=0"


def _subprocess_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def get_gateway_token_path() -> pathlib.Path:
    """Return the per-user `gateway.token` path."""
    override = (
        os.environ.get("KRYPTOS_GATEWAY_TOKEN_FILE", "").strip()
        or os.environ.get("LOCAL_LLM_GATEWAY_TOKEN_FILE", "").strip()
    )
    if override:
        return pathlib.Path(override).expanduser()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return pathlib.Path(local_app) / "KryptosCore" / "gateway.token"
    return pathlib.Path.home() / ".local" / "share" / "KryptosCore" / "gateway.token"


@functools.cache
def _windows_user_sid() -> str:
    """Identifier of the account running this process; `USERNAME` is only a variable that anyone can change."""
    result = subprocess.run(
        [_system_exe("whoami"), "/user", "/fo", "csv", "/nh"], timeout=10, check=True, **_subprocess_kwargs()
    )
    return result.stdout.strip().rsplit(",", 1)[1].strip('"')


def _system_exe(name: str) -> str:
    return str(pathlib.Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / f"{name}.exe")


def _replace_windows_acl(path: pathlib.Path) -> None:
    """Replace the whole access list in one step, so that no earlier permission is left, inherited or not."""
    if sys.platform != "win32":
        raise OSError("Windows only")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.SetFileSecurityW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_void_p]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    # P: nothing is inherited from the folder. FR, FW: read and write.
    sddl = f"D:P(A;;FRFW;;;{_windows_user_sid()})"
    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        ctypes.c_wchar_p(sddl), ctypes.c_ulong(1), ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not advapi32.SetFileSecurityW(str(path), 4, descriptor):  # 4: DACL_SECURITY_INFORMATION
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.LocalFree(descriptor)


def restrict_token_file_acl(token_path: pathlib.Path) -> bool:
    """Let only the current user read the file (access list on Windows, `0600` on POSIX); warn if it fails."""
    try:
        if sys.platform == "win32":
            _replace_windows_acl(token_path)
        else:
            os.chmod(token_path, 0o600)
    except (OSError, IndexError, subprocess.SubprocessError) as exc:
        _LOG.warning(
            "Access to %s could not be restricted to your account (%s): other users of this computer may read it.",
            token_path,
            type(exc).__name__,
        )
        return False
    return True


def rotate_gateway_token() -> str:
    """Generate/rotate the local gateway token and persist it with strict user-only ACL."""
    global _GATEWAY_TOKEN
    with _TOKEN_LOCK:
        token = secrets.token_urlsafe(32)
        token_path = get_gateway_token_path()
        try:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            # Restrict the empty file first: the key must never sit in a file others can read.
            os.close(os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
            restrict_token_file_acl(token_path)
            token_path.write_text(token, encoding="utf-8")
        except OSError as exc:
            _LOG.warning(
                "The access key could not be saved in %s (%s): commands and editors that read it will not connect.",
                token_path,
                type(exc).__name__,
            )
        _GATEWAY_TOKEN = token
        return token


def get_gateway_token() -> str:
    """Return the active gateway token, rotating if uninitialized."""
    global _GATEWAY_TOKEN
    with _TOKEN_LOCK:
        if _GATEWAY_TOKEN is not None:
            return _GATEWAY_TOKEN
    return rotate_gateway_token()


def read_gateway_token(token_file: pathlib.Path | str | None = None) -> str | None:
    """
    Read the token written by a running gateway, without ever creating or replacing it.

    Clients (CLI, scripts) must use this instead of `get_gateway_token()`: that one belongs to the gateway
    process, and in any other process it would overwrite the file with a token the gateway does not know.
    """
    path = pathlib.Path(token_file) if token_file else get_gateway_token_path()
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def is_allowed_host(raw_host: str | None, allowed_ports: set[int]) -> bool:
    """Validate HTTP `Host` header against loopback allowlist and bound ports."""
    clean = (raw_host or "").strip().lower()
    match = _HOST_HEADER_RE.fullmatch(clean)
    if not match:
        return False
    port_str = match.group(2)
    if port_str is not None:
        try:
            port_num = int(port_str)
        except ValueError:
            return False
        if port_num not in allowed_ports:
            return False
    return True


def is_allowed_origin_and_fetch_site(
    origin: str | None,
    sec_fetch_site: str | None,
    allowed_ports: set[int],
) -> bool:
    """Validate `Origin` and `Sec-Fetch-Site` headers to prevent CSRF."""
    if origin is not None:
        origin_clean = origin.strip()
        if not origin_clean or origin_clean.lower() == "null":
            return False
        try:
            parsed = urllib.parse.urlsplit(origin_clean)
            port = parsed.port
        except ValueError:
            return False
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() != "http" or host not in _ALLOWED_ORIGIN_HOSTS:
            return False
        if port is not None and port not in allowed_ports:
            return False

    if sec_fetch_site is not None:
        sfs_val = sec_fetch_site.strip().lower()
        if sfs_val not in ("same-origin", "none"):
            return False

    return True


def is_json_content_type(raw_ctype: str | None) -> bool:
    """Return True iff the media type is `application/json`."""
    media_type = (raw_ctype or "").split(";", 1)[0].strip().lower()
    return media_type == "application/json"


def _presented_key(x_local_token: str | None, authorization: str | None) -> str:
    candidate = (x_local_token or "").strip()
    if not candidate:
        auth_hdr = (authorization or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            candidate = auth_hdr[7:].strip()
    return candidate


def is_authorized_token(x_local_token: str | None, authorization: str | None) -> bool:
    """Verify `X-Kryptos-Token` (or the older `X-Local-LLM-Token`) or `Authorization: Bearer <token>`."""
    candidate = _presented_key(x_local_token, authorization)
    if not candidate:
        return False
    return secrets.compare_digest(candidate.encode(), get_gateway_token().encode())


def _scope_for_program(scope: Scope, program: access_keys.AccessKey) -> Scope:
    """
    Request of a connected program: usage goes to the name of its key, whatever it declares.

    Only the listed `X-` headers pass. The others switch engine, which needs the full key, start a new usage
    count to escape the owner's limit (`X-Workflow-Id`), or can ask for things this list does not know.
    A filter turned on by the owner, for everybody or for this key, cannot be turned off.
    """
    headers = [
        (name, value)
        for name, value in scope["headers"]
        if not name.lower().startswith(b"x-")
        or name.lower() in _PROGRAM_HEADERS
        or (
            name.lower() == b"x-prompt-firewall"
            and not program.always_filter
            and is_prompt_firewall_enabled(value.decode("latin-1"))
        )
    ]
    if program.always_filter:
        headers.append((b"x-prompt-firewall", b"on"))
    return {
        **scope,
        "headers": [*headers, (b"x-app-id", program.name.encode("ascii"))],
        access_policy.PERMISSIONS_SCOPE_KEY: program.permissions,
    }


async def _send_key_refused(send: Send) -> None:
    await _send_json_error(
        send,
        401,
        {"ok": False, "error": "Unauthorized: missing or invalid gateway token"},
        extra_headers=[(b"www-authenticate", b"Bearer")],
    )


async def _run_while_key_is_active(app: ASGIApp, scope: Scope, receive: Receive, send: Send, key_id: str) -> None:
    """Run the request of a connected program and stop it, even halfway, once its key is revoked or expired."""
    started = False

    async def send_if_active(message: Message) -> None:
        nonlocal started
        if not access_keys.is_active(key_id):
            task.cancel()
            return
        started = True
        await send(message)

    task = asyncio.ensure_future(app(scope, receive, send_if_active))
    try:
        # The check on each message is not enough: a model can think for minutes before the first word.
        while not (await asyncio.wait({task}, timeout=_KEY_CHECK_INTERVAL_SEC))[0]:
            if not access_keys.is_active(key_id):
                task.cancel()
    finally:
        task.cancel()
    if not task.cancelled():
        task.result()
    elif not started:
        await _send_key_refused(send)


def _allowed_ports_from_scope(scope: Scope) -> set[int]:
    ports = {PORT}
    try:
        env_port = int(os.environ.get("OFFLINE_CHAT_PORT", str(PORT)))
        ports.add(env_port)
    except ValueError:
        pass
    try:
        from .runtime_state import get_active_runtime_info

        rt_port = get_active_runtime_info().get("port")
        if isinstance(rt_port, int) and rt_port > 0:
            ports.add(rt_port)
    except Exception:
        pass
    server = scope.get("server")
    if isinstance(server, (tuple, list)) and len(server) >= 2 and isinstance(server[1], int):
        # Ignore Starlette TestClient's default dummy port 80 when no custom port was bound
        if server[1] > 0 and not (server[0] == "testserver" and server[1] == 80):
            ports.add(server[1])
    return ports


async def _send_json_error(
    send: Send,
    status_code: int,
    payload: dict[str, Any],
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", NO_STORE_HEADER.encode("ascii")),
        (b"pragma", b"no-cache"),
        (b"x-content-type-options", b"nosniff"),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class GatewaySecurityMiddleware:
    """
    Pure ASGI middleware enforcing:
    1. Strict loopback `Host` header allowlist (anti-DNS-rebinding -> 403).
    2. Strict `Origin` / `Sec-Fetch-Site` policy (anti-CSRF -> 403).
    3. `Content-Type: application/json` on every POST, PUT and PATCH request (-> 415).
    4. `gateway.token` auth (`Authorization: Bearer` or `X-Kryptos-Token` -> 401) on every route except the files of
       the interface and `POST /api/auth/browser-session`, which requires a single-use code. Request headers never prove
       that the caller is the interface: any local program can write them. The key of a connected program
       (`access_keys.py`) works only on the routes that `access_policy.py` gives to its permissions (-> 403).
    5. Size limit on every request body, applied while it arrives (-> 413), and a limit on JSON nesting (-> 400).
       Requests without a valid key are refused before their body is read.
    6. Strict `no-store` + security headers + strict CSP (no `'unsafe-inline'` in `script-src`).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        headers_map: dict[str, str] = {}
        for k_bytes, v_bytes in scope.get("headers", []):
            k = k_bytes.decode("latin-1").lower()
            v = v_bytes.decode("latin-1")
            headers_map[k] = v

        allowed_ports = _allowed_ports_from_scope(scope)

        # 1. Host allowlist on EVERY endpoint
        if not is_allowed_host(headers_map.get("host"), allowed_ports):
            await _send_json_error(
                send, 403, {"ok": False, "error": "Forbidden: Host header not allowed"}
            )
            return

        # 2. Public static UI assets (GET /, /index.html, /favicon.ico, /static/*, /assets/*)
        is_public_ui = method == "GET" and (
            path in ("/", "/index.html", "/favicon.ico")
            or path.startswith("/static/")
            or path.startswith("/assets/")
        )

        program: access_keys.AccessKey | None = None
        body = b""

        # 3. Everything else that is protected
        if not is_public_ui:
            is_protected = (
                path == "/api"
                or path.startswith("/api/")
                or path == "/v1"
                or path.startswith("/v1/")
                or path == "/mcp"
                or path.startswith("/mcp/")
                or method in ("POST", "PUT", "PATCH", "DELETE")
            )
            if is_protected:
                if not is_allowed_origin_and_fetch_site(
                    headers_map.get("origin"),
                    headers_map.get("sec-fetch-site"),
                    allowed_ports,
                ):
                    await _send_json_error(
                        send,
                        403,
                        {"ok": False, "error": "Forbidden: Origin / Sec-Fetch-Site policy violation"},
                    )
                    return

                if method in ("POST", "PUT", "PATCH") and not is_json_content_type(
                    headers_map.get("content-type")
                ):
                    await _send_json_error(
                        send,
                        415,
                        {
                            "ok": False,
                            "error": "Unsupported Media Type: Content-Type must be application/json",
                        },
                    )
                    return

                is_code_exchange = method == "POST" and path == BROWSER_SESSION_PATH
                credentials = (
                    headers_map.get("x-kryptos-token") or headers_map.get("x-local-llm-token"),
                    headers_map.get("authorization"),
                )
                if not is_code_exchange and not is_authorized_token(*credentials):
                    program = access_keys.authenticate(_presented_key(*credentials))
                    if program is None:
                        await _send_key_refused(send)
                        return
                    if not access_policy.is_route_allowed(program.permissions, method, path):
                        await _send_json_error(send, 403, _PERMISSION_DENIED)
                        return

                if "content-length" in headers_map or "transfer-encoding" in headers_map:
                    try:
                        body = await read_body(receive, headers_map.get("content-length"), body_limit(path))
                        await check_json_body(body)
                    except RequestRefused as exc:
                        await _send_json_error(
                            send, exc.status_code, {"ok": False, "code": exc.code, "error": exc.message}
                        )
                        return
                    except ClientDisconnect:
                        return
                    receive = replay_body(body, receive)

                if (
                    program is not None
                    and (method, path) == ("POST", "/mcp")
                    and not access_policy.is_mcp_call_allowed(program.permissions, body)
                ):
                    await _send_json_error(send, 403, _PERMISSION_DENIED)
                    return

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                present = {k.lower() for k, _ in raw_headers}

                def _ensure(name: bytes, value: bytes) -> None:
                    if name.lower() not in present:
                        raw_headers.append((name, value))
                        present.add(name.lower())

                _ensure(b"cache-control", NO_STORE_HEADER.encode("ascii"))
                _ensure(b"pragma", b"no-cache")
                _ensure(b"x-content-type-options", b"nosniff")
                _ensure(b"x-frame-options", b"DENY")
                _ensure(b"referrer-policy", b"no-referrer")
                if path in ("/", "/index.html") or path.startswith("/static/") or path.startswith("/assets/"):
                    _ensure(b"content-security-policy", STRICT_CSP_HEADER.encode("ascii"))

                message = {**message, "headers": raw_headers}
            await send(message)

        if program is None:
            await self.app(scope, receive, send_with_security_headers)
        else:
            await _run_while_key_is_active(
                self.app, _scope_for_program(scope, program), receive, send_with_security_headers, program.id
            )
