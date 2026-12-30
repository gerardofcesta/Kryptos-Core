"""Overnight jobs survive restarts and single failures, and say what they write to disk."""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from workspaces.local_llm_core.services import batch_runner
from workspaces.local_llm_core.services.batch_runner import (
    BatchJob,
    BatchJobRunner,
    ThermalRamWatchdog,
    WatchdogConfig,
    split_text_into_chunks,
)

COOL = {"tempC": 50}
ROOMY = {"totalGb": 32, "freeGb": 20}


@pytest.fixture(autouse=True)
def _fixed_sizing(monkeypatch: pytest.MonkeyPatch) -> None:
    sizing = {"max_safe_ctx": 4096, "max_chunk_chars": 5000, "effective_chunk_chars": 4000}
    monkeypatch.setattr(batch_runner, "compute_safe_chunk_chars", lambda *_: sizing)


def _runner(folder: pathlib.Path, answer: Callable[[str], str] = lambda _: "ok") -> BatchJobRunner:
    async def llm(model: str, messages: list[dict[str, str]], num_ctx: int) -> str:
        return answer(messages[-1]["content"])

    return BatchJobRunner(
        checkpoint_dir=folder, llm_fn=llm, watchdog=ThermalRamWatchdog(telemetry_fn=lambda: (COOL, ROOMY))
    )


async def _run(runner: BatchJobRunner, **payload: Any) -> BatchJob:
    status, body = await runner.create_and_start_job(payload)
    assert status == 200, body
    job_id = body["job"]["job_id"]
    await asyncio.wait_for(runner._tasks[job_id], 5)
    return runner._jobs[job_id]


def _saved_mid_run(folder: pathlib.Path, *, status: str = "running", attempts: int = 1) -> str:
    """Write the file left behind by a program closed while the second chunk was running."""
    runner = _runner(folder)

    async def create() -> str:
        payload = {"items": ["a", "b", "c"], "persist_checkpoint": True, "auto_start": False}
        return (await runner.create_and_start_job(payload))[1]["job"]["job_id"]

    job_id = asyncio.run(create())
    path = folder / f"{job_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["status"] = status
    data["chunks"][0] |= {"status": "done", "output_text": "first"}
    data["chunks"][1] |= {"status": "running", "attempts": attempts}
    path.write_text(json.dumps(data), encoding="utf-8")
    return job_id


def test_a_finished_job_does_not_wait_for_memory(tmp_path: pathlib.Path) -> None:
    hot: list[bool] = []
    runner = _runner(tmp_path, lambda _: hot.append(True) or "ok")
    runner.watchdog = ThermalRamWatchdog(telemetry_fn=lambda: ({"tempC": 99 if hot else 50}, ROOMY))
    job = asyncio.run(_run(runner, items=["only one part"]))  # the card is too hot as soon as the part is done
    assert (job.status, job.watchdog_pause_count) == ("completed", 0)


def test_interrupted_job_continues_after_a_restart(tmp_path: pathlib.Path) -> None:
    job_id = _saved_mid_run(tmp_path)
    seen: list[str] = []
    runner = _runner(tmp_path, lambda text: seen.append(text) or "ok")
    assert [(j["job_id"], j["status"]) for j in runner.list_jobs()["jobs"]] == [(job_id, "paused")]

    async def restart() -> None:
        assert await runner.resume_interrupted_jobs() == [job_id]
        await asyncio.wait_for(runner._tasks[job_id], 5)

    asyncio.run(restart())
    job = runner._jobs[job_id]
    assert job.status == "completed"
    assert [c.output_text for c in job.chunks] == ["first", "ok", "ok"]
    assert len(seen) == 2


def test_job_paused_by_the_user_stays_paused_after_a_restart(tmp_path: pathlib.Path) -> None:
    job_id = _saved_mid_run(tmp_path, status="paused")
    runner = _runner(tmp_path)
    assert asyncio.run(runner.resume_interrupted_jobs()) == []
    assert runner._jobs[job_id].status == "paused"


def test_chunk_that_keeps_closing_the_program_is_skipped(tmp_path: pathlib.Path) -> None:
    job_id = _saved_mid_run(tmp_path, attempts=3)
    assert _runner(tmp_path)._jobs[job_id].chunks[1].status == "error"


