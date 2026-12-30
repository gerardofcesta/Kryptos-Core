"""The support bundle is meant to be sent to others: it must not name the user, their folders or their computer."""

from __future__ import annotations

import json
import pathlib

import pytest

from workspaces.local_llm_core import cli


@pytest.fixture()
def home(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    folder = tmp_path / "Rossi Mario"
    monkeypatch.setenv("USERPROFILE", str(folder))
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("KRYPTOS_MODELS_DIR", str(folder / "models"))
    monkeypatch.setenv("LOCAL_LLM_MODELS_DIR", str(folder / "models"))
    return folder


def _login_as(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    for var in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        monkeypatch.setenv(var, name)


def test_home_folder_is_hidden_when_it_differs_from_the_account(home: pathlib.Path) -> None:
    report = cli.collect_doctor_report()
    assert home.name not in json.dumps(report)
    assert cli.redact_support_text(str(home / "models")).startswith("<HOME>")


@pytest.mark.parametrize("name", ["ti", "os", "gpu", "model", "version"])
def test_short_account_names_do_not_break_the_report(name: str, home: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = cli.collect_doctor_report()
    _login_as(monkeypatch, name)
    assert cli.collect_doctor_report().keys() == before.keys()
    assert cli.main(["doctor"]) == 0


def test_account_name_is_hidden_in_any_case_but_not_inside_words(monkeypatch: pytest.MonkeyPatch) -> None:
    _login_as(monkeypatch, "anna")
    text = cli.redact_support_text(r"D:\ANNA_models and annali")
    assert text == r"D:\<USER>_models and annali"


def test_existing_file_is_not_overwritten(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "thesis.zip"
    target.write_bytes(b"mine")
    assert cli.main(["doctor", "--support-bundle", str(target)]) == 1
    assert target.read_bytes() == b"mine"
    assert "already exists" in capsys.readouterr().err
