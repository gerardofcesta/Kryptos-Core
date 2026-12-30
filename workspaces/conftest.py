"""Keep every test away from the real Kryptos Core folder of whoever runs the suite."""

from __future__ import annotations

import os
import pathlib
from collections.abc import Iterator

import pytest


@pytest.fixture(scope="session", autouse=True)
def _isolated_user_files(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    base: pathlib.Path = tmp_path_factory.mktemp("kryptos-user")
    with pytest.MonkeyPatch.context() as mp:
        # The older variable names have the lowest priority, so single tests can still set their own.
        for name, path in (
            ("LOCAL_LLM_DATA_DIR", base / "data"),
            ("LOCAL_LLM_GATEWAY_TOKEN_FILE", base / "gateway.token"),
        ):
            if name not in os.environ:
                mp.setenv(name, str(path))
        # A real engine may be running on the computer: tests that need one bring their own.
        mp.setenv("KRYPTOS_RAG_SEMANTIC", "off")
        yield


@pytest.fixture(autouse=True)
def _no_engine_status_from_outside(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget what the previous test saw, and ignore an LM Studio or llama.cpp open on the computer of whoever runs the suite."""
    from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator

    async def closed() -> bool:
        return False

    async def no_models() -> list[str]:
        return []

    coord = get_gateway_coordinator()
    coord.forget_status()
    for backend in (coord.lmstudio, coord.llamacpp):
        monkeypatch.setattr(backend, "health", closed)
        monkeypatch.setattr(backend, "list_models", no_models)
