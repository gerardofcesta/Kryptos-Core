"""Splitting a document: bounded passages, right places, no secret cut in two."""

from __future__ import annotations

import pytest

from workspaces.local_llm_core.prompt_firewall import redact_text
from workspaces.local_llm_core.rag.chunks import MAX_PASSAGE_CHARS, Passage, join_passages, split_document
from workspaces.local_llm_core.rag.documents import DocumentError, DocumentLimits, ExtractedDocument

LIMITS = DocumentLimits.from_env()


def split(text: str, *, by_line: bool, words: int = 50) -> list[Passage]:
    document = ExtractedDocument(method="test", pages=[text], by_line=by_line)
    return split_document(document, target_words=words, overlap_words=10, limits=LIMITS)


@pytest.mark.parametrize("by_line", [True, False])
@pytest.mark.parametrize("text", ["x" * 1_600_000, "word " * 300_000, "数据" * 200_000, "a\n" * 100_000])
def test_no_passage_is_longer_than_the_ceiling(text: str, by_line: bool) -> None:
    passages = split(text, by_line=by_line)
    assert max(len(p.text) for p in passages) <= 500
    assert join_passages(passages).split() == text.split()


def test_line_numbers_match_the_file() -> None:
    lines = [f"line {n} has a few words" if n % 7 else "" for n in range(1, 400)]
    lines[200] = "long " * 500
    for passage in split("\n".join(lines), by_line=True):
        assert passage.line_start is not None and passage.line_end is not None
        assert passage.text.split("\n")[0].strip() in lines[passage.line_start - 1]
        assert passage.text.split("\n")[-1].strip() in lines[passage.line_end - 1]


def test_page_text_can_be_rebuilt() -> None:
    text = "\n".join(f"Row {n}: some value\twith tabs" for n in range(500))
    assert join_passages(split(text, by_line=False)) == text
    assert join_passages(split(text, by_line=True)) == text


SECRETS = {
    "iban": "IT60 X054 2811 1010 0000 0123 456",
    "key": "-----BEGIN " "PRIVATE KEY-----\n" + "\n".join("Q" * 64 for _ in range(50)) + "\n-----END PRIVATE KEY-----",
    "email": "mario.rossi@example.com",
}


@pytest.mark.parametrize("by_line", [True, False])
@pytest.mark.parametrize("name", SECRETS)
def test_no_passage_starts_or_ends_inside_a_secret(name: str, by_line: bool) -> None:
    secret = SECRETS[name]
    fragments = ["Q" * 64] if name == "key" else [secret, *(secret.split() if " " in secret else [])]
    for shift in range(0, 90, 3):
        separator = "\n" if by_line else " "
        text = separator.join(["filler"] * shift + [secret] + ["filler"] * 90)
        for passage in split(text, by_line=by_line):
            masked = redact_text(passage.text)[0]
            assert not [f for f in fragments if len(f) > 3 and f in masked], (shift, masked)


def test_long_line_with_secrets_is_cut_between_them() -> None:
    text = ",".join(f'"user{n}@example.com"' for n in range(5000))
    for passage in split(text, by_line=True):
        assert "example" not in redact_text(passage.text)[0]


def test_secret_longer_than_every_ceiling_does_not_stop_the_reading() -> None:
    text = "-----BEGIN " "PRIVATE KEY-----\n" + "Q" * 60_000 + "\n-----END PRIVATE KEY-----"
    assert max(len(p.text) for p in split(text, by_line=True)) <= MAX_PASSAGE_CHARS


def test_too_many_passages_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KRYPTOS_RAG_MAX_CHUNKS", "3")
    document = ExtractedDocument(method="test", pages=["word " * 1000])
    with pytest.raises(DocumentError) as caught:
        split_document(document, target_words=50, overlap_words=10, limits=DocumentLimits.from_env())
    assert (caught.value.code, caught.value.http_status) == ("too_many_chunks", 413)
