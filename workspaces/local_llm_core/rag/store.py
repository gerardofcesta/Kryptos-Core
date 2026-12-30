"""Ghost (RAM-only) & Vault (isolated disk) RAG stores with BM25 + TF-IDF cosine retrieval."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import itertools
import json
import os
import pathlib
import re
import secrets
import shutil
import threading
import time
from array import array
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from ..config import PROJECT_ROOT
from ..path_policy import allowed_roots
from ..paths import resolve_app_paths
from ..prompt_firewall import redact_text
from .chunks import Passage, join_passages, split_document
from .documents import DocumentError, DocumentLimits, clean_filename, read_document, too_large
from .reader_process import stop_reader
from .search import fuse, rank, rank_by_vector
from .search import tokenize as _tokenize
from .semantic import SemanticIndex, SemanticState

LEGACY_VAULT_ROOT = PROJECT_ROOT / "workspaces" / "vault" / "rag"
_DAMAGED_MARK = ".damaged-"
_RESERVED_NAME_RE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", re.IGNORECASE)
COLLECTION_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
MAX_QUERY_CHARS = 8_000
MAX_PAGE_CHARS = 200_000

_SENSITIVE_ROOT_PARTS = frozenset({".ssh", ".gnupg", ".aws", ".kube", ".azure", ".docker"})


def _format_citation(
    source_file: str,
    page_start: int,
    page_end: int,
    line_start: int | None = None,
    line_end: int | None = None,
) -> str:
    if line_start is not None:
        return f"[{source_file} · L.{line_start}" + (f"-{line_end}]" if (line_end or 0) > line_start else "]")
    if page_end > page_start:
        return f"[{source_file} · p.{page_start}-{page_end}]"
    return f"[{source_file} · p.{page_start}]"


def _wipe_bytearray(buf: bytearray) -> None:
    """Explicitly overwrite a mutable bytearray in RAM with zero bytes."""
    if len(buf) > 0:
        buf[:] = b"\x00" * len(buf)


def validate_collection_name(collection: str | None) -> str:
    """Validate RAG collection name against path traversal and unsafe characters."""
    clean = (collection or "default").strip()
    if not clean or clean in (".", "..") or ".." in clean or not COLLECTION_RE.fullmatch(clean):
        raise ValueError(
            "Invalid collection name: must match ^[a-zA-Z0-9._-]{1,64}$ without '..'."
        )
    return clean


def _norm_cmp(path: pathlib.Path) -> str:
    return os.path.normcase(os.path.normpath(str(path.resolve())))


def _is_same_or_child(candidate: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        c = pathlib.Path(_norm_cmp(candidate))
        p = pathlib.Path(_norm_cmp(parent))
        return c == p or c.is_relative_to(p)
    except Exception:
        return False


def validate_vault_root(vault_root: pathlib.Path | str | None = None) -> pathlib.Path:
    """
    Resolve and validate the Vault RAG root directory:
    - Rejects UNC paths, traversal, drive roots, and sensitive credential directories.
    - Respects `KRYPTOS_ALLOWED_ROOTS` when configured.
    """
    if vault_root is None:
        env_dir = os.environ.get("LOCAL_LLM_RAG_VAULT_DIR", "").strip()
        if not env_dir:
            # The program's own data folder is not a choice of the caller: the allowed roots do not apply.
            paths = resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True)
            return (paths.data_dir / "rag-vault").resolve()
        candidate = pathlib.Path(env_dir).expanduser()
    else:
        raw = str(vault_root).strip()
        if raw.startswith(("\\\\", "//")):
            raise PermissionError("UNC/network paths are forbidden for Vault RAG.")
        candidate = pathlib.Path(raw).expanduser()

    resolved = candidate.resolve()
    if str(resolved).startswith(("\\\\", "//")):
        raise PermissionError("UNC/network paths are forbidden for Vault RAG.")
    if resolved == resolved.parent:
        raise PermissionError("Drive or filesystem root cannot be used as Vault RAG root.")
    if {p.lower() for p in resolved.parts} & _SENSITIVE_ROOT_PARTS:
        raise PermissionError("Sensitive directory cannot be used as Vault RAG root.")

    roots = allowed_roots()
    if roots and not any(_is_same_or_child(resolved, root) for root in roots):
        raise PermissionError(f"Vault RAG root '{resolved}' is outside KRYPTOS_ALLOWED_ROOTS.")

    return resolved


@dataclass
class RagChunkRecord:
    """Indexed chunk representation (text stored in mutable bytearray in Ghost mode)."""

    chunk_id: str
    doc_id: str
    source_file: str
    page_start: int
    page_end: int
    heading: str | None
    token_estimate: int
    collection: str = ""
    start: int = 0
    line_start: int | None = None
    line_end: int | None = None
    tf: Counter[str] = field(default_factory=Counter)
    length: int = 0
    vector: array[float] | None = field(default=None, repr=False)
    vector_model: str | None = None
    _text_buf: bytearray | None = field(default=None, repr=False)
    _text_str: str | None = field(default=None, repr=False)

    @property
    def text(self) -> str:
        if self._text_buf is not None:
            return bytes(self._text_buf).decode("utf-8", errors="replace")
        return self._text_str or ""

    @property
    def is_wiped(self) -> bool:
        return self._text_buf is None and self._text_str is None

    def wipe(self) -> None:
        if self._text_buf is not None:
            _wipe_bytearray(self._text_buf)
            self._text_buf = None
        self._text_str = None
        if self.vector is not None:
            self.vector[:] = array("f", bytes(self.vector.itemsize * len(self.vector)))
            self.vector = None
        self.tf.clear()
        self.length = 0

    def to_persisted_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "source_file": self.source_file,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "start": self.start,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "heading": self.heading,
            "token_estimate": self.token_estimate,
            "text": self.text,
        }

    @classmethod
    def from_persisted_dict(cls, data: dict[str, Any]) -> RagChunkRecord:
        text = str(data.get("text") or "")
        tokens = _tokenize(text)
        return cls(
            chunk_id=str(data["chunk_id"]),
            doc_id=str(data["doc_id"]),
            source_file=str(data["source_file"]),
            page_start=int(data.get("page_start", 1)),
            page_end=int(data.get("page_end", 1)),
            start=int(data.get("start") or 0),
            line_start=int(data["line_start"]) if data.get("line_start") is not None else None,
            line_end=int(data["line_end"]) if data.get("line_end") is not None else None,
            heading=data.get("heading"),
            token_estimate=int(data.get("token_estimate", len(tokens))),
            tf=Counter(tokens),
            length=len(tokens),
            _text_str=text,
        )


@dataclass(frozen=True)
class RagQueryHit:
    """Single ranked retrieval hit with page/file citation."""

    chunk_id: str
    doc_id: str
    source_file: str
    page_start: int
    page_end: int
    heading: str | None
    citation: str
    score: float
    text: str
    collection: str = ""
    matched_by: str = "words"
    line_start: int | None = None
    line_end: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "collection": self.collection,
            "source_file": self.source_file,
            "filename": self.source_file,
            "page": self.page_start,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "heading": self.heading,
            "citation": self.citation,
            "score": round(self.score, 6),
            "matched_by": self.matched_by,
            "text": self.text,
        }


def _score_chunks_bm25_cosine(chunks: list[RagChunkRecord], query: str, top_k: int = 5) -> list[RagQueryHit]:
    """Return the best passages for a question, with their references."""
    return [_hit(score, chunk) for score, chunk in rank(chunks, query)[: max(1, top_k)]]


def _hit(score: float, chunk: RagChunkRecord, matched_by: str = "words") -> RagQueryHit:
    return RagQueryHit(
        chunk_id=chunk.chunk_id,
        doc_id=chunk.doc_id,
        source_file=chunk.source_file,
        collection=chunk.collection,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        line_start=chunk.line_start,
        line_end=chunk.line_end,
        heading=chunk.heading,
        citation=_format_citation(
            chunk.source_file, chunk.page_start, chunk.page_end, chunk.line_start, chunk.line_end
        ),
        score=score,
        text=chunk.text,
        matched_by=matched_by,
    )


def _document_id(content: bytes) -> str:
    return f"doc-{hashlib.sha256(content).hexdigest()[:12]}"


def _prepare_document(
    content: bytes, filename: str, target_tokens: int, *, collection: str, wipeable: bool
) -> tuple[dict[str, Any], list[RagChunkRecord]]:
    """Read a document held in memory and return its description and its indexed passages (no disk writes)."""
    limits = DocumentLimits.from_env()
    source_file = clean_filename(filename)
    doc_id = _document_id(content)
    document = read_document(content, source_file)
    target_words = max(50, min(2000, int(target_tokens)))
    records: list[RagChunkRecord] = []
    known_words: dict[str, tuple[str, ...]] = {}
    passages = split_document(
        document, target_words=target_words, overlap_words=min(60, max(10, target_words // 6)), limits=limits
    )
    for number, passage in enumerate(passages, start=1):
        tokens = _tokenize(passage.text, known_words)
        records.append(
            RagChunkRecord(
                chunk_id=f"{doc_id}-c{number:04d}",
                doc_id=doc_id,
                source_file=source_file,
                collection=collection,
                page_start=passage.page,
                page_end=passage.page,
                start=passage.start,
                line_start=passage.line_start,
                line_end=passage.line_end,
                heading=passage.heading,
                token_estimate=len(passage.text.split()),
                tf=Counter(tokens),
                length=len(tokens),
                _text_buf=bytearray(passage.text.encode("utf-8", errors="replace")) if wipeable else None,
                _text_str=None if wipeable else passage.text,
            )
        )
    description = {
        "doc_id": doc_id,
        "source_file": source_file,
        "collection": collection,
        "page_count": len(document.pages),
        "skipped_pages": document.skipped_pages,
        "chunk_count": len(records),
        "chars": sum(len(passage.text) for passage in passages),
        "encoding": document.encoding,
        "method": document.method,
        "language": "auto",
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    return description, records


def _ingest_result(description: dict[str, Any], outcome: str) -> dict[str, Any]:
    keys = ("doc_id", "page_count", "chunk_count", "skipped_pages", "encoding")
    return {
        "outcome": outcome,
        "filename": description["source_file"],
        **{key: description.get(key) for key in keys},
    }


def _same_name(description: dict[str, Any], source_file: str) -> bool:
    return str(description["source_file"]).casefold() == source_file.casefold()


def _check_room(documents: int, chars: int, limits: DocumentLimits) -> None:
    if documents > limits.documents:
        raise too_large("too_many_documents", f"There are already {limits.documents} documents: remove some first.")
    if chars > limits.total_chars:
        raise too_large(
            "memory_full", f"The documents would exceed {limits.total_chars:,} characters in all: remove some first."
        )


@dataclass(frozen=True)
class RagSearch:
    """Passages found, and what the answer does not cover."""

    hits: list[RagQueryHit]
    # `ok`, `no_documents`, `expired` (there were documents, deleted at their deadline) or `no_match`.
    status: str
    documents: list[str]
    documents_with_passages: int
    documents_without_passages: list[str]
    expired_documents: int = 0
    query_truncated: bool = False
    # `lexical` (words only) or `hybrid` (words and meaning).
    mode: str = "lexical"
    semantic: SemanticState = field(default_factory=lambda: SemanticState("off"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "search_status": self.status,
            "query_truncated": self.query_truncated,
            "search_mode": self.mode,
            "semantic": self.semantic.to_dict(),
            "coverage": {
                "documents": len(self.documents),
                "with_passages": self.documents_with_passages,
                "without_passages": self.documents_without_passages,
                "expired": self.expired_documents,
            },
        }


def _passages_of(chunks: list[RagChunkRecord], doc_id: str, page: int) -> list[Passage]:
    return [
        Passage(chunk.page_start, chunk.start, chunk.text, chunk.heading)
        for chunk in chunks
        if chunk.doc_id == doc_id and chunk.page_start == page
    ]


def _page(
    description: dict[str, Any], passages: list[Passage], page: int, offset: int, masked: bool
) -> dict[str, Any] | None:
    """Rebuild the text of a page, outside the lock: a plain text file is one page, of millions of characters."""
    if not passages:
        return None
    text = join_passages(passages)
    if masked:  # Before taking a part of it, which could end in the middle of a personal datum.
        text, _ = redact_text(text)
    end = offset + MAX_PAGE_CHARS
    return {
        **{key: description.get(key) for key in ("doc_id", "source_file", "page_count", "skipped_pages")},
        "page": page,
        "text": text[offset:end],
        "chars": len(text),
        "next_offset": end if end < len(text) else None,
    }


def _shorten(query: str) -> str:
    """Keep both ends of a long message: the question is usually at one of them."""
    half = MAX_QUERY_CHARS // 2
    return query if len(query) <= MAX_QUERY_CHARS else f"{query[:half]}\n{query[-half:]}"


def _search(
    chunks: list[RagChunkRecord],
    descriptions: list[dict[str, Any]],
    query: str,
    top_k: int,
    expired: int = 0,
    vector: array[float] | None = None,
) -> RagSearch:
    by_words = rank(chunks, _shorten(query))
    if vector is None:
        hits = [_hit(score, chunk) for score, chunk in by_words[: max(1, top_k)]]
    else:
        best = fuse(by_words, rank_by_vector(chunks, vector))
        hits = [_hit(score, chunk, matched_by) for score, chunk, matched_by in best[: max(1, top_k)]]
    found = {(hit.collection, hit.doc_id) for hit in hits}
    missing = [d["source_file"] for d in descriptions if (d["collection"], d["doc_id"]) not in found]
    if descriptions:
        status = "ok" if hits else "no_match"
    else:
        status = "expired" if expired else "no_documents"
    return RagSearch(
        hits=hits,
        status=status,
        documents=[d["source_file"] for d in descriptions],
        documents_with_passages=len(descriptions) - len(missing),
        documents_without_passages=missing,
        expired_documents=expired,
        query_truncated=len(query) > MAX_QUERY_CHARS,
        mode="lexical" if vector is None else "hybrid",
    )


@dataclass
class _GhostDocument:
    description: dict[str, Any]
    chunks: list[RagChunkRecord]
    ttl: float
    renewable: bool
    expires_at: float

    def renew(self, now: float) -> None:
        if self.renewable:
            self.expires_at = now + self.ttl

    def wipe(self) -> int:
        wiped = len(self.chunks)
        for chunk in self.chunks:
            chunk.wipe()
        self.chunks.clear()
        return wiped


class GhostRagStore:
    """
    RAM-only store: never touches the filesystem, overwrites the text it held when it forgets a document.

    Each document has its own deadline. Without an explicit one it is 45 minutes after the last use; an explicit one
    is final. A timer deletes expired documents even if nobody asks anything.
    """

    def __init__(self, default_ttl_seconds: float = 2700.0) -> None:
        self._lock = threading.RLock()
        self._default_ttl_seconds = max(1.0, float(default_ttl_seconds))
        self._collections: dict[str, dict[str, _GhostDocument]] = {}
        # Identifiers only, no names: enough to say that something expired and to forget it if it comes back.
        self._expired: dict[str, set[str]] = {}
        self._timer: threading.Timer | None = None
        self._timer_at = 0.0

    def _purge_expired_locked(self) -> None:
        now = time.monotonic()
        for collection, documents in list(self._collections.items()):
            for doc_id in [doc_id for doc_id, doc in documents.items() if now >= doc.expires_at]:
                documents.pop(doc_id).wipe()
                self._expired.setdefault(collection, set()).add(doc_id)
            if not documents:
                del self._collections[collection]
        self._schedule_locked()

    def _schedule_locked(self) -> None:
        """Keep at most one timer, set for the first deadline. It may ring early if a deadline was extended."""
        deadlines = [doc.expires_at for documents in self._collections.values() for doc in documents.values()]
        if self._timer is not None and (not deadlines or min(deadlines) < self._timer_at):
            self._timer.cancel()
            self._timer = None
        if self._timer is None and deadlines:
            self._timer_at = min(deadlines)
            self._timer = threading.Timer(max(0.0, self._timer_at - time.monotonic()) + 0.01, self._ring)
            self._timer.daemon = True
            self._timer.start()

    def _ring(self) -> None:
        with self._lock:
            self._timer = None
            self._purge_expired_locked()

    def _selected_locked(self, collection: str | None) -> dict[str, dict[str, _GhostDocument]]:
        if collection is None:
            return dict(self._collections)
        name = validate_collection_name(collection)
        return {name: self._collections[name]} if name in self._collections else {}

    def ingest(
        self,
        content: bytes,
        filename: str,
        *,
        collection: str = "default",
        ttl_seconds: float | None = None,
        target_tokens: int = 350,
    ) -> dict[str, Any]:
        col = validate_collection_name(collection)
        limits = DocumentLimits.from_env()
        doc_id = _document_id(content)
        ttl = self._default_ttl_seconds if ttl_seconds is None else max(0.05, float(ttl_seconds))

        def keep_known() -> dict[str, Any] | None:
            known = self._collections.get(col, {}).get(doc_id)
            if known is None:
                return None
            known.ttl, known.renewable = ttl, ttl_seconds is None
            known.expires_at = time.monotonic() + ttl
            self._schedule_locked()
            return {**_ingest_result(known.description, "unchanged"), **where}

        where = {"mode": "ghost", "collection": col, "ttl_seconds": ttl, "disk_writes": 0}
        with self._lock:
            self._purge_expired_locked()
            if result := keep_known():
                return result
            source_file = clean_filename(filename)
            documents = [doc.description for docs in self._collections.values() for doc in docs.values()]
            replacing = any(_same_name(d, source_file) for d in documents if d["collection"] == col)
            _check_room(len(documents) + (not replacing), 0, limits)

        description, records = _prepare_document(content, filename, target_tokens, collection=col, wipeable=True)
        with self._lock:
            self._purge_expired_locked()
            # The same file may have been added by another request while this one was reading it.
            if result := keep_known():
                return result
            documents = [doc.description for docs in self._collections.values() for doc in docs.values()]
            replaced = [d for d in documents if d["collection"] == col and _same_name(d, description["source_file"])]
            left = [d for d in documents if d not in replaced]
            _check_room(len(left) + 1, sum(d["chars"] for d in left) + description["chars"], limits)
            target = self._collections.setdefault(col, {})
            for old in replaced:
                target.pop(old["doc_id"]).wipe()
            target[doc_id] = _GhostDocument(
                description, records, ttl=ttl, renewable=ttl_seconds is None, expires_at=time.monotonic() + ttl
            )
            self._expired.get(col, set()).discard(doc_id)
            self._schedule_locked()
        return {**_ingest_result(description, "replaced" if replaced else "added"), **where}

    def search(
        self,
        query: str,
        *,
        collection: str | None = "default",
        top_k: int = 5,
        vector: array[float] | None = None,
    ) -> RagSearch:
        """Search one collection, or all of them with `None`; `vector` adds the search by meaning."""
        # The lock is held while reading: a passage erased halfway would come out empty or raise.
        with self._lock:
            self._purge_expired_locked()
            now = time.monotonic()
            documents = [doc for docs in self._selected_locked(collection).values() for doc in docs.values()]
            for doc in documents:
                doc.renew(now)
            expired = sum(len(ids) for col, ids in self._expired.items() if collection in (None, col))
            chunks = [chunk for doc in documents for chunk in doc.chunks]
            return _search(chunks, [doc.description for doc in documents], query, top_k, expired, vector)

    def query(self, query: str, *, collection: str | None = "default", top_k: int = 5) -> list[RagQueryHit]:
        return self.search(query, collection=collection, top_k=top_k).hits

    def _all_chunks_locked(self) -> Iterator[RagChunkRecord]:
        return (chunk for docs in self._collections.values() for doc in docs.values() for chunk in doc.chunks)

    def holds_documents(self) -> bool:
        with self._lock:
            self._purge_expired_locked()
            return bool(self._collections)

    def count_vectors(self, model: str) -> tuple[int, int]:
        with self._lock:
            ready = [chunk.vector_model == model for chunk in self._all_chunks_locked()]
            return sum(ready), len(ready)

    def passages_without_vector(self, model: str, limit: int) -> list[tuple[RagChunkRecord, str]]:
        with self._lock:
            self._purge_expired_locked()
            missing = (chunk for chunk in self._all_chunks_locked() if chunk.vector_model != model)
            return [(chunk, chunk.text) for chunk in itertools.islice(missing, limit)]

    def add_vectors(self, model: str, chunks: list[RagChunkRecord], vectors: list[array[float]]) -> None:
        with self._lock:
            for chunk, vector in zip(chunks, vectors, strict=True):
                if chunk.is_wiped:  # Cleared or expired while the engine was working.
                    continue
                chunk.vector, chunk.vector_model = vector, model

    def page(
        self, doc_id: str, page: int, *, collection: str = "default", offset: int = 0, masked: bool = False
    ) -> dict[str, Any] | None:
        with self._lock:
            self._purge_expired_locked()
            doc = self._collections.get(validate_collection_name(collection), {}).get(doc_id)
            if doc is None:
                return None
            doc.renew(time.monotonic())
            description, passages = dict(doc.description), _passages_of(doc.chunks, doc_id, page)
        return _page(description, passages, page, offset, masked)

    def clear(self, collection: str | None = None) -> int:
        with self._lock:
            names = list(self._collections) if collection is None else [validate_collection_name(collection)]
            wiped = sum(doc.wipe() for name in names for doc in self._collections.pop(name, {}).values())
            for name in list(self._expired) if collection is None else names:
                self._expired.pop(name, None)
            self._schedule_locked()
            return wiped

    def list_documents(self, collection: str = "default") -> list[dict[str, Any]]:
        with self._lock:
            self._purge_expired_locked()
            now = time.monotonic()
            return [
                {**doc.description, "ttl_remaining_sec": round(max(0.0, doc.expires_at - now), 1)}
                for docs in self._selected_locked(collection).values()
                for doc in docs.values()
            ]

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._purge_expired_locked()
            now = time.monotonic()
            collections = {
                name: {
                    "documents": len(docs),
                    "chunks": sum(len(doc.chunks) for doc in docs.values()),
                    "ttl_remaining_sec": round(max(0.0, min(doc.expires_at for doc in docs.values()) - now), 1),
                }
                for name, docs in self._collections.items()
            }
            return {
                "collections": collections,
                "total_chunks": sum(c["chunks"] for c in collections.values()),
                "total_chars": sum(d.description["chars"] for docs in self._collections.values() for d in docs.values()),
                "expired_documents": sum(len(ids) for ids in self._expired.values()),
            }


def _vault_damaged(copy_name: str) -> DocumentError:
    return DocumentError(
        "vault_damaged",
        f"The index of this collection is damaged. It was set aside as '{copy_name}' and nothing was overwritten. "
        "Add the documents again, or repair that file and rename it to 'chunks.json'.",
        http_status=409,
    )


@contextlib.contextmanager
def _vault_errors() -> Iterator[None]:
    """Turn a full disk, a locked file or a missing permission into a readable refusal."""
    try:
        yield
    except OSError as exc:
        if exc.errno is None:  # Raised by our own checks, not by the system.
            raise
        reason = exc.strerror or type(exc).__name__
        raise DocumentError(
            "vault_unavailable", f"The Vault folder cannot be read or written: {reason}.", http_status=409
        ) from exc


def _collections_in(root: pathlib.Path) -> list[pathlib.Path]:
    return sorted(folder for folder in root.iterdir() if folder.is_dir() and not folder.is_symlink())


def _damaged_copies(folder: pathlib.Path) -> list[str]:
    return sorted(file.name for file in folder.glob(f"*{_DAMAGED_MARK}*")) if folder.is_dir() else []


class VaultRagStore:
    """
    Documents kept on disk, NOT encrypted, as `<root>/<collection>/{chunks,documents}.json`.

    The default root is `rag-vault` in the user's data folder. Collections made by earlier versions inside the program
    folder are still read and updated where they are.
    """

    def __init__(self, vault_root: pathlib.Path | str | None = None) -> None:
        self._lock = threading.RLock()
        self._explicit_root = vault_root

    def _roots(self) -> list[pathlib.Path]:
        """Return the folder in use, followed by the one of earlier versions if it still exists."""
        root = validate_vault_root(self._explicit_root)
        custom = self._explicit_root is not None or os.environ.get("LOCAL_LLM_RAG_VAULT_DIR", "").strip()
        legacy = LEGACY_VAULT_ROOT.resolve()
        return [root] if custom or legacy == root or not legacy.is_dir() else [root, legacy]

    def _collection_dir(self, collection: str) -> pathlib.Path:
        name = validate_collection_name(collection)
        if name.endswith(".") or _RESERVED_NAME_RE.match(name):
            raise ValueError("Invalid collection name: Windows does not accept it as a folder name.")
        roots = self._roots()
        for root in roots:
            for folder in root.iterdir() if root.is_dir() else ():
                if folder.name == name and folder.is_dir():
                    return self._contained(folder, root)
                if folder.name.casefold() == name.casefold() and folder.is_dir():
                    raise ValueError(f"A collection named '{folder.name}' already exists: use the same capitals.")
        return self._contained(roots[0] / name, roots[0])

    @staticmethod
    def _contained(folder: pathlib.Path, root: pathlib.Path) -> pathlib.Path:
        target = folder.resolve()
        if target.parent != root:
            raise PermissionError(f"Vault RAG collection '{folder.name}' escapes root '{root}'.")
        return target

    @staticmethod
    def _atomic_write_json(target: pathlib.Path, payload: Any) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".{target.name}.{secrets.token_hex(4)}.tmp"
        raw = json.dumps(payload, ensure_ascii=False, indent=2)
        try:
            with open(tmp, "w", encoding="utf-8", errors="replace") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _read_records[T](file: pathlib.Path, convert: Callable[[dict[str, Any]], T]) -> list[T]:
        """Return the records of an index file; a damaged one is set aside, never overwritten."""
        if not file.is_file():
            return []
        try:
            raw = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                raise TypeError("not a list")
            return [convert(item) for item in raw]
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            aside = file.with_name(f"{file.name}{_DAMAGED_MARK}{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}")
            file.rename(aside)
            raise _vault_damaged(aside.name) from exc

    def _load(self, folder: pathlib.Path) -> tuple[list[RagChunkRecord], list[dict[str, Any]]]:
        """Return the passages and descriptions of a collection. The passages decide which documents exist."""
        with _vault_errors():
            chunks_file = folder / "chunks.json"
            chunks = self._read_records(chunks_file, RagChunkRecord.from_persisted_dict)
            if not chunks_file.exists() and (damaged := _damaged_copies(folder)):
                raise _vault_damaged(damaged[-1])
            try:
                described = dict(self._read_records(folder / "documents.json", lambda item: (item["doc_id"], item)))
            except DocumentError:
                described = {}
        descriptions: dict[str, dict[str, Any]] = {}
        for chunk in chunks:
            chunk.collection = folder.name
            basic = {"doc_id": chunk.doc_id, "source_file": chunk.source_file, "page_count": chunk.page_end}
            entry = descriptions.setdefault(
                chunk.doc_id, {**basic, **described.get(chunk.doc_id, {}), "chunk_count": 0, "chars": 0}
            )
            entry["collection"] = folder.name
            entry["chunk_count"] += 1
            entry["chars"] += len(chunk.text)
        return chunks, list(descriptions.values())

    def ingest(
        self,
        content: bytes,
        filename: str,
        *,
        collection: str = "default",
        target_tokens: int = 350,
    ) -> dict[str, Any]:
        col = validate_collection_name(collection)
        with self._lock:
            folder = self._collection_dir(col)
            where = {"mode": "vault", "collection": col, "vault_collection_dir": str(folder), "encrypted": False}
            known = next((d for d in self._load_for_writing(folder)[1] if d["doc_id"] == _document_id(content)), None)
        if known is not None:
            return {**_ingest_result(known, "unchanged"), **where}

        description, records = _prepare_document(content, filename, target_tokens, collection=col, wipeable=False)
        with self._lock:
            chunks, documents = self._load_for_writing(folder)
            replaced = {
                d["doc_id"]
                for d in documents
                if d["doc_id"] == description["doc_id"] or _same_name(d, description["source_file"])
            }
            left = [d for d in documents if d["doc_id"] not in replaced]
            _check_room(
                len(left) + 1, sum(d["chars"] for d in left) + description["chars"], DocumentLimits.from_env()
            )
            kept = [chunk for chunk in chunks if chunk.doc_id not in replaced]
            with _vault_errors():
                self._atomic_write_json(folder / "chunks.json", [c.to_persisted_dict() for c in (*kept, *records)])
                self._atomic_write_json(folder / "documents.json", [*left, description])
        return {**_ingest_result(description, "replaced" if replaced else "added"), **where}

    def _load_for_writing(self, folder: pathlib.Path) -> tuple[list[RagChunkRecord], list[dict[str, Any]]]:
        """Like `_load`, but a collection whose damaged index was already set aside can start again."""
        if not (folder / "chunks.json").exists():
            return [], []
        return self._load(folder)

    def search(self, query: str, *, collection: str = "default", top_k: int = 5) -> RagSearch:
        with self._lock:
            chunks, documents = self._load(self._collection_dir(collection))
        return _search(chunks, documents, query, top_k)

    def query(self, query: str, *, collection: str = "default", top_k: int = 5) -> list[RagQueryHit]:
        return self.search(query, collection=collection, top_k=top_k).hits

    def page(
        self, doc_id: str, page: int, *, collection: str = "default", offset: int = 0, masked: bool = False
    ) -> dict[str, Any] | None:
        with self._lock:
            chunks, documents = self._load(self._collection_dir(collection))
        description = next((d for d in documents if d["doc_id"] == doc_id), {})
        return _page(description, _passages_of(chunks, doc_id, page), page, offset, masked)

    def clear(self, collection: str | None = None) -> int:
        """Delete a collection, or all of them, damaged copies included. Return how many passages were there."""
        with self._lock, _vault_errors():
            if collection is not None:
                folders = [self._collection_dir(collection)]
            else:
                folders = [folder for root in self._roots() if root.is_dir() for folder in _collections_in(root)]
            wiped = 0
            for folder in folders:
                if folder.is_dir():
                    wiped += self._describe(folder)["chunks"]
                    shutil.rmtree(folder)
            return wiped

    def _describe(self, folder: pathlib.Path) -> dict[str, Any]:
        try:
            chunks, documents = self._load(folder)
            counts = {"documents": len(documents), "chunks": len(chunks)}
        except DocumentError as exc:
            counts = {"documents": 0, "chunks": 0, "code": exc.code}
        damaged = _damaged_copies(folder)
        return {**counts, **({"damaged_copies": damaged} if damaged else {})}

    def status(self) -> dict[str, Any]:
        with self._lock, _vault_errors():
            roots = self._roots()
            collections: dict[str, Any] = {}
            for root in reversed(roots):
                for folder in _collections_in(root) if root.is_dir() else ():
                    legacy = {"legacy_location": str(folder)} if root != roots[0] else {}
                    collections[folder.name] = {**self._describe(folder), **legacy}
            return {
                "collections": collections,
                "total_chunks": sum(c["chunks"] for c in collections.values()),
                "encrypted": False,
                "location": str(roots[0]),
            }


class RagStoreManager:
    """Unified facade isolating Ghost (RAM-only) and Vault (disk) RAG modes."""

    def __init__(
        self,
        vault_root: pathlib.Path | str | None = None,
        default_ttl_seconds: float = 2700.0,
    ) -> None:
        self.ghost = GhostRagStore(default_ttl_seconds=default_ttl_seconds)
        self.vault = VaultRagStore(vault_root=vault_root)
        self.semantic = SemanticIndex(self.ghost)

    def ingest(
        self,
        content: bytes | str,
        filename: str,
        *,
        mode: str = "ghost",
        collection: str = "default",
        ttl_seconds: float | None = None,
        target_tokens: int = 350,
        enable_ocr: bool = False,  # Accepted for older callers: there is no OCR.
    ) -> dict[str, Any]:
        raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
        norm_mode = (mode or "ghost").strip().lower()
        if norm_mode == "ghost":
            return self.ghost.ingest(
                raw_bytes,
                filename,
                collection=collection,
                ttl_seconds=ttl_seconds,
                target_tokens=target_tokens,
            )
        if norm_mode == "vault":
            return self.vault.ingest(
                raw_bytes,
                filename,
                collection=collection,
                target_tokens=target_tokens,
            )
        raise ValueError(f"Unsupported RAG mode '{mode}': expected 'ghost' or 'vault'.")

    def query(
        self,
        query: str,
        *,
        mode: str = "ghost",
        collection: str | None = "default",
        top_k: int = 5,
    ) -> list[RagQueryHit]:
        return self.search(query, mode=mode, collection=collection, top_k=top_k).hits

    def search(
        self, query: str, *, mode: str = "ghost", collection: str | None = "default", top_k: int = 5
    ) -> RagSearch:
        """Search one collection, or every collection with `None` (Ghost only)."""
        norm_mode = (mode or "ghost").strip().lower()
        if norm_mode == "ghost":
            return self.ghost.search(query, collection=collection, top_k=top_k)
        if norm_mode == "vault":
            return self.vault.search(query, collection=collection or "default", top_k=top_k)
        raise ValueError(f"Unsupported RAG mode '{mode}': expected 'ghost' or 'vault'.")

    async def find(
        self,
        query: str,
        *,
        mode: str = "ghost",
        collection: str | None = "default",
        top_k: int = 5,
        semantic: bool = True,
    ) -> RagSearch:
        """Search by words and, when an embedding model is installed, also by meaning."""
        state, vector = SemanticState("off"), None
        if (mode or "ghost").strip().lower() == "vault":
            state = SemanticState("not_in_vault")
        elif semantic and self.ghost.holds_documents():
            state, vector = await self.semantic.question_vector(_shorten(query))
        if vector is None:
            found = await asyncio.to_thread(self.search, query, mode=mode, collection=collection, top_k=top_k)
        else:
            found = await asyncio.to_thread(
                self.ghost.search, query, collection=collection, top_k=top_k, vector=vector
            )
        return dataclasses.replace(found, semantic=state)

    def clear(self, *, mode: str = "ghost", collection: str | None = None) -> dict[str, Any]:
        stop_reader(only_if_idle=True)
        norm_mode = (mode or "ghost").strip().lower()
        if norm_mode == "ghost":
            wiped = self.ghost.clear(collection=collection)
            return {"mode": "ghost", "cleared_chunks": wiped}
        if norm_mode == "vault":
            wiped = self.vault.clear(collection=collection)
            return {"mode": "vault", "cleared_chunks": wiped}
        if norm_mode == "all":
            g = self.ghost.clear(collection=collection)
            v = self.vault.clear(collection=collection)
            return {"mode": "all", "cleared_chunks": g + v}
        raise ValueError(f"Unsupported RAG mode '{mode}': expected 'ghost', 'vault', or 'all'.")

    def status(self) -> dict[str, Any]:
        return {
            "ghost": self.ghost.status(),
            "vault": self.vault.status(),
            "semantic": self.semantic.state().to_dict(),
            "limits": dataclasses.asdict(DocumentLimits.from_env()),
        }


_DEFAULT_RAG_MANAGER: RagStoreManager | None = None
_RAG_MGR_LOCK = threading.Lock()


def get_rag_manager() -> RagStoreManager:
    """Return the process-wide singleton `RagStoreManager`."""
    global _DEFAULT_RAG_MANAGER
    with _RAG_MGR_LOCK:
        if _DEFAULT_RAG_MANAGER is None:
            _DEFAULT_RAG_MANAGER = RagStoreManager()
        return _DEFAULT_RAG_MANAGER