def test_damaged_or_foreign_files_do_not_stop_the_reload(tmp_path: pathlib.Path) -> None:
    job_id = _saved_mid_run(tmp_path)
    (tmp_path / "batch_broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "batch_list.json").write_text("[]", encoding="utf-8")
    (tmp_path / "batch_odd.json").write_text('{"job_id": "../../x", "chunks": [1]}', encoding="utf-8")
    assert set(_runner(tmp_path)._jobs) == {job_id}


def test_failed_chunk_is_marked_and_the_others_go_on(tmp_path: pathlib.Path) -> None:
    def answer(text: str) -> str:
        if "BROKEN" in text:
            raise httpx.ReadTimeout("")
        return "ok"

    runner = _runner(tmp_path, answer)
    job = asyncio.run(_run(runner, items=["a", "BROKEN", "b"]))
    assert [c.status for c in job.chunks] == ["done", "error", "done"]
    assert job.chunks[1].error == "ReadTimeout"
    summary = job.to_dict(include_chunks=False)
    assert (summary["status"], summary["failed_chunks"]) == ("completed_with_errors", 1)

    async def retry() -> None:
        runner.set_llm_fn(lambda *_: asyncio.sleep(0, "fixed"))
        assert (await runner.resume_job(job.job_id))[0] == 200
        await asyncio.wait_for(runner._tasks[job.job_id], 5)

    asyncio.run(retry())
    assert (job.status, job.error, job.chunks[1].output_text) == ("completed", None, "fixed")


def test_engine_that_is_down_stops_the_job_and_keeps_the_rest_to_do(tmp_path: pathlib.Path) -> None:
    def answer(_: str) -> str:
        raise httpx.ConnectError("refused")

    job = asyncio.run(_run(_runner(tmp_path, answer), items=[str(n) for n in range(20)]))
    assert job.status == "failed"
    assert sum(c.status == "pending" for c in job.chunks) == 15


def test_nothing_is_saved_unless_asked_and_the_answer_says_what_is(tmp_path: pathlib.Path) -> None:
    async def create(**extra: Any) -> dict[str, Any]:
        return (await _runner(tmp_path).create_and_start_job({"items": ["private"], "auto_start": False, **extra}))[1]

    off = asyncio.run(create())
    assert off["storage"] == {"saved_to_disk": False, "folder": None, "contents": []}
    assert not list(tmp_path.iterdir())
    on = asyncio.run(create(persist_checkpoint=True))
    assert on["storage"]["saved_to_disk"] is True
    assert on["storage"]["folder"] == str(tmp_path)
    assert {"input text", "model answers"} <= set(on["storage"]["contents"])


@pytest.mark.parametrize("field", ["persist_checkpoint", "auto_start"])
def test_switches_must_be_real_booleans(tmp_path: pathlib.Path, field: str) -> None:
    status, _ = asyncio.run(_runner(tmp_path).create_and_start_job({"items": ["private"], field: "false"}))
    assert status == 422
    assert not list(tmp_path.iterdir())


def test_job_not_started_is_not_shown_as_running(tmp_path: pathlib.Path) -> None:
    _, body = asyncio.run(_runner(tmp_path).create_and_start_job({"items": ["a"], "auto_start": False}))
    assert (body["job"]["status"], body["job"]["started_at"]) == ("paused", None)


def test_delete_removes_the_file_and_refuses_a_job_at_work(tmp_path: pathlib.Path) -> None:
    job_id = _saved_mid_run(tmp_path)
    runner = _runner(tmp_path)
    runner._jobs[job_id].status = "running"
    assert runner.delete_job(job_id)[0] == 409
    runner.cancel_job(job_id)
    assert runner.delete_job(job_id)[0] == 200
    assert not list(tmp_path.iterdir())
    assert runner.delete_job(job_id)[0] == 404


def test_cancelling_a_finished_job_is_refused(tmp_path: pathlib.Path) -> None:
    runner = _runner(tmp_path)
    job = asyncio.run(_run(runner, items=["a"]))
    assert runner.cancel_job(job.job_id)[0] == 409
    assert job.status == "completed"


def test_full_disk_does_not_stop_the_job(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_space(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pathlib.Path, "write_text", no_space)
    job = asyncio.run(_run(_runner(tmp_path), items=["a"], persist_checkpoint=True))
    assert job.status == "completed"
    assert "No space left" in (job.checkpoint_error or "")


CODE = "def f(x):\n    if x:\n        return 1\n    return 0"


def test_code_keeps_its_indentation() -> None:
    assert split_text_into_chunks(CODE, 1000) == [CODE]
    assert split_text_into_chunks("    indented first line", 1000) == ["    indented first line"]
    long_code = "\n".join(f"    line_{n} = {n}" for n in range(200))
    parts = split_text_into_chunks(long_code, 400)
    assert "\n".join(parts) == long_code
    assert max(map(len, parts)) <= 400


def test_split_loses_no_words_whatever_the_shape() -> None:
    text = "one\n\n" + "word " * 300 + "\n\n" + "x" * 900 + "\nlast"
    parts = split_text_into_chunks(text, 250)
    assert max(map(len, parts)) <= 250
    assert "".join("".join(parts).split()) == "".join(text.split())
    assert split_text_into_chunks(" \n\n ", 250) == []


@pytest.mark.parametrize(("total", "free", "pauses"), [(8, 4.5, False), (8, 1.0, True), (32, 5.0, True), (16, 4.0, False)])
def test_memory_floor_follows_the_size_of_the_computer(total: float, free: float, pauses: bool) -> None:
    watchdog = ThermalRamWatchdog(telemetry_fn=lambda: (COOL, {"totalGb": total, "freeGb": free}))
    assert watchdog.evaluate()[0] is pauses


def test_unreadable_sensors_are_reported_and_do_not_block() -> None:
    watchdog = ThermalRamWatchdog(telemetry_fn=lambda: ({"tempC": None}, {"totalGb": 0.0, "freeGb": 0.0}))
    should_pause, can_resume, _, status = watchdog.evaluate()
    assert (should_pause, can_resume) == (False, True)
    assert status["unknown_sensors"] == ["gpu_temperature", "free_ram"]
    assert status["free_ram_gb"] is None


@pytest.mark.parametrize(
    "bad", [{"max_gpu_temp_c": "abc"}, {"enabled": "false"}, {"min_free_ram_gb": None}, {"poll_interval_sec": float("nan")}]
)
def test_invalid_thresholds_change_nothing(tmp_path: pathlib.Path, bad: dict[str, Any]) -> None:
    runner = _runner(tmp_path)
    before = runner.watchdog.config.to_dict()
    assert runner.update_watchdog_config({"cooldown_gpu_temp_c": 60, **bad})[0] == 422
    assert runner.watchdog.config.to_dict() == before


def test_lower_limit_keeps_a_margin_before_resuming(tmp_path: pathlib.Path) -> None:
    runner = _runner(tmp_path)
    runner.watchdog.config = WatchdogConfig()
    runner.update_watchdog_config({"max_gpu_temp_c": 60, "min_free_ram_gb": 10})
    limits = runner.get_watchdog_status()["watchdog"]["thresholds"]
    assert limits["cooldown_gpu_temp_c"] <= 55
    assert limits["resume_free_ram_gb"] > 10


@pytest.mark.parametrize("really_running", [True, False])
def test_only_the_running_program_restarts_saved_jobs(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, really_running: bool
) -> None:
    from workspaces.local_llm_core import app

    calls: list[bool] = []

    async def resume() -> list[str]:
        calls.append(True)
        return []

    runner = _runner(tmp_path)
    monkeypatch.setattr(runner, "resume_interrupted_jobs", resume)
    monkeypatch.setattr(app, "get_batch_runner", lambda: runner)
    monkeypatch.setattr(app, "get_active_runtime_info", lambda: {"port": 1} if really_running else {})
    monkeypatch.setattr(app, "rotate_gateway_token", lambda: None)

    async def start_and_stop() -> None:
        async with app._lifespan(app.app):
            pass

    asyncio.run(start_and_stop())
    assert calls == ([True] if really_running else [])


def test_closing_the_program_normally_is_not_an_interruption(tmp_path: pathlib.Path) -> None:
    async def close_mid_run() -> str:
        runner = _runner(tmp_path)
        runner.set_llm_fn(lambda *_: asyncio.sleep(60, "never"))
        _, body = await runner.create_and_start_job({"items": ["a"], "persist_checkpoint": True})
        await asyncio.sleep(0.05)
        return body["job"]["job_id"]

    job_id = asyncio.run(close_mid_run())
    chunk = _runner(tmp_path)._jobs[job_id].chunks[0]
    assert (chunk.status, chunk.attempts) == ("pending", 0)
