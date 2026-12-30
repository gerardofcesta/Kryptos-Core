"""A model file gets its final name only when it is whole, and nothing is overwritten or invented."""

from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
import types
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workspaces.local_llm_core.routes import models as model_routes
from workspaces.local_llm_core.services import model_manager as mm

URL = "https://huggingface.co/org/repo/resolve/main/m.gguf"
CDN = "https://cdn-lfs.huggingface.co/blob"
BODY = bytes(range(256)) * 64
SHA = hashlib.sha256(BODY).hexdigest()
Reply = Callable[[httpx.Request], httpx.Response]


class _Chunks(httpx.AsyncByteStream):
    """A body without `Content-Length`: httpx cannot notice by itself that it is short or long."""

    def __init__(self, *parts: bytes, error: Exception | None = None) -> None:
        self.parts, self.error = parts, error

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            yield part
        if self.error:
            raise self.error


def _file_server(request: httpx.Request) -> httpx.Response:
    """Serve BODY with ranges, as a well-behaved host does."""
    headers = {"Content-Length": str(len(BODY)), "ETag": '"v1"'}
    if request.method == "HEAD":
        return httpx.Response(200, headers=headers)
    if "range" not in request.headers:
        return httpx.Response(200, headers=headers, content=BODY)
    start = int(request.headers["range"].removeprefix("bytes=").removesuffix("-"))
    if start >= len(BODY):
        return httpx.Response(416, headers={"Content-Range": f"bytes */{len(BODY)}"})
    return httpx.Response(
        206, headers={"Content-Range": f"bytes {start}-{len(BODY) - 1}/{len(BODY)}"}, content=BODY[start:]
    )


def _client(reply: Reply = _file_server) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(reply), follow_redirects=False)


def _only_get(reply: Reply) -> Reply:
    return lambda request: _file_server(request) if request.method == "HEAD" else reply(request)


def _prepare(folder: pathlib.Path, reply: Reply = _file_server, **request: Any) -> dict[str, Any]:
    request = request or {"custom_url": URL}
    return asyncio.run(mm.prepare_model_download(models_dir=folder, head_client=_client(reply), **request))


def _start(folder: pathlib.Path, token: str, reply: Reply = _file_server, **options: Any) -> dict[str, Any]:
    async def last_event() -> dict[str, Any]:
        stream = mm.stream_resumable_model_download(
            token, confirm_authorize=True, models_dir=folder, http_client=_client(reply), **options
        )
        return [json.loads(raw[5:]) async for raw in stream][-1]

    return asyncio.run(last_event())


def _part(folder: pathlib.Path, data: bytes) -> pathlib.Path:
    (folder / ".downloads").mkdir(exist_ok=True)
    path = folder / ".downloads" / "m.gguf.part"
    path.write_bytes(data)
    return path


# --- What the preparation says -------------------------------------------------------------------


def test_digest_and_size_published_on_the_redirect_are_kept(tmp_path: pathlib.Path) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.host == "huggingface.co":
            headers = {"Location": CDN, "X-Linked-Etag": f'"{SHA}"', "X-Linked-Size": str(len(BODY))}
            return httpx.Response(302, headers=headers)
        return httpx.Response(200, headers={"ETag": '"cdn"'}) if request.method == "HEAD" else _file_server(request)

    prepared = _prepare(tmp_path, reply)
    assert (prepared["expected_sha256"], prepared["exact_bytes"]) == (SHA, len(BODY))
    assert prepared["source_url"] == URL
    assert _start(tmp_path, prepared["download_token"], reply)["status"] == "VERIFIED"


def test_size_and_licence_not_published_are_unknown(tmp_path: pathlib.Path) -> None:
    prepared = _prepare(tmp_path, lambda _: httpx.Response(200))
    assert (prepared["exact_bytes"], prepared["exact_gb"], prepared["sufficient_disk"]) == (None, None, None)
    assert prepared["license_spdx"] == "unknown"


@pytest.mark.parametrize("name", ["m.gguf:stream", "nul.gguf", "a%2F..%2Fb.gguf", "a%00.gguf"])
def test_file_names_windows_would_misread_are_refused(tmp_path: pathlib.Path, name: str) -> None:
    with pytest.raises((ValueError, PermissionError)):
        _prepare(tmp_path, custom_url=f"https://huggingface.co/org/repo/resolve/main/{name}")
    assert not list(tmp_path.rglob("*.*"))


