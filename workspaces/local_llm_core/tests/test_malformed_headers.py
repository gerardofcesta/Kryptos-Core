"""Headers that cannot be parsed are refused with 401 or 403, never with an internal error."""

from __future__ import annotations

import pathlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.security import (
    get_gateway_token,
    is_allowed_origin_and_fetch_site,
    is_authorized_token,
)


@pytest.fixture()
def client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    with TestClient(create_app(), base_url="http://127.0.0.1:8787", raise_server_exceptions=False) as test_client:
        test_client.headers["X-Kryptos-Token"] = get_gateway_token()
        yield test_client


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"X-Kryptos-Token": b"k\xe9y"}, 401),
        ({"Origin": b"http://127.0.0.1:99999"}, 403),
        ({"Origin": b"http://[x"}, 403),
    ],
)
def test_malformed_headers_are_refused(client: TestClient, headers: dict[str, bytes], expected: int) -> None:
    assert client.get("/v1/health", headers=headers).status_code == expected


def test_valid_values_are_still_accepted() -> None:
    assert is_authorized_token(None, f"Bearer {get_gateway_token()}")
    assert is_allowed_origin_and_fetch_site("http://127.0.0.1:8787", "same-origin", {8787})
