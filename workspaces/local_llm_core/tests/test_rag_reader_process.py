"""PDF and Word files are read in a process that can be stopped, and that never outlives the program."""

from __future__ import annotations

import base64
import pathlib
import subprocess
import sys
import threading
import time
from collections.abc import Iterator

import psutil
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.rag import documents, reader_process
from workspaces.local_llm_core.rag.documents import DocumentError, read_document
from workspaces.local_llm_core.rag.store import RagStoreManager

from .test_rag_documents import api, make_docx, make_pdf, par  # noqa: F401 - `api` is a fixture.

pymupdf = pytest.importorskip("pymupdf")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def slow_pdf() -> bytes:
    """A small file that keeps the PDF parser busy for seconds, also on Linux, where it is much faster."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 50), "x")
    operators = b"BT /helv 11 Tf " + b"1 0 0 1 50 50 Tm (testo) Tj " * 3_000_000 + b"ET"
    doc.update_stream(page.get_contents()[0], operators)
    data: bytes = doc.tobytes(deflate=True)
    doc.close()
    return data


@pytest.fixture(autouse=True)
def no_reader_left_behind() -> Iterator[None]:
    yield
    reader_process.stop_reader()


def test_slow_pdf_is_stopped_while_other_requests_are_served(
    api: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = slow_pdf()
    assert len(content) < 250_000
    monkeypatch.setenv("KRYPTOS_RAG_MAX_SECONDS", "1")
    monkeypatch.setenv("KRYPTOS_RAG_MAX_TEXT_CHARS", "500000000")
    answers = []
    body = {"files": [{"filename": "slow.pdf", "content_base64": base64.b64encode(content).decode()}]}
    upload = threading.Thread(target=lambda: answers.append(api.post("/api/chat/ephemeral-docs", json=body)))
    started = time.monotonic()
    upload.start()
    longest = 0.0
    while upload.is_alive():
        before = time.monotonic()
        assert api.get("/api/rag/status").status_code == 200
        longest = max(longest, time.monotonic() - before)
        time.sleep(0.02)
    assert time.monotonic() - started < 10
    assert longest < 1
    assert answers[0].status_code == 413
    assert answers[0].json()["rejected"][0]["code"] == "reading_timed_out"
    monkeypatch.setenv("KRYPTOS_RAG_MAX_SECONDS", "60")  # a busy computer can need seconds for an ordinary file
    assert read_document(make_pdf(["still working"]), "a.pdf").pages == ["still working"]


@pytest.mark.parametrize("call", ["malloc", "calloc", "realloc"])
def test_no_memory_left_is_not_called_a_damaged_file(monkeypatch: pytest.MonkeyPatch, call: str) -> None:
    def fail(**_: object) -> None:
        raise RuntimeError(f"code=2: {call} (4104 x 1 bytes) failed")

    monkeypatch.setattr(pymupdf, "open", fail)
    with pytest.raises(MemoryError):
        documents.parse_document(b"%PDF", ".pdf", documents.DocumentLimits.from_env())


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere the limit counts reserved addresses, too few at 200 MB")
def test_reader_memory_is_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KRYPTOS_RAG_MAX_READER_MB", "200")
    monkeypatch.setenv("KRYPTOS_RAG_MAX_TEXT_CHARS", "500000000")
    monkeypatch.setenv("KRYPTOS_RAG_MAX_ARCHIVE_MB", "1000")
    monkeypatch.setenv("KRYPTOS_RAG_MAX_ARCHIVE_RATIO", "100000")
    with pytest.raises(DocumentError) as caught:
        read_document(make_docx(par("word " * 60) * 700_000), "big.docx")
    assert caught.value.code == "too_heavy"
    assert read_document(make_docx(par("fine")), "a.docx").pages == ["fine"]


def test_one_process_serves_many_files_and_is_replaced_when_gone() -> None:
    read_document(make_pdf(["one"]), "a.pdf")
    first = reader_process._reader
    assert first is not None
    read_document(make_docx(par("two")), "b.docx")
    assert reader_process._reader is first
    first._process.kill()  # As when it leaves after some idle seconds.
    first._process.join()
    assert read_document(make_pdf(["three"]), "c.pdf").pages == ["three"]


PARENT = """
import multiprocessing, sys, threading, time
sys.path.insert(0, {root!r})
from workspaces.local_llm_core.rag import reader_process
from workspaces.local_llm_core.rag.documents import read_document
if __name__ == "__main__":
    data = open({pdf!r}, "rb").read()
    threading.Thread(target=read_document, args=(data, "slow.pdf"), daemon=True).start()
    while reader_process._reader is None:
        time.sleep(0.05)
    time.sleep(0.5)
    print(reader_process._reader._process.pid, flush=True)
    time.sleep(60)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere the reader ends at its CPU limit, not at once")
