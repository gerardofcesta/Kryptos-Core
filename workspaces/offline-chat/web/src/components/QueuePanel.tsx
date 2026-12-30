import React, { useCallback, useEffect, useRef, useState } from "react";
import { FileUp } from "lucide-react";
import { apiFetch, apiJson } from "../lib/api";
import { canAnswer } from "../lib/models";
import { holdFocus } from "../lib/focus";
import { getLang, num, t } from "../lib/lang";
import { saveFile } from "../lib/save";
import type { BatchJobItem, BatchWatchdogStatus } from "../types";

const TASKS = [
  { id: "translate_paragraphs", name: () => t("Tradurre", "Translate") },
  { id: "bulk_summarize", name: () => t("Riassumere", "Summarize") },
  { id: "jsonl_extract", name: () => t("Estrarre dati in JSON", "Extract data as JSON") },
  { id: "code_docstring_audit", name: () => t("Commentare codice", "Comment code") },
];
const LANGUAGES = [
  { id: "Italian", name: () => t("italiano", "Italian") },
  { id: "English", name: () => t("inglese", "English") },
  { id: "French", name: () => t("francese", "French") },
  { id: "German", name: () => t("tedesco", "German") },
  { id: "Spanish", name: () => t("spagnolo", "Spanish") },
];
const ALIASES = [
  { id: "local-fast", name: () => t("veloce", "fast") },
  { id: "local-balanced", name: () => t("equilibrato", "balanced") },
  { id: "local-heavy", name: () => t("molto grande, con Colibrì", "very large, with Colibri") },
];
const ACTIVE = ["queued", "running", "paused_watchdog"];

const stateWords = (status: string) =>
  ({
    queued: t("In attesa", "Waiting"),
    running: t("In corso", "Running"),
    paused: t("In pausa", "Paused"),
    paused_watchdog: t("In pausa per proteggere il computer", "Paused to protect the computer"),
    completed: t("Finito", "Finished"),
    completed_with_errors: t("Finito, con parti non riuscite", "Finished, with failed parts"),
    cancelled: t("Annullato", "Cancelled"),
    failed: t("Fermato da un errore", "Stopped by an error"),
  })[status] ?? status;

const timeLeft = (seconds: number) => {
  if (seconds < 90) return t("Mancano meno di due minuti", "Less than two minutes left");
  const time = seconds < 5400 ? `${num(Math.round(seconds / 60))} min` : `${num(seconds / 3600, 1)} ${t("ore", "hours")}`;
  return t(`Mancano circa ${time}`, `About ${time} left`);
};

