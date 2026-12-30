"""Word search: inflected forms, accents, numbers and other alphabets."""

from __future__ import annotations

import pytest

from workspaces.local_llm_core.rag.search import tokenize
from workspaces.local_llm_core.rag.stemming import stem_english, stem_italian
from workspaces.local_llm_core.rag.store import GhostRagStore


@pytest.mark.parametrize(
    ("words", "root"),
    [
        ("abbandonata abbandonate abbandonati abbandonato abbandonerà", "abbandon"),
        ("pronto pronta pronti", "pront"),
        ("propaga propagare propagato", "propag"),
        ("pronuncia pronunciamento", "pronunc"),
        ("attività attivo attivi", "attiv"),
        ("consegna consegne consegnare consegnato", "consegn"),
        ("nazionale", "nazional"),
        ("vendendolo", "vend"),
        ("esistenza", "esistent"),
        ("obbligazione obbligazioni", "obblig"),
        ("chiaramente", "chiar"),
        ("luoghi luogo", "luog"),
    ],
)
def test_italian_roots(words: str, root: str) -> None:
    assert {stem_italian(word) for word in words.split()} == {root}


@pytest.mark.parametrize(
    ("words", "root"),
    [
        ("consign consigned consigning consignment", "consign"),
        ("consist consisted consistency consistent consistently consisting consists", "consist"),
        ("consolation consolations", "consol"),
        ("conspicuous conspicuously", "conspicu"),
        ("conspiracy conspiracies", "conspiraci"),
        ("generously generous", "generous"),
        ("general generally", "general"),
        ("communication communications", "communic"),
        ("happy", "happi"),
        ("relational", "relat"),
        ("hopping hopped hop", "hop"),
        ("hoping hoped hope", "hope"),
        ("ties", "tie"),
        ("cries cry", "cri"),
        ("agreed", "agre"),
        ("knightly knights knight", "knight"),
        ("gas", "gas"),
        ("dying", "die"),
        ("proceed proceeds", "proceed"),
        ("rational", "ration"),
        ("controlling controlled", "control"),
    ],
)
def test_english_roots(words: str, root: str) -> None:
    assert {stem_english(word) for word in words.split()} == {root}


@pytest.mark.parametrize(
    ("text", "question"),
    [
        ("I documenti sono stati firmati", "chi firma il documento?"),
        ("The payments were delayed", "is there a payment delay"),
        ("La qualità dell'attività", "QUALITA attivita"),
        ("Ricavi: 1.250.000,00 euro", "1250000"),
        ("Revenue 1,250,000", "1.250.000"),
        ("Договор подписан в Москве", "договор"),
        ("Η σύμβαση υπογράφηκε", "συμβαση"),
        ("合同于三月签署", "合同签署"),
        ("契約は三月に締結された", "契約"),
        ("अनुबंध पर हस्ताक्षर किए गए", "हस्ताक्षर"),
        ("تم توقيع العقد", "العقد"),
        ("สัญญาลงนามแล้ว", "ลงนาม"),
        ("Straße 5", "strasse"),
        ("ﬁnal oﬀer", "final offer"),
        ("codice AB_12-x7", "AB_12"),
    ],
)
def test_questions_find_the_passage(text: str, question: str) -> None:
    store = GhostRagStore()
    store.ingest(b"nothing to do with it", "other.md")
    store.ingest(text.encode(), "right.md")
    assert [hit.source_file for hit in store.query(question)] == ["right.md"]


def test_function_words_alone_find_nothing() -> None:
    store = GhostRagStore()
    store.ingest("Il documento è di durata annuale and it is renewed".encode(), "a.md")
    for question in ("che cosa è?", "what is it?", "di chi sono i topi?"):
        assert store.search(question).status == "no_match", question


def test_hindi_words_are_not_split_at_vowel_signs() -> None:
    assert tokenize("हिन्दी") == ["हिन्दी"]
