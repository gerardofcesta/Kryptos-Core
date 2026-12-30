import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Copy, Download, Eraser, FileUp, HardDrive, RotateCcw, SlidersHorizontal, Square, X } from "lucide-react";
import { useConversation, type Settings, type Turn } from "../lib/conversation";
import { num, t } from "../lib/lang";
import { renderSafeMarkdownHtml, type CiteContext } from "../lib/markdown";
import type { PromptPreset, RagHit } from "../types";
import { whereOf } from "../lib/documents";
import { ArchivePanel } from "./ArchivePanel";
import { saveFile } from "../lib/save";
import { Sources } from "./Sources";
import { Trace } from "./Trace";

const ACCEPT = ".pdf,.docx,.md,.txt,.csv,.json,.py,.ts,.tsx";

const plain = (s: string) => s.toLowerCase().replace(/[\s[\]]/g, "").replace(/–/g, "-");

/** The passage a citation points to: same file, and same page or lines. */
function findHit(hits: RagHit[], label: string): number {
  const wanted = plain(label);
  const exact = hits.findIndex((h) => plain(whereOf(h)) === wanted);
  if (exact >= 0) return exact;
  const page = /^(.*),p\.(\d+)$/.exec(wanted);
  if (!page) return -1;
  return hits.findIndex((h) => {
    const first = h.page_start ?? h.page ?? 0;
    return plain(h.source_file || h.filename) === page[1] && Number(page[2]) >= first && Number(page[2]) <= (h.page_end ?? first);
  });
}

const TurnView: React.FC<{
  turn: Turn;
  last: boolean;
  chosen: number;
  onCite: (hit: number) => void;
  onAgain: () => void;
}> = ({ turn, last, chosen, onCite, onAgain }) => {
  const body = useRef<HTMLDivElement>(null);
  const cites = useMemo<CiteContext | null>(
    () =>
      turn.hits.length
        ? {
            find: (label) => findHit(turn.hits, label),
            unknownTitle: t(
              "Il modello cita un punto che non gli è stato dato: controllalo nel documento.",
              "The model cites a place it was not given: check it in the document."
            ),
          }
        : null,
    [turn.hits]
  );
  const html = useMemo(() => renderSafeMarkdownHtml(turn.answer, cites), [turn.answer, cites]);
  const unknown = html.split('class="cite unknown"').length - 1;
  const known = html.split('class="cite"').length - 1;

  useLayoutEffect(() => {
    body.current?.querySelectorAll<HTMLElement>("[data-cite]").forEach((b) => {
      b.toggleAttribute("data-on", Number(b.dataset.cite) === chosen);
    });
  }, [html, chosen]);

  return (
    <article className="turn" data-turn={turn.id}>
      <h2 className={turn.question.length > 320 ? "question long" : "question"}>{turn.question}</h2>
      {turn.thinking && (
        <details className="thinking" open={turn.end === "open" && !turn.answer}>
          <summary>{t("Ragionamento del modello", "The model's reasoning")}</summary>
          <pre>{turn.thinking}</pre>
        </details>
      )}
      <div className="answer" ref={body}>
        <div
          className="llm-prose"
          onClick={(e) => {
            const b = (e.target as HTMLElement).closest<HTMLElement>("[data-cite]");
            if (b) onCite(Number(b.dataset.cite));
          }}
          // devsecops:ignore-xss renderSafeMarkdownHtml escapes all HTML entities first
          dangerouslySetInnerHTML={{ __html: html }}
        />
      </div>
      {turn.end === "failed" && (
        <div className="notice error" role="alert">
          <b>{turn.answer ? t("Risposta interrotta da un errore", "An error cut the answer short") : t("Nessuna risposta", "No answer")}</b>
          {turn.error}
          <div>
            {last && !turn.lost && (
              <button type="button" className="action quiet" onClick={onAgain}>
                {t("Riprova", "Try again")}
              </button>
            )}
          </div>
        </div>
      )}
      {turn.end === "stopped" && (
        <div className="notice">{t("Risposta fermata da te: è incompleta.", "You stopped this answer: it is incomplete.")}</div>
      )}
      {turn.missed && (
        <div className="notice">
          {t(
            "Nei documenti non c'è un passaggio che corrisponde: il modello risponde senza averli letti.",
            "No passage in the documents matches: the model answers without having read them."
          )}
        </div>
      )}
      {turn.expired > 0 && (
        <div className="notice">
          {turn.expired === 1
            ? t("Un documento non è più in memoria: non era in uso da 45 minuti. La risposta non lo considera.", "One document is no longer in memory: it had not been used for 45 minutes. The answer leaves it out.")
            : t(`${turn.expired} documenti non sono più in memoria: non erano in uso da 45 minuti. La risposta non li considera.`, `${turn.expired} documents are no longer in memory: they had not been used for 45 minutes. The answer leaves them out.`)}
        </div>
      )}
      {turn.end === "done" && turn.hits.length > 0 && known === 0 && (
        <div className="notice">
          {t(
            "La risposta non indica da quale pagina viene. Confrontala con i passaggi trovati.",
            "The answer does not say which page it comes from. Compare it with the passages found."
          )}
        </div>
      )}
      {turn.end === "done" && unknown > 0 && (
        <div className="notice">
          {t(
            `Citazioni senza riscontro: ${unknown}. Puntano a parti che il modello non ha ricevuto.`,
            `Citations without a match: ${unknown}. They point to parts the model did not receive.`
          )}
        </div>
      )}
      {turn.end !== "open" && turn.answer && (
        <div className="answer-foot">
          <span className="code">{turn.model}</span>
          <span className="data">{num(turn.seconds, 1)} s</span>
          {turn.restored > 0 && (
            <span title={t("Il modello ha letto dei segnaposto: i dati veri sono tornati nella risposta solo su questo computer.", "The model read placeholders: the real data came back into the answer only on this computer.")}>
              {turn.restored === 1 ? t("un dato rimesso solo qui", "one value put back only here") : t(`${turn.restored} dati rimessi solo qui`, `${turn.restored} values put back only here`)}
            </span>
          )}
          {turn.escalated && <span>{t("passata a un modello più grande", "moved to a larger model")}</span>}
          <span className="tools">
            <button type="button" className="tool" onClick={() => void navigator.clipboard?.writeText(turn.answer)}>
              <Copy /> {t("Copia", "Copy")}
            </button>
            {last && (
              <button type="button" className="tool" onClick={onAgain}>
                <RotateCcw /> {t("Rispondi di nuovo", "Answer again")}
              </button>
            )}
          </span>
        </div>
      )}
    </article>
  );
};

