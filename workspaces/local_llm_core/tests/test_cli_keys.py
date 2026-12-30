"""Managing the keys of the connected programs from the terminal, with the gateway on or off."""

from __future__ import annotations

import pathlib

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import cli
from workspaces.local_llm_core.app import create_app


def test_create_list_and_revoke(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    client = TestClient(create_app(), base_url="http://127.0.0.1:8787")
    assert cli.main(["keys", "list"]) == 0
    assert "keys create" in capsys.readouterr().out
    assert cli.main(["keys", "create", "My editor", "--allow", "chat,documents", "--expires-days", "7"]) == 0
    secret = capsys.readouterr().out.strip()
    headers = {"Authorization": f"Bearer {secret}"}
    assert client.get("/v1/models", headers=headers).status_code == 200

    assert cli.main(["keys", "list"]) == 0
    listed = capsys.readouterr().out
    assert "My editor" in listed and "chat,documents" in listed and secret not in listed

    assert cli.main(["keys", "create", "my EDITOR"]) == 1
    assert cli.main(["keys", "revoke", "my editor"]) == 0
    assert cli.main(["keys", "revoke", "my editor"]) == 1
    assert client.get("/v1/models", headers=headers).status_code == 401
