import React, { useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ChevronLeft, ChevronRight, FileText } from "lucide-react";
import type { Conversation, Turn } from "../lib/conversation";
import { pagesWords, readPage, whereOf } from "../lib/documents";
import { num, t } from "../lib/lang";
import type { RagHit } from "../types";

interface Place {
  docId: string;
  name: string;
  page: number;
  /** Known only for documents in memory: without it, the arrows are not shown. */
  pageCount: number;
  mode: "ghost" | "vault";
  collection: string;
  passage: string;
}

/** The whole page, with the passage given to the model marked in it. */
const PageText: React.FC<{ place: Place; onPage: (page: number) => void; onClose: () => void }> = ({ place, onPage, onClose }) => {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");
  const back = useRef<HTMLButtonElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const { docId, page, mode, collection } = place;

  useEffect(() => back.current?.focus(), []);

  useEffect(() => {
    let current = true;
    setText(null);
    setError("");
    readPage(docId, page, { mode, collection }).then(
      (whole) => current && setText(whole),
      (err: Error) =>
        current &&
        setError(
          err.message === "404"
            ? t("Questa pagina non ha testo, oppure il documento non è più in memoria.", "This page has no text, or the document is no longer in memory.")
            : t("La pagina non si può leggere adesso.", "The page cannot be read now.")
        )
    );
    return () => {
      current = false;
    };
  }, [docId, page, mode, collection]);

  const at = text && place.passage ? text.indexOf(place.passage) : -1;
  useEffect(() => {
    if (text !== null) (body.current?.querySelector("mark") ?? body.current?.firstElementChild)?.scrollIntoView({ block: "start" });
  }, [text]);

  return (
    <>
      <div className="sources-head">
        <button type="button" className="tool" ref={back} onClick={onClose}>
          <ArrowLeft /> {t("Passaggi", "Passages")}
        </button>
        {place.pageCount > 1 && (
          <span className="turn-page">
            <button type="button" className="tool" disabled={page <= 1} aria-label={t("Pagina precedente", "Previous page")} onClick={() => onPage(page - 1)}>
              <ChevronLeft />
            </button>
            <span className="data">
              {num(page)} / {num(place.pageCount)}
            </span>
            <button type="button" className="tool" disabled={page >= place.pageCount} aria-label={t("Pagina successiva", "Next page")} onClick={() => onPage(page + 1)}>
              <ChevronRight />
            </button>
          </span>
        )}
      </div>
      <div className="page-text" ref={body} tabIndex={0} role="region" aria-label={`${place.name}, ${t("pagina", "page")} ${page}`}>
        <h3>{place.name}</h3>
        {error && <p className="none">{error}</p>}
        {text === null && !error && <p className="none">{t("Apro la pagina", "Opening the page")}</p>}
        {text !== null && (
          <pre>
            {at < 0 ? (
              text
            ) : (
              <>
                {text.slice(0, at)}
                <mark>{place.passage}</mark>
                {text.slice(at + place.passage.length)}
              </>
            )}
          </pre>
        )}
      </div>
    </>
  );
};

