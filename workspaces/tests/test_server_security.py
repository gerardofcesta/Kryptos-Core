"""What the running gateway refuses, on a real port, and which folders the tools may read."""

from __future__ import annotations

import contextlib
import http.client
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from unittest import mock

import uvicorn

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.config import HEAVY_PORT
from workspaces.local_llm_core.path_policy import SchemaValidationError, validate_target_path
from workspaces.local_llm_core.routes import legacy_proxy
from workspaces.local_llm_core.services import telemetry


@contextlib.contextmanager
def _running_gateway() -> Iterator[int]:
    """The real application on a free port of this computer."""
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        limit = time.monotonic() + 15
        while not server.started and time.monotonic() < limit:
            time.sleep(0.02)
        assert server.started
        yield listener.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()


@contextlib.contextmanager
def _engine_that_drops_the_line() -> Iterator[str]:
    """An engine that sends one piece of the answer and closes the connection before the end."""
    listener = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        with contextlib.suppress(OSError):
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                piece = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
                    + f"{len(piece):x}\r\n".encode() + piece + b"\r\n"
                )

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        listener.close()
        thread.join(timeout=5)


class TestGatewayServerSecurity(unittest.TestCase):
    """Raw HTTP requests, as a hostile program could write them."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._token_file = pathlib.Path(self._tmpdir.name) / "LocalLLM" / "gateway.token"
        env = mock.patch.dict(os.environ, {"LOCAL_LLM_GATEWAY_TOKEN_FILE": str(self._token_file)}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.port = self.enterContext(_running_gateway())
        self.token = self._token_file.read_text(encoding="utf-8").strip()  # written when the gateway starts

    def _raw_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True)
            hdrs = headers or {}
            if "Host" not in hdrs and "host" not in hdrs:
                conn.putheader("Host", f"127.0.0.1:{self.port}")
            for k, v in hdrs.items():
                conn.putheader(k, v)
            if body is not None and "Content-Length" not in hdrs:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders()
            if body is not None:
                conn.send(body)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def test_host_header_allowlist_blocks_dns_rebinding(self) -> None:
        for bad_host in ("evil.attacker.com", f"evil.attacker.com:{self.port}", "127.0.0.1:9999", "0.0.0.0:8787", ""):
            status, _, _ = self._raw_request(
                "GET",
                "/api/prompts",
                headers={"Host": bad_host, "Authorization": f"Bearer {self.token}"},
            )
            self.assertEqual(status, 403, f"Expected 403 for Host={bad_host!r}, got {status}")

        # Root UI also rejects DNS rebinding Host
        status_root, _, _ = self._raw_request("GET", "/", headers={"Host": "evil.attacker.com"})
        self.assertEqual(status_root, 403)

        # Allowed loopback Hosts (with matching port and without port)
        for good_host in (
            f"127.0.0.1:{self.port}",
            f"localhost:{self.port}",
            f"[::1]:{self.port}",
            "127.0.0.1",
            "localhost",
            "[::1]",
        ):
            status, _, _ = self._raw_request(
                "GET",
                "/api/prompts",
                headers={"Host": good_host, "Authorization": f"Bearer {self.token}"},
            )
            self.assertEqual(status, 200, f"Expected 200 for Host={good_host!r}, got {status}")

    def test_csrf_origin_and_sec_fetch_site_blocked(self) -> None:
        # Cross-site simple request with text/plain
        status, _, _ = self._raw_request(
            "POST",
            "/api/control/engine",
            headers={
                "Origin": "https://evil.attacker.com",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": "text/plain",
            },
            body=b'{"action":"stop_all"}',
        )
        self.assertEqual(status, 403)

        # Cross-site POST even with application/json
        status2, _, _ = self._raw_request(
            "POST",
            "/api/prompts/save",
            headers={
                "Origin": "https://evil.attacker.com",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
            },
            body=b"{}",
        )
        self.assertEqual(status2, 403)

        # Cross-port localhost origin & null origin blocked
        for bad_origin in ("http://127.0.0.1:3000", "http://localhost:9999", "null"):
            st, _, _ = self._raw_request(
                "POST",
                "/api/control/engine",
                headers={
                    "Origin": bad_origin,
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.token}",
                },
                body=b'{"action":"stop_all"}',
            )
            self.assertEqual(st, 403, f"Expected 403 for Origin={bad_origin!r}")

        # Sec-Fetch-Site same-site / cross-site blocked on GET /api/*
        for bad_sfs in ("cross-site", "same-site"):
            st, _, _ = self._raw_request(
                "GET",
                "/api/prompts",
                headers={
                    "Sec-Fetch-Site": bad_sfs,
                    "Authorization": f"Bearer {self.token}",
                },
            )
            self.assertEqual(st, 403, f"Expected 403 for Sec-Fetch-Site={bad_sfs!r}")

    def test_415_enforced_on_non_json_post(self) -> None:
        for endpoint in (
            "/api/control/engine",
            "/api/prompts/save",
            "/api/ollama/chat",
        ):
            for bad_ctype in ("text/plain", "application/x-www-form-urlencoded", ""):
                hdrs = {"Authorization": f"Bearer {self.token}"}
                if bad_ctype:
                    hdrs["Content-Type"] = bad_ctype
                status, _, _ = self._raw_request(
                    "POST", endpoint, headers=hdrs, body=b"{}"
                )
                self.assertEqual(
                    status,
                    415,
                    f"Expected 415 for {endpoint} with Content-Type={bad_ctype!r}, got {status}",
                )

    def test_gateway_token_acl_session_endpoint_and_auth(self) -> None:
        self.assertTrue(self._token_file.is_file())
        self.assertEqual(self._token_file.read_text(encoding="utf-8").strip(), self.token)
        self.assertGreaterEqual(len(self.token), 32)

        # Verify NTFS ACL restricts access to current user on Windows
        if sys.platform == "win32":
            icacls_exe = shutil.which("icacls")
            if icacls_exe:
                proc = subprocess.run(
                    [icacls_exe, str(self._token_file)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0)
                acl_out = proc.stdout.lower()
                user_name = (os.environ.get("USERNAME") or "").lower()
                if user_name:
                    self.assertIn(user_name, acl_out)
                self.assertNotIn("everyone", acl_out)
                self.assertNotIn("builtin\\users", acl_out)
                self.assertNotIn("authenticated users", acl_out)

        # Browser headers alone never return the key
        st_forged, _, body_forged = self._raw_request(
            "GET",
            "/api/auth/session-token",
            headers={
                "Origin": f"http://127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        self.assertEqual(st_forged, 401)
        self.assertNotIn(self.token.encode("ascii"), body_forged)

        # Protected API calls require valid token
        st_unauth, hdrs_unauth, _ = self._raw_request("GET", "/api/prompts")
        self.assertEqual(st_unauth, 401)
        self.assertEqual(hdrs_unauth.get("www-authenticate"), "Bearer")

        st_bad_tok, _, _ = self._raw_request(
            "GET", "/api/prompts", headers={"Authorization": "Bearer wrong-token"}
        )
        self.assertEqual(st_bad_tok, 401)

        # Both X-Local-LLM-Token and Authorization: Bearer are accepted
        st_hdr, _, _ = self._raw_request(
            "GET", "/api/prompts", headers={"X-Local-LLM-Token": self.token}
        )
        self.assertEqual(st_hdr, 200)

        st_bearer, _, _ = self._raw_request(
            "GET", "/api/prompts", headers={"Authorization": f"Bearer {self.token}"}
        )
        self.assertEqual(st_bearer, 200)

        # Public root UI does not require token
        st_root, _, _ = self._raw_request("GET", "/")
        self.assertEqual(st_root, 200)

class TestTargetPathPolicy(unittest.TestCase):
    """Unit tests for `validate_target_path`."""

    def test_blocks_traversal_unc_roots_and_system_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            traversal = os.path.join(tmpdir, "sub", "..", "other")
            os.makedirs(os.path.join(tmpdir, "other"), exist_ok=True)
            with self.assertRaises(SchemaValidationError):
                validate_target_path(traversal)

        for bad_path in (
            r"\\evil-server\share\folder",
            "//evil-server/share/folder",
            r"C:\\",
            "/",
        ):
            with self.assertRaises(SchemaValidationError, msg=f"Should reject {bad_path!r}"):
                validate_target_path(bad_path)

        # System & user sensitive paths
        candidates: list[str] = []
        for env_key in ("WINDIR", "ProgramFiles", "APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            val = os.environ.get(env_key)
            if val and os.path.isdir(val):
                candidates.append(val)
        ssh_dir = pathlib.Path.home() / ".ssh"
        if ssh_dir.is_dir():
            candidates.append(str(ssh_dir))
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                fake_ssh = pathlib.Path(tmpdir) / ".ssh"
                fake_ssh.mkdir()
                candidates.append(str(fake_ssh))
                with self.assertRaises(SchemaValidationError):
                    validate_target_path(str(fake_ssh))

        for bad_dir in candidates:
            with self.assertRaises(SchemaValidationError, msg=f"Should deny {bad_dir!r}"):
                validate_target_path(bad_dir)

    def test_allowed_roots_allowlist_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as root_a, tempfile.TemporaryDirectory() as root_b:
            allowed_sub = pathlib.Path(root_a) / "project_ok"
            allowed_sub.mkdir()
            outside_sub = pathlib.Path(root_b) / "project_outside"
            outside_sub.mkdir()

            # The second name was used up to version 3.2: a limit already set must keep working.
            for name in ("KRYPTOS_ALLOWED_ROOTS", "ORCHESTRATOR_ALLOWED_ROOTS"):
                with mock.patch.dict(os.environ, {name: root_a}, clear=False):
                    resolved = validate_target_path(str(allowed_sub))
                    self.assertEqual(resolved, allowed_sub.resolve())
                    with self.assertRaises(SchemaValidationError):
                        validate_target_path(str(outside_sub))


class TestGatewayReliability(unittest.TestCase):
    """Errors in the middle of an answer, and the memory of the last measures."""

    def test_an_engine_that_drops_the_line_is_reported_inside_the_stream(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            token_file = pathlib.Path(tmpdir) / "gateway.token"
            with (
                mock.patch.dict(os.environ, {"LOCAL_LLM_GATEWAY_TOKEN_FILE": str(token_file)}, clear=False),
                _engine_that_drops_the_line() as engine,
                mock.patch.object(legacy_proxy, "HEAVY_BASE", engine),
                _running_gateway() as port,
            ):
                token = token_file.read_text(encoding="utf-8").strip()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request(
                    "POST",
                    "/api/heavy/chat/completions",
                    body=b'{"model":"heavy","messages":[]}',
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                )
                resp = conn.getresponse()
                body = resp.read().decode("utf-8", errors="replace")
                conn.close()
        self.assertEqual(resp.status, 200)
        self.assertIn('data: {"choices"', body)
        self.assertIn('"error":', body)
        self.assertNotIn("HTTP/1.1 503", body)

    def test_telemetry_ttl_cache_and_heavy_skips_models_when_health_fails(self) -> None:
        called_paths: list[str] = []

        def fake_http_json(
            host: str, port: int, method: str, path: str, timeout: float = 0.9
        ) -> tuple[bool, int, object, str | None]:
            called_paths.append(f"{port}{path}")
            return False, 0, None, "offline"

        telemetry.invalidate_telemetry_cache()
        gpu = mock.Mock(return_value={"available": False})
        first = telemetry.get_full_telemetry(http_json_fn=fake_http_json, gpu_fn=gpu)
        second = telemetry.get_full_telemetry(http_json_fn=fake_http_json, gpu_fn=gpu)
        self.assertIs(first, second)
        self.assertEqual(gpu.call_count, 1)
        # Heavy /v1/models must be skipped when /health fails
        self.assertIn(f"{HEAVY_PORT}/health", called_paths)
        self.assertNotIn(f"{HEAVY_PORT}/v1/models", called_paths)

        telemetry.invalidate_telemetry_cache()
