"""Models already on the computer are found wherever their program keeps them."""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from workspaces.local_llm_core.services import model_manager as mm


def _manifest(root: pathlib.Path, relative: str, doc: Any = None) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"layers": [{"size": 5 * 2**30}]} if doc is None else doc), encoding="utf-8")


def _names(root: pathlib.Path) -> list[str]:
    found = mm.discover_local_models(ollama_dir=root, hf_cache_dir=root / "none", lmstudio_dir=root / "none")
    return sorted(model["name"] for model in found["models"])


def test_both_ollama_catalogues_are_read_without_duplicates(tmp_path: pathlib.Path) -> None:
    _manifest(tmp_path, "manifests/registry.ollama.ai/library/old/latest")
    _manifest(tmp_path, "manifests/registry.ollama.ai/library/both/latest")
    _manifest(tmp_path, "manifests-v2/ollama.com/library/both/latest")
    _manifest(tmp_path, "manifests-v2/ollama.com/library/new/latest")
    assert _names(tmp_path) == ["both:latest", "new:latest", "old:latest"]


def test_owner_is_part_of_the_name(tmp_path: pathlib.Path) -> None:
    _manifest(tmp_path, "manifests/registry.ollama.ai/someone/m/1")
    _manifest(tmp_path, "manifests/hf.co/org/Repo-GGUF/Q4_K_M")
    assert _names(tmp_path) == ["hf.co/org/Repo-GGUF:Q4_K_M", "someone/m:1"]


@pytest.mark.parametrize("doc", [{"layers": None}, {"layers": [{"size": "many"}]}, [], {"layers": [3]}, {"layers": []}])
def test_one_odd_file_does_not_stop_the_search(tmp_path: pathlib.Path, doc: Any) -> None:
    _manifest(tmp_path, "manifests/registry.ollama.ai/library/odd/latest", doc)
    _manifest(tmp_path, "manifests/registry.ollama.ai/library/good/latest")
    assert _names(tmp_path) == ["good:latest"]


def test_folders_moved_by_the_user_are_followed(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "ollama"))
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    _manifest(tmp_path, "ollama/manifests/registry.ollama.ai/library/m/latest")
    weights = tmp_path / "hf/hub/models--a--b/snapshots/1/b.gguf"
    weights.parent.mkdir(parents=True)
    weights.write_bytes(b"GGUF")
    assert {m["name"] for m in mm.discover_local_models()["models"]} == {"m:latest", "b.gguf"}