/** What the model received: the documents, the passages chosen and the pages they come from. */
export const Sources: React.FC<{
  talk: Conversation;
  turn: Turn | undefined;
  answered: boolean;
  chosen: number;
  onChoose: (hit: number) => void;
}> = ({ talk, turn, answered, chosen, onChoose }) => {
  const { docs, stage, settings, meaning } = talk;
  const hits = useMemo(() => turn?.hits ?? [], [turn]);
  const [place, setPlace] = useState<Place | null>(null);
  const list = useRef<HTMLElement>(null);
  const cameBack = useRef(false);
  const fromArchive = turn ? turn.archive : settings.archive;

  // A citation chosen in the answer shows its passage, not the page that was open.
  useEffect(() => setPlace(null), [chosen, turn?.id]);

  // Closing the page gives the keyboard back to the passage it was opened from.
  useEffect(() => {
    if (place || !cameBack.current) return;
    cameBack.current = false;
    (list.current?.querySelector<HTMLElement>(".passage[data-on] .tool") ?? list.current?.querySelector<HTMLElement>("button"))?.focus();
  }, [place]);

  const openHit = (hit: RagHit) => {
    const doc = docs.find((d) => d.doc_id === hit.doc_id);
    setPlace({
      docId: hit.doc_id ?? "",
      name: hit.source_file || hit.filename,
      page: hit.page_start ?? hit.page ?? 1,
      pageCount: fromArchive ? 0 : (doc?.page_count ?? 0),
      mode: fromArchive ? "vault" : "ghost",
      collection: fromArchive || "session_docs",
      passage: hit.text,
    });
  };

  if (place)
    return (
      <aside className="sources" aria-label={t("Testo della pagina", "Text of the page")}>
        <PageText place={place} onPage={(page) => setPlace({ ...place, page })} onClose={() => {
            cameBack.current = true;
            setPlace(null);
          }}
        />
      </aside>
    );

  return (
    <aside className="sources" ref={list} aria-label={t("Fonti", "Sources")}>
      <div className="sources-head">
        <h2>{hits.length ? t("Passaggi dati al modello", "Passages given to the model") : t("Documenti in memoria", "Documents in memory")}</h2>
        {docs.length > 0 && (
          <button type="button" className="tool" onClick={() => void talk.clearDocs()} disabled={Boolean(stage)}>
            {t("Togli tutti", "Remove all")}
          </button>
        )}
      </div>
      {settings.archive ? (
        <p className="sources-note">
          {t("Le domande cercano nell'archivio su disco", "Questions search the archive on disk")} <b>{settings.archive}</b>.
          {docs.length > 0 && ` ${t("I documenti in memoria restano fuori.", "The documents in memory are left out.")}`}
          <button type="button" className="tool" onClick={() => talk.set({ archive: "" })}>
            {t("Smetti", "Stop using it")}
          </button>
        </p>
      ) : (
        docs.length > 0 && (
          <ul className="docs">
            {docs.map((d) => {
              const pages = new Set<number>();
              for (const h of hits) {
                if (h.doc_id !== d.doc_id) continue;
                const first = h.page_start ?? h.page ?? 0;
                for (let n = first; n <= (h.page_end ?? first); n++) pages.add(n);
              }
              const blank = d.skipped_pages ?? [];
              return (
                <li key={d.doc_id}>
                  <div className="name">
                    <button
                      type="button"
                      title={t(`Leggi ${d.source_file}`, `Read ${d.source_file}`)}
                      onClick={() => {
                        let page = 1;
                        while (blank.includes(page) && page < d.page_count) page++;
                        setPlace({ docId: d.doc_id, name: d.source_file, page, pageCount: d.page_count, mode: "ghost", collection: "session_docs", passage: "" });
                      }}
                    >
                      {d.source_file}
                    </button>
                    <span className="data">{pagesWords(d.page_count)}</span>
                  </div>
                  {d.page_count > 1 && d.page_count <= 240 && (
                    <div className="pages" aria-hidden="true">
                      {Array.from({ length: d.page_count }, (_, n) => (
                        <i key={n} data-hit={pages.has(n + 1) ? "" : undefined} data-blank={blank.includes(n + 1) ? "" : undefined} />
                      ))}
                    </div>
                  )}
                  {blank.length > 0 && (
                    <p className="warn">
                      {blank.length === 1
                        ? t(`La pagina ${blank[0]} non ha testo: di solito è una scansione. Il modello non la legge.`, `Page ${blank[0]} has no text: it is usually a scan. The model does not read it.`)
                        : t(
                            `${blank.length} pagine non hanno testo (${blank.slice(0, 8).join(", ")}${blank.length > 8 ? "…" : ""}): di solito sono scansioni. Il modello non le legge.`,
                            `${blank.length} pages have no text (${blank.slice(0, 8).join(", ")}${blank.length > 8 ? "…" : ""}): they are usually scans. The model does not read them.`
                          )}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )
      )}
      {meaning?.status === "indexing" && !settings.archive && (
        <p className="sources-note">
          {t("Preparo la ricerca per significato", "Preparing the search by meaning")}{" "}
          <span className="data">
            {num(meaning.ready)} / {num(meaning.total)}
          </span>
          <button type="button" className="tool" onClick={() => void talk.stopMeaning()}>
            {t("Ferma", "Stop")}
          </button>
        </p>
      )}
      <div className="passages">
        {!hits.length && (
          <p className="none">
            {answered
              ? t("Nessun passaggio corrisponde alla domanda.", "No passage matches the question.")
              : t("Fai una domanda: qui compaiono i punti usati per rispondere.", "Ask a question: the parts used to answer appear here.")}
          </p>
        )}
        {hits.map((h, at) => (
          <div key={h.chunk_id ?? at} className="passage" data-on={at === chosen ? "" : undefined}>
            <button type="button" aria-expanded={at === chosen} onClick={() => onChoose(at)}>
              <span>{whereOf(h)}</span>
            </button>
            <p>{h.text}</p>
            {at === chosen && h.doc_id && (
              <button type="button" className="tool" onClick={() => openHit(h)}>
                <FileText /> {t("Leggi nella pagina", "Read it in the page")}
              </button>
            )}
          </div>
        ))}
        {hits.length > 0 && turn && (
          <p className="none">
            {turn.search === "meaning"
              ? t("Cercati per parole e per significato.", "Searched by words and by meaning.")
              : turn.search === "preparing"
                ? t("Cercati solo per parole: la ricerca per significato non era ancora pronta.", "Searched by words only: the search by meaning was not ready yet.")
                : t("Cercati per parole: chi scrive lo stesso concetto con parole diverse può sfuggire.", "Searched by words: the same idea written in other words can be missed.")}
            {turn.without.length > 0 &&
              ` ${t("Nessun passaggio da", "No passage from")}: ${turn.without.slice(0, 5).join(", ")}${turn.without.length === 6 ? t(" e un altro", " and one more") : turn.without.length > 6 ? t(` e altri ${turn.without.length - 5}`, ` and ${turn.without.length - 5} more`) : ""}.`}
          </p>
        )}
      </div>
    </aside>
  );
};
