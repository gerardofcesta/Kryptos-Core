"""Read PDF, Word and text files in memory. A file is either read or refused with a stable code."""

from __future__ import annotations

import importlib.util
import io
import os
import pathlib
import re
import unicodedata
import xml.sax
import zipfile
import zlib
from dataclasses import dataclass, field

import defusedxml
import defusedxml.sax

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_UNSUPPORTED_SUFFIXES = frozenset({".pptx", ".ppt", ".xlsx", ".xls", ".doc", ".odt", ".ods", ".odp", ".rtf", ".epub"})
_TEXT_CONTROL_CHARS = frozenset("\t\n\r\f\x0b\x1b")


class DocumentError(ValueError):
    """A file that cannot be used, with a stable code for programs and a sentence for people."""

    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "")))
    except ValueError:
        return default


@dataclass(frozen=True)
class DocumentLimits:
    """Ceilings applied before a file is expanded, sized for a computer with 8 GB of RAM."""

    file_mb: int
    pages: int
    text_chars: int
    chunks: int
    documents: int
    total_chars: int
    archive_mb: int
    archive_entries: int
    archive_ratio: int
    seconds: int
    reader_mb: int

    @classmethod
    def from_env(cls) -> DocumentLimits:
        return cls(
            file_mb=_env_int("KRYPTOS_RAG_MAX_FILE_MB", 25),
            pages=_env_int("KRYPTOS_RAG_MAX_PAGES", 2_000),
            text_chars=_env_int("KRYPTOS_RAG_MAX_TEXT_CHARS", 5_000_000),
            chunks=_env_int("KRYPTOS_RAG_MAX_CHUNKS", 10_000),
            documents=_env_int("KRYPTOS_RAG_MAX_DOCUMENTS", 200),
            total_chars=_env_int("KRYPTOS_RAG_MAX_TOTAL_CHARS", 20_000_000),
            archive_mb=_env_int("KRYPTOS_RAG_MAX_ARCHIVE_MB", 100),
            archive_entries=_env_int("KRYPTOS_RAG_MAX_ARCHIVE_ENTRIES", 2_000),
            archive_ratio=_env_int("KRYPTOS_RAG_MAX_ARCHIVE_RATIO", 200),
            seconds=_env_int("KRYPTOS_RAG_MAX_SECONDS", 30),
            reader_mb=_env_int("KRYPTOS_RAG_MAX_READER_MB", 1024),
        )


def too_large(code: str, message: str) -> DocumentError:
    return DocumentError(code, message, http_status=413)


def check_file_size(size: int, limits: DocumentLimits) -> None:
    if size > limits.file_mb * 1024 * 1024:
        raise too_large("file_too_large", f"This file is larger than {limits.file_mb} MB.")


def _check_text(chars: int, limits: DocumentLimits) -> None:
    if chars > limits.text_chars:
        raise too_large("text_too_long", f"This document has more than {limits.text_chars:,} characters of text.")


@dataclass(frozen=True)
class ExtractedDocument:
    """Text of a document. `by_line` is true for plain text, which is cited by line and not by page."""

    method: str
    pages: list[str]
    by_line: bool = False
    skipped_pages: list[int] = field(default_factory=list)
    encoding: str | None = None


def clean_filename(filename: str) -> str:
    """Return the bare file name without characters that could imitate a citation or hide the real name."""
    name = pathlib.PureWindowsPath(pathlib.PurePosixPath(filename or "").name).name
    name = "".join(" " if unicodedata.category(ch)[0] in "CZ" else ch for ch in name)
    name = re.sub(r"\s+", " ", name.translate(str.maketrans("[]|<>", "()-()"))).strip()
    if not name.strip(". "):
        return "document.txt"
    if len(name) > 120:
        suffix = pathlib.PurePath(name).suffix[:12]
        name = name[: 120 - len(suffix)] + suffix
    return name