def test_reader_dies_with_a_program_that_is_killed(tmp_path: pathlib.Path) -> None:
    (tmp_path / "slow.pdf").write_bytes(slow_pdf())
    script = tmp_path / "parent.py"
    script.write_text(PARENT.format(root=str(REPO_ROOT), pdf=str(tmp_path / "slow.pdf")), encoding="utf-8")
    parent = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    assert parent.stdout is not None
    reader = psutil.Process(int(parent.stdout.readline()))
    children = psutil.Process(parent.pid).children(recursive=True)
    assert reader.is_running()
    for process in (*(c for c in children if c.pid != reader.pid), psutil.Process(parent.pid)):
        process.kill()
    parent.wait(10)
    reader.wait(5)
    parent.stdout.close()


FROZEN = """
import multiprocessing.spawn as spawn, sys
sys.path.insert(0, {root!r})
entry = {entry!r}
child = (
    "import runpy, sys; sys.frozen = True; sys.path.insert(0, {root_child}); "
    "runpy.run_path(" + repr(entry) + ", run_name='__main__')"
)
sys.frozen = True
spawn.WINEXE = True
spawn.get_command_line = lambda **kw: [
    sys.executable, "-c", child, "--multiprocessing-fork", *(f"{{k}}={{v!r}}" for k, v in kw.items())
]
from workspaces.local_llm_core.rag.documents import read_document
print(read_document(open({pdf!r}, "rb").read(), "a.pdf").pages)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="imitates how the packaged Windows program starts itself again")
def test_packaged_entry_point_can_be_started_again_as_a_reader(tmp_path: pathlib.Path) -> None:
    (tmp_path / "a.pdf").write_bytes(make_pdf(["read by the packaged program"]))
    code = FROZEN.format(
        root=str(REPO_ROOT),
        root_child=repr(str(REPO_ROOT)).replace("\\", "\\\\"),
        entry=str(REPO_ROOT / "scripts" / "packaged_app.py"),
        pdf=str(tmp_path / "a.pdf"),
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert done.stdout.strip() == "['read by the packaged program']", done.stderr


def test_reader_is_available_again_after_the_program_closes_and_reopens() -> None:
    read_document(make_pdf(["one"]), "a.pdf")
    reader_process.stop_reader()
    assert read_document(make_pdf(["two"]), "a.pdf").pages == ["two"]


def test_a_script_without_a_main_guard_can_read_documents(tmp_path: pathlib.Path) -> None:
    (tmp_path / "a.pdf").write_bytes(make_pdf(["one"]))
    script = tmp_path / "script.py"
    script.write_text(
        f"import sys\nsys.path.insert(0, {str(REPO_ROOT)!r})\nprint('started')\n"
        "from workspaces.local_llm_core.rag.documents import read_document\n"
        f"print(read_document(open({str(tmp_path / 'a.pdf')!r}, 'rb').read(), 'a.pdf').pages)\n",
        encoding="utf-8",
    )
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60, check=False)
    assert done.stdout.split("\n") == ["started", "['one']", ""], done.stderr


def test_reader_that_cannot_start_is_not_blamed_on_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(reader_process, "_confine_windows_process", refuse)
    with pytest.raises(DocumentError, match="not the problem") as caught:
        read_document(make_pdf(["one"]), "a.pdf")
    assert (caught.value.code, caught.value.http_status) == ("reader_unavailable", 503)
    monkeypatch.undo()
    assert read_document(make_pdf(["one"]), "a.pdf").pages == ["one"]


def test_clearing_the_documents_ends_the_idle_reader() -> None:
    read_document(make_pdf(["one"]), "a.pdf")
    reader = reader_process._reader
    assert reader is not None
    RagStoreManager().clear()
    assert reader_process._reader is None
    assert reader._process.exitcode is not None


def test_build_scripts_use_the_entry_point_made_for_packaging() -> None:
    for name in ("build_dist.ps1", "build_linux.sh", "build_macos.sh"):
        text = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8").replace("\\", "/")
        assert "scripts/packaged_app.py" in text