@pytest.mark.parametrize(
    "tag",
    [
        "evil.example.com/x/m:latest",
        "127.0.0.1:9/x/y",
        "evil.example.com/m",
        "../../x y",
        "https://hf.co/a/b",
        "hf.co/a",
        "a/b/c",
        "-x",
        "m:latest\n",
        "gpt-oss:120b-cloud",
    ],
)
def test_ollama_names_outside_the_allowed_registries_are_refused(tmp_path: pathlib.Path, tag: str) -> None:
    with pytest.raises((PermissionError, ValueError)):
        _prepare(tmp_path, ollama_tag=tag)


@pytest.mark.parametrize("tag", ["llama3.1", "qwen2.5:7b-instruct-q4_K_M", "user/model:1", "hf.co/org/Repo-GGUF:Q4_K_M"])
def test_ollama_names_in_the_allowed_registries_are_accepted(
    tmp_path: pathlib.Path, tag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mm, "_http_json", lambda *_, **__: (False, 0, None, None))
    prepared = _prepare(tmp_path, lambda _: httpx.Response(404), ollama_tag=tag)
    assert (prepared["exact_bytes"], prepared["license_spdx"]) == (None, "unknown")


def test_ollama_size_is_an_estimate_and_nothing_is_asked_online(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = {"models": [{"name": "qwen3:4b-instruct-2507-q4_K_M"}]}
    monkeypatch.setattr(mm, "_http_json", lambda *_, **__: (True, 200, installed, None))
    prepared = _prepare(tmp_path, lambda _: pytest.fail("no request"), model_id="qwen3-4b-instruct")
    assert (prepared["exact_gb"], prepared["estimated_gb"], prepared["target_exists"]) == (None, 2.5, True)


# --- The final file is whole, or it does not exist -----------------------------------------------


def test_part_already_complete_is_verified_without_downloading(tmp_path: pathlib.Path) -> None:
    _part(tmp_path, BODY)
    token = _prepare(tmp_path)["download_token"]
    result = _start(tmp_path, token, lambda _: pytest.fail("nothing was missing"))
    assert (result["stage"], (tmp_path / "m.gguf").read_bytes()) == ("completed", BODY)


def test_part_that_is_complete_with_unknown_size_is_recognised(tmp_path: pathlib.Path) -> None:
    _part(tmp_path, BODY)
    token = _prepare(tmp_path, lambda _: httpx.Response(200))["download_token"]
    assert _start(tmp_path, token)["stage"] == "completed"


def test_part_longer_than_the_file_starts_again(tmp_path: pathlib.Path) -> None:
    _part(tmp_path, BODY + b"extra")
    assert _start(tmp_path, _prepare(tmp_path)["download_token"])["stage"] == "completed"
    assert (tmp_path / "m.gguf").read_bytes() == BODY


def test_short_answer_keeps_the_part_and_can_be_resumed(tmp_path: pathlib.Path) -> None:
    short = _only_get(lambda _: httpx.Response(200, stream=_Chunks(BODY[:1000])))
    result = _start(tmp_path, _prepare(tmp_path)["download_token"], short)
    assert (result["stage"], result["code"]) == ("error", "incomplete")
    assert not (tmp_path / "m.gguf").exists()
    prepared = _prepare(tmp_path)
    assert prepared["resume_offset_bytes"] == 1000
    assert _start(tmp_path, prepared["download_token"])["stage"] == "completed"
    assert (tmp_path / "m.gguf").read_bytes() == BODY


def test_connection_lost_midway_keeps_the_part(tmp_path: pathlib.Path) -> None:
    broken = _only_get(lambda _: httpx.Response(200, stream=_Chunks(BODY[:700], error=httpx.ReadError("lost"))))
    assert _start(tmp_path, _prepare(tmp_path)["download_token"], broken)["stage"] == "error"
    assert _prepare(tmp_path)["resume_offset_bytes"] == 700


def test_answer_longer_than_declared_is_stopped(tmp_path: pathlib.Path) -> None:
    sent: list[int] = []

    class _Endless(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for number in range(1000):
                sent.append(number)
                yield b"x" * 262144

    long = _only_get(lambda _: httpx.Response(200, stream=_Endless()))
    result = _start(tmp_path, _prepare(tmp_path)["download_token"], long)
    assert (result["stage"], result["code"]) == ("error", "size_mismatch")
    assert len(sent) < 5
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and p.suffix != ".json"]


@pytest.mark.parametrize("content_range", ["bytes 0-99/100", "bytes 5-16383/16384", "nonsense", None])
def test_range_different_from_the_one_asked_starts_again(tmp_path: pathlib.Path, content_range: str | None) -> None:
    _part(tmp_path, BODY[:1000])

    def reply(request: httpx.Request) -> httpx.Response:
        if "range" in request.headers:
            headers = {"Content-Range": content_range} if content_range else {}
            return httpx.Response(206, headers=headers, content=BODY[:100])
        return _file_server(request)

    assert _start(tmp_path, _prepare(tmp_path)["download_token"], _only_get(reply))["stage"] == "completed"
    assert (tmp_path / "m.gguf").read_bytes() == BODY


def test_only_the_missing_part_needs_free_space(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _part(tmp_path, BODY[:-1000])
    monkeypatch.setattr(mm.shutil, "disk_usage", lambda _: types.SimpleNamespace(total=1, used=0, free=1100))
    prepared = _prepare(tmp_path)
    assert prepared["sufficient_disk"] is True
    assert _start(tmp_path, prepared["download_token"])["stage"] == "completed"


def test_disk_too_small_is_refused_before_writing(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mm.shutil, "disk_usage", lambda _: types.SimpleNamespace(total=1, used=0, free=1000))
    prepared = _prepare(tmp_path)
    assert prepared["sufficient_disk"] is False
    result = _start(tmp_path, prepared["download_token"], lambda _: pytest.fail("must not download"))
    assert result["code"] == "insufficient_disk"


# --- Nothing is replaced in silence, nobody writes twice -----------------------------------------


def test_existing_model_is_replaced_only_after_confirmation(tmp_path: pathlib.Path) -> None:
    (tmp_path / "m.gguf").write_bytes(b"mine")
    mm.pin_model_sha256("m.gguf", models_dir=tmp_path)
    prepared = _prepare(tmp_path)
    assert prepared["target_exists"] is True
    refused = _start(tmp_path, prepared["download_token"], lambda _: pytest.fail("must not download"))
    assert refused["code"] == "target_exists"
    assert (tmp_path / "m.gguf").read_bytes() == b"mine"

    assert _start(tmp_path, prepared["download_token"], confirm_overwrite=True)["verified"] is False
    assert (tmp_path / "m.gguf").read_bytes() == BODY
    assert mm.verify_model_sha256("m.gguf", models_dir=tmp_path)["status"] == "UNVERIFIED_NO_MANIFEST"


def test_file_that_appears_during_the_download_is_kept(tmp_path: pathlib.Path) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        (tmp_path / "m.gguf").write_bytes(b"mine")
        return _file_server(request)

    assert _start(tmp_path, _prepare(tmp_path)["download_token"], _only_get(reply))["code"] == "target_exists"
    assert (tmp_path / "m.gguf").read_bytes() == b"mine"


def test_authorization_is_valid_once(tmp_path: pathlib.Path) -> None:
    token = _prepare(tmp_path)["download_token"]
    assert _start(tmp_path, token)["stage"] == "completed"
    assert _start(tmp_path, token)["code"] == "invalid_token"


def test_two_downloads_of_the_same_file_do_not_mix(tmp_path: pathlib.Path) -> None:
    async def both() -> list[dict[str, Any]]:
        gate = asyncio.Event()

        class _Slow(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                yield BODY[:100]
                await gate.wait()
                yield BODY[100:]

        slow = _only_get(lambda _: httpx.Response(200, stream=_Slow()))
        tokens = []
        for _ in range(2):
            prepared = await mm.prepare_model_download(custom_url=URL, models_dir=tmp_path, head_client=_client())
            tokens.append(prepared["download_token"])

        async def last(token: str) -> dict[str, Any]:
            stream = mm.stream_resumable_model_download(
                token, confirm_authorize=True, models_dir=tmp_path, http_client=_client(slow)
            )
            return [json.loads(raw[5:]) async for raw in stream][-1]

        first = asyncio.create_task(last(tokens[0]))
        await asyncio.sleep(0.05)
        second = await asyncio.wait_for(last(tokens[1]), 5)
        gate.set()
        return [await first, second]

    first, second = asyncio.run(both())
    assert (first["stage"], second["code"]) == ("completed", "already_downloading")
    assert (tmp_path / "m.gguf").read_bytes() == BODY


def test_digest_is_computed_outside_the_event_loop(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    where: list[threading.Thread] = []
    real = mm.compute_file_sha256
    monkeypatch.setattr(mm, "compute_file_sha256", lambda p: where.append(threading.current_thread()) or real(p))
    _start(tmp_path, _prepare(tmp_path)["download_token"])
    assert where and where[0] is not threading.main_thread()


# --- Ollama --------------------------------------------------------------------------------------


def _pull(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, lines: list[dict[str, Any]], **options: Any) -> dict:
    real = httpx.AsyncClient
    body = "\n".join(json.dumps(line) for line in lines).encode()
    engine = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    monkeypatch.setattr(mm, "refuse_cloud_model", lambda *_: None)
    prepared = _prepare(tmp_path, lambda _: httpx.Response(404), ollama_tag="m:1")

    async def last() -> dict[str, Any]:
        stream = mm.stream_resumable_model_download(
            prepared["download_token"], confirm_authorize=True, models_dir=tmp_path, **options
        )
        return [json.loads(raw[5:]) async for raw in stream][-1]

    with monkeypatch.context() as patch:
        patch.setattr(mm.httpx, "AsyncClient", lambda **k: real(transport=engine, base_url=k.get("base_url", "")))
        return asyncio.run(last())


def test_interrupted_ollama_pull_is_an_error(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mm, "_http_json", lambda *_, **__: (False, 0, None, None))
    assert _pull(tmp_path, monkeypatch, [{"status": "pulling", "total": 100, "completed": 40}])["code"] == "incomplete"
    assert _pull(tmp_path, monkeypatch, [])["code"] == "incomplete"
    done = _pull(tmp_path, monkeypatch, [{"status": "pulling"}, {"status": "success"}])
    assert (done["stage"], done["verified"], done["status"]) == ("completed", False, "UNVERIFIED_NO_MANIFEST")


def test_installed_ollama_model_is_replaced_only_after_confirmation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mm, "_http_json", lambda *_, **__: (True, 200, {"models": [{"name": "m:1"}]}, None))
    success = [{"status": "success"}]
    assert _pull(tmp_path, monkeypatch, success)["code"] == "target_exists"
    assert _pull(tmp_path, monkeypatch, success, confirm_overwrite=True)["stage"] == "completed"


# --- Routes --------------------------------------------------------------------------------------


def test_download_needs_a_boolean_consent() -> None:
    app = FastAPI()
    app.include_router(model_routes.router)
    client = TestClient(app)
    assert client.post("/api/models/pull", json={"model_id": "x", "confirm_online_pull": True}).status_code == 404
    start = "/api/models/download/start"
    token = {"download_token": "x" * 24}
    assert client.post(start, json=token).status_code == 403
    assert client.post(start, json={**token, "confirm_authorize": "true"}).status_code == 422
    assert client.post(start, json={**token, "confirm_authorize": True, "confirm_overwrite": 1}).status_code == 422


def test_redirect_to_an_internal_address_is_refused_while_downloading(tmp_path: pathlib.Path) -> None:
    trap = _only_get(lambda _: httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}))
    assert _start(tmp_path, _prepare(tmp_path)["download_token"], trap)["code"] == "blocked_host"
    assert not (tmp_path / "m.gguf").exists()


# --- Command line --------------------------------------------------------------------------------


@pytest.mark.parametrize(("options", "expected"), [(["--yes"], None), (["--yes", "--replace"], True)])
def test_command_line_replaces_a_model_only_when_told(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], options: list[str], expected: bool | None
) -> None:
    from workspaces.local_llm_core import cli

    asked: list[bool] = []

    async def prepare(**_: Any) -> dict[str, Any]:
        return {"model_id": "m", "download_token": "t", "exact_gb": None, "estimated_gb": 4.7, "target_exists": True}

    async def start(token: str, *, confirm_authorize: bool, confirm_overwrite: bool) -> AsyncIterator[bytes]:
        asked.append(confirm_overwrite)
        yield b'data: {"stage": "completed", "status": "UNVERIFIED_NO_MANIFEST", "verified": false}\n\n'

    monkeypatch.setattr(mm, "prepare_model_download", prepare)
    monkeypatch.setattr(mm, "stream_resumable_model_download", start)
    assert cli.main(["models", "pull", "m", *options]) == (0 if expected else 1)
    assert asked == ([True] if expected else [])
    assert "about 4.7 GB" in capsys.readouterr().out
