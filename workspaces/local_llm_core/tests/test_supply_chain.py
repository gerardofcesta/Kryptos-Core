"""What builds and publishes the program, and the example settings, must stay locked down."""

from __future__ import annotations

import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_actions_are_pinned_and_do_not_keep_credentials(path: pathlib.Path) -> None:
    for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values():
        for step in job["steps"]:
            if "uses" not in step:
                continue
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
            if step["uses"].startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False


def test_only_the_publishing_job_can_write() -> None:
    for path in WORKFLOWS:
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert workflow["permissions"] == {"contents": "read"}
        writers = [name for name, job in workflow["jobs"].items() if "permissions" in job]
        assert writers == (["publish-release"] if path.name == "release.yml" else [])


def test_release_installs_the_locked_versions() -> None:
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "uv sync --frozen" in text
    assert "--extra build" in text and "pip install" not in text


def test_example_settings_do_not_open_ollama_to_other_pages() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^\s*OLLAMA_ORIGINS\s*=", text, re.MULTILINE)


def test_windows_launcher_accepts_only_known_modes() -> None:
    vbs = (ROOT / "launcher" / "launch-app.vbs").read_text(encoding="utf-8")
    ps1 = (ROOT / "launcher" / "launch-app.ps1").read_text(encoding="utf-8")
    modes = re.search(r"\[ValidateSet\((.+?)\)\]", ps1)
    assert modes
    assert f"Case {modes[1].replace(chr(39), chr(34))}" in vbs
