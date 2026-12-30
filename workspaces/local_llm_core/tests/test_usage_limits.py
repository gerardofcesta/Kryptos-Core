"""Usage limits: none unless the user sets one, per-request limits do not stick, and the ledger can be cleared."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.config import load_settings
from workspaces.local_llm_core.services.ledger import BudgetExceededError, CostTokenLedger, get_cost_ledger
from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body

CHAT = "/v1/chat/completions"


@pytest.mark.parametrize("value", [None, "0", "-5", "many"])
def test_no_limit_unless_the_user_sets_one(value: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GATEWAY_MAX_TOKENS_PER_WORKFLOW", "GATEWAY_MAX_COST_USD_PER_WORKFLOW"):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    settings = load_settings()
    assert settings.default_max_tokens_per_workflow == 0
    assert settings.default_max_cost_usd_per_workflow == 0.0


def test_unlimited_workflow_is_never_refused() -> None:
    ledger = CostTokenLedger(default_max_tokens=0, default_max_cost_usd=0.0)
    entry = ledger.record_usage("a", "w", model_alias="local-heavy", prompt_tokens=50_000_000, completion_tokens=50_000_000)
    ledger.check_budget("a", "w")
    assert entry["budget"] == {
        "max_tokens": 0,
        "max_cost_usd": 0.0,
        "remaining_tokens": None,
        "remaining_cost_usd": None,
        "exceeded": False,
    }


def test_limits_chosen_by_the_user_are_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATEWAY_MAX_TOKENS_PER_WORKFLOW", "100")
    ledger = CostTokenLedger(default_max_tokens=load_settings().default_max_tokens_per_workflow, default_max_cost_usd=0.0)
    ledger.record_usage("a", "w", model_alias="m", prompt_tokens=100, completion_tokens=0)
    with pytest.raises(BudgetExceededError):
        ledger.check_budget("a", "w")


def test_request_limit_applies_to_that_request_only(client: TestClient, engine: FakeEngine) -> None:
    assert client.post(CHAT, json=chat_body()).status_code == 200  # 10 tokens
    refused = client.post(CHAT, json=chat_body(), headers={"X-Budget-Max-Tokens": "5"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "budget_exceeded")
    assert "Retry-After" not in refused.headers  # Waiting does not help: only a higher limit or a reset does.
    assert client.post(CHAT, json=chat_body()).status_code == 200
    assert client.get("/api/ledger").json()["workflows"][0]["budget"]["exceeded"] is False


def test_ledger_can_be_cleared(client: TestClient) -> None:
    ledger = get_cost_ledger()
    for app, flow in (("a", "1"), ("a", "2"), ("b", "1")):
        ledger.record_usage(app, flow, model_alias="m", prompt_tokens=1, completion_tokens=0)
    left = client.delete("/api/ledger", params={"app_id": "a", "workflow_id": "1"}).json()
    assert [(e["app_id"], e["workflow_id"]) for e in left["workflows"]] == [("a", "2"), ("b", "1")]
    assert [e["app_id"] for e in client.delete("/api/ledger", params={"app_id": "a"}).json()["workflows"]] == ["b"]
    assert client.delete("/api/ledger").json()["workflows"] == []


@pytest.mark.parametrize(("headers", "status"), [({"X-Kryptos-Token": ""}, 401), ({"Origin": "http://evil.example"}, 403)])
def test_clearing_needs_the_key_and_the_right_origin(client: TestClient, headers: dict[str, str], status: int) -> None:
    get_cost_ledger().record_usage("a", "1", model_alias="m", prompt_tokens=1, completion_tokens=0)
    assert client.delete("/api/ledger", headers=headers).status_code == status
    assert len(client.get("/api/ledger").json()["workflows"]) == 1


def test_long_names_can_be_looked_up(client: TestClient) -> None:
    name = "x" * 200
    get_cost_ledger().record_usage(name, None, model_alias="m", prompt_tokens=1, completion_tokens=0)
    assert len(client.get("/api/ledger", params={"app_id": name}).json()["workflows"]) == 1
