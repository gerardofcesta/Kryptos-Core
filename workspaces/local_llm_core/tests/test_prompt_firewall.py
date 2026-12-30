"""What the prompt firewall recognizes, what it leaves alone, and which parts of a request it covers."""

from __future__ import annotations

import base64
import json
import random
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.prompt_firewall import (
    is_prompt_firewall_enabled,
    redact_structure,
    redact_text,
)
from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body

IBAN = "IT60X0542811101000000123456"
FISCAL_CODE = "RSSMRA80A01H501U"
EMAIL = "mario.rossi@example.com"
TOKEN = "sk-" + "a1B2" * 8
ON = {"X-Prompt-Firewall": "true"}


@pytest.mark.parametrize(
    "written",
    [
        "IT60X05428\n11101000000123456",
        "IT60 X054 2811 1010\r\n0000 0123 456",
        "IT60  X054  2811  1010  0000  0123  456",
        "IT60.X054.2811.1010.0000.0123.456",
        "IT60X0542811101000000123457",  # wrong check digits, but written as an IBAN
        "GB29 NWBK 6016 1331 9268 19",
        "MT84MALT011000012345MTLCAST001S",
    ],
)
def test_iban_forms(written: str) -> None:
    assert redact_text(f"pay {written}, thanks")[0] == "pay [REDACTED:IBAN], thanks"


@pytest.mark.parametrize("prefix", ["IBAN", "iban", "IBAN_", "conto_"])
def test_iban_attached_to_a_label(prefix: str) -> None:
    assert redact_text(f"{prefix}{IBAN}")[0] == f"{prefix}[REDACTED:IBAN]"


def test_text_after_an_iban_is_kept() -> None:
    assert redact_text(f"{IBAN} GRAZIE MILLE 2024")[0] == "[REDACTED:IBAN] GRAZIE MILLE 2024"


@pytest.mark.parametrize(
    "text",
    [
        "CE20 CALENDARIO DELLE LEZIONI 2024",
        "EN10 2041 MELE ROSSE MATURE 3 PEZZI",
        "DE10 CALENDARIO DELLE LEZIONI 2024",
        "within it60 days from the date of this agreement",
        "lodash@4.17.21 and user@localhost",
        "RSS feed MRA 80 pages",
    ],
)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert redact_text(text) == (text, dict.fromkeys(("private_key", "api_token", "iban", "codice_fiscale", "email"), 0))


@pytest.mark.parametrize(
    ("written", "kind"),
    [
        ("RSS MRA 80A01 H501U", "CODICE_FISCALE"),
        ("rssmra80a01h501u", "CODICE_FISCALE"),
        (f"cf_{FISCAL_CODE}", "CODICE_FISCALE"),
        ("josé.muñoz@example.com", "EMAIL"),
        ("a+b_c%d@mail.example.co.uk", "EMAIL"),
        ("sk_live_" + "a1B2" * 6, "API_TOKEN"),
        ("AIza" + "a1B2_" * 7, "API_TOKEN"),
        ("hf_" + "a1B2" * 9, "API_TOKEN"),
        ("kryptos_" + "a1-B_" * 8 + "a1B", "API_TOKEN"),
        ("glpat-" + "a1B2" * 5, "API_TOKEN"),
        ("eyJ" + "a1B2" * 5 + ".eyJ" + "a1B2" * 9 + "." + "a1-B_" * 9, "API_TOKEN"),
        ("-----BEGIN " + "PRIVATE KEY-----\n" + "MIIE" * 16 + "\n" + "abCD" * 16, "PRIVATE_KEY"),
    ],
)
def test_other_kinds(written: str, kind: str) -> None:
    masked, counts = redact_text(f"see {written} here")
    assert masked.removeprefix("see ").removeprefix("cf_") == f"[REDACTED:{kind}] here"
    assert counts[kind.lower()] == 1