/** The line from the citation to its passage, along right angles like the rest of the path. */
const Wire: React.FC<{ area: React.RefObject<HTMLDivElement>; from: string; watch: unknown }> = ({ area, from, watch }) => {
  const [line, setLine] = useState<{ d: string; x: number; y: number } | null>(null);
  useLayoutEffect(() => {
    const box = area.current;
    if (!box || !from) return setLine(null);
    let frame = 0;
    const draw = () => {
      frame = 0;
      const cite = box.querySelector<HTMLElement>(`${from} [data-cite][data-on]`);
      const passage = box.querySelector<HTMLElement>(".passage[data-on], .page-text mark");
      const left = box.querySelector<HTMLElement>(".reading");
      const right = box.querySelector<HTMLElement>(".passages, .page-text");
      if (!cite || !passage?.getClientRects().length || !left || !right) return setLine(null);
      const o = box.getBoundingClientRect();
      const a = cite.getBoundingClientRect();
      const b = passage.getClientRects()[0];
      const l = left.getBoundingClientRect();
      const r = right.getBoundingClientRect();
      const y1 = a.bottom - o.top + 3;
      const y2 = b.top - o.top + (passage.tagName === "MARK" ? b.height / 2 : 24);
      const seen = a.top >= l.top && a.bottom <= l.bottom && y2 + o.top >= r.top && y2 + o.top <= r.bottom;
      if (!seen || r.left < l.right - 2) return setLine(null);
      const x1 = a.left + a.width / 2 - o.left;
      const x2 = r.left - o.left;
      const turn = l.right - o.left - 14;
      const down = y2 >= y1 ? 1 : -1;
      const cut = Math.min(8, Math.abs(y2 - y1) / 2);
      setLine({
        d: `M${x1} ${y1 - 3}V${y1 + 2}H${turn - cut}L${turn} ${y1 + 2 + cut * down}V${y2 - cut * down}L${turn + cut} ${y2}H${x2}`,
        x: x2,
        y: y2,
      });
    };
    const ask = () => {
      frame ||= requestAnimationFrame(draw);
    };
    ask();
    const size = new ResizeObserver(ask);
    size.observe(box);
    // The passage and the open page take each other's place without a change here.
    const swap = new MutationObserver(ask);
    const side = box.querySelector(".talk-body");
    if (side) swap.observe(side, { childList: true, subtree: true });
    box.addEventListener("scroll", ask, { capture: true, passive: true });
    return () => {
      cancelAnimationFrame(frame);
      size.disconnect();
      swap.disconnect();
      box.removeEventListener("scroll", ask, { capture: true });
    };
  }, [area, from, watch]);
  if (!line) return null;
  return (
    <svg className="wire" aria-hidden="true">
      <path key={from} d={line.d} pathLength={1} />
      <rect x={line.x - 3.5} y={line.y - 3.5} width={7} height={7} rx={1.75} />
    </svg>
  );
};

