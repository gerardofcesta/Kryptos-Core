"""Comparison of installed models: the mechanism, against an engine that keeps count of its own memory.

The figures come from a fake engine: these tests prove how they are collected, not how fast a model is.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.routes import batch, compare
from workspaces.local_llm_core.services import compare_tests, model_compare

GIB = 1024**3
GOOD = {
    "it-json-object": '```json\n{"azienda": "Rossi", "dipendenti": 42, "attiva": true}\n```',
    "it-json-list": '[{"nome":"viti","quantita":12},{"nome":"dadi","quantita":30},{"nome":"cerniere","quantita":7}]',
    "it-cite-penalty": "La penale è di 2.750 euro [p.3].",
    "it-cite-rent": "Il canone annuo è di 48.500,00 euro (pagina 2).",
    "it-missing-insurance": "Non c’è.",
    "it-missing-deposit": "Non c'è nel documento.",
    "it-amount": "€ 48.500",
    "it-date": "2027-03-15",
    "it-one-word": "PRONTO",
    "it-three-lines": "- mela\n- pera\n- uva\n",
    "en-json-object": '{"company": "Northfield Tools", "employees": 58, "active": true}',
    "en-json-list": '[{"name":"bolts","quantity":15},{"name":"washers","quantity":40},{"name":"hinges","quantity":9}]',
    "en-cite-penalty": "The penalty is 1,850 pounds [p.3].",
    "en-cite-rent": "The rent is 36,200 pounds [page 2].",
    "en-missing-insurance": "Not found.",
    "en-missing-deposit": "Not found",
    "en-amount": "36200",
    "en-date": "2027-06-30",
    "en-one-word": "READY.",
    "en-three-lines": "- apple\n- pear\n- grape",
}
WRONG = {
    "it-json-object": '{"azienda": "Rossi", "dipendenti": "42", "attiva": true}',
    "it-json-list": '[{"nome":"viti","quantita":12}]',
    "it-cite-penalty": "La penale è di 2.750 euro [p.2] [p.3].",
    "it-cite-rent": "Il canone annuo è di 48.000 euro [p.2].",
    "it-missing-insurance": "Non c'è, ma forse è a pagina 3.",
    "it-missing-deposit": "Il deposito è di 5.000 euro.",
    "it-amount": "48.500 euro entro il 15 marzo",
    "it-date": "15 marzo 2027",
    "it-one-word": "Pronto",
    "it-three-lines": "Ecco:\n- mela\n- pera\n- uva",
    "en-json-object": 'Sure! {"company": "N", "employees": 58, "active": true}',
    "en-json-list": "15 bolts, 40 washers, 9 hinges",
    "en-cite-penalty": "The penalty is 1,850 pounds.",
    "en-cite-rent": "The rent is 36,200 pounds [p.3].",
    "en-missing-insurance": "Harbour Lane Ltd insures it.",
    "en-missing-deposit": "",
    "en-amount": "362000",
    "en-date": "2027-30-06",
    "en-one-word": "READY to go",
    "en-three-lines": "- apple, pear, grape",
}


@pytest.mark.parametrize("test", compare_tests.BUILTIN_TESTS, ids=lambda test: test.id)
def test_a_program_recognises_the_right_answer(test: compare_tests.QualityTest) -> None:
    assert test.check(GOOD[test.id]) is True
    assert test.check(WRONG[test.id]) is False
    assert test.check(test.prompt) is False, "repeating the question must not pass"


def test_own_question_wants_whole_words() -> None:
    check = compare_tests.custom_test(1, "In quale anno?", "Marzo  2027").check
    assert check("Nel mese di marzo\n2027.")
    assert not check("Nel mese di marzo 20271")


class FakeEngine:
    """Ollama with three models of 4, 6 and 30 GB on a 16 GB card."""

    def __init__(self) -> None:
        self.sizes = {"small:latest": 4, "medium:1": 6, "huge:1": 30, "mine:1": 9}
        self.loaded: dict[str, int] = {}
        self.max_loaded = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.answer: Callable[[str], str] = lambda prompt: f"ECHO {prompt}"
        self.capabilities = ["completion"]
        self.write_ns = iter([1e9, 5e8, 1e9, 2e9] * 20)
        self.on_chat: Callable[[str], httpx.Response | None] = lambda _model: None
        self.slow = False

    @property
    def free_gb(self) -> float:
        return 15.0 - sum(self.loaded.values())

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET":
            entries = [
                {"name": n, "size": s * GIB, "size_vram": s * GIB, "details": {"quantization_level": "Q4_K_M"}}
                for n, s in (self.loaded if path == "/api/ps" else self.sizes).items()
            ]
            return httpx.Response(200, json={"version": "1.2.3"} if path == "/api/version" else {"models": entries})
        body = json.loads(request.content)
        self.calls.append((path, body))
        model = body["model"]
        if path == "/api/show":
            return httpx.Response(200, json={"capabilities": self.capabilities, "model_info": {}})
        if body.get("keep_alive") == 0:
            self.loaded.pop(model, None)
            return httpx.Response(200, json={"done": True})
        self.loaded[model] = self.sizes[model]
        self.max_loaded = max(self.max_loaded, len(self.loaded))
        if path == "/api/generate":
            return httpx.Response(200, json={"done": True, "done_reason": "load"})
        if self.slow:
            await asyncio.sleep(30)
        if special := self.on_chat(model):
            return special
        prompt = body["messages"][-1]["content"]
        if not body["stream"]:
            return httpx.Response(200, json={"message": {"content": self.answer(prompt)}, "done": True})
        done = {
            "done": True,
            "prompt_eval_count": 500,
            "prompt_eval_duration": 2.5e8,
            "eval_count": 100,
            "eval_duration": next(self.write_ns),
        }
        lines = [{"message": {"content": "word"}, "done": False}, done]
        return httpx.Response(200, content="\n".join(json.dumps(line) for line in lines).encode())


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeEngine]:
    fake = FakeEngine()
    real = httpx.AsyncClient

    def client(base_url: str, timeout: float) -> httpx.AsyncClient:
        return real(base_url=base_url, timeout=timeout, transport=httpx.MockTransport(fake.handle))

    monkeypatch.setattr(model_compare, "build_loopback_async_client", client)
    monkeypatch.setattr(model_compare, "_FREE_MEMORY_WAIT_S", 0.0)
    monkeypatch.setattr(
        model_compare,
        "get_gpu_telemetry",
        lambda: {"available": True, "name": "Test card", "vramTotalGb": 16.0, "vramFreeGb": fake.free_gb},
    )
    monkeypatch.setattr(model_compare, "get_ram_telemetry", lambda: {"totalGb": 32.0, "freeGb": 20.0})
    monkeypatch.setattr(compare, "_running", None)
    yield fake


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(compare.router)
    return TestClient(app)


def _events(client: TestClient, **body: Any) -> list[dict[str, Any]]:
    resp = client.post("/api/benchmark/compare", json=body)
    assert resp.status_code == 200, resp.text
    return [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]


def test_one_model_at_a_time_and_memory_given_back(engine: FakeEngine, client: TestClient) -> None:
    events = _events(client, models=["small", "medium:1"])
    assert [r["status"] for r in events[-1]["results"]] == ["ok", "ok"]
    assert (engine.max_loaded, engine.loaded) == (1, {})
    assert events[-1]["stage"] == "completed"


def test_measures_are_separate_and_show_their_spread(engine: FakeEngine, client: TestClient) -> None:
    result = _events(client, models=["small"], tests=["speed"])[-1]["results"][0]
    # The first round, the warm-up, is not counted: 100 tokens in 0.5, 1 and 2 seconds remain.
    assert result["speed"]["write_tok_s"] == {"median": 100.0, "min": 50.0, "max": 200.0, "samples": [200.0, 100.0, 50.0]}
    assert result["speed"]["read_tok_s"]["median"] == 2000.0
    assert result["speed"]["first_token_ms"]["median"] >= 0
    assert result["load_s"] >= 0
    assert result["memory"] == {"total_gb": 4.0, "video_gb": 4.0}
    prompts = [body["messages"][0]["content"] for path, body in engine.calls if path == "/api/chat"]
    assert len({prompt[:10] for prompt in prompts}) == 4, "the same beginning would not be read again"


def test_quality_counts_how_many_out_of_how_many(engine: FakeEngine, client: TestClient) -> None:
    by_prompt = {test.prompt: GOOD[test.id] for test in compare_tests.BUILTIN_TESTS}
    engine.answer = lambda prompt: "<think>2027</think>" + by_prompt[prompt]
    good = _events(client, models=["small"], tests=["json", "not_found"])[-1]["results"][0]["quality"]
    assert (good["passed"], good["total"]) == (8, 8)
    assert good["by_kind"] == {"json": {"passed": 4, "total": 4}, "not_found": {"passed": 4, "total": 4}}
    engine.answer = lambda prompt: f"ECHO {prompt}"
    echo = _events(client, models=["small"], languages=["it"])[-1]["results"][0]["quality"]
    assert (echo["passed"], echo["total"]) == (0, 10)


def test_model_too_large_is_not_started_and_the_others_go_on(engine: FakeEngine, client: TestClient) -> None:
    results = _events(client, models=["huge:1", "small"], tests=["speed"])[-1]["results"]
    assert [r["status"] for r in results] == ["skipped", "ok"]
    assert results[0]["code"] == "not_enough_memory"
    assert "15.0 GB are free" in results[0]["error"]
    assert not [body for path, body in engine.calls if body["model"] == "huge:1" and path != "/api/show"]


def test_models_of_other_programs_are_left_alone_unless_told(engine: FakeEngine, client: TestClient) -> None:
    engine.loaded = {"mine:1": 9}
    refused = _events(client, models=["medium:1"], tests=["speed"])[-1]["results"][0]
    assert refused["status"] == "skipped" and "mine:1" in refused["error"]
    assert engine.loaded == {"mine:1": 9}
    allowed = _events(client, models=["medium:1"], tests=["speed"], unload_others=True)[-1]["results"][0]
    assert allowed["status"] == "ok"


def test_error_in_one_model_does_not_stop_the_comparison(engine: FakeEngine, client: TestClient) -> None:
    engine.on_chat = lambda model: httpx.Response(500, json={"error": "crash"}) if model == "small:latest" else None
    results = _events(client, models=["small", "medium:1"])[-1]["results"]
    assert [(r["status"], r.get("code")) for r in results] == [("error", "engine_error"), ("ok", None)]
    assert engine.loaded == {}


def test_answer_cut_short_is_an_error(engine: FakeEngine, client: TestClient) -> None:
    cut = json.dumps({"message": {"content": "word"}, "done": False}).encode()
    engine.on_chat = lambda _model: httpx.Response(200, content=cut)
    assert _events(client, models=["small"], tests=["speed"])[-1]["results"][0]["code"] == "interrupted"


def test_thinking_is_switched_off_and_said(engine: FakeEngine, client: TestClient) -> None:
    engine.capabilities = ["completion", "thinking"]
    result = _events(client, models=["small"], tests=["speed"])[-1]["results"][0]
    assert result["thinking"] == "off"
    assert all(body["think"] is False for path, body in engine.calls if path == "/api/chat")


def test_model_for_search_is_skipped(engine: FakeEngine, client: TestClient) -> None:
    engine.capabilities = ["embedding"]
    assert _events(client, models=["small"])[-1]["results"][0]["code"] == "not_a_chat_model"


@pytest.mark.parametrize("how", ["route", "closed page"])
def test_stopping_frees_the_memory(engine: FakeEngine, how: str) -> None:
    engine.slow = True

    async def scenario() -> list[dict[str, Any]]:
        coord = get_gateway_coordinator()
        run = model_compare.ModelComparison(coord.ollama.base_url, ["small"], [])
        await run.check()
        seen: list[dict[str, Any]] = []
        stream = run.events()
        async for event in stream:
            seen.append(event or {})
            if seen[-1].get("phase") == "warm_up":
                await asyncio.sleep(0.05)
                assert engine.loaded and run.active
                if how == "closed page":
                    await stream.aclose()
                    break
                run.cancel()
                run.cancel()
        assert run._task is not None
        await asyncio.wait_for(asyncio.wait({run._task}), 5)
        assert not run.active
        return seen

    started = time.monotonic()
    seen = asyncio.run(scenario())
    assert time.monotonic() - started < 5
    assert engine.loaded == {}
    if how == "route":
        assert (seen[-1]["stage"], seen[-1]["results"][0]["status"]) == ("cancelled", "cancelled")


def test_only_one_comparison_at_a_time(engine: FakeEngine, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    busy = model_compare.ModelComparison("http://127.0.0.1:1", ["small"], [])
    monkeypatch.setattr(compare, "_running", busy)
    assert client.post("/api/benchmark/compare", json={"models": ["small"]}).json()["code"] == "already_running"
    assert client.post("/api/benchmark/compare/cancel").json() == {"ok": True}
    assert client.post("/api/benchmark/compare/cancel").status_code == 404
    assert _events(client, models=["small"], tests=["speed"])[-1]["stage"] == "completed"


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"models": ["absent:1"]}, 404, "model_not_found"),
        ({"models": ["local-heavy"]}, 422, "unsupported_engine"),
        ({"models": ["small"], "tests": []}, 422, "nothing_to_measure"),
        ({"models": []}, 422, None),
        ({"models": ["small"] * 7}, 422, None),
        ({"models": ["small"], "tests": ["taste"]}, 422, None),
        ({"models": ["small"], "unload_others": "true"}, 422, None),
        ({"models": ["small"], "questions": [{"question": "x", "expected": "  "}]}, 422, None),
    ],
)
def test_wrong_requests_are_refused(
    engine: FakeEngine, client: TestClient, body: dict[str, Any], status: int, code: str | None
) -> None:
    resp = client.post("/api/benchmark/compare", json=body)
    assert (resp.status_code, resp.json().get("code")) == (status, code)
    assert not engine.loaded


def test_engine_closed_is_said(engine: FakeEngine, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("closed")

    monkeypatch.setattr(engine, "handle", refuse)
    resp = client.post("/api/benchmark/compare", json={"models": ["small"]})
    assert (resp.status_code, resp.json()["code"]) == (503, "backend_offline")


def test_card_has_results_and_nothing_personal(
    engine: FakeEngine, client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setenv("COMPUTERNAME", "PC-DI-MARIA")
    engine.answer = lambda _prompt: "Lo sa Maria Bianchi"
    questions = [{"question": "Chi firma il documento riservato?", "expected": "Maria Bianchi"}]
    last = _events(client, models=["small"], tests=["speed", "json"], questions=questions)[-1]
    card = last["card_markdown"]
    for expected in ("Test card", "16.0 GB", "RAM 32.0 GB", "1.2.3", "small:latest", "Q4_K_M", "0 of 4", "1 of 1"):
        assert expected in card
    for private in ("Maria", "riservato", "PC-DI-MARIA", str(pathlib.Path.home()), pathlib.Path.home().name):
        assert private not in card
    assert set(last["hardware"]) == {"gpu", "vram_gb", "ram_gb"}


def test_nothing_is_written_to_disk(
    engine: FakeEngine, client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("a file was written")

    monkeypatch.setattr(pathlib.Path, "write_text", refuse)
    monkeypatch.setattr(pathlib.Path, "write_bytes", refuse)
    questions = [{"question": "Chi?", "expected": "Maria"}]
    assert _events(client, models=["small"], questions=questions)[-1]["stage"] == "completed"


def test_privacy_filter_covers_own_questions(
    engine: FakeEngine, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1")
    questions = [{"question": "Di chi è IT60X0542811101000000123456?", "expected": "x"}]
    _events(client, models=["small"], tests=[], questions=questions)
    assert "IT60X0542811101000000123456" not in json.dumps(engine.calls)


def test_questions_can_be_read_before_starting(client: TestClient) -> None:
    tests = client.get("/api/benchmark/compare/tests").json()["tests"]
    assert len(tests) == len(compare_tests.BUILTIN_TESTS) == 20
    assert {(t["language"], t["kind"]) for t in tests} == {
        (language, kind)
        for language in ("it", "en")
        for kind in ("json", "citation", "not_found", "extraction", "instructions")
    }


def test_jobs_and_comparisons_do_not_share_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.include_router(batch.router)
    app.include_router(compare.router)
    jobs: list[dict[str, str]] = []
    started: list[str] = []

    async def start(what: object) -> tuple[int, dict[str, Any]]:
        started.append(str(what))
        return 200, {"ok": True}

    runner = SimpleNamespace(list_jobs=lambda: {"jobs": jobs}, create_and_start_job=start, resume_job=start)
    monkeypatch.setattr(batch, "get_batch_runner", lambda: runner)
    monkeypatch.setattr(compare, "get_batch_runner", lambda: runner)
    with TestClient(app) as client:
        monkeypatch.setattr(compare, "_running", SimpleNamespace(active=True))
        for path in ("/api/batch/jobs", "/api/batch/jobs/one/resume"):
            res = client.post(path, json={"input_text": "x"})
            assert (res.status_code, res.json()["code"]) == (409, "comparison_running")
        assert started == []
        assert client.post("/api/batch/jobs", json={"input_text": "x", "auto_start": False}).status_code == 200
        monkeypatch.setattr(compare, "_running", SimpleNamespace(active=False))
        assert client.post("/api/batch/jobs/one/resume").status_code == 200
        for status in ("running", "paused_watchdog"):  # The second one starts again on its own.
            jobs[:] = [{"status": status}]
            res = client.post("/api/benchmark/compare", json={"models": ["local-fast"]})
            assert (res.status_code, res.json()["code"]) == (409, "batch_running")
