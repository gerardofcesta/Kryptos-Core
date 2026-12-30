"""Files holding a key are readable only by their owner, and a failure to ensure it is reported."""

from __future__ import annotations

import logging
import pathlib
import subprocess
import sys

import pytest

from workspaces.local_llm_core import security

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows permissions")


def _entries(target: pathlib.Path) -> list[str]:
    acl = subprocess.run(["icacls", str(target)], capture_output=True, text=True, errors="replace", check=True).stdout
    return [line for line in acl.replace(str(target), "").splitlines() if ":(" in line]


@windows_only
def test_only_the_current_user_is_granted_access(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The variable can be changed by whoever starts the program: it must not decide who reads the key.
    monkeypatch.setenv("USERNAME", "Guest")
    target = tmp_path / "secret"
    target.write_text("x", encoding="utf-8")
    assert security.restrict_token_file_acl(target) is True
    entries = _entries(target)
    assert len(entries) == 1
    assert "Guest" not in entries[0]
    assert target.read_text(encoding="utf-8") == "x"


@windows_only
def test_permissions_already_on_the_file_are_removed(tmp_path: pathlib.Path) -> None:
    everyone = "*S-1-1-0"
    target = tmp_path / "secret"
    target.write_text("x", encoding="utf-8")
    subprocess.run(["icacls", str(target), "/grant", f"{everyone}:(R)"], capture_output=True, check=True)
    before = _entries(target)
    assert security.restrict_token_file_acl(target) is True
    after = _entries(target)
    assert len(before) > len(after) == 1
    # A permission added to the folder later does not reach the file.
    subprocess.run(["icacls", str(tmp_path), "/grant", f"{everyone}:(OI)(CI)(R)"], capture_output=True, check=True)
    assert _entries(target) == after
    target.write_text("y", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "y"
    target.unlink()


def test_a_failure_is_reported(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert security.restrict_token_file_acl(tmp_path / "missing") is False
    assert "could not be restricted" in caplog.text


def test_a_key_that_cannot_be_saved_is_reported(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "file").write_text("", encoding="utf-8")
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "file" / "gateway.token"))
    monkeypatch.setattr(security, "_GATEWAY_TOKEN", None)
    with caplog.at_level(logging.WARNING):
        key = security.rotate_gateway_token()
    assert "could not be saved" in caplog.text
    assert key not in caplog.text