interface Props {
  presets: PromptPreset[];
  selectedPresetId: string;
  onSelectPreset: (id: string) => void;
  systemPrompt: string;
  onSystemPromptChange: (text: string) => void;
}

export const ConversationView: React.FC<Props> = (p) => {
  const talk = useConversation(p.systemPrompt);
  const { settings, set, turns, stage, docs } = talk;
  const [text, setText] = useState("");
  const [fine, setFine] = useState(false);
  const [side, setSide] = useState<"" | "vault">("");
  const [drop, setDrop] = useState(false);
  const [chosen, setChosen] = useState<{ turn: string; hit: number } | null>(null);
  const area = useRef<HTMLDivElement>(null);
  const reading = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const follow = useRef(true);
  /** The turn whose passage was already opened, by its first citation or by the reader. */
  const opened = useRef("");
  const archiveButton = useRef<HTMLButtonElement>(null);
  const fineButton = useRef<HTMLButtonElement>(null);
  const archiveSeen = useRef(false);
  archiveSeen.current ||= side === "vault";

  const last = turns[turns.length - 1];
  const shown = turns.find((x) => x.id === chosen?.turn) ?? last;
  const hits = shown?.hits ?? [];
  const hit = chosen && shown?.id === chosen.turn ? chosen.hit : -1;

  // Follows the answer while it is being written, unless the reader has scrolled away from the end.
  useEffect(() => {
    const el = reading.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  }, [last?.answer, last?.thinking, last?.end, last?.id]);

  // The first citation written opens its passage: the proof arrives with the answer.
  useEffect(() => {
    if (!last || opened.current === last.id || !last.hits.length) return;
    for (const m of last.answer.matchAll(/\[([^[\]\n]{1,200}?,\s*(?:p|L)\.\s?\d+(?:\s?[-–]\s?\d+)?)\]/g)) {
      const at = findHit(last.hits, m[1]);
      if (at < 0) continue;
      opened.current = last.id;
      return setChosen({ turn: last.id, hit: at });
    }
  }, [last]);

  const choose = (turn: string, at: number) => {
    opened.current = last?.id ?? "";
    setChosen({ turn, hit: at });
  };

  useEffect(() => {
    area.current?.querySelector(".passage[data-on]")?.scrollIntoView({ block: "nearest" });
  }, [chosen]);

  const send = () => {
    const question = text.trim();
    // A question sent while a file is being read would be answered without it.
    if (!question || stage || talk.reading) return;
    follow.current = true;
    setText("");
    field.current?.focus();
    void talk.ask(question);
  };

  const examples: Array<[string, string]> = [
    [
      t("Riassumi un documento e indica le pagine", "Summarise a document and give the pages"),
      t(
        "Riassumi il documento in 5 punti. Per ogni punto cita la pagina.",
        "Summarise the document in 5 points. Cite the page for each point."
      ),
    ],
    [
      t("Trova date, importi e scadenze", "Find dates, amounts and deadlines"),
      t(
        "Elenca in una tabella date, importi e scadenze presenti nel documento. Cita la pagina di ognuno.",
        "List the dates, amounts and deadlines in the document in a table. Cite the page of each one."
      ),
    ],
    [
      t("Riscrivi un testo in modo più chiaro", "Rewrite a text more clearly"),
      t("Riscrivi questo testo in modo chiaro, senza togliere informazioni:\n\n", "Rewrite this text clearly, without dropping information:\n\n"),
    ],
  ];

  const markdown = () =>
    turns.map((x) => `## ${x.question}\n\n${x.answer}${x.end === "done" ? "" : `\n\n_${t("Risposta incompleta", "Incomplete answer")}_`}`).join("\n\n---\n\n");

  const option = <K extends keyof Settings>(key: K, label: string, input: React.ReactNode) => (
    <label key={key}>
      <span>{label}</span>
      {input}
    </label>
  );

  return (
    <div
      className={drop ? "talk dropping" : "talk"}
      data-drop={t("Lascia qui i documenti", "Drop the documents here")}
      ref={area}
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDrop(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setDrop(false);
      }}
      onDrop={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDrop(false);
        void talk.addFiles(Array.from(e.dataTransfer.files));
      }}
    >
      <Trace talk={talk} turn={last} />
      <div className={docs.length || hits.length || side || settings.archive ? "talk-body with-sources" : "talk-body"}>
        <section className="talk-main">
          <div
            className="reading"
            ref={reading}
            onScroll={(e) => {
              const el = e.currentTarget;
              follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
            }}
          >
            {talk.docError && (
              <div className="notice error" role="alert">
                <b>{t("Documenti non letti", "Documents not read")}</b>
                {talk.docError.split("\n").map((line) => (
                  <div key={line}>{line}</div>
                ))}
                <button type="button" className="tool" onClick={() => {
                    talk.dismissDocError();
                    field.current?.focus();
                  }}>
                  {t("Ho capito", "Got it")}
                </button>
              </div>
            )}
            {turns.length === 0 ? (
              <div className="start">
                <h1>
                  {docs.length
                    ? t("Che cosa vuoi sapere?", "What do you want to know?")
                    : t("Interroga i tuoi documenti, su questo computer", "Question your documents, on this computer")}
                </h1>
                <p>
                  {docs.length
                    ? t("Ogni risposta ti porta al passaggio da cui viene.", "Every answer takes you to the passage it comes from.")
                    : t(
                        "Li legge un modello installato qui. Ogni risposta ti porta al passaggio da cui viene.",
                        "A model installed here reads them. Every answer takes you to the passage it comes from."
                      )}
                </p>
                {!docs.length && (
                  <button type="button" className="action" onClick={() => picker.current?.click()} disabled={Boolean(talk.reading)}>
                    <FileUp size={18} />
                    {talk.reading ? t("Lettura in corso", "Reading") : t("Scegli i documenti", "Choose documents")}
                  </button>
                )}
                <div className="examples">
                  {examples.map(([label, prompt]) => (
                    <button
                      key={label}
                      type="button"
                      onClick={() => {
                        setText(prompt);
                        field.current?.focus();
                      }}
                    >
                      {label} <ArrowRight />
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              turns.map((turn) => (
                <TurnView
                  key={turn.id}
                  turn={turn}
                  last={turn === last}
                  chosen={turn.id === chosen?.turn ? chosen.hit : -1}
                  onCite={(at) => choose(turn.id, at)}
                  onAgain={() => {
                    follow.current = true;
                    field.current?.focus();
                    talk.again();
                  }}
                />
              ))
            )}
            {talk.notice && <div className="notice">{t("Cambio modello", "Changing model")}: {talk.notice}</div>}
          </div>

          <div className="write">
            <input
              ref={picker}
              type="file"
              multiple
              hidden
              accept={ACCEPT}
              onChange={(e) => {
                void talk.addFiles(Array.from(e.target.files ?? []));
                e.target.value = "";
              }}
            />
            <div className="box">
              <textarea
                ref={field}
                value={text}
                aria-label={t("La tua domanda", "Your question")}
                placeholder={docs.length ? t("Chiedi qualcosa sui documenti", "Ask something about the documents") : t("Scrivi una domanda o un testo", "Write a question or a text")}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    send();
                  }
                }}
              />
              <div className="box-row">
                <button type="button" className="tool" onClick={() => picker.current?.click()} disabled={Boolean(talk.reading)} title={t("PDF con testo, Word, testo e codice", "PDF with text, Word, text and code")}>
                  <FileUp /> {t("Documenti", "Documents")}
                </button>
                <select
                  aria-label={t("Modello", "Model")}
                  value={settings.model}
                  onFocus={() => void talk.loadModels()}
                  onChange={(e) => set({ model: e.target.value })}
                >
                  <option value="auto">{t("automatico", "automatic")}</option>
                  <option value="local-fast">{t("veloce", "fast")}</option>
                  <option value="local-balanced">{t("equilibrato", "balanced")}</option>
                  <option value="local-heavy">{t("grande", "large")}</option>
                  {talk.models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="tool"
                  aria-pressed={settings.filter}
                  onClick={() => set({ filter: !settings.filter })}
                  title={t(
                    "Nasconde al modello IBAN, codici fiscali, email e chiavi. Nomi, importi e partite IVA restano leggibili.",
                    "Hides IBANs, Italian tax codes, emails and keys from the model. Names, amounts and VAT numbers stay readable."
                  )}
                >
                  <Eraser /> {settings.filter ? t("Dati nascosti", "Data hidden") : t("Nascondi dati", "Hide data")}
                </button>
                <button
                  ref={fineButton}
                  type="button"
                  className="tool"
                  aria-expanded={fine}
                  aria-label={t("Regolazioni", "Settings")}
                  onClick={() => setFine(!fine)}
                >
                  <SlidersHorizontal />
                </button>
                {stage ? (
                  <button type="button" className="action quiet" onClick={() => {
                    field.current?.focus();
                    talk.stop();
                  }}>
                    <Square size={15} /> {t("Ferma", "Stop")}
                  </button>
                ) : (
                  <button type="button" className="action" onClick={send} disabled={!text.trim() || Boolean(talk.reading)}>
                    {talk.reading ? t("Leggo il documento", "Reading the document") : t("Chiedi", "Ask")}
                  </button>
                )}
              </div>
              {fine && (
                <div className="fine">
                  <label className="wide">
                    <span>{t("Istruzioni per il modello", "Instructions for the model")}</span>
                    <select value={p.selectedPresetId} onChange={(e) => p.onSelectPreset(e.target.value)}>
                      <option value="">{t("Scritte da te", "Written by you")}</option>
                      {p.presets.map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <textarea
                    className="wide"
                    rows={3}
                    aria-label={t("Testo delle istruzioni", "Text of the instructions")}
                    value={p.systemPrompt}
                    onChange={(e) => p.onSystemPromptChange(e.target.value)}
                  />
                  {option(
                    "temperature",
                    t("Varietà (temperatura)", "Variety (temperature)"),
                    <input type="number" min={0} max={2} step={0.05} value={settings.temperature} onChange={(e) => set({ temperature: Number(e.target.value) })} />
                  )}
                  {option(
                    "maxTokens",
                    t("Lunghezza massima (token)", "Maximum length (tokens)"),
                    <input type="number" min={0} max={65536} step={256} value={settings.maxTokens} onChange={(e) => set({ maxTokens: Number(e.target.value) })} />
                  )}
                  {option("appId", t("Nome nei consumi", "Name in the usage log"), <input value={settings.appId} onChange={(e) => set({ appId: e.target.value })} />)}
                  {option("workflowId", t("Lavoro nei consumi", "Job in the usage log"), <input value={settings.workflowId} onChange={(e) => set({ workflowId: e.target.value })} />)}
                  <label className="check">
                    <input type="checkbox" checked={settings.allowTierSwitch} onChange={(e) => set({ allowTierSwitch: e.target.checked })} />
                    <span>{t("Può passare a un altro modello", "May switch to another model")}</span>
                  </label>
                  <label className="check">
                    <input type="checkbox" checked={settings.json} onChange={(e) => set({ json: e.target.checked })} />
                    <span>{t("Rispondi in JSON", "Answer in JSON")}</span>
                  </label>
                  <label className="check wide">
                    <input type="checkbox" checked={settings.meaning} onChange={(e) => set({ meaning: e.target.checked })} />
                    <span>{t("Cerca nei documenti anche per significato, se c'è un modello adatto", "Also search the documents by meaning, if there is a suitable model")}</span>
                  </label>
                  <div className="wide">
                    <button ref={archiveButton} type="button" className="tool" aria-expanded={side === "vault"} onClick={() => setSide(side === "vault" ? "" : "vault")}>
                      <HardDrive /> {t("Archivio su disco", "Archive on disk")}
                    </button>
                    <button type="button" className="tool" disabled={!turns.length} onClick={() => saveFile("kryptos.md", markdown(), "text/markdown;charset=utf-8")}>
                      <Download /> Markdown
                    </button>
                    <button type="button" className="tool" disabled={!turns.length} onClick={() => saveFile("kryptos.json", JSON.stringify({ turns }, null, 2), "application/json")}>
                      <Download /> JSON
                    </button>
                    <button type="button" className="tool" disabled={!turns.length || Boolean(stage)} onClick={talk.clear}>
                      <X /> {t("Cancella la conversazione", "Clear the conversation")}
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>
        </section>

        {/* It stays mounted once opened: closing it must not hide which files were refused. */}
        {archiveSeen.current && (
          <ArchivePanel
            talk={talk}
            accept={ACCEPT}
            open={side === "vault"}
            onClose={() => {
              setSide("");
              (archiveButton.current ?? fineButton.current)?.focus();
            }}
          />
        )}
        {!side && (docs.length > 0 || hits.length > 0 || settings.archive) && (
          <Sources
            talk={talk}
            turn={shown}
            answered={Boolean(last && last.end !== "open" && (docs.length || last.archive))}
            chosen={hit}
            onChoose={(at) => shown && choose(shown.id, at)}
          />
        )}
      </div>
      {!side && <Wire area={area} from={chosen && hit >= 0 ? `[data-turn="${chosen.turn}"]` : ""} watch={`${hit} ${last?.answer.length} ${turns.length} ${fine}`} />}
    </div>
  );
};