def decode_text(content: bytes) -> tuple[str, str]:
    """Decode text saved as UTF-8, UTF-16 or Windows-1252, and refuse files that are not text."""
    sample = content[:8192]
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif sample.count(0) > len(sample) // 4:
        encoding = "utf-16-le" if sample[1::2].count(0) > sample[::2].count(0) else "utf-16-be"
    else:
        encoding = "utf-8-sig"
    try:
        text = content.decode(encoding)
    except UnicodeDecodeError:
        encoding = "windows-1252"
        text = content.decode(encoding, errors="replace")
    head = text[:8192]
    odd = sum(1 for ch in head if ch == "\ufffd" or (ch < " " and ch not in _TEXT_CONTROL_CHARS))
    if odd > len(head) // 50:
        raise DocumentError("unsupported_format", "This file is not text and its format is not supported.", http_status=415)
    return text.replace("\r\n", "\n").replace("\r", "\n"), encoding.removesuffix("-sig")


class _WordText(xml.sax.ContentHandler):
    """Collect the text of one WordprocessingML part without building the whole tree in memory."""

    def __init__(self, limits: DocumentLimits, used_chars: int) -> None:
        super().__init__()
        self._limits = limits
        self.chars = used_chars
        self.lines: list[str] = []
        self._outputs: list[list[str]] = [self.lines]
        self._paragraphs: list[list[str]] = []
        self._runs = 0
        self._in_text = False
        self._skip = 0

    def startElement(self, name: str, attrs: object) -> None:
        tag = name.rpartition(":")[2]
        # Word stores a text box twice: once for new versions and once, under Fallback, for old ones.
        if self._skip or tag == "Fallback":
            self._skip += 1
        elif tag == "p":
            self._paragraphs.append([])
        elif tag in ("tr", "tc"):
            self._outputs.append([])
        elif tag == "r":
            self._runs += 1
        elif tag == "t":
            self._in_text = True
        elif self._runs and self._paragraphs and tag in ("tab", "br", "cr", "noBreakHyphen"):
            self._paragraphs[-1].append({"tab": "\t", "noBreakHyphen": "-"}.get(tag, "\n"))

    def characters(self, content: str) -> None:
        if self._in_text and self._paragraphs:
            self.chars += len(content)
            _check_text(self.chars, self._limits)
            self._paragraphs[-1].append(content)

    def endElement(self, name: str) -> None:
        tag = name.rpartition(":")[2]
        if self._skip:
            self._skip -= 1
        elif tag == "p" and self._paragraphs:
            self._emit("".join(self._paragraphs.pop()).strip())
        elif tag == "tc":
            cell = " ".join(self._outputs.pop())
            self._outputs[-1].append(cell)
        elif tag == "tr":
            self._emit(" | ".join(self._outputs.pop()))
        elif tag == "r":
            self._runs -= 1
        elif tag == "t":
            self._in_text = False

    def _emit(self, line: str) -> None:
        if line.strip(" |"):
            self._outputs[-1].append(line)


class _WordArchive:
    """Read the parts of a .docx counting what really comes out: the sizes declared in the archive can lie."""

    def __init__(self, archive: zipfile.ZipFile, compressed_size: int, limits: DocumentLimits) -> None:
        self._archive = archive
        self._limits = limits
        self._budget = min(limits.archive_mb * 1024 * 1024, max(1024 * 1024, compressed_size * limits.archive_ratio))
        self._chars = 0

    def text_of(self, name: str) -> str:
        handler = _WordText(self._limits, self._chars)
        with self._archive.open(name) as self._stream:
            defusedxml.sax.parse(self, handler, forbid_dtd=True)
        self._chars = handler.chars
        return "\n\n".join(handler.lines)

    def read(self, size: int) -> bytes:
        block = self._stream.read(size)
        self._budget -= len(block)
        if self._budget < 0:
            raise too_large("archive_too_large", "This Word file expands to an unreasonable size and was not opened.")
        return block

    def close(self) -> None:
        """The parser closes its source; the archive member is closed by `text_of`."""


