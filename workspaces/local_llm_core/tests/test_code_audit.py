"""Read-only code audit: what it finds, what it admits not reading, and that it never leaves the folder.

Every secret below is invented and joined at run time, so that secret scanners do not mistake this file for a leak.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import time
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.path_policy import SchemaValidationError
from workspaces.local_llm_core.security import get_gateway_token
from workspaces.local_llm_core.services import code_audit
from workspaces.local_llm_core.services.code_audit import run_code_audit

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

AWS = "AK" + "IA" + "Q3EGZ7PL" + "M2WX9T4B"
OPENAI = "s" + "k-proj-" + "a8Kd02mZqPw7" + "Lx4RtYvB31nC"
GITHUB = "gh" + "p_" + "Zk29dLq8XwPv73mNt" + "Rb51sYcHa60eJfUgT4i"
RSA_KEY = "-----BEGIN RSA " + "PRIVATE KEY-----"
ENCRYPTED_KEY = "-----BEGIN ENCRYPTED " + "PRIVATE KEY-----"
JWT = "ey" + "JhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTYifQ." + "c2lnbmF0dXJhLWRpLXByb3Zh"
SHORT_KEY = "9fK2mQ7x" + "Lp4RtZ8w"
AWS_SECRET = "wJ4lrXUtnFE" + "MIxK7MDENGbPxRfiCYzz91kQpLm2T"
GOOGLE = "AI" + "zaSyD3k9Lm2Qp7RtXv4" + "Wz8Bn1Cf6Gh5Jd0KsE"
SLACK = "xo" + "xb-2839471029-" + "9283746510-kLmQ82hsPqZx71"
PASSWORD = "C0rrect" + "!Horse7battery"
DB_PASSWORD = "Vx9" + "3kdPqLm20"
SECRETS = (AWS, OPENAI, GITHUB, JWT, SHORT_KEY, AWS_SECRET, GOOGLE, SLACK, PASSWORD, DB_PASSWORD)

COMMON_SECRETS = {
    ("real.py", 1),
    ("real.py", 2),
    ("real.py", 3),
    ("real.py", 4),
    ("real.py", 5),
    ("real.py", 6),
    ("real.py", 7),
    ("expected.py", 1),
    ("expected.py", 2),
    ("expected.py", 3),
    ("expected.py", 4),
    (".env", 1),
    (".env", 2),
    ("config.json", 1),
}
SECRETS_IN_UNUSUAL_FILES = {
    ("key.pem", 1),
    ("enc.txt", 1),
    ("app.properties", 1),
    ("note.ipynb", 1),
    ("build/out.js", 1),
    ("utf16.txt", 1),
    ("large.txt", 600_001),
}


def _write(root: pathlib.Path, name: str, text: str, encoding: str = "utf-8") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding, newline="\n")


@pytest.fixture
def planted(tmp_path: pathlib.Path) -> pathlib.Path:
    """A small project with 21 planted secrets and harmless look-alikes."""
    root = tmp_path / "project"
    _write(
        root,
        "real.py",
        f'AWS="{AWS}"\nOPENAI="{OPENAI}"\nGIT="{GITHUB}"\nPEM="""{RSA_KEY}"""\nJ="{JWT}"\n'
        f'DB="postgres://app:{DB_PASSWORD[:8]}@10.0.0.5/orders"\napi_key = "{SHORT_KEY}"\n',
    )
    _write(
        root,
        "expected.py",
        f'password = "{PASSWORD}"\nAWS_SECRET_ACCESS_KEY = "{AWS_SECRET}"\nGOOGLE = "{GOOGLE}"\nSLACK = "{SLACK}"\n',
    )
    _write(root, ".env", f"API_KEY={SHORT_KEY}AAbb\nDB_PASSWORD={DB_PASSWORD}\n")
    _write(root, "config.json", json.dumps({"api_key": SHORT_KEY + "CCdd"}))
    _write(root, "key.pem", RSA_KEY + "\nMIIB\n")
    _write(root, "enc.txt", ENCRYPTED_KEY + "\n")
    _write(root, "app.properties", f"k={GITHUB}\n")
    _write(root, "note.ipynb", json.dumps({"x": GITHUB}))
    _write(root, "build/out.js", f'k="{GITHUB}"\n')
    _write(root, "utf16.txt", GITHUB, "utf-16")
    _write(root, "large.txt", "x\n" * 600_000 + GITHUB + "\n")

    _write(
        root,
        "fake.py",
        'E1="AK' + 'IAIOSFODNN7EXAMPLE"\nE2="s' + 'k-your-api-key-goes-here-1234"\n'
        'CSS="s' + 'k-fading-circle-container-large"\nE4="postgres://user:' + 'password@localhost/db"\n',
    )
    _write(root, "broken.py", "def (:\nimport another_invented_package\n")
    return root


def _places(result: dict) -> set[tuple[str, int]]:
    return {(finding["file"], finding["line"]) for finding in result["secrets"]["findings"]}


def _reasons(result: dict) -> dict[str, int]:
    return {reason: entry["count"] for reason, entry in result["secrets"]["not_read"].items()}


# --- What it finds ---


def test_planted_project_finds_every_secret_and_nothing_else(planted: pathlib.Path) -> None:
    result = run_code_audit(planted)
    assert _places(result) == COMMON_SECRETS | SECRETS_IN_UNUSUAL_FILES
    assert (result["status"], result["passed"], result["blocked"]) == ("blocked", False, True)
    assert result["secrets"]["findings_total"] == len(result["blockers"]) == 21


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("a.yaml", f"db:\n  password: {DB_PASSWORD}\n"),
        ("a.yml", f"env:\n  - POSTGRES_PASSWORD={DB_PASSWORD}\n"),
        ("a.toml", f'client_secret = "{SHORT_KEY}"\n'),
        ("a.ini", "[db]\npwd = onlywordshere\n"),
        (".env.production", "SMTP_PASS=onlywordshere\n"),
        ("web.config", f'<add cs="Server=db;User Id=app;Password={DB_PASSWORD};" />\n'),
        ("a.cs", f'var cs = "Server=db;User Id=app;Password={DB_PASSWORD}";\n'),
        ("settings.xml", f"<password>{DB_PASSWORD}</password>\n"),
        ("a.ts", f"const cfg = {{ dbPassword: '{DB_PASSWORD}' }};\n"),
        ("a.py", f'connect(user="app", password="{DB_PASSWORD}")\n'),
        ("b.py", f'password: str = "{DB_PASSWORD}"\n'),
        ("notes", f"password: {DB_PASSWORD}\n"),
        ("a.md", f"mysql://app:{DB_PASSWORD}@db.internal/orders\n"),
        ("remote.txt", f"https://app:{SHORT_KEY}@git.interno/repo.git\n"),
        ("stripe.rb", "s" + "k_live_" + SHORT_KEY + "Aa1\n"),
        ("gitlab.txt", "gl" + "pat-" + SHORT_KEY + "Aa12\n"),
        ("hf.txt", "h" + "f_" + SHORT_KEY * 2 + "\n"),
        ("npmrc.txt", "np" + "m_" + SHORT_KEY * 2 + "Aa12\n"),
        ("azure.txt", "Account" + "Key=" + (SHORT_KEY * 6)[:86] + "==\n"),
    ],
)
def test_common_formats_are_found(tmp_path: pathlib.Path, name: str, text: str) -> None:
    _write(tmp_path, name, text)
    result = run_code_audit(tmp_path)
    assert len(result["secrets"]["findings"]) == 1, result["summary"]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        (".env", "DB_PASSWORD=${DB_PASSWORD}\nAPI_KEY=\nPASSWORD=changeme\nPASSWORD_MIN_LENGTH=12345\n"),
        (".env.example", "DB_PASSWORD=postgres\nAPI_KEY=your-api-key-here-12345\n"),
        ("a.yml", "password: {{ vault_db_password1 }}\nsecret: db-credentials-2\nsecretName: app-tls-2024\n"),
        ("a.py", 'password = os.environ["DB_PASSWORD1"]\ntoken = get_token(user1)\nif password == "abc12345":\n    pass\n'),
        ("b.py", 'max_tokens = 4096\npassword_field = "password_1"\ntoken_url = "https://a.example/token1"\n'),
        ("it.json", '{"password": "Password", "token": "Gettone di accesso 2"}\n'),
        ("package-lock.json", '{"integrity": "sha512-' + SHORT_KEY * 5 + '=="}\n'),
        ("a.css", ".s" + "k-chasing-dot-before-animation2 { color: red }\n"),
        ("README.md", "Token: see the section below2.\nPassword: ********\n"),
        ("regole.py", 'API_KEY = r"AI' + 'za[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])"\n'),
        ("dsn.py", 'DSN = f"postgres://{user}:{password}@{host}/db"\n'),
    ],
)
def test_look_alikes_raise_no_alarm(tmp_path: pathlib.Path, name: str, text: str) -> None:
    _write(tmp_path, name, text)
    result = run_code_audit(tmp_path)
    assert result["blockers"] == []
    assert result["status"] == "pass"


def test_package_names_are_not_judged(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, "app.py", "import django\nimport cchardet\n")
    result = run_code_audit(tmp_path)
    assert result["slopsquatting"]["checked"] is False
    assert result["slopsquatting"]["passed"] is None
    assert result["blockers"] == []
    assert "Package names are not checked" in result["summary"]


# --- What it says ---


def test_no_secret_ever_appears_in_the_answer(planted: pathlib.Path) -> None:
    answer = json.dumps(run_code_audit(planted), ensure_ascii=False)
    for secret in SECRETS:
        for start in range(len(secret) - 4):
            assert secret[start : start + 5] not in answer


def test_pass_lists_what_is_never_read_and_needs_the_rest(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "app.py", "x = 1\n")
    assert run_code_audit(tmp_path)["summary"].startswith("code_audit PASS: 0 secret(s) in 1 file(s) read.")

    (tmp_path / "logo.png").write_bytes(b"\x89PNG\x00\x00")
    _write(tmp_path, "node_modules/lib/index.js", "x\n")
    _write(tmp_path, "environment/pyvenv.cfg", "home = x\n")
    result = run_code_audit(tmp_path)
    assert (result["status"], result["passed"], result["blocked"]) == ("pass", True, False)
    assert _reasons(result) == {"binary": 1, "tool_folder": 2}
    assert result["secrets"]["not_read_count"] == 3
    assert "binary files: 1 (logo.png)" in result["summary"]
    assert "environment/, node_modules/" in result["summary"]

    monkeypatch.setattr(code_audit, "MAX_FILE_BYTES", 10)
    _write(tmp_path, "data.csv", "1;2;3;4;5;6;7;8\n")
    result = run_code_audit(tmp_path)
    assert (result["status"], result["passed"]) == ("incomplete", False)
    assert "PASS" not in result["summary"]


def test_empty_folder_is_not_a_pass(tmp_path: pathlib.Path) -> None:
    assert run_code_audit(tmp_path)["status"] == "incomplete"


def test_size_limits_are_declared(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        _write(tmp_path, name, "x" * 50)
    _write(tmp_path, "d.txt", "x" * 200)
    monkeypatch.setattr(code_audit, "MAX_FILE_BYTES", 100)
    assert _reasons(run_code_audit(tmp_path)) == {"too_large": 1}
    monkeypatch.setattr(code_audit, "MAX_TOTAL_BYTES", 100)
    assert _reasons(run_code_audit(tmp_path)) == {"limit": 2}


@pytest.mark.parametrize(
    "piece",
    ["a", "-eyJ", "eyJaaaaaaaaaa.", "password", "pwd: ", "token:a,", "a://b:", ";pwd=aaaa", "s" + "k-", "a.a-", "BEGIN "],
)
def test_hostile_text_is_read_in_linear_time(piece: str) -> None:
    text = piece * (1_000_000 // len(piece))
    start = time.perf_counter()
    code_audit._find_secrets(text, "a.txt")
    assert time.perf_counter() - start < 10


def test_unreadable_file_is_declared(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, "a.txt", "x\n")
    _write(tmp_path, "b.txt", "x\n")
    real_open = os.open

    def refuse(path: str, *args: object, **kwargs: object) -> int:
        if str(path).endswith("b.txt"):
            raise PermissionError(path)
        return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(code_audit.os, "open", refuse)
    result = run_code_audit(tmp_path)
    assert result["secrets"]["files_scanned"] == 1
    assert _reasons(result) == {"unreadable": 1}


def test_long_list_of_findings_is_cut_but_counted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(code_audit, "MAX_FINDINGS", 3)
    _write(tmp_path, "a.env", f"PASSWORD={DB_PASSWORD}\n" * 10)
    result = run_code_audit(tmp_path)
    assert len(result["secrets"]["findings"]) == 3
    assert result["summary"].startswith("code_audit BLOCKED: 10 secret(s)")


# --- Where it looks ---


@pytest.fixture
def outside(tmp_path: pathlib.Path) -> pathlib.Path:
    folder = tmp_path / "outside"
    _write(folder, "note.txt", GITHUB + "\n")
    return folder


def _link_file(link: pathlib.Path, target: pathlib.Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot create symbolic links")


def _link_folder(link: pathlib.Path, target: pathlib.Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_linked_folder_is_not_followed(tmp_path: pathlib.Path, outside: pathlib.Path) -> None:
    project = tmp_path / "project"
    _write(project, "app.py", "x = 1\n")
    _link_folder(project / "bridge", outside)
    result = run_code_audit(project)
    assert result["blockers"] == []
    assert _reasons(result) == {"link": 1}
    assert "bridge" in result["summary"]
    assert "note.txt" not in json.dumps(result)


def test_linked_file_is_not_followed(tmp_path: pathlib.Path, outside: pathlib.Path) -> None:
    project = tmp_path / "project"
    _write(project, "app.py", "x = 1\n")
    _link_file(project / "harmless.txt", outside / "note.txt")
    result = run_code_audit(project)
    assert result["blockers"] == []
    assert _reasons(result) == {"link": 1}


def _swap_before(monkeypatch: pytest.MonkeyPatch, call: str, name: str, swap: Callable[[], None]) -> None:
    """Run `swap` once, after the audit has checked `name` and just before it uses it."""
    real = getattr(code_audit.os, call)
    pending: Iterator[Callable[[], None]] = iter([swap])

    def wrapper(path: object, *args: object, **kwargs: object) -> object:
        if str(path).replace("\\", "/").rsplit("/", 1)[-1] == name:
            for action in pending:
                action()
        return real(path, *args, **kwargs)

    monkeypatch.setattr(code_audit.os, call, wrapper)


@pytest.mark.parametrize("moment", ["folder", "file"])
def test_folder_swapped_for_a_link_during_the_scan(
    tmp_path: pathlib.Path, outside: pathlib.Path, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    project = tmp_path / "project"
    _write(project, "sub/note.txt", "nothing here\n")
    swapped: list[bool] = []

    def swap() -> None:
        (project / "sub").rename(tmp_path / "moved")
        _link_folder(project / "sub", outside)
        swapped.append(True)

    if moment == "file":
        _swap_before(monkeypatch, "open", "note.txt", swap)
    elif sys.platform == "win32":
        monkeypatch.setattr(code_audit.os.path, "realpath", _after_first_use(os.path.realpath, "sub", swap))
    else:
        _swap_before(monkeypatch, "open", "sub", swap)
    result = run_code_audit(project)
    assert swapped
    assert result["blockers"] == []
    if moment == "folder" or sys.platform == "win32":
        assert result["status"] == "incomplete"


def _after_first_use(real: Callable[..., str], name: str, swap: Callable[[], None]) -> Callable[..., str]:
    """Swap right after the folder was found to be genuine, before it is listed."""
    pending = iter([swap])

    def wrapper(path: object, **kwargs: bool) -> str:
        answer = real(path, **kwargs)
        if str(path).endswith(name):
            for action in pending:
                action()
        return answer

    return wrapper


def test_file_swapped_for_a_link_during_the_scan(
    tmp_path: pathlib.Path, outside: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    _write(project, "note.txt", "nothing here\n")
    _link_file(tmp_path / "probe", outside / "note.txt")

    def swap() -> None:
        (project / "note.txt").unlink()
        (project / "note.txt").symlink_to(outside / "note.txt")

    _swap_before(monkeypatch, "open", "note.txt", swap)
    result = run_code_audit(project)
    assert result["blockers"] == []
    assert result["status"] == "incomplete"


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes in folders exist only on POSIX systems")
def test_named_pipe_does_not_hang_the_scan(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    os.mkfifo(tmp_path / "pipe")
    _write(tmp_path, "note.txt", "x\n")

    def swap() -> None:
        (tmp_path / "note.txt").unlink()
        os.mkfifo(tmp_path / "note.txt")

    _swap_before(monkeypatch, "open", "note.txt", swap)
    assert _reasons(run_code_audit(tmp_path)) == {"special": 2}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names are always valid text")
def test_file_name_that_is_not_text(tmp_path: pathlib.Path) -> None:
    try:
        (tmp_path / os.fsdecode(b"caf\xe9.env")).write_text(f"PASSWORD={DB_PASSWORD}\n", encoding="utf-8")
    except OSError:
        pytest.skip("this file system refuses names that are not valid text")
    result = run_code_audit(tmp_path)
    assert len(result["blockers"]) == 1
    json.dumps(result, ensure_ascii=False).encode("utf-8")


def test_refused_folders(tmp_path: pathlib.Path) -> None:
    for bad in ("", "../x", str(tmp_path / "missing"), pathlib.Path(tmp_path.anchor)):
        with pytest.raises(SchemaValidationError):
            run_code_audit(bad)


# --- Over HTTP ---


def test_api_and_mcp_give_the_same_masked_answer(planted: pathlib.Path) -> None:
    client = TestClient(create_app(), base_url="http://127.0.0.1:8787")
    headers = {"Authorization": f"Bearer {get_gateway_token()}"}
    arguments = {"target_path": str(planted)}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "code_audit", "arguments": arguments}}
    answers = [
        client.post("/api/code-audit", headers=headers, json=arguments),
        client.post("/api/orchestrator/code-audit", headers=headers, json=arguments),
        client.post("/mcp", headers=headers, json=call),
    ]
    assert [answer.status_code for answer in answers] == [200, 200, 200]
    first, alias, tool = (answer.json() for answer in answers)
    assert first == alias == tool["result"]["structuredContent"]
    assert len(first["blockers"]) == 21
    for answer in answers:
        for secret in SECRETS:
            assert not any(secret[start : start + 5] in answer.text for start in range(len(secret) - 4))


@pytest.mark.parametrize(
    ("body", "status"),
    [(b"[]", 400), (b"{", 400), (b"", 400), (b'{"target_path": "../x"}', 403), (b'{"target_path": 5}', 400)],
)
def test_bad_requests(body: bytes, status: int) -> None:
    client = TestClient(create_app(), base_url="http://127.0.0.1:8787")
    headers = {"Authorization": f"Bearer {get_gateway_token()}", "Content-Type": "application/json"}
    answer = client.post("/api/code-audit", headers=headers, content=body)
    assert (answer.status_code, answer.json()["ok"]) == (status, False)
    assert client.post("/api/code-audit", content=body, headers={"Content-Type": "application/json"}).status_code == 401
