"""Preset names become file names, so they must be valid on every system."""

from __future__ import annotations

import pathlib

import pytest

from workspaces.local_llm_core.services.prompts import delete_prompt_preset, save_prompt_preset


@pytest.mark.parametrize("name", ["CON", "nul", "Aux", "prn", "COM1", "lpt9", "../x", "a.b", "x", "ſab"])
def test_unusable_names_are_refused(tmp_path: pathlib.Path, name: str) -> None:
    payload = {"id": name, "title": "t", "systemPrompt": "text", "content": "text"}
    assert save_prompt_preset(payload, tmp_path)[0] == 400
    assert list(tmp_path.iterdir()) == []
    assert delete_prompt_preset(name, tmp_path)[0] == 400


@pytest.mark.parametrize("name", ["console", "null", "com10", "my-preset", "A_1"])
def test_ordinary_names_are_accepted(tmp_path: pathlib.Path, name: str) -> None:
    payload = {"id": name, "title": "t", "systemPrompt": "text", "content": "text"}
    assert save_prompt_preset(payload, tmp_path)[0] == 200