@pytest.mark.parametrize(
    "unit",
    ["a.", "a@", "a@1.", "-----BEGIN " + "PRIVATE KEY-----", "eyJ-", "eyJaaaaaaaaaaaa.", "IT60 ", "sk-", "RSS MRA ", "IT60          ", "é."],
)
def test_time_grows_with_the_length_not_with_its_square(unit: str) -> None:
    def seconds(size: int) -> float:
        text = unit * (size // len(unit))
        runs = []
        for _ in range(3):
            start = time.perf_counter()
            redact_text(text)
            runs.append(time.perf_counter() - start)
        return min(runs)

    small, large = seconds(20_000), seconds(160_000)
    assert large < 30 * max(small, 0.001)  # 8 times the text: about 8 times the time, not 64.


def test_images_are_left_alone() -> None:
    noise = random.Random(7)
    for _ in range(20):
        data = base64.b64encode(noise.randbytes(300_000)).decode()
        body = [{"url": f"data:image/png;base64,{data}"}, {"images": [data]}]
        assert redact_structure(body)[0] == body


def test_text_in_a_data_url_is_not_a_way_around() -> None:
    assert IBAN not in redact_text(f"data:text/plain,{IBAN}")[0]
    assert IBAN not in redact_structure(f"data:image/png;name={IBAN};base64,AAAA")[0]
    assert redact_structure({"images": [IBAN]})[0] == {"images": ["[REDACTED:IBAN]"]}


def test_a_long_column_of_values_is_not_mistaken_for_a_file() -> None:
    assert IBAN not in redact_text("\n".join([IBAN] * 20))[0]


def test_names_of_fields_are_covered_and_none_is_lost() -> None:
    body = {"other@example.com": 1, EMAIL: 2}
    masked, counts = redact_structure(body)
    assert sorted(masked.values()) == [1, 2]
    assert "example.com" not in json.dumps(masked)
    assert counts["email"] == 2


@pytest.mark.parametrize(
    ("env", "header", "active"),
    [
        (None, None, False),
        (None, "true", True),
        (None, "maybe", False),
        ("0", None, False),
        ("off", None, False),
        ("1", None, True),
        ("sì", None, True),
        ("1", "", True),
        ("1", "maybe", True),
        ("1", "enabled", True),
        ("1", "false", False),
        ("1", " OFF ", False),
        ("1", "0", False),
        ("1", "no", False),
    ],
)
def test_switch(env: str | None, header: str | None, active: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCAL_LLM_PROMPT_FIREWALL", raising=False)
    monkeypatch.delenv("KRYPTOS_PROMPT_FIREWALL", raising=False)
    if env is not None:
        monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", env)
    assert is_prompt_firewall_enabled(header) is active


SECRETS = f"{IBAN} {FISCAL_CODE} {EMAIL} {TOKEN}"


def _assert_clean(sent: Any) -> None:
    text = json.dumps(sent, ensure_ascii=False)
    for value in SECRETS.split():
        assert value not in text


def test_every_part_of_a_chat_request_is_covered(client: TestClient, engine: FakeEngine) -> None:
    schema = {"type": "object", "properties": {EMAIL: {"enum": [SECRETS]}}}
    call = {"id": "1", "type": "function", "function": {"name": "f", "arguments": json.dumps({"to": SECRETS})}}
    body = {
        "model": "m",
        "messages": [
            {"role": "system", "content": SECRETS},
            {"role": "user", "name": EMAIL, "content": [{"type": "text", "text": SECRETS}]},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "1", "content": json.dumps({"iban": IBAN})},
        ],
        "tools": [{"type": "function", "function": {"name": "f", "description": SECRETS, "parameters": schema}}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "s", "schema": schema}},
        "stop": [IBAN],
        "user": EMAIL,
        "metadata": {"note": SECRETS},
    }
    for stream in (False, True):
        res = client.post("/v1/chat/completions", json={**body, "stream": stream}, headers=ON)
        assert res.status_code == 200
        assert int(res.headers["X-Prompt-Firewall-Redactions"]) > 20
        _assert_clean(engine.sent[-1])


def test_every_part_of_an_embeddings_request_is_covered(client: TestClient, engine: FakeEngine) -> None:
    res = client.post("/v1/embeddings", json={"model": "nomic-embed-text", "input": [SECRETS], "user": EMAIL}, headers=ON)
    assert res.status_code == 200
    _assert_clean(engine.sent[-1])


def test_the_model_name_is_not_changed(client: TestClient, engine: FakeEngine) -> None:
    client.post("/v1/chat/completions", json=chat_body(model="team@example.com/model"), headers=ON)
    assert engine.sent[-1]["model"] == "team@example.com/model"
