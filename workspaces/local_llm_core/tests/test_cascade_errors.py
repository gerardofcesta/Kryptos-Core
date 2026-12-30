"""`auto` reports what the engine really answered, even when the last step needs an engine that is off."""

from __future__ import annotations

from fastapi.testclient import TestClient

from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body


def test_engine_error_is_not_hidden_by_the_tier_switch(client: TestClient, engine: FakeEngine) -> None:
    engine.status, engine.reply = 500, {"error": {"message": "out of memory"}}
    res = client.post("/v1/chat/completions", json=chat_body(model="auto"), headers={"X-Prompt-Firewall": "true"})
    assert res.status_code == 500
    assert res.json()["error"]["message"] == "out of memory"
    assert res.headers["X-Cascade-Heavy-Blocked"] == "tier_switch_not_allowed"
    assert res.headers["X-Prompt-Firewall"] == "active"