const Job: React.FC<{ job: BatchJobItem; busy: boolean; onAct: (job: BatchJobItem, action: "pause" | "resume" | "cancel" | "delete") => void; onError: (text: string) => void }> = ({
  job,
  busy,
  onAct,
  onError,
}) => {
  const [open, setOpen] = useState(false);
  const [parts, setParts] = useState<BatchJobItem["chunks"] | null>(null);
  const total = Math.max(1, job.total_chunks);
  const done = (job.completed_chunks / total) * 100;
  const failed = ((job.failed_chunks ?? 0) / total) * 100;
  const task = TASKS.find((x) => x.id === job.task_type)?.name() ?? job.task_type;
  const started = new Date(job.created_at).toLocaleString(getLang() === "it" ? "it-IT" : "en-GB", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });

  // An open result follows the job: it is read again when a part ends or is tried again.
  useEffect(() => {
    if (!open) return setParts(null);
    let current = true;
    apiJson<{ job?: BatchJobItem; error?: string }>(`/api/batch/jobs/${encodeURIComponent(job.job_id)}`)
      .then((res) => {
        if (!current) return;
        if (res.ok && res.data.job) setParts(res.data.job.chunks ?? []);
        else onError(res.data?.error || t("Il risultato non si può leggere.", "The result cannot be read."));
      })
      .catch(() => current && onError(t("Kryptos Core non risponde.", "Kryptos Core is not responding.")));
    return () => {
      current = false;
    };
  }, [open, job.job_id, job.status, job.completed_chunks, job.failed_chunks, onError]);

  const save = async (format: "md" | "json" | "csv") => {
    try {
      const res = await apiFetch(`/api/batch/jobs/${encodeURIComponent(job.job_id)}/export?format=${format}`);
      if (!res.ok) throw new Error();
      saveFile(`${job.job_id}.${format}`, await res.blob());
    } catch {
      onError(t("Il file non è stato salvato.", "The file was not saved."));
    }
  };

  return (
    <li>
      <div className="job-head">
        <b>
          {task}
          {job.task_type === "translate_paragraphs" && `, ${LANGUAGES.find((l) => l.id === job.target_language)?.name() ?? job.target_language}`}
        </b>
        <span className="data">
          {job.model}, {started}
        </span>
      </div>
      <svg className="parts" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
        <rect className="room" width="100" height="10" />
        <rect className="need" width={done} height="10" />
        <rect className="over" x={done} width={failed} height="10" />
      </svg>
      <p className={job.status === "failed" ? "bad" : undefined}>
        {stateWords(job.status)}. {t("Parti fatte:", "Parts done:")} <span className="data">{num(job.completed_chunks)}</span> {t("su", "of")}{" "}
        <span className="data">{num(job.total_chunks)}</span>
        {(job.failed_chunks ?? 0) > 0 && (
          <>
            , {t("non riuscite:", "failed:")} <span className="data">{num(job.failed_chunks)}</span>
          </>
        )}
        {job.status === "running" && job.eta_seconds ? `. ${timeLeft(job.eta_seconds)}` : ""}
      </p>
      {job.status === "paused_watchdog" && <p>{t("Riparte da solo quando il computer torna nei limiti.", "It starts again by itself when the computer is back within its limits.")}</p>}
      {job.error && job.status === "failed" && <pre className="console bad">{job.error}</pre>}
      {job.checkpoint_error && (
        <p className="verdict" data-level="amber">
          {t("Il lavoro va avanti, ma non riesco a salvarlo su disco.", "The job goes on, but it cannot be saved to disk.")}
        </p>
      )}
      <div className="actions">
        {job.status === "running" && (
          <button type="button" className="action quiet" disabled={busy} onClick={() => onAct(job, "pause")}>
            {t("Pausa", "Pause")}
          </button>
        )}
        {["paused", "failed", "completed_with_errors"].includes(job.status) && (
          <button type="button" className="action quiet" disabled={busy} onClick={() => onAct(job, "resume")}>
            {job.status === "completed_with_errors" ? t("Riprova le parti non riuscite", "Try the failed parts again") : t("Riprendi", "Resume")}
          </button>
        )}
        {job.completed_chunks > 0 && (
          <>
            <button type="button" className="action quiet" aria-expanded={open} onClick={() => setOpen(!open)}>
              {open ? t("Chiudi il risultato", "Close the result") : t("Leggi il risultato", "Read the result")}
            </button>
            {(["md", "csv", "json"] as const).map((format) => (
              <button key={format} type="button" className="tool" aria-label={t(`Salva in ${format}`, `Save as ${format}`)} onClick={() => void save(format)}>
                .{format}
              </button>
            ))}
          </>
        )}
        {[...ACTIVE, "paused"].includes(job.status) ? (
          <button type="button" className="tool danger" disabled={busy} onClick={() => onAct(job, "cancel")}>
            {t("Annulla", "Cancel")}
          </button>
        ) : (
          <button type="button" className="tool danger" disabled={busy} onClick={() => onAct(job, "delete")}>
            {t("Elimina", "Delete")}
          </button>
        )}
      </div>
      {parts && (
        <div className="result">
          {parts.map((part) =>
            part.status === "done" ? (
              <p key={part.index}>{part.output_text}</p>
            ) : part.status === "error" ? (
              <p key={part.index} className="bad">
                {t(`Parte ${part.index + 1} non riuscita`, `Part ${part.index + 1} failed`)}: {part.error}
              </p>
            ) : null
          )}
        </div>
      )}
    </li>
  );
};

