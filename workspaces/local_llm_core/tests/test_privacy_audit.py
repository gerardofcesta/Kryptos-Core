"""The privacy audit, the configurations for connected programs and the attached window."""

from __future__ import annotations

import io
import os
import pathlib
import re
import subprocess
import zipfile
from typing import Any
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from scripts.privacy_audit import run_audit
from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.config import PROJECT_ROOT
from workspaces.local_llm_core.desktop import build_desktop_config, launch
from workspaces.local_llm_core.rag.store import RagStoreManager
from workspaces.local_llm_core.security import get_gateway_token


def _git_tracked_files() -> list[str]:
    out = subprocess.check_output(
        ["git", "-C", str(PROJECT_ROOT), "ls-files"],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [line.strip() for line in out.splitlines() if line.strip()]


def _check(report: dict[str, Any], check_id: int) -> dict[str, Any]:
    return next(chk for chk in report["checks"] if chk["id"] == check_id)


def _audit_sample(tmp_path: pathlib.Path, files: dict[str, str]) -> dict[str, Any]:
    root = tmp_path / "repo"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return run_audit(root)


def test_repository_has_no_personal_data_or_outside_dependencies() -> None:
    tracked = _git_tracked_files()
    assert "config/hardware-profile.json" not in tracked
    assert "config/hardware-profile.example.json" in tracked
    report = run_audit(PROJECT_ROOT)
    for check_id in (1, 6):
        assert _check(report, check_id)["passed"], _check(report, check_id)["detail"]

    # Editable installs in the local environment must point inside the repository too.
    for pth in (PROJECT_ROOT / ".venv" / "Lib" / "site-packages").glob("*.pth"):
        for line in pth.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip() and not line.startswith("import") and pathlib.Path(line.strip()).is_absolute():
                assert pathlib.Path(line.strip()).resolve().is_relative_to(PROJECT_ROOT), pth.name


@pytest.mark.parametrize("prefix", ["C:" + "\\Users\\", "c:" + "/Users/", "/ho" + "me/", "/Us" + "ers/"])
def test_audit_finds_home_paths_in_any_file(tmp_path: pathlib.Path, prefix: str) -> None:
    # No file is exempt, not even the audit script.
    files = {"scripts/privacy_audit.py": f"ROOT = r'{prefix}jdoe'", "README.md": f"see {prefix}<user> or {prefix}username"}
    chk = _check(_audit_sample(tmp_path, files), 1)
    assert not chk["passed"]
    assert "scripts/privacy_audit.py (home path)" in chk["detail"]
    assert "README.md" not in chk["detail"]
    assert "jdoe" not in chk["detail"]


def test_audit_finds_text_hidden_as_character_codes(tmp_path: pathlib.Path) -> None:
    codes = ", ".join(str(ord(ch)) for ch in "workstation")
    chk = _check(_audit_sample(tmp_path, {"tests/test_x.py": f"TERM = _d(({codes}))", "ok.py": "PORTS = (8787, 8795)"}), 1)
    assert not chk["passed"]
    assert "tests/test_x.py (text hidden as character codes)" in chk["detail"]
    assert "ok.py" not in chk["detail"]


def test_audit_reads_private_terms_from_a_file_outside_the_repository(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KRYPTOS_PRIVACY_DENYLIST", raising=False)
    files = {"notes.md": "Built on Project Bluebird."}
    assert "no private denylist" in _check(_audit_sample(tmp_path, files), 1)["detail"]

    (tmp_path / ".kryptos-privacy-denylist.txt").write_text("# internal\nbluebird\n", encoding="utf-8")
    chk = _check(_audit_sample(tmp_path, files), 1)
    assert not chk["passed"]
    assert "bluebird" not in chk["detail"].lower()

    monkeypatch.setenv("KRYPTOS_PRIVACY_DENYLIST", str(tmp_path / "missing.txt"))
    assert not _check(_audit_sample(tmp_path, files), 1)["passed"]


def test_audit_finds_private_terms_in_any_word_order_and_as_whole_words(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KRYPTOS_PRIVACY_DENYLIST", raising=False)
    (tmp_path / ".kryptos-privacy-denylist.txt").write_text("blue bird\n=jdo\n", encoding="utf-8")
    files = {
        "reversed.md": "Tested on the bird, model Blue.",
        "word.md": "Written by jdo.",
        "ok.md": "A blue sky.\nA bird.\nBluebirds, and https://example.com/jdoe",
    }
    detail = _check(_audit_sample(tmp_path, files), 1)["detail"]
    assert "reversed.md (private term)" in detail and "word.md (private term)" in detail
    assert "ok.md" not in detail


def test_audit_finds_dependencies_outside_the_repository(tmp_path: pathlib.Path) -> None:
    files = {"pyproject.toml": 'kit = { path = "../kit" }', "web/package.json": '{"dependencies": {"ui": "file:./ui"}}'}
    chk = _check(_audit_sample(tmp_path, files), 6)
    assert not chk["passed"]
    assert "pyproject.toml" in chk["detail"] and "package.json" not in chk["detail"]


def test_launcher_does_not_name_fixed_models() -> None:
    for rel in _git_tracked_files():
        if rel.startswith(("launcher/", "scripts/", "workspaces/offline-chat/")) and rel.endswith((".ps1", ".html")):
            text = (PROJECT_ROOT / rel).read_text(encoding="utf-8", errors="ignore")
            for engine in ("Ollama", "Colibr", "Heavy MoE"):
                assert not re.search(rf"(?i)\b\d+B\b.*{engine}|{engine}.*\b\d+B\b", text), (rel, engine)


def test_ide_configs_endpoint_generates_safe_snippets(tmp_path: pathlib.Path) -> None:
    """Verify GET /api/system/ide-configs covers all tools and never exposes real gateway.token."""
    token_file = tmp_path / "LocalLLM" / "gateway.token"
    with mock.patch.dict(
        os.environ,
        {"LOCAL_LLM_GATEWAY_TOKEN_FILE": str(token_file)},
        clear=False,
    ):
        app = create_app()
        with TestClient(app, base_url="http://127.0.0.1:8787") as client:
            token = get_gateway_token()
            r_unauth = client.get("/api/system/ide-configs")
            assert r_unauth.status_code == 401

            r_ok = client.get(
                "/api/system/ide-configs",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_ok.status_code == 200
            payload = r_ok.json()
            assert payload["ok"] is True
            assert payload["openaiBaseUrl"] == "http://127.0.0.1:8787/v1"
            assert payload["mcpUrl"] == "http://127.0.0.1:8787/mcp"
            assert payload["tokenPlaceholder"] == "<YOUR_GATEWAY_TOKEN>"

            configs = {item["id"]: item for item in payload["configs"]}
            # Cursor is missing on purpose: its servers call the address, so it cannot reach this computer.
            online = {"claude_code": "Anthropic", "codex": "OpenAI", "antigravity": "Google"}
            assert set(configs) == {*online, "continue", "cline", "openai_sdk", "mcp"}
            assert {cid: item["company"] for cid, item in configs.items() if "company" in item} == online
            for cid, item in configs.items():
                assert token not in item["snippet"], f"Real token leaked in {cid} snippet!"
                assert "<YOUR_GATEWAY_TOKEN>" in item["snippet"]
            assert "/mcp" in configs["mcp"]["snippet"]
            assert "/v1" in configs["openai_sdk"]["snippet"]


def test_standalone_rag_ingestion_for_text_and_docx(tmp_path: pathlib.Path) -> None:
    """Verify standalone RAG ingestion handles txt/md/docx purely in memory without external packages."""
    mgr = RagStoreManager(vault_root=tmp_path / "vault")

    res_md = mgr.ingest("# Local Architecture\nStandalone Ghost RAG verification token.", "notes.md", mode="ghost")
    assert res_md["disk_writes"] == 0
    assert res_md["chunk_count"] >= 1
    hits_md = mgr.query("Standalone Ghost verification", mode="ghost")
    assert len(hits_md) == 1
    assert "[notes.md" in hits_md[0].citation

    # Build a minimal valid .docx archive in memory
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Offline DOCX compliance checkpoint alpha77.</w:t></w:r></w:p></w:body>"
            "</w:document>",
        )
    res_docx = mgr.ingest(docx_buf.getvalue(), "policy.docx", mode="ghost", collection="docx-col")
    assert res_docx["chunk_count"] >= 1
    hits_docx = mgr.query("alpha77", mode="ghost", collection="docx-col")
    assert len(hits_docx) == 1
    assert "alpha77" in hits_docx[0].text


def test_desktop_attach_url_enforces_loopback_and_private_mode(tmp_path: pathlib.Path) -> None:
    """Verify desktop.launch --attach-url strictly enforces loopback and private_mode=True."""
    cfg = build_desktop_config(preferred_port=0, private_mode=True)
    with pytest.raises(ValueError, match="loopback"):
        launch(config=cfg, attach_url="https://example.com:8787", use_mutex=False)

    seen: dict[str, Any] = {}

    def fake_win(**kwargs: Any) -> dict[str, Any]:
        seen["win"] = kwargs
        return {"ok": True}

    def fake_start(win: Any, **kwargs: Any) -> None:
        seen["start"] = kwargs

    rc = launch(
        config=cfg,
        attach_url="http://127.0.0.1:8787",
        window_factory=fake_win,
        start_hook=fake_start,
        use_mutex=False,
    )
    assert rc == 0
    assert seen["win"]["private_mode"] is True
    assert seen["start"]["private_mode"] is True
    assert seen["win"]["url"] == "http://127.0.0.1:8787"
