"""Documents kept on disk: in the user's data folder, never overwritten when damaged, declared as not encrypted."""

from __future__ import annotations

import json
import os
import pathlib

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.rag import store as store_module
from workspaces.local_llm_core.rag.documents import DocumentError
from workspaces.local_llm_core.rag.store import VaultRagStore

from .test_rag_documents import api  # noqa: F401 - fixture.


@pytest.fixture
def data_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LOCAL_LLM_RAG_VAULT_DIR", raising=False)
    monkeypatch.setattr(store_module, "LEGACY_VAULT_ROOT", tmp_path / "program" / "vault")
    return tmp_path / "data"


def test_vault_lives_in_the_data_folder_and_says_it_is_not_encrypted(
    data_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setenv("KRYPTOS_ALLOWED_ROOTS", str(tmp_path / "elsewhere"))
    vault = VaultRagStore()
    assert vault.status()["collections"] == {}
    assert not data_dir.exists()
    assert vault.ingest(b"apples", "a.md", collection="fruit")["encrypted"] is False
    assert (data_dir / "rag-vault" / "fruit" / "chunks.json").is_file()
    status = vault.status()
    assert (status["encrypted"], status["location"]) == (False, str((data_dir / "rag-vault").resolve()))


def test_collections_of_earlier_versions_are_found_where_they_are(
    data_dir: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    old = tmp_path / "program" / "vault"
    VaultRagStore(vault_root=old).ingest(b"old apples", "old.md", collection="fruit")
    raw = json.loads((old / "fruit" / "chunks.json").read_text(encoding="utf-8"))
    for item in raw:
        del item["start"]
    (old / "fruit" / "chunks.json").write_text(json.dumps(raw), encoding="utf-8")

    vault = VaultRagStore()
    assert [h.source_file for h in vault.query("apples", collection="fruit")] == ["old.md"]
    assert vault.status()["collections"]["fruit"]["legacy_location"] == str((old / "fruit").resolve())
    vault.ingest(b"new apples", "new.md", collection="fruit")
    vault.ingest(b"pears", "p.md", collection="other")
    assert not (data_dir / "rag-vault" / "fruit").exists()
    assert (data_dir / "rag-vault" / "other").is_dir()
    assert vault.clear() == 3
    assert vault.status()["collections"] == {}


@pytest.mark.parametrize("content", ["{broken", "{}", '[{"chunk_id": "x"}]', "[1]", ""])
def test_damaged_index_is_reported_and_set_aside(
    tmp_path: pathlib.Path, api: TestClient, content: str  # noqa: F811
) -> None:
    body = {"mode": "vault", "collection": "fruit"}
    assert api.post("/api/rag/ingest", json={**body, "filename": "a.md", "content": "apples"}).status_code == 200
    folder = tmp_path / "vault" / "fruit"
    (folder / "chunks.json").write_text(content, encoding="utf-8")

    for path, extra in (("query", {"query": "apples"}), ("ingest", {"filename": "b.md", "content": "pears"})):
        (folder / "chunks.json").write_text(content, encoding="utf-8")
        answer = api.post(f"/api/rag/{path}", json={**body, **extra})
        assert (answer.status_code, answer.json()["code"]) == (409, "vault_damaged")
    copies = sorted(folder.glob("chunks.json.damaged-*"))
    assert [copy.read_text(encoding="utf-8") for copy in copies] == [content] * 2

    assert api.post("/api/rag/query", json={**body, "query": "apples"}).status_code == 409
    shown = api.get("/api/rag/status").json()["vault"]["collections"]["fruit"]
    assert (shown["code"], shown["damaged_copies"]) == ("vault_damaged", [copy.name for copy in copies])
    assert api.post("/api/rag/ingest", json={**body, "filename": "b.md", "content": "pears"}).status_code == 200
    assert api.post("/api/rag/query", json={**body, "query": "pears"}).json()["count"] == 1
    assert sorted(folder.glob("chunks.json.damaged-*")) == copies


def test_damaged_list_of_documents_is_rebuilt_from_the_passages(tmp_path: pathlib.Path) -> None:
    vault = VaultRagStore(vault_root=tmp_path)
    vault.ingest(b"apples", "a.md")
    (tmp_path / "default" / "documents.json").write_text("{broken", encoding="utf-8")
    assert vault.search("apples").documents == ["a.md"]
    assert vault.ingest(b"apples", "a.md")["outcome"] == "unchanged"
    assert len(list((tmp_path / "default").glob("documents.json.damaged-*"))) == 1


def test_duplicates_and_replacements(tmp_path: pathlib.Path) -> None:
    vault = VaultRagStore(vault_root=tmp_path)
    outcomes = [vault.ingest(text, "a.md")["outcome"] for text in (b"apples", b"apples", b"pears")]
    assert outcomes == ["added", "unchanged", "replaced"]
    assert vault.query("apples") == []
    assert vault.search("pears").documents == ["a.md"]


@pytest.mark.parametrize("name", ["con", "NUL.txt", "fruit.", "Fruit", "../x", ".."])
def test_names_that_share_or_break_a_folder_are_refused(tmp_path: pathlib.Path, name: str) -> None:
    vault = VaultRagStore(vault_root=tmp_path)
    vault.ingest(b"apples", "a.md", collection="fruit")
    with pytest.raises(ValueError, match=r"Invalid collection name|same capitals"):
        vault.ingest(b"pears", "b.md", collection=name)
    assert [folder.name for folder in tmp_path.iterdir()] == ["fruit"]


def test_unwritable_vault_is_a_readable_refusal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(source: object, target: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full_disk)
    with pytest.raises(DocumentError, match="No space left") as caught:
        VaultRagStore(vault_root=tmp_path).ingest(b"apples", "a.md")
    assert (caught.value.code, caught.value.http_status) == ("vault_unavailable", 409)
    assert list((tmp_path / "default").iterdir()) == []
