"""Unfiltered models are named as such and never suggested; example model files start from the standard ones."""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from workspaces.local_llm_core.config import SEARCH_ONLY_NAMES
from workspaces.local_llm_core.services.hardware_wizard import recommend_hardware_profile

ROOT = pathlib.Path(__file__).resolve().parents[2]
UNFILTERED = re.compile(r"abliterat|uncensor|unfilter|dolphin|heretic", re.IGNORECASE)
CATALOG = json.loads((ROOT / "config" / "model-catalog.json").read_text(encoding="utf-8"))["models"]


@pytest.mark.parametrize("path", sorted((ROOT / "models" / "modelfiles").glob("*.Modelfile")), ids=lambda p: p.stem)
def test_example_model_files_use_standard_models(path: pathlib.Path) -> None:
    assert not UNFILTERED.search(path.read_text(encoding="utf-8"))


def test_unfiltered_catalog_models_say_so_in_both_languages() -> None:
    unfiltered = [m for m in CATALOG if UNFILTERED.search(json.dumps({**m, "summary": "", "summary_it": ""}))]
    assert unfiltered
    for model in unfiltered:
        assert model["summary"].startswith("Unfiltered:"), model["id"]
        assert model["summary_it"].startswith("Senza filtri:"), model["id"]


@pytest.mark.parametrize("vram", [0, 4, 6, 8, 10, 12, 16, 20, 24, 48])
@pytest.mark.parametrize("ram", [8, 16, 32, 64])
def test_unfiltered_models_are_never_suggested(vram: int, ram: int) -> None:
    advice = recommend_hardware_profile(vram_gb=vram, ram_gb=ram)
    assert not UNFILTERED.search(json.dumps([advice["recommended_models"], advice["alternatives"], advice["env_overrides"]]))


def test_interface_and_search_know_the_same_search_only_models() -> None:
    text = (ROOT / "workspaces/offline-chat/web/src/lib/models.ts").read_text(encoding="utf-8")
    listed = re.search(r"SEARCH_ONLY = \[(.*?)\]", text)
    assert listed and tuple(re.findall(r'"([^"]+)"', listed[1])) == SEARCH_ONLY_NAMES
