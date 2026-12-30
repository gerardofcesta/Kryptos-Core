"""The text of a whole page, to read a passage in its place."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.rag import store

from .test_rag_documents import api, make_pdf  # noqa: F401 - `api` is a fixture.

IBAN = "IT60X0542811101000000123456"


@pytest.mark.parametrize("mode", ["ghost", "vault"])
def test_page_of_a_pdf(api: TestClient, mode: str) -> None:  # noqa: F811
    long_page = " ".join(f"word{n}" for n in range(500))
    pdf = base64.b64encode(make_pdf(["first", long_page, ""])).decode()
    body = {"filename": "a.pdf", "content_base64": pdf, "mode": mode, "target_tokens": 50}
    doc_id = api.post("/api/rag/ingest", json=body).json()["doc_id"]
    page = api.get(f"/api/rag/documents/{doc_id}/pages/2", params={"mode": mode}).json()
    assert page["text"].split() == long_page.split()
    assert (page["source_file"], page["page_count"], page["skipped_pages"]) == ("a.pdf", 3, [3])
    for missing in (f"{doc_id}/pages/3", f"{doc_id}/pages/9", f"{doc_id}/pages/-1", "doc-none/pages/1"):
        answer = api.get(f"/api/rag/documents/{missing}", params={"mode": mode})
        assert (answer.status_code, answer.json()["code"]) == (404, "page_not_found")


def test_long_text_comes_in_parts_and_is_masked(
    api: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(store, "MAX_PAGE_CHARS", 1000)
    text = f"Pay to {IBAN}\n" + "\n".join(f"line {n}" for n in range(400))
    doc_id = api.post("/api/rag/ingest", json={"filename": "a.md", "content": text}).json()["doc_id"]
    parts, offset = [], 0
    while offset is not None:
        part = api.get(f"/api/rag/documents/{doc_id}/pages/1", params={"offset": offset}).json()
        parts.append(part["text"])
        offset = part["next_offset"]
    assert "".join(parts) == text
    monkeypatch.setattr(store, "MAX_PAGE_CHARS", 20)  # A part that would end inside the IBAN.
    masked = api.get(f"/api/rag/documents/{doc_id}/pages/1", headers={"X-Prompt-Firewall": "true"})
    assert "IT60" not in masked.text
    assert masked.json()["text_masked"] is True


def test_key_and_valid_values_are_required(api: TestClient) -> None:  # noqa: F811
    doc_id = api.post("/api/rag/ingest", json={"filename": "a.md", "content": "text"}).json()["doc_id"]
    path = f"/api/rag/documents/{doc_id}/pages/1"
    assert api.get(path).status_code == 200
    assert api.get(path, params={"collection": "../x"}).status_code == 400
    assert api.get(path, params={"offset": -1}).status_code == 422
    assert api.get(path, headers={"X-Kryptos-Token": "wrong"}).status_code == 401
