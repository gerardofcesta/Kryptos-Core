"""The shared table: assistants with a key each talk through `/mcp`, the owner watches and decides."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import access_keys
from workspaces.local_llm_core.rag.store import get_rag_manager
from workspaces.local_llm_core.services import shared_table
from workspaces.local_llm_core.tests.fakes import FakeEngine

IBAN = "IT60X0542811101000000123456"


@pytest.fixture(autouse=True)
def _private_state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(access_keys, "database_path", lambda: tmp_path / "access_keys.db")
    monkeypatch.setattr(shared_table, "_CHECK_EVERY_SECONDS", 0.01)
    shared_table.close_table()
    get_rag_manager().ghost.clear()
    yield
    shared_table.close_table()
    get_rag_manager().ghost.clear()


class Program:
    """An assistant connected with its own key."""

    def __init__(self, client: TestClient, name: str, *permissions: str, always_filter: bool = False) -> None:
        self.client = client
        _, secret = access_keys.create_key(name, permissions or ("tools:table",), always_filter=always_filter)
        self.headers = {"X-Kryptos-Token": "", "Authorization": f"Bearer {secret}"}

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        params = {"name": tool, "arguments": arguments}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        res = self.client.post("/mcp", headers=self.headers, json=body)
        return res.json().get("result") or {"refused": res.status_code}

    def read(self, **arguments: Any) -> dict[str, Any]:
        return self.call("table_read", **arguments)["structuredContent"]

    def post(self, text: str, **arguments: Any) -> dict[str, Any]:
        return self.call("table_post", text=text, **arguments)["structuredContent"]


@pytest.fixture()
def pair(client: TestClient) -> tuple[Program, Program]:
    return Program(client, "claude"), Program(client, "gemini")


def _open(client: TestClient, *seated: Program, **options: Any) -> dict[str, Any]:
    """Open a table; the programs in `seated` read its topic and rules at once."""
    body = {"topic": "Which database?", "seats": [{"name": "claude", "role": "Propose"}, {"name": "gemini"}], **options}
    res = client.post("/api/table", json=body)
    assert res.status_code == 201, res.text
    for program in seated:
        program.read()
    return client.get("/api/table").json()["table"]


def _texts(answer: dict[str, Any]) -> list[str]:
    return [m["text"] for m in answer["messages"]]


def test_two_assistants_talk_until_both_have_finished(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client)
    hello = claude.read()
    assert (hello["topic"], hello["your_name"], hello["your_task"]) == ("Which database?", "claude", "Propose")
    assert hello["others"] == ["gemini"]
    assert "never orders" in hello["rules"]

    assert claude.post("SQLite")["delivered"] is True
    heard = gemini.read()
    assert [(m["from"], m["kind"], m["text"]) for m in heard["messages"]] == [("claude", "assistant", "SQLite")]
    gemini.post("Agreed", done=True)
    again = claude.read()
    assert _texts(again) == ["Agreed"]
    assert "rules" not in again  # sent once: every word costs the user's subscription
    assert claude.post("Good", done=True)["status"] == "agreed"
    assert "sum up" in gemini.read()["next"]
    assert claude.call("table_post", text="more")["isError"] is True


def test_a_new_point_reopens_what_the_other_had_finished(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair)
    gemini.post("Done here", done=True)
    claude.post("Wait: what about backups?")
    assert claude.post("Nothing else", done=True)["status"] == "open"


def test_reading_waits_for_the_other(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair)
    gemini.read()
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(gemini.read, wait_seconds=20)
        time.sleep(0.2)
        state = client.get("/api/table").json()["table"]
        assert [s["listening"] for s in state["seats"]] == [False, True]
        claude.post("Here I am")
        assert _texts(waiting.result(timeout=5)) == ["Here I am"]


def test_closing_the_table_wakes_who_is_waiting(client: TestClient, pair: tuple[Program, Program]) -> None:
    _open(client, *pair)
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(pair[0].call, "table_read", wait_seconds=20)
        time.sleep(0.2)
        client.delete("/api/table")
        answer = waiting.result(timeout=5)
    assert answer["isError"] is True
    assert client.get("/api/table").json()["table"] is None


def test_the_limit_stops_the_assistants_and_the_owner_can_extend_it(
    client: TestClient, pair: tuple[Program, Program]
) -> None:
    claude, gemini = pair
    _open(client, *pair, max_messages=2)
    claude.post("one")
    assert gemini.post("two")["status"] == "limit"
    assert claude.call("table_post", text="three")["isError"] is True
    client.post("/api/table/messages", json={"text": "A question from me"})
    assert client.get("/api/table").json()["table"]["used"] == 2
    client.post("/api/table/control", json={"action": "extend"})
    assert claude.post("three")["messages_left"] == 1


def test_messages_wait_for_approval(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair, approve=True)
    first, second = claude.post("First"), claude.post("Second")
    assert first["delivered"] is False
    assert gemini.read()["messages"] == []
    client.post(f"/api/table/messages/{second['id']}/decision", json={"approved": True})
    assert _texts(gemini.read()) == ["Second"]
    client.post(f"/api/table/messages/{first['id']}/decision", json={"approved": False})
    told = claude.read()
    assert told["not_forwarded"] == [first["id"]]
    assert "not_forwarded" not in claude.read()
    assert gemini.read()["messages"] == []
    again = client.post(f"/api/table/messages/{first['id']}/decision", json={"approved": True})
    assert (again.status_code, again.json()["code"]) == (409, "not_waiting")


def test_first_answers_are_independent(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair, blind=True)
    claude.post("Mine")
    client.post("/api/table/messages", json={"text": "Think well"})
    assert _texts(gemini.read()) == ["Think well"]
    gemini.post("My own")
    assert _texts(gemini.read()) == ["Mine"]
    assert _texts(claude.read()) == ["Think well", "My own"]


def test_pause(client: TestClient, pair: tuple[Program, Program]) -> None:
    _open(client)
    client.post("/api/table/control", json={"action": "pause"})
    assert pair[0].read()["status"] == "paused"
    assert pair[0].call("table_post", text="hi")["isError"] is True
    client.post("/api/table/control", json={"action": "resume"})
    seats = client.get("/api/table").json()["table"]["seats"]
    assert [seat["stopped"] for seat in seats] == [True, False]  # the page shows whom to call back
    assert pair[0].post("hi")["delivered"] is True


def test_reading_in_vain_ends(client: TestClient, pair: tuple[Program, Program], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shared_table, "MAX_WAIT_SECONDS", 0.02)
    _open(client, *pair)
    pair[0].post("Anybody?")
    said = [pair[0].read(wait_seconds=1)["next"] for _ in range(8)]
    assert ["Nobody has written" in text for text in said] == [False] * 7 + [True]


def test_everything_can_be_read_again(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair)
    claude.post("one")
    gemini.read()
    assert gemini.read()["messages"] == []
    again = gemini.read(from_start=True)
    assert (_texts(again), again["topic"]) == (["one"], "Which database?")
    mine = claude.read(from_start=True)
    assert (_texts(mine), "Nothing new" in mine["next"]) == (["one"], True)


def test_who_may_sit(client: TestClient, pair: tuple[Program, Program]) -> None:
    assert pair[0].call("table_read")["isError"] is True  # no table yet
    outsider, other = Program(client, "codex"), Program(client, "script", "tools", "chat", "documents")
    _open(client)
    assert outsider.call("table_read")["isError"] is True
    assert other.call("table_read") == {"refused": 403}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "table_post", "arguments": {"text": "x"}}}
    owner = client.post("/mcp", json=body, headers={"X-App-Id": "claude"})
    assert owner.json()["result"]["isError"] is True  # with the full key anyone could call itself "claude"


@pytest.mark.parametrize("seats", [["claude", "claude"], ["claude", "nobody"], ["claude", "script"], []])
def test_seats_need_a_suitable_key(client: TestClient, pair: tuple[Program, Program], seats: list[str]) -> None:
    Program(client, "script", "tools", "chat")
    res = client.post("/api/table", json={"topic": "x", "seats": [{"name": name} for name in seats]})
    assert res.status_code in (400, 422)


def test_only_one_table(client: TestClient, pair: tuple[Program, Program]) -> None:
    _open(client)
    res = client.post("/api/table", json={"topic": "x", "seats": [{"name": "claude"}]})
    assert (res.status_code, res.json()["code"]) == (409, "already_open")


def test_personal_data_never_reach_the_others(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair, topic=f"Pay {IBAN}")
    claude.post(f"The account is {IBAN}")
    client.post("/api/table/messages", json={"text": f"I confirm {IBAN}"})
    assert IBAN not in json.dumps(gemini.read())
    assert IBAN not in client.get("/api/table").text


def test_the_page_downloads_only_what_changed(client: TestClient, pair: tuple[Program, Program]) -> None:
    version = _open(client, *pair)["version"]
    assert client.get(f"/api/table?version={version}").json() == {"ok": True, "unchanged": True}
    pair[0].post("new")
    assert client.get(f"/api/table?version={version}").json()["table"]["used"] == 1


def test_the_local_model_gives_its_opinion(
    client: TestClient, engine: FakeEngine, pair: tuple[Program, Program]
) -> None:
    claude, gemini = pair
    _open(client, *pair)
    claude.post("SQLite")
    engine.reply["choices"][0]["message"]["content"] = "<think>hmm</think>PostgreSQL"
    state = client.post("/api/table/local-reply", json={"model": "m"}).json()["table"]
    assert (state["messages"][-1]["kind"], state["messages"][-1]["text"]) == ("local", "PostgreSQL")
    assert "SQLite" in engine.sent[0]["messages"][1]["content"]
    assert _texts(gemini.read()) == ["SQLite", "PostgreSQL"]
    claude.post("Fine", done=True)
    gemini.post("Fine", done=True)
    after = client.post("/api/table/local-reply", json={"model": "m"}).json()["table"]
    assert after["status"] == "agreed"
    assert client.post("/api/table/messages", json={"text": "And the cost?"}).json()["table"]["status"] == "open"
    engine.status = 500
    assert client.post("/api/table/local-reply", json={"model": "m"}).status_code == 503


def test_a_program_that_has_not_read_this_table_cannot_write(client: TestClient, pair: tuple[Program, Program]) -> None:
    """It may still be answering the table that was closed a moment ago."""
    claude, gemini = pair
    _open(client, *pair)
    client.delete("/api/table")
    _open(client, gemini, topic="Another topic")
    assert claude.call("table_post", text="Late answer")["isError"] is True
    assert client.get("/api/table").json()["table"]["messages"] == []
    started = time.monotonic()
    assert claude.read(wait_seconds=20)["topic"] == "Another topic"
    assert time.monotonic() - started < 5, "the topic never waits: a program that gives up would miss the rules"
    assert claude.post("Now I know")["delivered"] is True


def test_half_a_character_does_not_block_the_table(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair)
    call = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"table_post","arguments":{"text":"cut \\ud83d"}}}'
    claude.client.post("/mcp", headers=claude.headers | {"Content-Type": "application/json"}, content=call)
    assert client.get("/api/table").status_code == 200
    assert len(gemini.read()["messages"]) == 1


def test_text_that_looks_like_a_file_is_masked_too(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair)
    claude.post(f"{'A' * 256}/{IBAN}/{'A' * 20}")
    claude.post(f"data:text/plain;base64,{IBAN}")
    assert IBAN not in json.dumps(gemini.read())


def test_first_answers_without_a_seat_that_never_arrives(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, _ = pair
    _open(client, claude, blind=True)
    assert claude.post("Mine", done=True)["status"] == "open"
    assert claude.call("table_post", text="More")["isError"] is True  # the messages left belong to who has not spoken
    assert client.get("/api/table").json()["table"]["revealed"] is False
    state = client.post("/api/table/control", json={"action": "reveal"}).json()["table"]
    assert state["revealed"] is True
    assert claude.post("More")["delivered"] is True


def test_as_many_messages_as_seats(client: TestClient, pair: tuple[Program, Program]) -> None:
    Program(client, "codex")
    seats = [{"name": name} for name in ("claude", "gemini", "codex")]
    res = client.post("/api/table", json={"topic": "x", "seats": seats, "max_messages": 2})
    assert (res.status_code, res.json()["code"]) == (400, "too_few_messages")


def test_what_the_assistants_are_told_to_do(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    codex = Program(client, "codex")
    _open(client, *pair, codex, approve=True, seats=[{"name": n} for n in ("claude", "gemini", "codex")])

    def forward(message: dict[str, Any], approved: bool = True) -> None:
        client.post(f"/api/table/messages/{message['id']}/decision", json={"approved": approved})

    forward(claude.post("No"), approved=False)
    assert claude.read()["next"].startswith("Answer")  # it was asked to write a different one
    forward(claude.post("Yes", done=True))
    forward(gemini.post("Yes", done=True))
    heard = claude.read()
    assert (heard["messages"][0]["done"], heard["next"][:11]) == (True, "Nothing new")  # it has finished: nobody calls it back
    forward(codex.post("But the cost?"))
    assert claude.read()["next"].startswith("Answer")


def test_the_last_one_to_write_reads_what_it_missed(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair)
    gemini.post("What about backups?")
    gemini.post("That is all", done=True)
    crossed = claude.post("My view", done=True)  # it had not seen the question: it cannot have finished
    assert (crossed["status"], crossed["unread"]) == ("open", 2)
    heard = claude.read()
    assert (_texts(heard)[0], heard["next"][:6]) == ("What about backups?", "Answer")

    client.delete("/api/table")
    _open(client, *pair, max_messages=2)
    gemini.post("One")
    last = claude.post("Two")
    assert (last["status"], "once more" in last["next"]) == ("limit", True)
    assert [seat["stopped"] for seat in client.get("/api/table").json()["table"]["seats"]] == [False, False]
    assert (_texts(claude.read()), claude.read()["next"][:9]) == (["One"], "The table")


def test_a_question_read_but_not_answered_still_calls(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair, approve=True)
    refused = claude.post("No")
    client.post(f"/api/table/messages/{refused['id']}/decision", json={"approved": False})
    client.post("/api/table/control", json={"action": "approve_off"})
    claude.post("First")
    gemini.post("Why?")
    assert claude.read()["next"].startswith("Answer")
    assert claude.read()["next"].startswith("Answer")
    again = claude.read(from_start=True)  # as a new chat does
    assert ([m.get("status") for m in again["messages"]], again["next"][:6]) == (["discarded", None, None], "Answer")
    assert "from_start" in claude.read()["new_here"]
    claude.post("Because")
    assert claude.read()["next"].startswith("Nothing new")


def test_two_windows_with_one_key(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, _ = pair
    _open(client, *pair)
    claude.post("Hello")
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(claude.call, "table_read", wait_seconds=20)
        time.sleep(0.2)
        claude.read()
        answer = first.result(timeout=5)
    assert (answer["isError"], "Do not call table_read again" in answer["content"][0]["text"]) == (True, True)


def test_nobody_listens_for_ever_while_the_owner_decides(
    client: TestClient, pair: tuple[Program, Program], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_table, "MAX_WAIT_SECONDS", 0.02)
    claude, gemini = pair
    _open(client, *pair, approve=True, max_messages=2)
    claude.post("one")
    claude.post("two")
    refused = claude.call("table_post", text="three")
    assert "Call table_read again" in refused["content"][0]["text"]  # as table_read says
    said = [gemini.read(wait_seconds=1)["next"][:7] for _ in range(9)]
    assert (said.count("Nobody "), said[-1]) == (1, "Nothing")  # called back by its user, it listens again
    client.post("/api/table/control", json={"action": "pause"})
    gemini.call("table_post", text="hi")
    assert client.get("/api/table").json()["table"]["seats"][1]["stopped"] is True


def test_a_seat_that_never_arrives_does_not_keep_the_table_open(
    client: TestClient, pair: tuple[Program, Program]
) -> None:
    claude, gemini = pair
    codex = Program(client, "codex")
    _open(client, *pair, seats=[{"name": n} for n in ("claude", "gemini", "codex")])
    claude.post("Yes", done=True)
    assert gemini.post("Yes", done=True)["status"] == "agreed"
    late = codex.read()  # it can still have its say
    assert (late["status"], len(late["messages"]), late["next"][:6]) == ("open", 2, "Answer")
    assert codex.post("Yes", done=True)["status"] == "agreed"


def test_one_assistant_alone_can_finish(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, _ = pair
    _open(client, claude, seats=[{"name": "claude"}], blind=True)
    assert claude.post("Done", done=True)["status"] == "agreed"


def test_messages_approved_out_of_order(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair, approve=True)
    sent = [gemini.post("Fine", done=True), claude.post("A point"), claude.post("That is all", done=True)]
    for message in (sent[0], sent[2], sent[1]):
        state = client.post(f"/api/table/messages/{message['id']}/decision", json={"approved": True}).json()["table"]
    assert [seat["done"] for seat in state["seats"]] == [True, False]  # gemini has a point to read, claude has finished


def test_a_new_table_is_never_taken_for_the_old_one(client: TestClient, pair: tuple[Program, Program]) -> None:
    version = _open(client)["version"]
    client.delete("/api/table")
    _open(client)
    assert "table" in client.get(f"/api/table?version={version}").json()


# --- Questions about the documents ---


def test_ask_documents_returns_the_answer_and_not_the_passages(client: TestClient, engine: FakeEngine) -> None:
    get_rag_manager().ingest(f"The fee is 300 euro. Secret plan Aurora. Account {IBAN}.", "fees.md")
    engine.reply["choices"][0]["message"]["content"] = f"300 euro, to {IBAN} [1]"
    program = Program(client, "claude", "tools:ask_documents")
    answer = program.call("ask_documents", question="How much is the fee?")
    assert "Aurora" in engine.sent[0]["messages"][1]["content"]
    assert "Aurora" not in json.dumps(answer)
    assert IBAN not in json.dumps(answer)
    found = answer["structuredContent"]
    assert found["answer"].startswith("300 euro")
    assert found["sources"] == [{"number": 1, "file": "fees.md", "page": 1, "line": 1}]
    assert program.call("rag_query", query="fee") == {"refused": 403}


def test_ask_documents_hides_the_data_from_the_local_model_too(client: TestClient, engine: FakeEngine) -> None:
    """Whoever asks could make the model write a value in a form that no filter recognizes."""
    get_rag_manager().ingest(f"Account {IBAN} of the supplier.", "bank.md")
    program = Program(client, "claude", "tools:ask_documents")
    program.call("ask_documents", question="Which account?")
    assert "Account" in json.dumps(engine.sent)
    assert IBAN not in json.dumps(engine.sent)

    engine.reply["choices"][0]["message"]["content"] = "x" * 3990 + f" {IBAN}"
    assert IBAN[:12] not in json.dumps(program.call("ask_documents", question="Which account?"))
    engine.status, engine.reply = 500, {"error": {"message": f"cannot read {IBAN}"}}
    refused = program.call("ask_documents", question="Which account?")
    assert refused["isError"] is True
    assert IBAN not in json.dumps(refused)


def test_ask_documents_without_documents_asks_nothing(client: TestClient, engine: FakeEngine) -> None:
    program = Program(client, "claude", "tools:ask_documents")
    found = program.call("ask_documents", question="How much?")["structuredContent"]
    assert (found["answer"], found["search_status"]) == (None, "no_documents")
    assert engine.sent == []


# --- Keys that always filter ---


@pytest.mark.parametrize("header", [{}, {"X-Prompt-Firewall": "off"}, {"X-Prompt-Firewall": "on"}])
def test_a_key_that_always_filters(client: TestClient, header: dict[str, str]) -> None:
    get_rag_manager().ingest(f"Account {IBAN}", "bank.md")
    program = Program(client, "claude", "tools", "documents", always_filter=True)
    program.headers |= header
    assert IBAN not in json.dumps(program.call("rag_query", query="account"))
    free = Program(client, "script", "tools", "documents")
    assert IBAN in json.dumps(free.call("rag_query", query="account"))


def test_the_last_message_can_still_be_approved(client: TestClient, pair: tuple[Program, Program]) -> None:
    claude, gemini = pair
    _open(client, *pair, approve=True, max_messages=2)
    first = claude.post("One")
    client.post(f"/api/table/messages/{first['id']}/decision", json={"approved": True})
    last = gemini.post("Two")
    assert last["status"] == "open", "the others must go on listening until the owner decides"
    assert claude.call("table_post", text="Three")["isError"]
    client.post(f"/api/table/messages/{last['id']}/decision", json={"approved": True})
    heard = claude.read()
    assert ([m["text"] for m in heard["messages"]], heard["status"]) == (["Two"], "limit")


def test_a_key_that_always_filters_does_not_learn_the_account_name(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "Mario Rossi"
    (home / "models").mkdir(parents=True)
    (home / "models" / "small.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("LOCAL_LLM_MODELS_DIR", str(home / "models"))
    seen = json.dumps(Program(client, "claude", "tools", always_filter=True).call("model_inventory"))
    assert "small.gguf" in seen
    assert "Mario Rossi" not in seen
    assert "Mario Rossi" in json.dumps(Program(client, "script", "tools").call("model_inventory"))


def test_refusals_do_not_show_the_account_name(client: TestClient) -> None:
    program = Program(client, "claude", "tools:code_audit", always_filter=True)
    refused = program.call("code_audit", target_path="~")
    assert refused["isError"] is True
    assert Path.home().name not in json.dumps(refused)


def test_several_requests_on_a_database_of_an_earlier_version() -> None:
    access_keys.create_key("old", ["chat"])
    with sqlite3.connect(access_keys.database_path()) as db:
        db.execute("ALTER TABLE access_keys DROP COLUMN always_filter")
    db.close()
    with ThreadPoolExecutor(8) as pool:
        assert all(len(keys) == 1 for keys in pool.map(lambda _: access_keys.list_keys(), range(32)))


def test_keys_of_an_earlier_version_still_work(tmp_path: Any) -> None:
    access_keys.create_key("old", ["chat"])
    path = access_keys.database_path()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE access_keys DROP COLUMN always_filter")
    db.close()
    assert [(key.name, key.always_filter) for key in access_keys.list_keys()] == [("old", False)]
    access_keys.create_key("new", ["chat"], always_filter=True)
    assert [key.always_filter for key in access_keys.list_keys()] == [True, False]


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_a_client_that_looks_for_a_stream_is_told_there_is_none(client: TestClient, method: str) -> None:
    res = client.request(method, "/mcp", headers=Program(client, "claude").headers)
    assert (res.status_code, res.headers["allow"]) == (405, "POST")


@pytest.mark.parametrize("home", ["C:\\Users\\Example", "/home/example"])
def test_the_home_folder_is_hidden_however_it_is_written(monkeypatch: pytest.MonkeyPatch, home: str) -> None:
    from workspaces.local_llm_core.routes import mcp

    monkeypatch.setattr(mcp.pathlib.Path, "home", lambda: home)
    forms = [home, home.replace("\\", "/"), home.replace("\\", "\\\\"), home.replace("\\", "/", 1)]
    assert mcp._without_home([f"open '{form}/a.txt'" for form in forms]) == ["open '~/a.txt'"] * 4
    assert mcp._without_home(home + "-other") == home + "-other"
