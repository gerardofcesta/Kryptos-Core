"""
Measure how often the document search finds the right passage, on invented documents with known answers.

    python scripts/evaluate_retrieval.py              word search only, no engine needed
    python scripts/evaluate_retrieval.py --semantic   also by meaning, with the embedding model of your local engine

DEVELOPMENT questions were known while the search was being written, so they flatter it. HELD_OUT questions were
written after the search was finished and must not be used to tune it: when they are, move them to the first list and
write new ones.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import pathlib
import random
import sys
import zipfile
from collections import defaultdict
from typing import NamedTuple
from xml.sax.saxutils import escape

import pymupdf

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from workspaces.local_llm_core.rag.store import RagQueryHit, RagStoreManager

CONTRACT, MANUAL, HR = "accordo_alfa.pdf", "manuale_reparto.docx", "hr_policy.pdf"
MINUTES, PRICES, PLANTS = "verbale.txt", "listino.csv", "impianti.pdf"
LEASE, INCIDENT = "affitto_ufficio.docx", "incident_report.pdf"


class Question(NamedTuple):
    kind: str
    text: str
    file: str
    expected: str
    place: int
    """Page of a PDF, line of a text file, 0 for Word files, which have no fixed pages."""


FILLER_IT = (
    "Le parti si impegnano a collaborare in buona fede per tutta la durata del rapporto.",
    "Ogni comunicazione deve avvenire in forma scritta agli indirizzi indicati in premessa.",
    "Il presente documento annulla e sostituisce ogni accordo precedente sullo stesso oggetto.",
    "Eventuali modifiche sono valide solo se approvate per iscritto da entrambe le parti.",
    "La documentazione tecnica resta a disposizione presso la sede operativa.",
    "Il responsabile di progetto coordina le attività e riferisce alla direzione ogni mese.",
    "Le attività sono svolte nel rispetto delle norme vigenti e delle procedure interne.",
    "I dati raccolti sono conservati per il tempo necessario e poi eliminati.",
    "Il fornitore garantisce personale qualificato e strumenti adeguati.",
    "Resta inteso che nessuna rinuncia si presume in assenza di una dichiarazione espressa.",
)
FILLER_EN = (
    "The parties shall cooperate in good faith for the whole duration of the agreement.",
    "All notices must be sent in writing to the addresses listed in the preamble.",
    "This document supersedes any previous agreement on the same subject.",
    "Any amendment is valid only if approved in writing by both parties.",
    "The technical documentation is available at the main office.",
    "The project lead coordinates the activities and reports to management every month.",
    "Activities are carried out in line with current rules and internal procedures.",
    "Collected data are kept for as long as needed and then deleted.",
)
CONTRACT_PAGES = (
    "Il canone annuo di manutenzione dei server è pari a 18.450 euro oltre imposta.",
    "La consegna dei macchinari avviene entro 45 giorni dalla firma dell'ordine.",
    "In caso di ritardo si applica una penale dello 0,7 per cento per ogni settimana.",
    "Il recesso anticipato richiede un preavviso di 90 giorni con raccomandata.",
    "Il foro competente per le controversie è quello di Forlì.",
    "La garanzia sui pezzi di ricambio dura 30 mesi dal collaudo.",
    "La riservatezza permane per 5 anni dopo la cessazione del rapporto.",
    "Il subappalto è vietato salvo autorizzazione scritta del committente.",
    "L'assicurazione copre danni fino a 2 milioni di euro per sinistro.",
    "I pagamenti sono effettuati a 60 giorni dalla fattura tramite bonifico.",
)
MANUAL_PAGES = (
    "Prima di aprire il quadro elettrico togliere la corrente con l'interruttore Q7.",
    "In caso di fuga di ammoniaca evacuare il reparto e chiamare il numero interno 4412.",
    "L'olio della pressa va sostituito ogni 1200 ore di lavoro.",
    "I guanti in nitrile sono obbligatori nella zona verniciatura.",
    "La perizia sull'edificio nord ha rilevato crepe nel solaio del terzo piano.",
)
HR_PAGES = (
    "Employees accrue 26 vacation days per calendar year.",
    "Remote work is allowed up to three days per week with manager approval.",
    "Travel expenses above 250 dollars need prior authorization from finance.",
    "Parental leave lasts twenty weeks at full salary.",
    "The whistleblowing mailbox is monitored by the ethics committee every Friday.",
    "Laptops are replaced every four years by the IT department.",
    "New hires complete a probation period of six months.",
    "Overtime is paid at 150 percent of the hourly rate.",
)
MINUTES_LINES = (
    "Verbale della riunione del 12 marzo",
    "Presenti: Bianchi, Neri, Colombo",
    "La direttrice ha comunicato la chiusura della filiale di Trieste a settembre.",
    "Si è deciso di assumere quattro tecnici per il laboratorio.",
    "Il budget pubblicità è stato ridotto a 32.000 euro.",
    "",
    "Verbale della riunione del 9 aprile",
    "Presenti: Bianchi, Ferri",
    "La società acquisterà due furgoni elettrici.",
    "Il cliente Rossi ha contestato la fornitura di bulloni zincati.",
)
LEASE_PAGES = (
    "La locazione dell'ufficio ha durata di sei anni a partire dal primo febbraio.",
    "Il canone mensile è di 2.300 euro e si adegua ogni anno all'indice ISTAT.",
    "Alla firma il conduttore versa un deposito cauzionale pari a tre mensilità.",
    "Sono a carico del conduttore le spese condominiali e il riscaldamento.",
    "Ogni riparazione straordinaria spetta al locatore, salvo danni causati dal conduttore.",
    "Nei locali non sono ammessi animali.",
)
INCIDENT_PAGES = (
    "Ticket INC-20871: the outage of 3 May was caused by an expired certificate and noticed by the night operator.",
    "The payment service was unreachable for 47 minutes and 1,840 customers could not complete an order.",
    "Two damaged tables were restored from the backup taken at midnight.",
    "To prevent a repetition, the team introduced the automatic renewal of certificates and a weekly check.",
)
PLANT_NOTES = {
    57: "La caldaia di questo stabilimento perde pressione durante la notte.",
    143: "Il collaudo antincendio è fallito per mancanza di estintori.",
    211: "Una colonia di pipistrelli impedisce i lavori sul tetto.",
}

DEVELOPMENT = (
    Question("words", "canone annuo di manutenzione dei server", CONTRACT, "18.450", 1),
    Question("words", "penale per ogni settimana di ritardo", CONTRACT, "0,7 per cento", 3),
    Question("words", "garanzia sui pezzi di ricambio", CONTRACT, "30 mesi", 6),
    Question("words", "subappalto autorizzazione scritta committente", CONTRACT, "subappalto è vietato", 8),
    Question("words", "olio della pressa ore di lavoro", MANUAL, "1200 ore", 0),
    Question("words", "budget pubblicità", MINUTES, "32.000", 5),
    Question("words", "parental leave weeks salary", HR, "twenty weeks", 4),
    Question("words", "probation period new hires", HR, "six months", 7),
    Question("paraphrase", "Quanto costa all'anno l'assistenza ai server?", CONTRACT, "18.450", 1),
    Question("paraphrase", "Entro quando arrivano i macchinari?", CONTRACT, "45 giorni", 2),
    Question("paraphrase", "In quale città si va in tribunale in caso di lite?", CONTRACT, "Forlì", 5),
    Question("paraphrase", "Con quanto anticipo posso disdire l'accordo con Alfa?", CONTRACT, "90 giorni", 4),
    Question("paraphrase", "Per quanti anni devo tenere il segreto dopo la fine dell'accordo?", CONTRACT, "5 anni", 7),
    Question("paraphrase", "Qual è il massimale della polizza?", CONTRACT, "2 milioni", 9),
    Question("paraphrase", "How many days off do I get each year?", HR, "26 vacation", 1),
    Question("paraphrase", "Can I work from home?", HR, "three days per week", 2),
    Question("paraphrase", "Quale sede verrà chiusa?", MINUTES, "Trieste", 3),
    Question("paraphrase", "How often do I get a new computer?", HR, "four years", 6),
    Question("inflection", "quali penali sono previste per i ritardi", CONTRACT, "0,7 per cento", 3),
    Question("inflection", "controversia fori competenti", CONTRACT, "Forlì", 5),
    Question("inflection", "il pagamento con bonifici", CONTRACT, "60 giorni", 10),
    Question("inflection", "crepa nei solai degli edifici", MANUAL, "terzo piano", 0),
    Question("inflection", "guanto obbligatorio verniciature", MANUAL, "nitrile", 0),
    Question("inflection", "acquisto di un furgone elettrico", MINUTES, "furgoni", 9),
    Question("inflection", "assunzione di un tecnico in laboratorio", MINUTES, "quattro tecnici", 4),
    Question("inflection", "FORLI foro", CONTRACT, "Forlì", 5),
    Question("inflection", "pubblicita budget", MINUTES, "32.000", 5),
    Question("other language", "What is the notice period for early termination?", CONTRACT, "90 giorni", 4),
    Question("other language", "Which court has jurisdiction?", CONTRACT, "Forlì", 5),
    Question("other language", "quanti giorni di ferie spettano ai dipendenti", HR, "26 vacation", 1),
    Question("other language", "il lavoro da casa è permesso?", HR, "three days per week", 2),
    Question("other language", "chi controlla la casella delle segnalazioni anonime", HR, "ethics committee", 5),
    Question("numbers", "AR-217", PRICES, "AR-217", 119),
    Question("numbers", "numero interno 4412", MANUAL, "4412", 0),
    Question("numbers", "matricola MX-9080", PLANTS, "MX-9080", 160),
    Question("numbers", "interruttore Q7", MANUAL, "Q7", 0),
    Question("numbers", "scheda impianto 088", PLANTS, "impianto 088", 88),
    Question("220 pages", "caldaia che perde pressione di notte", PLANTS, "caldaia", 57),
    Question("220 pages", "collaudo antincendio fallito estintori", PLANTS, "estintori", 143),
    Question("220 pages", "pipistrelli sul tetto", PLANTS, "pipistrelli", 211),
    Question("220 pages", "perché non si possono fare i lavori sul tetto?", PLANTS, "pipistrelli", 211),
    Question("220 pages", "In quale impianto mancano gli estintori?", PLANTS, "estintori", 143),
)

HELD_OUT = (
    Question("words", "Quanto dura l'affitto dell'ufficio?", LEASE, "sei anni", 0),
    Question("words", "deposito cauzionale versato alla firma", LEASE, "tre mensilità", 0),
    Question("words", "chi paga le spese condominiali", LEASE, "spese condominiali", 0),
    Question("words", "What caused the outage of 3 May?", INCIDENT, "expired certificate", 1),
    Question("words", "how many customers were affected", INCIDENT, "1,840 customers", 2),
    Question("words", "numero di telefono interno per la fuga di ammoniaca", MANUAL, "4412", 0),
    Question("inflection", "riparazioni straordinarie a carico del proprietario", LEASE, "riparazione straordinaria", 0),
    Question("inflection", "aumento dei canoni secondo gli indici ISTAT", LEASE, "indice ISTAT", 0),
    Question("inflection", "restoring the backups", INCIDENT, "restored from the backup", 3),
    Question("inflection", "quali furgoni ha acquistato la società", MINUTES, "furgoni elettrici", 9),
    Question("paraphrase", "Posso tenere un cane in ufficio?", LEASE, "animali", 0),
    Question("paraphrase", "Quanti soldi devo lasciare come garanzia al padrone di casa?", LEASE, "tre mensilità", 0),
    Question("paraphrase", "Who found the problem first?", INCIDENT, "night operator", 1),
    Question("paraphrase", "What will you do so that it does not happen again?", INCIDENT, "automatic renewal", 4),
    Question("paraphrase", "Ogni quanto si cambia il lubrificante della pressa?", MANUAL, "1200 ore", 0),
    Question("paraphrase", "Quanto si paga in più se la merce arriva tardi?", CONTRACT, "0,7 per cento", 3),
    Question("paraphrase", "Can I get paid more for working extra hours?", HR, "150 percent", 8),
    Question("other language", "Quando è scaduto il certificato che ha causato il guasto?", INCIDENT, "expired certificate", 1),
    Question("other language", "Are pets allowed in the office?", LEASE, "animali", 0),
    Question("other language", "How long is the warranty on spare parts?", CONTRACT, "30 mesi", 6),
    Question("other language", "quanti giorni a settimana si può lavorare da remoto?", HR, "three days per week", 2),
    Question("numbers", "2300 euro al mese", LEASE, "2.300 euro", 0),
    Question("numbers", "1840 customers", INCIDENT, "1,840 customers", 2),
    Question("numbers", "ticket INC-20871", INCIDENT, "INC-20871", 1),
    Question("numbers", "articolo AR-342 prezzo", PRICES, "AR-342", 244),
)


def _page(rng: random.Random, sentence: str, filler: tuple[str, ...] = FILLER_IT, size: int = 14) -> str:
    sentences = [rng.choice(filler) for _ in range(size)]
    sentences.insert(rng.randrange(3, size - 2), sentence)
    return " ".join(sentences)


def _pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=9)
    data: bytes = doc.tobytes()
    doc.close()
    return data


def _docx(paragraphs: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>" for text in paragraphs)
    namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{namespace}"><w:body>{body}</w:body></w:document>')
    return buffer.getvalue()


def build_documents() -> dict[str, bytes]:
    """Return 32 invented files: eight with the answers and 24 similar contracts that must not be confused with them."""
    rng = random.Random(7)
    documents = {
        CONTRACT: _pdf([_page(rng, text) for text in CONTRACT_PAGES]),
        MANUAL: _docx([_page(rng, text, size=24) for text in MANUAL_PAGES]),
        HR: _pdf([_page(rng, text, FILLER_EN) for text in HR_PAGES]),
        MINUTES: "\n".join(MINUTES_LINES).encode(),
        LEASE: _docx([_page(rng, text, size=24) for text in LEASE_PAGES]),
        INCIDENT: _pdf([_page(rng, text, FILLER_EN) for text in INCIDENT_PAGES]),
        PRICES: "\n".join(
            ["codice;descrizione;prezzo", *(f"AR-{100 + n};articolo {n};{n * 7 + 3},50" for n in range(300))]
        ).encode(),
        PLANTS: _pdf(
            [
                _page(
                    rng,
                    f"Scheda impianto {n:03d}: matricola MX-{7000 + n * 13}, potenza {20 + n * 3} kW, "
                    f"installato nel {1990 + n % 33}. {PLANT_NOTES.get(n, '')}",
                    size=6,
                )
                for n in range(1, 221)
            ]
        ),
    }
    for n in range(24):
        paragraphs = (
            f"# Accordo fornitore {n:02d}",
            f"Il canone annuo di noleggio delle stampanti è pari a {900 + n * 37} euro.",
            _page(rng, f"La consegna della cancelleria avviene entro {3 + n} giorni."),
            f"Le pulizie sono fatturate a {15 + n % 4} giorni.",
            _page(rng, "Il preavviso di disdetta è regolato a parte."),
        )
        documents[f"accordo_{n:02d}.md"] = "\n\n".join(paragraphs).encode()
    return documents


def _position(hits: list[RagQueryHit], question: Question) -> tuple[int | None, bool]:
    """Return where the right passage is (from 1) and whether its reference points to the right page or line."""
    for position, hit in enumerate(hits, start=1):
        # The lines of a PDF break anywhere, also in the middle of the expected words.
        if hit.source_file == question.file and question.expected in " ".join(hit.text.split()):
            if hit.line_start is not None:
                return position, hit.line_start <= question.place <= (hit.line_end or hit.line_start)
            return position, hit.page_start == question.place or question.file.endswith(".docx")
    return None, False


async def measure(questions: tuple[Question, ...], *, semantic: bool, target_tokens: int) -> dict[str, dict[str, int]]:
    """Return, for each kind of question: how many, right passage first, in the first three, right reference."""
    manager = RagStoreManager()
    for name, content in build_documents().items():
        manager.ingest(content, name, target_tokens=target_tokens)
    if semantic:
        manager.semantic.documents_added()
        while (state := manager.semantic.state()).status == "indexing":
            await asyncio.sleep(0.2)
        if state.status != "ready":
            raise SystemExit(f"Search by meaning is not available: {state.status}.")
        print(f"Embedding model: {state.model}", file=sys.stderr)
    results: dict[str, dict[str, int]] = defaultdict(lambda: {"questions": 0, "first": 0, "top_3": 0, "right_place": 0})
    for question in questions:
        found = await manager.find(question.text, top_k=10, semantic=semantic)
        if semantic and found.mode != "hybrid":
            raise SystemExit(f"The engine stopped answering: {found.semantic.status}.")
        position, right_place = _position(found.hits, question)
        for row in (results[question.kind], results["TOTAL"]):
            row["questions"] += 1
            row["first"] += position == 1
            row["top_3"] += position is not None and position <= 3
            row["right_place"] += right_place
    manager.clear()
    results["TOTAL"] = results.pop("TOTAL")
    return dict(results)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--semantic", action="store_true", help="use the embedding model of the local engine")
    parser.add_argument("--target-tokens", type=int, default=600, help="words per passage (the interface uses 600)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    report = {
        name: asyncio.run(measure(questions, semantic=args.semantic, target_tokens=args.target_tokens))
        for name, questions in (("development", DEVELOPMENT), ("held_out", HELD_OUT))
        if questions
    }
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    for name, results in report.items():
        print(f"\n{name:16}{'questions':>10}{'first':>8}{'top 3':>8}{'right page or line':>20}")
        for kind, row in results.items():
            total = row["questions"]
            print(f"{kind:16}{total:>10}{row['first'] / total:>8.0%}{row['top_3'] / total:>8.0%}{row['right_place']:>20}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
