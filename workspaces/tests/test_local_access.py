"""
Two local attacks that must be refused:

1. A program that never received the access key must not get it by sending one browser header.
2. A program holding the key must not be able to run commands.
"""

from __future__ import annotations

import pathlib
import re
import sys
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import browser_access, desktop, runtime_state
from workspaces.local_llm_core import cli as cli_module
from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.security import get_gateway_token, rotate_gateway_token

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE_URL = "http://127.0.0.1:8787"
SAME_ORIGIN = {"Origin": BASE_URL, "Sec-Fetch-Site": "same-origin"}


@pytest.fixture()
def client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    browser_access.reset()
    with TestClient(create_app(), base_url=BASE_URL) as test_client:
        yield test_client
    browser_access.reset()


def _key() -> dict[str, str]:
    return {"X-Kryptos-Token": get_gateway_token()}


# --- Attack 1: obtaining the key without having received it ---


@pytest.mark.parametrize("path", ["/api/auth/session-token", "/api/auth/browser-session", "/api/auth/browser-code"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_forged_browser_headers_never_return_the_key(client: TestClient, method: str, path: str) -> None:
    body = {"json": {}} if method == "POST" else {}
    res = client.request(method, path, headers=SAME_ORIGIN, **body)
    assert res.status_code >= 400
    assert get_gateway_token() not in res.text


def test_code_works_once_and_returns_the_key(client: TestClient) -> None:
    code = browser_access.mint_code()
    first = client.post("/api/auth/browser-session", headers=SAME_ORIGIN, json={"code": code})
    assert first.status_code == 200
    assert first.json()["token"] == get_gateway_token()
    assert "no-store" in first.headers["cache-control"]

    second = client.post("/api/auth/browser-session", headers=SAME_ORIGIN, json={"code": code})
    assert second.status_code == 403
    assert "token" not in second.json()


def test_code_expires(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(browser_access, "_now", lambda: now[0])
    code = browser_access.mint_code(ttl_sec=60)
    now[0] += 61
    assert client.post("/api/auth/browser-session", json={"code": code}).status_code == 403


@pytest.mark.parametrize("bad", ["", "wrong", None, 7, ["x"], "è" * 10])
def test_invalid_codes_are_refused(client: TestClient, bad: object) -> None:
    browser_access.mint_code()
    assert client.post("/api/auth/browser-session", json={"code": bad}).status_code == 403


def test_code_exchange_refuses_other_websites(client: TestClient) -> None:
    code = browser_access.mint_code()
    for headers in ({"Origin": "https://attacker.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Host": "evil.com"}):
        res = client.post("/api/auth/browser-session", headers=headers, json={"code": code})
        assert res.status_code == 403
    # The refused attempts must not have consumed the code.
    assert client.post("/api/auth/browser-session", json={"code": code}).status_code == 200


def test_new_codes_require_the_key(client: TestClient) -> None:
    refused = client.post("/api/auth/browser-code", json={})
    assert refused.status_code == 401
    assert "www-authenticate" in refused.headers  # the interface locks the page only when it sees this
    res = client.post("/api/auth/browser-code", headers=_key(), json={})
    assert res.status_code == 200
    assert get_gateway_token() not in res.text
    assert client.post("/api/auth/browser-session", json={"code": res.json()["code"]}).status_code == 200


def test_link_keeps_the_code_out_of_server_logs() -> None:
    url = browser_access.ui_url("http://127.0.0.1:8787/")
    # Browsers never send the part after '#', so it cannot reach an access log.
    assert re.fullmatch(r"http://127\.0\.0\.1:8787/#code=[A-Za-z0-9_-]{43}", url)


def test_interface_gets_the_key_only_with_a_code() -> None:
    web = ROOT / "workspaces" / "offline-chat"
    for path in (web / "web/src/lib/api.ts", web / "web/dist/static/app.js"):
        text = path.read_text(encoding="utf-8")
        assert "session-token" not in text, path
        assert "/api/auth/browser-session" in text, path
        assert "sessionStorage" not in text and "localStorage.setItem" not in text, path
    # Panels ask for data before App opens the session: a request sent too early would lock the page.
    api = (web / "web/src/lib/api.ts").read_text(encoding="utf-8")
    body = api[api.index("export async function apiFetch") :]
    assert body.index("await sessionReady()") < body.index("await fetch(")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_key_file_is_private_from_the_first_byte(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key_file = tmp_path / "gateway.token"
    key_file.write_text("old", encoding="utf-8")
    key_file.chmod(0o644)
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(key_file))
    rotate_gateway_token()
    assert key_file.stat().st_mode & 0o777 == 0o600


# --- Every way of opening the window hands over a working code ---


def test_desktop_window_receives_a_code(
    client: TestClient, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOCAL_LLM_MODELS_DIR", str(tmp_path / "models"))  # launch() rewrites it: restored here
    opened: list[str] = []
    cfg = desktop.build_desktop_config(preferred_port=0)
    rc = desktop.launch(
        config=cfg,
        window_factory=lambda **kw: opened.append(kw["url"]),
        start_hook=lambda *_a, **_k: None,
        use_mutex=False,
    )
    assert rc == 0
    assert "/#code=" in opened[0]
    assert browser_access.redeem_code(opened[0].split("#code=")[1])


def test_open_command_prints_a_link(client: TestClient, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(cli_module, "_resolve_chat_target", lambda _url: BASE_URL)
    monkeypatch.setattr(runtime_state, "read_token_for_url", lambda _url: "key")
    monkeypatch.setattr(browser_access, "request_ui_url", lambda base, token: f"{base}/#code=abc")
    assert cli_module.main(["open", "--print"]) == 0
    assert capsys.readouterr().out.strip() == f"{BASE_URL}/#code=abc"


def test_open_command_reports_a_stopped_gateway(tmp_path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "missing.token"))
    monkeypatch.setattr(cli_module, "_resolve_chat_target", lambda _url: "http://127.0.0.1:9")
    assert cli_module.main(["open", "--print"]) == 1
    assert "kryptos-core serve" in capsys.readouterr().err


# --- Attack 2: running commands with the key alone ---


@pytest.mark.parametrize("path", ["go-mode/config", "go-mode/propose", "go-mode/approve", "orchestrator/start", "orchestrator/vaults/x"])
def test_no_address_can_run_commands(client: TestClient, path: str) -> None:
    for method in ("GET", "POST", "DELETE"):
        answer = client.request(method, f"/api/{path}", headers=_key(), json={"action": "run_command", "command": "whoami"})
        assert answer.status_code == 404, (method, path)


@pytest.mark.parametrize("option", ["--enable-go-mode", "--enable-orchestrator"])
def test_command_running_options_are_refused_by_name(option: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli_module.build_parser().parse_args(["serve", option])
    assert stopped.value.code == 2
    assert option in capsys.readouterr().err


@pytest.mark.parametrize("path", ["/api/code-audit", "/api/orchestrator/code-audit"])
def test_read_only_code_audit_stays_available(client: TestClient, tmp_path: pathlib.Path, path: str) -> None:
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    res = client.post(
        path,
        headers=_key(),
        json={"target_path": str(tmp_path)},
    )
    assert res.status_code == 200
    assert client.post(path, json={"target_path": str(tmp_path)}).status_code == 401
