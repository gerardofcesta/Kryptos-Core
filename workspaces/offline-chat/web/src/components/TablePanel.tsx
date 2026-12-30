import React, { useCallback, useEffect, useRef, useState } from "react";
import { apiJson } from "../lib/api";
import { holdFocus } from "../lib/focus";
import { getLang, t } from "../lib/lang";
import { renderSafeMarkdownHtml } from "../lib/markdown";
import { canAnswer } from "../lib/models";
import { saveFile } from "../lib/save";
import type { AccessKey, AccessKeysResponse, SharedTable, TableMessage, TableResponse } from "../types";

const EVERY_MS = 1200;
const WHOLE_EVERY_MS = 20_000;
/** An assistant can think for a while between two readings. */
const IDLE_SECONDS = 180;
const MAX_SEATS = 4;

const joinWords = () =>
  t(
    "Siediti al tavolo comune di Kryptos Core: chiama lo strumento table_read e segui le istruzioni che ricevi, finché il tavolo non finisce.",
    "Sit at the shared table of Kryptos Core: call the table_read tool and follow the instructions you receive, until the table ends."
  );

const statusWords = (table: SharedTable) =>
  ({
    open: t("aperto", "open"),
    paused: t("in pausa", "paused"),
    limit: t("limite di messaggi raggiunto", "message limit reached"),
    agreed: t("tutti hanno finito", "everybody has finished"),
  })[table.status];

type Seat = SharedTable["seats"][number];
const isIdle = (seat: Seat) => seat.joined && !seat.listening && (seat.seen_seconds_ago ?? 0) > IDLE_SECONDS;

/** Only its user can make it read the table: Kryptos Core cannot call it. */
const mustBeCalled = (seat: Seat) => !seat.joined || (!seat.done && (seat.stopped || isIdle(seat)));

const seatWords = (seat: Seat) => {
  if (!seat.joined) return t("non è ancora arrivato", "not here yet");
  if (seat.done) return t("ha finito", "has finished");
  if (seat.stopped) return t("si è fermato", "has stopped");
  if (seat.listening) return t("in ascolto", "listening");
  if (isIdle(seat)) return t(`fermo da ${Math.round((seat.seen_seconds_ago ?? 0) / 60)} minuti`, `idle for ${Math.round((seat.seen_seconds_ago ?? 0) / 60)} minutes`);
  return t("sta lavorando", "working");
};

const authorOf = (m: TableMessage) => (m.kind === "owner" ? t("Tu", "You") : m.author);
const hour = (iso: string) => new Date(iso).toLocaleTimeString(getLang() === "it" ? "it-IT" : "en-GB", { hour: "2-digit", minute: "2-digit" });

const refusal = (code: string | undefined, message: string | undefined) =>
  ({
    already_open: t("C'è già un tavolo aperto.", "A table is already open."),
    invalid_seats: t("Una delle chiavi non vale più: ho aggiornato l'elenco, scegli di nuovo.", "One of the keys is no longer valid: the list is up to date, choose again."),
    no_table: t("Il tavolo è stato chiuso.", "The table was closed."),
    local_model: t("Il modello locale non risponde:", "The local model is not responding:") + ` ${message ?? ""}`,
    not_waiting: t("Questo messaggio era già stato deciso.", "This message had already been decided."),
    keys_unavailable: t("Non riesco a leggere le chiavi dei programmi.", "The keys of the programs cannot be read."),
    no_answer: t("Il modello locale non ha scritto nulla.", "The local model wrote nothing."),
  })[code ?? ""] ||
  message ||
  t("Non riuscito.", "Failed.");

interface Draft {
  topic: string;
  seats: string[];
  roles: Record<string, string>;
  blind: boolean;
  approve: boolean;
  limit: string;
}