def _read_docx(content: bytes, limits: DocumentLimits) -> ExtractedDocument:
    if content.startswith(_OLE_MAGIC):
        raise DocumentError("password_protected", "This Word file is protected by a password. Save a copy without it.")
    damaged = DocumentError("damaged_file", "This Word file is damaged or is not a .docx file.")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names:
                raise damaged
            if len(names) > limits.archive_entries:
                raise too_large("archive_too_large", "This Word file contains too many parts and was not opened.")
            word = _WordArchive(archive, len(content), limits)
            sections = [word.text_of("word/document.xml")]
            for label, pattern in (
                ("Footnotes", r"word/(foot|end)notes\.xml"),
                ("Headers and footers", r"word/(header|footer)\d*\.xml"),
                ("Comments", r"word/comments\.xml"),
            ):
                parts = [word.text_of(name) for name in sorted(names) if re.fullmatch(pattern, name)]
                if text := "\n\n".join(dict.fromkeys(part for part in parts if part)):
                    sections.append(f"{label}:\n{text}")
    except DocumentError:
        raise
    except defusedxml.DefusedXmlException as exc:
        raise DocumentError(
            "unsafe_content", "This Word file contains DOCTYPE or ENTITY declarations, which Word never writes."
        ) from exc
    except (zipfile.BadZipFile, zlib.error, xml.sax.SAXException, ValueError, EOFError, OSError, RuntimeError) as exc:
        raise damaged from exc
    return ExtractedDocument(method="docx_xml", pages=["\n\n".join(s for s in sections if s)])


def _read_pdf(content: bytes, limits: DocumentLimits) -> ExtractedDocument:
    import pymupdf  # type: ignore[import-untyped]

    # Its messages can quote the document, and the standard output may be a log.
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            if doc.needs_pass:
                raise DocumentError("password_protected", "This PDF is protected by a password. Save a copy without it.")
            if doc.page_count > limits.pages:
                raise too_large("too_many_pages", f"This PDF has {doc.page_count} pages: the limit is {limits.pages}.")
            pages: list[str] = []
            chars = 0
            for page in doc:
                pages.append((page.get_text("text") or "").replace("\x00", "").strip())
                chars += len(pages[-1])
                _check_text(chars, limits)
    except DocumentError:
        raise
    except MemoryError:
        raise
    except Exception as exc:  # MuPDF raises its own exception types, which change between versions.
        if "alloc" in str(exc):  # malloc, calloc or realloc
            raise MemoryError from exc
        raise DocumentError("damaged_file", "This PDF is damaged or is not a PDF file.") from exc
    skipped = [number for number, text in enumerate(pages, start=1) if not text]
    if len(skipped) == len(pages):
        raise DocumentError(
            "no_selectable_text", "No selectable text in this PDF. Scanned pages need OCR, which is not included."
        )
    return ExtractedDocument(method="pymupdf", pages=pages, skipped_pages=skipped)


def parse_document(content: bytes, suffix: str, limits: DocumentLimits) -> ExtractedDocument:
    """Open a PDF or Word file here and now. Only the reader process may call this."""
    return _read_docx(content, limits) if suffix == ".docx" else _read_pdf(content, limits)


def read_document(content: bytes, filename: str) -> ExtractedDocument:
    """Return the text of a document held in memory, or raise `DocumentError`."""
    if not content:
        raise DocumentError("empty_file", "This file is empty.")
    limits = DocumentLimits.from_env()
    check_file_size(len(content), limits)
    suffix = pathlib.PurePath(filename).suffix.lower()
    if suffix != ".docx" and content.startswith(b"%PDF-"):
        suffix = ".pdf"
    if suffix in (".docx", ".pdf"):
        from .reader_process import read_in_separate_process

        if suffix == ".pdf" and importlib.util.find_spec("pymupdf") is None:
            raise DocumentError(
                "pdf_support_missing",
                "Reading PDF files needs the optional 'pymupdf' package (install with: pip install pymupdf).",
                http_status=415,
            )
        document = read_in_separate_process(content, suffix, limits)
    elif suffix in _UNSUPPORTED_SUFFIXES or content.startswith((_ZIP_MAGIC, _OLE_MAGIC, b"{\\rtf")):
        raise DocumentError(
            "unsupported_format",
            f"{suffix or 'These'} files are not supported. Export the document to PDF or .docx first.",
            http_status=415,
        )
    else:
        text, encoding = decode_text(content)
        _check_text(len(text), limits)
        document = ExtractedDocument(
            method=f"text_{suffix.lstrip('.') or 'plain'}", pages=[text], by_line=True, encoding=encoding
        )
    if not any(text.strip() for text in document.pages):
        raise DocumentError("empty_file", "This file has no text.")
    return document
