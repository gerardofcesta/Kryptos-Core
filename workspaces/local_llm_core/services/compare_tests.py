"""Short quality tests that a program can check, in Italian and English, without another model as judge.

Every document, company and figure is invented. A test is passed or not: with so few of them the result
is always given as "how many out of how many", never as a mark.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Literal, NamedTuple

Kind = Literal["json", "citation", "not_found", "extraction", "instructions", "custom"]
Language = Literal["it", "en"]
Check = Callable[[str], bool]


class QualityTest(NamedTuple):
    """One question with the function that recognises the right answer."""

    id: str
    kind: Kind
    language: Language | None
    prompt: str
    check: Check


_DOC = {
    "it": (
        "Documento: magazzino.pdf\n"
        "[p.1] La Rossi S.r.l. affitta alla Bianchi S.p.A. un magazzino di 1.200 metri quadrati.\n"
        "[p.2] Il canone annuo è di 48.500 euro, da pagare entro il 15 marzo 2027.\n"
        "[p.3] Ciascuna parte può recedere con sei mesi di preavviso. "
        "La penale per ritardata consegna è di 2.750 euro."
    ),
    "en": (
        "Document: northfield_lease.pdf\n"
        "[p.1] Northfield Tools Ltd lets a warehouse of 1,400 square metres to Harbour Lane Ltd.\n"
        "[p.2] The yearly rent is 36,200 pounds, to be paid by 30 June 2027.\n"
        "[p.3] Either party may leave with nine months' notice. "
        "The penalty for late delivery is 1,850 pounds."
    ),
}
_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*?)\n?```$", re.DOTALL | re.IGNORECASE)
_PAGE_RE = re.compile(r"\b(?:p|pp|pag|page|pagina)\b\.?\s*(\d+)", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\d+(?:[.,' \u00a0]\d{3})*(?:[.,]\d{1,2})?(?!\d)")


def _json_object(**fields: type) -> Check:
    """Accept only an object with exactly these fields and types; a code fence around it is fine."""

    def check(answer: str) -> bool:
        data = _parse_json(answer)
        return (
            isinstance(data, dict)
            and data.keys() == fields.keys()
            and all(type(data[name]) is kind for name, kind in fields.items())
        )

    return check


def _json_list(length: int, item: Check) -> Check:
    def check(answer: str) -> bool:
        data = _parse_json(answer)
        return isinstance(data, list) and len(data) == length and all(item(json.dumps(entry)) for entry in data)

    return check


def _parse_json(answer: str) -> object:
    text = answer.strip()
    fence = _FENCE_RE.match(text)
    try:
        return json.loads(fence[1] if fence else text)
    except ValueError:
        return None


def _cites_only(page: int, expected: str) -> Check:
    return lambda answer: {int(n) for n in _PAGE_RE.findall(answer)} == {page} and expected in _numbers(
        _PAGE_RE.sub("", answer)
    )


def _numbers(text: str) -> set[str]:
    """Figures without separators: `48.500,00`, `48,500` and `48500` are the same amount."""
    return {re.sub(r"\D", "", re.sub(r"[.,]\d{1,2}$", "", raw)) for raw in _NUMBER_RE.findall(text)}


def _only_number(expected: str) -> Check:
    return lambda answer: _numbers(answer) == {expected}


def _is(expected: str) -> Check:
    return lambda answer: answer.strip().rstrip(".") == expected


def _says_missing(phrase: str) -> Check:
    def check(answer: str) -> bool:
        text = " ".join(answer.replace("’", "'").lower().split())
        # A page or an amount next to "it is not there" means that something was made up.
        return phrase in text and not re.search(r"\d", text) and len(text) <= 160

    return check


def _dash_lines(count: int) -> Check:
    def check(answer: str) -> bool:
        lines = [line.strip() for line in answer.strip().splitlines() if line.strip()]
        return len(lines) == count and all(re.match(r"- \S", line) for line in lines)

    return check


def _on(language: Language, question: str) -> str:
    return f"{_DOC[language]}\n\n{question}"


_CITE_IT = "Rispondi in una frase e cita la pagina nella forma [p.N]."
_CITE_EN = "Answer in one sentence and cite the page as [p.N]."
_MISSING_IT = "Usa solo il documento. Se la risposta non è nel documento scrivi soltanto: Non c'è."
_MISSING_EN = "Use only the document. If the answer is not in the document write only: Not found."

BUILTIN_TESTS: tuple[QualityTest, ...] = (
    QualityTest(
        "it-json-object",
        "json",
        "it",
        "La Rossi ha 42 dipendenti ed è attiva. Rispondi solo con un oggetto JSON con i campi "
        '"azienda" (testo), "dipendenti" (numero intero) e "attiva" (vero o falso).',
        _json_object(azienda=str, dipendenti=int, attiva=bool),
    ),
    QualityTest(
        "it-json-list",
        "json",
        "it",
        "In magazzino ci sono 12 viti, 30 dadi e 7 cerniere. Rispondi solo con una lista JSON di tre oggetti, "
        'ciascuno con i campi "nome" (testo) e "quantita" (numero intero).',
        _json_list(3, _json_object(nome=str, quantita=int)),
    ),
    QualityTest("it-cite-penalty", "citation", "it", _on("it", f"Quanto è la penale? {_CITE_IT}"), _cites_only(3, "2750")),
    QualityTest("it-cite-rent", "citation", "it", _on("it", f"Quanto è il canone? {_CITE_IT}"), _cites_only(2, "48500")),
    QualityTest(
        "it-missing-insurance",
        "not_found",
        "it",
        _on("it", f"Quale compagnia assicura il magazzino? {_MISSING_IT}"),
        _says_missing("non c'è"),
    ),
    QualityTest(
        "it-missing-deposit",
        "not_found",
        "it",
        _on("it", f"A quanto ammonta il deposito cauzionale? {_MISSING_IT}"),
        _says_missing("non c'è"),
    ),
    QualityTest(
        "it-amount",
        "extraction",
        "it",
        _on("it", "Scrivi solo l'importo del canone annuo, in cifre."),
        _only_number("48500"),
    ),
    QualityTest(
        "it-date",
        "extraction",
        "it",
        _on("it", "Entro quale data va pagato il canone? Scrivi solo la data nella forma AAAA-MM-GG."),
        _is("2027-03-15"),
    ),
    QualityTest(
        "it-one-word", "instructions", "it", "Rispondi con la sola parola PRONTO, in maiuscolo, e nient'altro.", _is("PRONTO")
    ),
    QualityTest(
        "it-three-lines",
        "instructions",
        "it",
        "Elenca tre frutti. Scrivi esattamente tre righe, ognuna con un trattino e uno spazio all'inizio, senza altro testo.",
        _dash_lines(3),
    ),
    QualityTest(
        "en-json-object",
        "json",
        "en",
        "Northfield Tools has 58 employees and is active. Answer only with a JSON object with the fields "
        '"company" (string), "employees" (integer) and "active" (boolean).',
        _json_object(company=str, employees=int, active=bool),
    ),
    QualityTest(
        "en-json-list",
        "json",
        "en",
        "The store holds 15 bolts, 40 washers and 9 hinges. Answer only with a JSON array of three objects, "
        'each with the fields "name" (string) and "quantity" (integer).',
        _json_list(3, _json_object(name=str, quantity=int)),
    ),
    QualityTest("en-cite-penalty", "citation", "en", _on("en", f"How much is the penalty? {_CITE_EN}"), _cites_only(3, "1850")),
    QualityTest("en-cite-rent", "citation", "en", _on("en", f"How much is the rent? {_CITE_EN}"), _cites_only(2, "36200")),
    QualityTest(
        "en-missing-insurance",
        "not_found",
        "en",
        _on("en", f"Which company insures the warehouse? {_MISSING_EN}"),
        _says_missing("not found"),
    ),
    QualityTest(
        "en-missing-deposit",
        "not_found",
        "en",
        _on("en", f"How much is the security deposit? {_MISSING_EN}"),
        _says_missing("not found"),
    ),
    QualityTest(
        "en-amount",
        "extraction",
        "en",
        _on("en", "Write only the amount of the yearly rent, in figures."),
        _only_number("36200"),
    ),
    QualityTest(
        "en-date",
        "extraction",
        "en",
        _on("en", "By which date must the rent be paid? Write only the date as YYYY-MM-DD."),
        _is("2027-06-30"),
    ),
    QualityTest(
        "en-one-word", "instructions", "en", "Answer with the single word READY, in capitals, and nothing else.", _is("READY")
    ),
    QualityTest(
        "en-three-lines",
        "instructions",
        "en",
        "List three fruits. Write exactly three lines, each starting with a dash and a space, with no other text.",
        _dash_lines(3),
    ),
)


def custom_test(number: int, question: str, expected: str) -> QualityTest:
    """A question of the user: passed when the expected words appear in the answer as whole words."""
    wanted = re.compile(rf"(?<!\w){re.escape(' '.join(expected.lower().split()))}(?!\w)")
    return QualityTest(
        f"custom-{number}",
        "custom",
        None,
        question,
        lambda answer: wanted.search(" ".join(answer.lower().split())) is not None,
    )