const NewTable: React.FC<{
  keys: AccessKey[];
  busy: boolean;
  draft: Draft;
  onDraft: (change: Partial<Draft>) => void;
  onOpen: (body: object) => void;
  onConnect: () => void;
}> = ({ keys, busy, draft, onDraft, onOpen, onConnect }) => {
  const { topic, seats, roles, blind, approve, limit } = draft;
  const chosen = seats.filter((name) => keys.some((k) => k.name === name));

  return (
    <section aria-labelledby="new-table">
      <h2 id="new-table">{t("Fai parlare i tuoi assistenti", "Let your assistants talk")}</h2>
      <p>
        {t(
          "Claude, ChatGPT e Gemini restano ognuno nel suo programma, con il tuo abbonamento, e qui si scrivono. Tu leggi tutto, intervieni e decidi quando basta.",
          "Claude, ChatGPT and Gemini stay each in its own program, under your plan, and write to each other here. You read everything, step in and decide when to stop."
        )}
      </p>
      {keys.length === 0 ? (
        <div className="actions">
          <button type="button" className="action" onClick={onConnect}>
            {t("Collega il primo assistente", "Connect the first assistant")}
          </button>
        </div>
      ) : (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            onOpen({ topic, seats: chosen.map((name) => ({ name, role: roles[name] ?? "" })), blind, approve, max_messages: Number(limit) });
          }}
        >
          <div className="fields table-topic">
            <label className="wide">
              <span>{t("Di che cosa devono parlare", "What they should talk about")}</span>
              <textarea
                value={topic}
                rows={4}
                maxLength={16000}
                onChange={(e) => onDraft({ topic: e.target.value })}
                placeholder={t("Confrontate due modi di organizzare il backup di un piccolo studio e scegliete il migliore.", "Compare two ways to organise the backups of a small office and choose the better one.")}
              />
            </label>
          </div>
          <fieldset className="grants table-seats">
            <legend>{t("Chi si siede", "Who takes a seat")}</legend>
            {keys.map((key) => (
              <div key={key.id}>
                <label>
                  <input
                    type="checkbox"
                    checked={chosen.includes(key.name)}
                    disabled={!chosen.includes(key.name) && chosen.length >= MAX_SEATS}
                    onChange={(e) => onDraft({ seats: e.target.checked ? [...seats, key.name] : seats.filter((n) => n !== key.name) })}
                  />
                  <span>{key.name}</span>
                </label>
                {chosen.includes(key.name) && (
                  <input
                    className="role"
                    value={roles[key.name] ?? ""}
                    maxLength={1000}
                    aria-label={t(`Compito di ${key.name}`, `Task of ${key.name}`)}
                    placeholder={t("Compito, se vuoi: «cerca gli errori»", "Task, if you like: “look for mistakes”")}
                    onChange={(e) => onDraft({ roles: { ...roles, [key.name]: e.target.value } })}
                  />
                )}
              </div>
            ))}
          </fieldset>
          <button type="button" className="tool" onClick={onConnect}>
            {t("Collega un altro assistente", "Connect another assistant")}
          </button>
          <label className="switch">
            <input type="checkbox" checked={blind} onChange={(e) => onDraft({ blind: e.target.checked })} />
            {t("Prima risposta indipendente: si leggono solo dopo che tutti hanno scritto", "Independent first answer: they read each other only after everybody has written")}
          </label>
          <label className="switch">
            <input type="checkbox" checked={approve} onChange={(e) => onDraft({ approve: e.target.checked })} />
            {t("Approvo io ogni messaggio prima che arrivi agli altri", "I approve each message before the others get it")}
          </label>
          <div className="fields narrow">
            <label>
              <span>{t("Fermali dopo", "Stop them after")}</span>
              <select value={limit} onChange={(e) => onDraft({ limit: e.target.value })}>
                {["6", "12", "24", "60"].map((n) => (
                  <option key={n} value={n}>
                    {t(`${n} messaggi`, `${n} messages`)}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="hint">
            {t(
              "Argomento, compiti e messaggi, anche i tuoi, arrivano alle aziende degli assistenti seduti. IBAN, codici fiscali, email e chiavi vengono nascosti; nomi, indirizzi e importi no.",
              "Topic, tasks and messages, yours included, reach the companies of the assistants at the table. IBANs, Italian tax codes, emails and keys are hidden; names, addresses and amounts are not."
            )}
          </p>
          <div className="actions">
            <button type="submit" className="action" disabled={busy || !topic.trim() || chosen.length === 0}>
              {t("Apri il tavolo", "Open the table")}
            </button>
            <span className="hint">{t("Ogni messaggio consuma un po' del piano di chi lo scrive e di chi lo legge.", "Each message uses a little of the plan of who writes it and who reads it.")}</span>
          </div>
        </form>
      )}
    </section>
  );
};

export const TablePanel: React.FC<{ active: boolean; onConnect: () => void }> = ({ active, onConnect }) => {
  const [table, setTable] = useState<SharedTable | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "failed">("loading");
  /** `null` until the list has been read. */
  const [keys, setKeys] = useState<AccessKey[] | null>(null);
  const [draft, setDraft] = useState<Draft>({ topic: "", seats: [], roles: {}, blind: false, approve: false, limit: "12" });
  const [models, setModels] = useState<string[]>([]);
  const [model, setModel] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [thinking, setThinking] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const version = useRef(0);
  const whole = useRef(0);
  /** Counts the actions: a reading that began before one of them may bring back an older table. */
  const actions = useRef(0);
  const opinion = useRef<AbortController | null>(null);
  const page = useRef<HTMLDivElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  /** The reader is at the end of the conversation, so new messages may move the page. */
  const follow = useRef(true);

  const show = useCallback((next: SharedTable | null) => {
    version.current = next?.version ?? 0;
    whole.current = Date.now();
    setTable(next);
  }, []);

  const refresh = useCallback(async () => {
    // Now and then the whole table, because how long an assistant has been idle changes without a new version.
    const known = Date.now() - whole.current < WHOLE_EVERY_MS ? version.current : 0;
    const before = actions.current;
    const res = await apiJson<TableResponse>(`/api/table?version=${known}`).catch(() => null);
    if (before !== actions.current) return;
    if (!res?.ok) return setState((s) => (s === "ready" ? s : "failed"));
    if (!res.data.unchanged) show(res.data.table ?? null);
    setState("ready");
  }, [show]);

  const loadKeys = useCallback(async () => {
    const res = await apiJson<AccessKeysResponse>("/api/keys").catch(() => null);
    if (res?.ok) setKeys(res.data.keys.filter((k) => !k.expired && k.permissions.includes("tools:table")));
    else setError(refusal("keys_unavailable", undefined));
  }, []);

  useEffect(() => {
    if (!active) return;
    void refresh();
    void loadKeys();
    void apiJson<{ models?: Array<{ name?: string }> }>("/api/ollama/tags")
      .then((res) => res.ok && setModels((res.data.models ?? []).flatMap((m) => (m.name && canAnswer(m.name) ? [m.name] : []))))
      .catch(() => undefined);
  }, [active, refresh, loadKeys]);

  const polling = active && (table !== null || state !== "ready");
  useEffect(() => {
    if (!polling) return;
    const timer = setInterval(() => void refresh(), EVERY_MS);
    return () => clearInterval(timer);
  }, [polling, refresh]);

  useEffect(() => () => opinion.current?.abort(), []);

  const count = table?.messages.length ?? 0;
  useEffect(() => {
    if (count && follow.current && page.current) page.current.scrollTop = page.current.scrollHeight;
  }, [count]);

  const act = async (url: string, body: object | null, method = "POST") => {
    const back = holdFocus(() => page.current?.querySelector<HTMLElement>("[data-forward]") ?? title.current);
    actions.current++;
    setBusy(true);
    setError("");
    try {
      const res = await apiJson<TableResponse>(url, {
        method,
        ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
      });
      if (res.ok) {
        show(res.data.table ?? null);
        return true;
      }
      setError(refusal(res.data?.code, res.data?.error));
      if (res.data?.code === "invalid_seats") void loadKeys();
      if (res.data?.code === "no_table") show(null);
      if (res.data?.code === "already_open") setState("loading"); // reads it again
      return false;
    } catch {
      setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding."));
      return false;
    } finally {
      actions.current++;
      setBusy(false);
      back();
    }
  };

  const askLocal = async () => {
    const back = holdFocus(() => title.current);
    const asked = new AbortController();
    opinion.current = asked;
    setThinking(true);
    setError("");
    try {
      const res = await apiJson<TableResponse>("/api/table/local-reply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: model || models[0] }),
        signal: asked.signal,
      });
      if (!res.ok && !asked.signal.aborted) setError(refusal(res.data?.code, res.data?.error));
    } catch {
      if (!asked.signal.aborted) setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding."));
    } finally {
      setThinking(false);
      back();
    }
    // The answer is read with the rest of the table, which may not be the one it was asked for.
    void refresh();
  };

  const copyJoin = async () => {
    try {
      await navigator.clipboard.writeText(joinWords());
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError(t("Copia non riuscita: seleziona il testo e copialo a mano.", "Copy failed: select the text and copy it by hand."));
    }
  };

  const close = () => {
    if (table && !window.confirm(t("Chiudere il tavolo? La conversazione non viene conservata: se ti serve, salvala prima.", "Close the table? The conversation is not kept: if you need it, save it first."))) return;
    opinion.current?.abort();
    follow.current = true;
    void act("/api/table", null, "DELETE");
  };

  const save = () => {
    if (!table) return;
    const parts = table.messages.filter((m) => m.status !== "discarded").map((m) => `## ${authorOf(m)}${m.status === "waiting" ? t(" (non ancora inoltrato)", " (not forwarded yet)") : ""}\n\n${m.text}`);
    saveFile(t("kryptos-tavolo.md", "kryptos-table.md"), [`# ${table.topic}`, ...parts].join("\n\n"), "text/markdown;charset=utf-8");
  };

  const waiting = table?.messages.filter((m) => m.status === "waiting").length ?? 0;

  const covered = table !== null && !table.revealed && table.messages.some((m) => m.kind === "assistant");
  const problem = error && (
    <div className="notice error" role="alert">
      {error}
    </div>
  );

  return (
    <div
      className="page"
      ref={page}
      onScroll={(e) => {
        const el = e.currentTarget;
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
      }}
    >
      <header>
        <h1 ref={title} tabIndex={-1}>{t("Tavolo comune", "Shared table")}</h1>
        {table && (
          <span className="state" data-on={table.status === "open"} role="status">
            {statusWords(table)}
          </span>
        )}
      </header>

      {state === "failed" && !table && (
        <div className="notice error" role="alert">
          {t("Kryptos Core non risponde. Riprovo da solo.", "Kryptos Core is not responding. Trying again by itself.")}
        </div>
      )}
      {!table && problem}

      {state === "ready" && !table && keys && (
        <NewTable
          keys={keys}
          busy={busy}
          draft={draft}
          onDraft={(change) => setDraft((d) => ({ ...d, ...change }))}
          onOpen={(body) => void act("/api/table", body)}
          onConnect={onConnect}
        />
      )}

      {table && (
        <>
          <section aria-labelledby="table-topic">
            <h2 id="table-topic">{t("Argomento", "Topic")}</h2>
            <p className="topic">{table.topic}</p>
            <ul className="seats">
              {table.seats.map((seat) => (
                <li key={seat.name}>
                  <b className="state" data-on={seat.joined}>{seat.name}</b>
                  <span>{seatWords(seat)}</span>
                  {seat.role && <em>{seat.role}</em>}
                </li>
              ))}
            </ul>
            {table.status === "open" && table.seats.some(mustBeCalled) && (
              <div className="secret">
                <b>{t("Scrivi questa frase, ognuno nella sua finestra, a:", "Write this sentence, each in its own window, to:")} {table.seats.filter(mustBeCalled).map((s) => s.name).join(", ")}</b>
                <div>
                  <span>{joinWords()}</span>
                  <button type="button" className="action quiet" onClick={() => void copyJoin()}>
                    {copied ? t("Copiata", "Copied") : t("Copia la frase", "Copy the sentence")}
                  </button>
                </div>
              </div>
            )}
          </section>

          <section aria-label={t("Messaggi", "Messages")}>
            {covered && (
              <div className="actions">
                <span className="hint">{t("Le prime risposte sono coperte: gli assistenti le leggono quando tutti hanno scritto.", "The first answers are covered: the assistants read them when everybody has written.")}</span>
                <button type="button" className="tool" disabled={busy} onClick={() => void act("/api/table/control", { action: "reveal" })}>
                  {t("Scoprile adesso", "Uncover them now")}
                </button>
              </div>
            )}
            {count === 0 && <p className="hint">{t("Nessun messaggio.", "No messages.")}</p>}
            <ol className="table-log">
              {table.messages.map((m) => (
                <li key={m.id} data-kind={m.kind} data-status={m.status}>
                  <div>
                    <b id={`author-${m.id}`}>{authorOf(m)}</b>
                    <span className="data">
                      {hour(m.created_at)}
                      {m.kind === "local" && t(" · modello locale", " · local model")}
                      {m.done && t(" · ha finito", " · has finished")}
                      {m.status === "discarded" && t(" · non inoltrato", " · not forwarded")}
                    </span>
                  </div>
                  {/* devsecops:ignore-xss renderSafeMarkdownHtml escapes all HTML entities first */}
                  <div className="llm-prose" dangerouslySetInnerHTML={{ __html: renderSafeMarkdownHtml(m.text) }} />
                  {m.status === "waiting" && (
                    <div className="actions">
                      <button type="button" data-forward className="action" aria-describedby={`author-${m.id}`} disabled={busy} onClick={() => void act(`/api/table/messages/${m.id}/decision`, { approved: true })}>
                        {t("Inoltra agli altri", "Forward to the others")}
                      </button>
                      <button type="button" className="action quiet" aria-describedby={`author-${m.id}`} disabled={busy} onClick={() => void act(`/api/table/messages/${m.id}/decision`, { approved: false })}>
                        {t("Non inoltrare", "Do not forward")}
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ol>
            <p className="sr-only" role="status">
              {waiting > 0 ? t(`Messaggi che aspettano la tua approvazione: ${waiting}`, `Messages that wait for your approval: ${waiting}`) : t(`Messaggi: ${count}`, `Messages: ${count}`)}
            </p>
          </section>

          <section aria-label={t("Intervieni", "Step in")}>
            {problem}
            <form
              className="box"
              onSubmit={(e) => {
                e.preventDefault();
                void act("/api/table/messages", { text }).then((done) => done && setText((now) => (now === text ? "" : now)));
              }}
            >
              <textarea
                value={text}
                maxLength={16000}
                aria-label={t("Scrivi al tavolo", "Write to the table")}
                placeholder={t("Scrivi a tutti", "Write to everybody")}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    if (text.trim() && !busy) e.currentTarget.form?.requestSubmit();
                  }
                }}
              />
              <div className="box-row">
                {models.length > 0 && (
                  <>
                    <select value={model || models[0]} aria-label={t("Modello locale", "Local model")} onChange={(e) => setModel(e.target.value)}>
                      {models.map((m) => (
                        <option key={m}>{m}</option>
                      ))}
                    </select>
                    <button type="button" className="tool" disabled={thinking} onClick={() => void askLocal()}>
                      {thinking ? t("Il modello locale sta scrivendo…", "The local model is writing…") : t("Chiedi il suo parere", "Ask its opinion")}
                    </button>
                  </>
                )}
                <button type="submit" className="action" disabled={busy || !text.trim()}>
                  {t("Invia", "Send")}
                </button>
              </div>
            </form>
            <label className="switch">
              <input type="checkbox" checked={table.approve} disabled={busy} onChange={(e) => void act("/api/table/control", { action: e.target.checked ? "approve_on" : "approve_off" })} />
              {t("Approvo io ogni messaggio", "I approve each message")}
            </label>
            <div className="actions">
              {table.status === "limit" && (
                <button type="button" className="action" disabled={busy} onClick={() => void act("/api/table/control", { action: "extend" })}>
                  {t("Concedi altri messaggi", "Allow more messages")}
                </button>
              )}
              {table.status === "open" && (
                <button type="button" className="action quiet" disabled={busy} onClick={() => void act("/api/table/control", { action: "pause" })}>
                  {t("Metti in pausa", "Pause")}
                </button>
              )}
              {table.status === "paused" && (
                <button type="button" className="action" disabled={busy} onClick={() => void act("/api/table/control", { action: "resume" })}>
                  {t("Riprendi", "Resume")}
                </button>
              )}
              <button type="button" className="action quiet" disabled={!count} onClick={save}>
                {t("Salva la conversazione", "Save the conversation")}
              </button>
              <button type="button" className="tool danger" disabled={busy} onClick={close}>
                {t("Chiudi il tavolo", "Close the table")}
              </button>
              <span className="hint">
                {t("Messaggi degli assistenti:", "Messages of the assistants:")} {table.used}/{table.max_messages}
              </span>
            </div>
            {table.status !== "open" && (
              <p className="hint">
                {table.status === "agreed"
                  ? t("Gli assistenti hanno finito. Per farli continuare, scrivi un messaggio.", "The assistants have finished. To make them go on, write a message.")
                  : t("Gli assistenti si fermano. Quando il tavolo riparte, qui trovi la frase per richiamarli.", "The assistants stop. When the table starts again, you find here the sentence to call them back.")}
              </p>
            )}
            <p className="hint">
              {t(
                "Ogni messaggio, anche il tuo, arriva alle aziende degli assistenti seduti. IBAN, codici fiscali, email e chiavi vengono nascosti; nomi, indirizzi e importi no.",
                "Every message, yours included, reaches the companies of the assistants at the table. IBANs, Italian tax codes, emails and keys are hidden; names, addresses and amounts are not."
              )}
            </p>
          </section>
        </>
      )}
    </div>
  );
};
