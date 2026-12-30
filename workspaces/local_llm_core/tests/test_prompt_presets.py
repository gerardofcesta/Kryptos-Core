"""Prompt presets keep every field the page sends and never lose the file already on disk."""

from __future__ import annotations

import json
import pathlib

import pytest

from workspaces.local_llm_core.services.prompts import load_prompt_presets, save_prompt_preset

PAGE_PAYLOAD = {
    "id": "mine",
    "name": "My name",
    "description": 'says "hello" \\ and\nleaves',
    "recommended_temperature": 0.2,
    "language": "en",
    "version": "1.10",
    "content": "text",
}


def _save(payload: dict[str, object], folder: pathlib.Path) -> dict[str, object]:
    status, body = save_prompt_preset(payload, folder)
    assert status == 200, body
    return body["prompt"]


def test_fields_sent_by_the_page_survive_a_round_trip(tmp_path: pathlib.Path) -> None:
    _save(PAGE_PAYLOAD, tmp_path)
    for _ in range(2):
        preset = load_prompt_presets(tmp_path)[0]
        assert {k: preset[k] for k in PAGE_PAYLOAD} == PAGE_PAYLOAD
        _save({k: preset[k] for k in PAGE_PAYLOAD}, tmp_path)


def test_fields_not_sent_keep_their_saved_value(tmp_path: pathlib.Path) -> None:
    (tmp_path / "mine.md").write_text(
        "---\nname: Old\ntarget_models: [\"a\"]\nauthor: me\nlanguage: en\n---\n\nold", encoding="utf-8"
    )
    preset = _save({"id": "mine", "content": "new", "description": "added"}, tmp_path)
    assert (preset["name"], preset["language"], preset["target_models"]) == ("Old", "en", ["a"])
    assert preset["meta"]["author"] == "me"
    assert (preset["description"], preset["content"]) == ("added", "new")
    assert _save({"id": "mine", "content": "new", "description": ""}, tmp_path)["description"] == ""


def test_nested_meta_is_still_accepted(tmp_path: pathlib.Path) -> None:
    preset = _save({"id": "mine", "content": "x", "meta": {"name": "N", "recommended_temperature": 1.5}}, tmp_path)
    assert (preset["name"], preset["recommended_temperature"]) == ("N", 1.5)


def test_line_break_in_a_field_cannot_break_the_header(tmp_path: pathlib.Path) -> None:
    preset = _save({"id": "mine", "name": "a\n---\nout", "content": "body\r\nend"}, tmp_path)
    assert (preset["name"], preset["content"]) == ("a --- out", "body\nend")
    assert load_prompt_presets(tmp_path)[0]["content"] == "body\nend"


def test_text_that_cannot_be_written_leaves_the_old_file(tmp_path: pathlib.Path) -> None:
    _save({"id": "mine", "content": "good"}, tmp_path)
    assert save_prompt_preset({"id": "mine", "content": "\ud800"}, tmp_path)[0] == 400
    assert load_prompt_presets(tmp_path)[0]["content"] == "good"
    assert [p.name for p in tmp_path.iterdir()] == ["mine.md"]


@pytest.mark.parametrize("value", ["9.9e999", "[NaN]", "[1e999]"])
def test_numbers_json_cannot_carry_stay_text(tmp_path: pathlib.Path, value: str) -> None:
    raw = f"---\nname: x\nrecommended_temperature: {value}\n---\nhello"
    json.dumps(_save({"id": "mine", "raw": raw}, tmp_path), allow_nan=False)
    json.dumps(load_prompt_presets(tmp_path), allow_nan=False)


def test_folder_named_like_a_preset_is_ignored(tmp_path: pathlib.Path) -> None:
    (tmp_path / "folder.md").mkdir()
    assert load_prompt_presets(tmp_path) == []


@pytest.mark.parametrize("reserved", ["con", "NUL", "com1"])
def test_windows_device_names_are_refused(tmp_path: pathlib.Path, reserved: str) -> None:
    status, answer = save_prompt_preset({"id": reserved, "content": "x"}, tmp_path)
    assert (status, answer["code"]) == (400, "reserved_name")


def test_protected_preset_cannot_be_overwritten(tmp_path: pathlib.Path) -> None:
    for prompt_id in ("direct-answers", "Direct-Answers", "risposte-dirette", "readme"):
        assert save_prompt_preset({"id": prompt_id, "content": "x"}, tmp_path)[0] == 403
    assert not list(tmp_path.iterdir())


def test_built_in_instructions_exist_in_both_languages() -> None:
    shown = [str(preset["meta"].get("shown_in")) for preset in load_prompt_presets() if "shown_in" in preset["meta"]]
    assert shown.count("en") == shown.count("it") == 4
