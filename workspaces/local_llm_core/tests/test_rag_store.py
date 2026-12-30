"""Documents in memory: one per content, each with its deadline, and searches that say what they do not cover."""

from __future__ import annotations

import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.rag.documents import DocumentError
from workspaces.local_llm_core.rag.store import GhostRagStore

from .test_rag_documents import api  # noqa: F401 - fixture.


def add(store: GhostRagStore, name: str, text: str, **options: object) -> dict[str, object]:
    return store.ingest(text.encode(), name, **options)  # type: ignore[arg-type]


def test_same_content_is_one_document_and_same_name_replaces() -> None:
    store = GhostRagStore()
    assert add(store, "a.md", "red apples")["outcome"] == "added"
    assert add(store, "a.md", "red apples")["outcome"] == "unchanged"
    assert add(store, "copy.md", "red apples")["filename"] == "a.md"
    assert len(store.query("apples")) == 1
    assert add(store, "A.md", "green pears")["outcome"] == "replaced"
    assert [d["source_file"] for d in store.list_documents()] == ["A.md"]
    assert store.query("apples") == []
    assert add(store, "a.md", "red apples", collection="other")["outcome"] == "added"


def test_each_document_has_its_own_deadline_and_is_deleted_without_being_asked() -> None:
    store = GhostRagStore()
    add(store, "short.md", "apples", ttl_seconds=0.1)
    add(store, "long.md", "pears", ttl_seconds=60)
    chunks = store._collections["default"]
    short = next(doc for doc in chunks.values() if doc.description["source_file"] == "short.md").chunks[0]
    text = short._text_buf
    assert text is not None
    deadline = time.monotonic() + 3
    while len(chunks) > 1 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert [doc.description["source_file"] for doc in chunks.values()] == ["long.md"]
    assert set(text) == {0}
    assert store.search("apples").to_dict() == {
        "search_status": "no_match",
        "query_truncated": False,
        "search_mode": "lexical",
        "semantic": {"status": "off", "model": None, "ready": 0, "total": 0},
        "coverage": {"documents": 1, "with_passages": 0, "without_passages": ["long.md"], "expired": 1},
    }
    add(store, "short.md", "apples")
    assert store.search("apples").expired_documents == 0


def test_use_renews_the_default_deadline_but_not_an_explicit_one() -> None:
    store = GhostRagStore(default_ttl_seconds=1)
    add(store, "used.md", "apples")
    add(store, "fixed.md", "apples and pears", ttl_seconds=1)
    for _ in range(4):
        time.sleep(0.35)
        store.query("apples")
    assert [d["source_file"] for d in store.list_documents()] == ["used.md"]


def test_search_tells_apart_empty_expired_and_not_found() -> None:
    store = GhostRagStore()
    assert store.search("apples").status == "no_documents"
    add(store, "a.md", "apples", ttl_seconds=0.05)
    assert store.search("apples").status == "ok"
    assert store.search("zeppelin").status == "no_match"
    time.sleep(0.08)
    assert store.search("apples").status == "expired"
    store.clear()
    assert store.search("apples").status == "no_documents"


def test_one_collection_or_all_of_them() -> None:
    store = GhostRagStore()
    add(store, "a.md", "apples", collection="one")
    add(store, "b.md", "apples", collection="session_docs")
    assert {h.collection for h in store.query("apples", collection=None)} == {"one", "session_docs"}
    assert {h.collection for h in store.query("apples", collection="one")} == {"one"}


def test_total_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    store = GhostRagStore()
    monkeypatch.setenv("KRYPTOS_RAG_MAX_DOCUMENTS", "2")
    add(store, "a.md", "apples")
    add(store, "b.md", "pears", collection="other")
    with pytest.raises(DocumentError) as caught:
        add(store, "c.md", "plums")
    assert (caught.value.code, caught.value.http_status) == ("too_many_documents", 413)
    assert add(store, "a.md", "figs")["outcome"] == "replaced"
    monkeypatch.setenv("KRYPTOS_RAG_MAX_TOTAL_CHARS", "20")
    with pytest.raises(DocumentError) as caught:
        add(store, "a.md", "more than twenty characters")
    assert caught.value.code == "memory_full"
    assert store.query("figs")


def test_clearing_and_expiring_while_searching() -> None:
    store = GhostRagStore()
    errors: list[BaseException] = []
    stop = threading.Event()

    def repeat(action: object) -> None:
        try:
            while not stop.is_set():
                action()  # type: ignore[operator]
        except BaseException as exc:  # noqa: BLE001 - reported by the main thread.
            errors.append(exc)

    def search() -> None:
        assert all(hit.text for hit in store.query("apples"))

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    actions = [search, search, store.clear, lambda: add(store, "a.md", "apples pears " * 2000, ttl_seconds=0.05)]
    threads = [threading.Thread(target=repeat, args=(action,)) for action in actions]
    try:
        for thread in threads:
            thread.start()
        time.sleep(2)
    finally:
        stop.set()
        for thread in threads:
            thread.join()
        sys.setswitchinterval(interval)
    assert errors == []


def test_no_timer_is_left_after_clearing() -> None:
    store = GhostRagStore()
    add(store, "a.md", "apples")
    assert store._timer is not None and store._timer.daemon
    store.clear()
    assert store._timer is None


def test_routes_report_status_and_coverage(api: TestClient) -> None:  # noqa: F811
    files = [{"filename": f"{n}.md", "content": text} for n, text in enumerate(["apples", "pears", "figs"])]
    assert api.post("/api/chat/ephemeral-docs", json={"files": files}).status_code == 200
    for path, body in (
        ("/api/chat/ephemeral-docs/query", {}),
        ("/api/rag/query", {"collection": "session_docs"}),
    ):
        answer = api.post(path, json={"query": "apples " * 3000, **body}).json()
        assert answer["search_status"] == "ok"
        assert answer["query_truncated"] is True
        assert answer["coverage"] == {
            "documents": 3, "with_passages": 1, "without_passages": ["1.md", "2.md"], "expired": 0
        }  # fmt: skip
    assert api.post("/api/rag/query", json={"query": "apples"}).json()["search_status"] == "no_documents"


def test_one_unusual_name_does_not_refuse_the_other_files(api: TestClient) -> None:  # noqa: F811
    files = [{"filename": "", "content": "apples"}, {"filename": "x" * 400, "content": "pears"}]
    answer = api.post("/api/chat/ephemeral-docs", json={"files": files}).json()
    assert [d["source_file"] for d in answer["documents"]] == ["document.txt", "x" * 120]
