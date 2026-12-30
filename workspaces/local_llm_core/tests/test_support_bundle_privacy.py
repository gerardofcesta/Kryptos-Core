"""What leaves the computer in a support bundle, and what the terminal shows while serving."""

from __future__ import annotations

import pathlib
import zipfile

import pytest
import uvicorn

from workspaces.local_llm_core import cli


def test_bundle_never_names_the_models_folder(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KRYPTOS_MODELS_DIR", str(tmp_path / "Acme customer" / "models"))
    bundle = tmp_path / "bundle.zip"
    assert cli.main(["doctor", "--support-bundle", str(bundle)]) == 0
    with zipfile.ZipFile(bundle) as archive:
        content = "".join(archive.read(name).decode("utf-8") for name in archive.namelist())
    assert "Acme" not in content
    assert "custom" in content


def test_requests_are_not_written_to_the_terminal(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    options: dict[str, object] = {}
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))

    def record(server: uvicorn.Server, sockets: object = None) -> None:
        options["access_log"] = server.config.access_log

    monkeypatch.setattr(uvicorn.Server, "run", record)
    cli.main(["serve"])
    assert options["access_log"] is False
