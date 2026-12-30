"""Keep the repeatable search measure working, and notice if the word search gets worse."""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys

SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts" / "evaluate_retrieval.py"


def test_word_search_does_not_get_worse() -> None:
    spec = importlib.util.spec_from_file_location("evaluate_retrieval", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    results = asyncio.run(module.measure(module.DEVELOPMENT, semantic=False, target_tokens=600))
    assert results["TOTAL"]["questions"] == 42
    assert results["TOTAL"]["first"] >= 33
    for kind in ("words", "inflection", "numbers", "220 pages"):
        assert results[kind]["first"] == results[kind]["questions"], kind