export const QueuePanel: React.FC<{ active: boolean }> = ({ active }) => {
  const [task, setTask] = useState("translate_paragraphs");
  const [language, setLanguage] = useState(getLang() === "it" ? "Italian" : "English");
  const [model, setModel] = useState("local-fast");
  const [models, setModels] = useState<string[]>([]);
  const [instruction, setInstruction] = useState("");
  const [text, setText] = useState("");
  const [keep, setKeep] = useState(false);
  const [partChars, setPartChars] = useState(0);
  const [jobs, setJobs] = useState<BatchJobItem[] | null>(null);
  const [guard, setGuard] = useState<BatchWatchdogStatus | null>(null);
  const [limits, setLimits] = useState<{ temp: string; ram: string } | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const title = useRef<HTMLHeadingElement>(null);

  const refresh = useCallback(async () => {
    try {
      const res = await apiJson<{ jobs?: BatchJobItem[]; watchdog?: BatchWatchdogStatus }>("/api/batch/jobs");
      if (!res.ok) return;
      setJobs(res.data.jobs ?? []);
      const next = res.data.watchdog;
      if (next) {
        setGuard(next);
        // Only the first time: a refresh must not undo what is being typed.
        setLimits((old) => old ?? { temp: String(next.thresholds.max_gpu_temp_c), ram: String(next.thresholds.min_free_ram_gb) });
      }
    } catch {
      // The next refresh tries again; an action says when the program does not answer.
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    void refresh();
    void apiJson<{ ollama?: { models?: Array<{ name?: string }> } }>("/api/registry/local")
      .then((res) => res.ok && setModels((res.data.ollama?.models ?? []).flatMap((m) => (m.name && canAnswer(m.name) ? [m.name] : []))))
      .catch(() => undefined);
  }, [refresh, active]);

  useEffect(() => {
    void apiJson<{ effective_chunk_chars?: number }>(`/api/batch/sizing?model=${encodeURIComponent(model)}`)
      .then((res) => res.ok && setPartChars(res.data.effective_chunk_chars ?? 0))
      .catch(() => undefined);
  }, [model]);

  const working = jobs?.some((j) => ACTIVE.includes(j.status)) ?? false;
  useEffect(() => {
    if (!working || !active) return;
    const timer = window.setInterval(() => void refresh(), 1500);
    return () => window.clearInterval(timer);
  }, [refresh, working, active]);

  const send = async (url: string, method: "POST" | "DELETE", body: object): Promise<boolean> => {
    const back = holdFocus(() => title.current);
    setBusy(true);
    setError("");
    try {
      const res = await apiJson<{ error?: string; code?: string }>(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const comparing = t(
        "Un confronto fra modelli sta usando il motore: aspetta che finisca o fermalo.",
        "A comparison of models is using the engine: wait for it to end or stop it."
      );
      if (!res.ok) setError((res.data?.code === "comparison_running" && comparing) || res.data?.error || t(`Non riuscito (errore ${res.status}).`, `Failed (error ${res.status}).`));
      return res.ok;
    } catch {
      setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding."));
      return false;
    } finally {
      setBusy(false);
      void refresh().then(back);
    }
  };

  const start = async () => {
    const ok = await send("/api/batch/jobs", "POST", {
      task_type: task,
      model,
      target_language: language,
      instruction,
      input_text: text,
      persist_checkpoint: keep,
    });
    if (ok) setText("");
  };

  const act = (job: BatchJobItem, action: "pause" | "resume" | "cancel" | "delete") => {
    if (action === "cancel" && !window.confirm(t("Annullare il lavoro? Le parti già fatte restano leggibili.", "Cancel the job? The parts already done stay readable."))) return;
    if (action === "delete" && !window.confirm(t("Eliminare il lavoro e il suo risultato? Non si può recuperare.", "Delete the job and its result? It cannot be recovered."))) return;
    const url = `/api/batch/jobs/${encodeURIComponent(job.job_id)}`;
    void send(action === "delete" ? url : `${url}/${action}`, action === "delete" ? "DELETE" : "POST", {});
  };

  const saveLimits = async () => {
    if (!limits) return;
    const temp = Number(limits.temp);
    const ram = Number(limits.ram);
    if (await send("/api/batch/watchdog", "POST", { max_gpu_temp_c: temp, cooldown_gpu_temp_c: temp - 8, min_free_ram_gb: ram, resume_free_ram_gb: ram * 1.25 })) {
      setSaved(true);
      setTimeout(() => setSaved(false), 2500);
    }
  };

  const load = async (files: FileList | null) => {
    const texts = await Promise.all([...(files ?? [])].map((file) => file.text()));
    if (texts.some((x) => x.includes("\u0000"))) setError(t("Qui si possono aprire solo file di testo.", "Only text files can be opened here."));
    else setText((old) => [old, ...texts].filter(Boolean).join("\n\n"));
  };

  const parts = partChars && text.trim() ? Math.ceil(text.length / partChars) : 0;
  const blind = guard?.unknown_sensors ?? [];

  return (
    <div className="page">
      <header>
        <h1>{t("Lavori in coda", "Queued jobs")}</h1>
      </header>

      <section aria-labelledby="new-job">
        <h2 id="new-job">{t("Nuovo lavoro", "New job")}</h2>
        <p>
          {t(
            "Per testi troppo lunghi per una conversazione: vengono divisi in parti e lavorati una alla volta, anche di notte.",
            "For texts too long for a conversation: they are split into parts and worked on one at a time, also overnight."
          )}
        </p>
        <form
          className="connect"
          onSubmit={(e) => {
            e.preventDefault();
            void start();
          }}
        >
          <div className="fields">
            <label>
              <span>{t("Che cosa fare", "What to do")}</span>
              <select value={task} onChange={(e) => setTask(e.target.value)}>
                {TASKS.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name()}
                  </option>
                ))}
              </select>
            </label>
            {task === "translate_paragraphs" && (
              <label>
                <span>{t("In quale lingua", "Into which language")}</span>
                <select value={language} onChange={(e) => setLanguage(e.target.value)}>
                  {LANGUAGES.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name()}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              <span>{t("Modello", "Model")}</span>
              <select value={model} onChange={(e) => setModel(e.target.value)}>
                {ALIASES.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name()}
                  </option>
                ))}
                {models.map((x) => (
                  <option key={x} value={x}>
                    {x}
                  </option>
                ))}
              </select>
            </label>
            <label className="wide">
              <span>{t("Indicazioni (facoltative)", "Directions (optional)")}</span>
              <input value={instruction} maxLength={2000} onChange={(e) => setInstruction(e.target.value)} />
            </label>
            <label className="wide">
              <span>{t("Testo", "Text")}</span>
              <textarea rows={8} value={text} onChange={(e) => setText(e.target.value)} />
            </label>
          </div>
          <label className="switch">
            <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
            {t("Conserva testo e risultato sul disco, per continuare dopo un riavvio", "Keep text and result on disk, to go on after a restart")}
          </label>
          <div className="actions">
            <button type="submit" className="action" disabled={busy || !text.trim()}>
              {t("Avvia", "Start")}
            </button>
            <button type="button" className="action quiet" onClick={() => picker.current?.click()}>
              <FileUp size={16} aria-hidden="true" /> {t("Apri file di testo", "Open text files")}
            </button>
            <input
              ref={picker}
              type="file"
              hidden
              multiple
              accept=".txt,.md,.csv,.json,.jsonl,.py,.js,.ts,.tsx,.java,.c,.cpp,.cs,.go,.rs,.sql,.html,.css"
              onChange={(e) => {
                void load(e.target.files);
                e.target.value = "";
              }}
            />
            {parts > 0 && (
              <span className="data">
                {parts === 1 ? t("una parte", "one part") : t(`circa ${num(parts)} parti`, `about ${num(parts)} parts`)}
              </span>
            )}
          </div>
        </form>
        {error && (
          <div className="notice error" role="alert">
            {error}
          </div>
        )}
      </section>

      <section aria-labelledby="jobs-title">
        <h2 id="jobs-title" ref={title} tabIndex={-1}>{t("Lavori", "Jobs")}</h2>
        {jobs?.length === 0 && <p>{t("Ancora nessun lavoro.", "No jobs yet.")}</p>}
        <ul className="jobs">
          {jobs?.map((job) => (
            <Job key={job.job_id} job={job} busy={busy} onAct={act} onError={setError} />
          ))}
        </ul>
      </section>

      {guard && limits && (
        <section aria-labelledby="guard-title">
          <h2 id="guard-title">{t("Protezione del computer", "Protection of the computer")}</h2>
          <p>
            {t(
              "Se la scheda video scalda troppo o la memoria sta per finire, i lavori vanno in pausa e poi ripartono da soli.",
              "If the graphics card gets too hot or memory is about to run out, jobs are paused and then start again by themselves."
            )}
          </p>
          <p className="verdict" data-level={guard.triggered ? "amber" : undefined}>
            {t("Adesso", "Now")}:{" "}
            <span className="data">
              {guard.gpu_temp_c == null ? t("temperatura non leggibile", "temperature not readable") : `${num(guard.gpu_temp_c)} °C`},{" "}
              {guard.free_ram_gb == null ? t("memoria non leggibile", "memory not readable") : `${num(guard.free_ram_gb, 1)} GB ${t("liberi", "free")}`}
            </span>
          </p>
          {blind.length > 0 && (
            <p className="verdict" data-level="amber">
              {t("Quello che non si può leggere non viene sorvegliato.", "What cannot be read is not watched.")}
            </p>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void saveLimits();
            }}
          >
            <div className="fields narrow connect">
              <label>
                <span>{t("Pausa sopra questa temperatura (°C, 50-95)", "Pause above this temperature (°C, 50-95)")}</span>
                <input type="number" required min={50} max={95} value={limits.temp} onChange={(e) => setLimits({ ...limits, temp: e.target.value })} />
              </label>
              <label>
                <span>{t("Pausa sotto i GB liberi", "Pause below free GB")}</span>
                <input type="number" required min={1} max={128} step="any" value={limits.ram} onChange={(e) => setLimits({ ...limits, ram: e.target.value })} />
              </label>
            </div>
            <div className="actions">
              <button type="submit" className="action quiet" disabled={busy}>
                {t("Salva i limiti", "Save the limits")}
              </button>
              <span role="status">{saved && t("Salvati fino allo spegnimento.", "Saved until you turn it off.")}</span>
            </div>
          </form>
        </section>
      )}
    </div>
  );
};
