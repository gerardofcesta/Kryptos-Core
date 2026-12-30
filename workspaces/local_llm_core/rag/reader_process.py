"""Read PDF and Word files in a separate process that can be stopped.

A hostile file can keep a parser busy for minutes, fill the memory or crash it. Here it can only do that to a small
process with a time limit and, where the system allows it, a memory limit. Files and text travel through a pipe,
never through the disk. The process is started when needed and leaves on its own after a few idle seconds.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import multiprocessing
import signal
import sys
import threading
import types
from collections.abc import Iterator
from multiprocessing.connection import Connection

from .documents import DocumentError, DocumentLimits, ExtractedDocument, parse_document, too_large

_START_SECONDS = 60
_IDLE_SECONDS = 10

_LOCK = threading.Lock()
_reader: _Reader | None = None


def _serve(connection: Connection, limits: DocumentLimits) -> None:
    """Body of the reader process: one answer for every file, until nothing arrives for a while."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _limit_posix_process(limits)
    connection.send_bytes(b"ready")
    with contextlib.suppress(EOFError, OSError):
        while connection.poll(_IDLE_SECONDS):
            suffix = connection.recv_bytes().decode()
            try:
                answer = {"document": dataclasses.asdict(parse_document(connection.recv_bytes(), suffix, limits))}
            except DocumentError as exc:
                answer = {"error": [exc.code, str(exc), exc.http_status]}
            except MemoryError:
                answer = {"error": ["too_heavy", "This file needs too much memory to be read.", 413]}
            connection.send_bytes(json.dumps(answer).encode())


def _limit_posix_process(limits: DocumentLimits) -> None:
    if sys.platform == "win32":
        return
    import resource

    # The CPU limit also ends a reader left alone by a parent that was killed.
    memory = limits.reader_mb * 1024 * 1024
    for kind, value in ((resource.RLIMIT_AS, memory), (resource.RLIMIT_CPU, limits.seconds * 10)):
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(kind, (value, value))


def _confine_windows_process(process_handle: int, memory_bytes: int) -> object:
    """Put the process in a job that caps its memory and ends it with this program, even if this one is killed."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class _Limits(ctypes.Structure):
        """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""

        _fields_ = [
            ("times", ctypes.c_int64 * 2),
            ("flags", wintypes.DWORD),
            ("working_set", ctypes.c_size_t * 2),
            ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority_and_scheduling", wintypes.DWORD * 2),
            ("io_counters", ctypes.c_uint64 * 6),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peaks", ctypes.c_size_t * 2),
        ]

    process_memory, active_process, kill_on_close = 0x100, 0x8, 0x2000
    extended_limit_information = 9
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    limits = _Limits(
        flags=process_memory | active_process | kill_on_close, active_processes=1, process_memory=memory_bytes
    )
    if not (
        job
        and kernel32.SetInformationJobObject(job, extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits))
        and kernel32.AssignProcessToJobObject(job, process_handle)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def _close_windows_handle(handle: object) -> None:
    if handle is not None and sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))  # type: ignore[arg-type]


@contextlib.contextmanager
def _without_main_module() -> Iterator[None]:
    """
    Keep the new process from running the program's main file again, as `multiprocessing` does.

    The reader needs nothing from it: it would start more slowly, and a script without the usual
    `if __name__ == "__main__"` would start itself over and over.
    """
    main = sys.modules["__main__"]
    sys.modules["__main__"] = types.ModuleType("__main__")
    try:
        yield
    finally:
        sys.modules["__main__"] = main


def _reader_unavailable() -> DocumentError:
    return DocumentError(
        "reader_unavailable",
        "The process that reads PDF and Word files could not start. The file is not the problem: try again, or "
        "restart the program.",
        http_status=503,
    )


class _Reader:
    """Handle on one reader process, used by one file at a time."""

    def __init__(self, limits: DocumentLimits) -> None:
        context = multiprocessing.get_context("spawn")
        self.limits = limits
        self.killed = False
        self._job: object = None
        self._connection, child = context.Pipe()
        self._process = context.Process(
            target=_serve, args=(child, limits), name="kryptos-document-reader", daemon=True
        )
        try:
            with _without_main_module():
                self._process.start()
        except OSError as exc:
            raise _reader_unavailable() from exc
        child.close()
        try:
            self._job = _confine_windows_process(self._process.sentinel, limits.reader_mb * 1024 * 1024)
            self._answer(_START_SECONDS)
        except (EOFError, OSError) as exc:
            self.close()
            raise _reader_unavailable() from exc

    def _answer(self, seconds: float) -> bytes:
        alarm = threading.Timer(seconds, self.kill)
        alarm.daemon = True
        alarm.start()
        try:
            return self._connection.recv_bytes(self.limits.text_chars * 12 + 1024 * 1024)
        finally:
            alarm.cancel()

    def read(self, content: bytes, suffix: str) -> dict[str, object]:
        self._connection.send_bytes(suffix.encode())
        self._connection.send_bytes(content)
        answer: dict[str, object] = json.loads(self._answer(self.limits.seconds))
        return answer

    def kill(self) -> None:
        self.killed = True
        self._process.kill()

    def close(self) -> None:
        self._process.kill()
        self._process.join()
        self._connection.close()
        _close_windows_handle(self._job)
        self._job = None


def stop_reader(*, only_if_idle: bool = False) -> None:
    """End the reader process at once: with the text it still holds, or in the middle of a file on closing."""
    global _reader
    if _LOCK.acquire(blocking=False):
        try:
            if _reader is not None:
                _reader.close()
                _reader = None
        finally:
            _LOCK.release()
    elif not only_if_idle and (busy := _reader) is not None:
        busy.kill()


def read_in_separate_process(content: bytes, suffix: str, limits: DocumentLimits) -> ExtractedDocument:
    global _reader
    with _LOCK:
        for last_attempt in (False, True):
            reused = _reader is not None and _reader.limits == limits
            try:
                if not reused:
                    if _reader is not None:
                        _reader.close()
                        _reader = None
                    _reader = _Reader(limits)
                answer = _reader.read(content, suffix)
                break
            except (EOFError, OSError) as exc:
                stopped = _reader
                _reader = None
                if stopped is not None:
                    stopped.close()
                    if stopped.killed:
                        raise too_large(
                            "reading_timed_out", f"This file takes more than {limits.seconds} seconds to read."
                        ) from exc
                # A reader that had been idle may have left just before this file arrived.
                if last_attempt or not reused:
                    raise too_large(
                        "too_heavy", "This file stopped the reader: it is damaged or needs too much memory."
                    ) from exc
    if "error" in answer:
        code, message, status = answer["error"]  # type: ignore[misc]
        raise DocumentError(code, message, http_status=status)
    return ExtractedDocument(**answer["document"])  # type: ignore[arg-type]
