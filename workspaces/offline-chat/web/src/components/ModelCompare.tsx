import React, { useEffect, useRef, useState } from "react";
import { apiFetch, apiJson, streamSsePost } from "../lib/api";
import { num, t } from "../lib/lang";
import { saveFile } from "../lib/save";
import type { CompareEvent, CompareResult, Spread } from "../types";

const TESTS = [
  { id: "speed", name: () => t("Velocità", "Speed") },
  { id: "json", name: () => t("Risposte in JSON", "Answers in JSON") },
  { id: "citation", name: () => t("Pagina giusta citata", "Right page cited") },
  { id: "not_found", name: () => t("Ammette che la risposta non c'è", "Admits the answer is missing") },
  { id: "extraction", name: () => t("Importi e date", "Amounts and dates") },
  { id: "instructions", name: () => t("Istruzioni seguite", "Instructions followed") },
];
const MAX_MODELS = 6;

const refusal = (code: string | undefined, message: string) =>
  ({
    already_running: t("Un confronto è già in corso.", "A comparison is already running."),
    batch_running: t("Un lavoro in coda sta usando il motore: mettilo in pausa, poi confronta.", "A queued job is using the engine: pause it, then compare."),
    backend_offline: t("Ollama non risponde: accendilo e riprova.", "Ollama is not responding: turn it on and try again."),
    not_enough_memory: t("memoria libera insufficiente", "not enough free memory"),
    not_a_chat_model: t("non scrive testo: serve solo alla ricerca", "it writes no text: it is only for search"),
  })[code ?? ""] || message;

const phaseWords = (e: CompareEvent) => {
  const part = e.step && e.of ? ` ${e.step}/${e.of}` : "";
  return (
    {
      freeing_memory: t("libero la memoria", "freeing memory"),
      loading: t("carico il modello", "loading the model"),
      warm_up: t("riscaldamento", "warming up"),
      speed: t("misuro la velocità", "measuring speed") + part,
      quality: t("prova di qualità", "quality test") + part,
    }[e.phase ?? "loading"] ?? ""
  );
};

const Range: React.FC<{ value?: Spread | null; unit: string }> = ({ value, unit }) =>
  value ? (
    <span title={t(`da ${num(value.min)} a ${num(value.max)}`, `from ${num(value.min)} to ${num(value.max)}`)}>
      {num(value.median)} {unit}
    </span>
  ) : (
    <>–</>
  );

export const ModelCompare: React.FC<{ models: string[]; online: boolean }> = ({ models, online }) => {
  const [chosen, setChosen] = useState<string[]>([]);
  const [tests, setTests] = useState<string[]>(TESTS.map((test) => test.id));
  const [questions, setQuestions] = useState<Array<{ question: string; expected: string }>>([]);
  const [freeOthers, setFreeOthers] = useState(false);
  const [running, setRunning] = useState(false);
  const [now, setNow] = useState<CompareEvent | null>(null);
  const [place, setPlace] = useState({ index: 0, total: 0 });
  const [results, setResults] = useState<CompareResult[]>([]);
  const [card, setCard] = useState("");
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const [prompts, setPrompts] = useState<Record<string, string>>({});
  const asked = useRef<Array<{ question: string }>>([]);

  useEffect(() => {
    if (!results.length || Object.keys(prompts).length) return;
    void apiJson<{ tests?: Array<{ id: string; prompt: string }> }>("/api/benchmark/compare/tests")
      .then((res) => res.ok && setPrompts(Object.fromEntries((res.data.tests ?? []).map((test) => [test.id, test.prompt]))))
      .catch(() => undefined);
  }, [prompts, results.length]);

  const toggle = (list: string[], id: string, on: boolean) => (on ? [...list, id] : list.filter((x) => x !== id));
  const selected = chosen.filter((m) => models.includes(m));
  const own = questions.filter((q) => q.question.trim() && q.expected.trim());

  const start = async () => {
    setRunning(true);
    setError("");
    setResults([]);
    setCard("");
    setNow(null);
    asked.current = own;
    let ended = false;
    try {
      await streamSsePost(
        "/api/benchmark/compare",
        { models: selected, tests, questions: own, unload_others: freeOthers },
        (raw) => {
          const e = raw as unknown as CompareEvent;
          if (e.stage === "model_started") setPlace({ index: e.index ?? 0, total: e.total ?? 0 });
          if (e.stage === "progress") setNow(e);
          if (e.stage === "model_finished" && e.result) setResults((r) => [...r, e.result as CompareResult]);
          if (e.stage === "error") setError(e.error || "");
          if (e.results) {
            ended = true;
            setResults(e.results);
            setCard(e.stage === "completed" ? e.card_markdown ?? "" : "");
          }
        },
        (message, code) => {
          ended = true;
          setError(refusal(code, message));
        }
      );
      if (!ended) throw new Error();
    } catch {
      setError(t("Il confronto si è interrotto.", "The comparison stopped."));
    } finally {
      setRunning(false);
    }
  };

  // The stream then closes by itself, with what was measured until here.
  const cancel = () =>
    void apiFetch("/api/benchmark/compare/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).catch(() => undefined);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(card);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError(t("Copia non riuscita: usa «Salva».", "Copy failed: use “Save”."));
    }
  };

  const fastest = Math.max(0, ...results.map((r) => r.speed?.write_tok_s?.median ?? 0));
  const promptOf = (id: string) => prompts[id] ?? asked.current[Number(id.replace("custom-", "")) - 1]?.question ?? id;

  return (
    <section aria-labelledby="compare-title">
      <h2 id="compare-title">{t("Quale va meglio qui", "Which works best here")}</h2>
      <p>
        {t(
          "Misura i modelli uno alla volta su questo computer. Velocità e memoria sono misure vere; le prove di qualità sono poche e brevi: mostrano i limiti evidenti, non quale modello è migliore.",
          "It measures the models one at a time on this computer. Speed and memory are real measures; the quality tests are few and short: they show evident limits, not which model is better."
        )}
      </p>
      {!online || models.length === 0 ? (
        <p className="verdict">{t("Serve Ollama acceso con almeno un modello.", "It needs Ollama running with at least one model.")}</p>
      ) : (
        <>
          <div className="choices">
            <fieldset className="grants" disabled={running}>
              <legend>{t(`Modelli (al massimo ${MAX_MODELS})`, `Models (at most ${MAX_MODELS})`)}</legend>
              {models.map((m) => (
                <label key={m}>
                  <input
                    type="checkbox"
                    checked={selected.includes(m)}
                    disabled={!selected.includes(m) && selected.length >= MAX_MODELS}
                    onChange={(e) => setChosen(toggle(selected, m, e.target.checked))}
                  />
                  <span className="code">{m}</span>
                </label>
              ))}
            </fieldset>
            <fieldset className="grants" disabled={running}>
              <legend>{t("Prove", "Tests")}</legend>
              {TESTS.map((test) => (
                <label key={test.id}>
                  <input type="checkbox" checked={tests.includes(test.id)} onChange={(e) => setTests(toggle(tests, test.id, e.target.checked))} />
                  {test.name()}
                </label>
              ))}
            </fieldset>
          </div>
          <details>
            <summary>{t("Aggiungi domande tue", "Add your own questions")}</summary>
            <p>{t("La prova è superata se la risposta contiene le parole attese. Le domande non vengono salvate.", "The test passes if the answer contains the expected words. Questions are not saved.")}</p>
            {questions.map((q, i) => (
              <div className="fields pair" key={i}>
                {(["question", "expected"] as const).map((field) => (
                  <label key={field}>
                    <span>{field === "question" ? t("Domanda", "Question") : t("Parole attese", "Expected words")}</span>
                    <input
                      value={q[field]}
                      maxLength={field === "question" ? 8000 : 200}
                      disabled={running}
                      onChange={(e) => setQuestions((all) => all.map((x, k) => (k === i ? { ...x, [field]: e.target.value } : x)))}
                    />
                  </label>
                ))}
                <button type="button" className="tool" disabled={running} onClick={() => setQuestions((all) => all.filter((_, k) => k !== i))}>
                  {t("Togli", "Remove")}
                </button>
              </div>
            ))}
            <button type="button" className="action quiet" disabled={running || questions.length >= 20} onClick={() => setQuestions((all) => [...all, { question: "", expected: "" }])}>
              {t("Aggiungi una domanda", "Add a question")}
            </button>
          </details>
          <label className="switch">
            <input type="checkbox" checked={freeOthers} disabled={running} onChange={(e) => setFreeOthers(e.target.checked)} />
            {t("Se serve memoria, chiudi anche i modelli aperti da altri programmi", "If memory is needed, also close models opened by other programs")}
          </label>
          <div className="actions">
            {running ? (
              <button type="button" className="action quiet" onClick={cancel}>
                {t("Interrompi", "Stop")}
              </button>
            ) : (
              <button type="button" className="action" disabled={!selected.length || (!tests.length && !own.length)} onClick={() => void start()}>
                {selected.length > 1 ? t("Confronta", "Compare") : t("Misura", "Measure")}
              </button>
            )}
            <span role="status" className="data">
              {running && now ? `${place.index}/${place.total} ${now.model}: ${phaseWords(now)}` : running ? t("inizio…", "starting…") : ""}
            </span>
          </div>
        </>
      )}
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}

      {results.length > 0 && (
        <>
          <div className="scroll-x">
            <table className="rows">
              <thead>
                <tr>
                  <th>{t("Modello", "Model")}</th>
                  <th>{t("Scrittura", "Writing")}</th>
                  <th className="n">{t("Lettura", "Reading")}</th>
                  <th className="n">{t("Prima parola", "First word")}</th>
                  <th className="n">{t("Memoria", "Memory")}</th>
                  <th>{t("Prove superate", "Tests passed")}</th>
                </tr>
              </thead>
              <tbody>
                {results.map((r) => {
                  const pace = r.speed?.write_tok_s;
                  const at = (value: number) => (fastest ? (value / fastest) * 100 : 0);
                  return (
                    <tr key={r.model}>
                      <td className="code">{r.model}</td>
                      {r.status !== "ok" && !r.speed && !r.quality ? (
                        <td colSpan={5} className={r.status === "error" ? "bad" : undefined}>
                          {r.status === "cancelled" ? t("interrotto", "stopped") : refusal(r.code, r.error ?? "")}
                        </td>
                      ) : (
                        <>
                          <td>
                            <div className="fit">
                              {pace && (
                                <svg viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
                                  <rect className="need" y="2" width={at(pace.median)} height="6" />
                                </svg>
                              )}
                              <span className="fit-text data">
                                <Range value={pace} unit={t("token/s", "tokens/s")} />
                              </span>
                            </div>
                          </td>
                          <td className="n">
                            <Range value={r.speed?.read_tok_s} unit={t("token/s", "tokens/s")} />
                          </td>
                          <td className="n">
                            <Range value={r.speed?.first_token_ms} unit="ms" />
                          </td>
                          <td className="n">{r.memory ? `${num(r.memory.total_gb, 1)} GB` : "–"}</td>
                          <td>
                            {r.quality ? (
                              <span className="passed">
                                <span aria-hidden="true">
                                  {r.quality.answers.map((a) => (
                                    <i key={a.id} data-hit={a.passed || undefined} />
                                  ))}
                                </span>
                                <span className="data">
                                  {r.quality.passed} {t("su", "of")} {r.quality.total}
                                </span>
                              </span>
                            ) : (
                              "–"
                            )}
                          </td>
                        </>
                      )}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {results
            .filter((r) => r.quality?.answers.some((a) => !a.passed))
            .map((r) => (
              <details key={r.model}>
                <summary>
                  {t("Prove non superate da", "Tests not passed by")} <span className="code">{r.model}</span>
                </summary>
                <ul className="missed">
                  {r.quality?.answers
                    .filter((a) => !a.passed)
                    .map((a) => (
                      <li key={a.id}>
                        <pre>{promptOf(a.id)}</pre>
                        <pre className="given">{a.answer || t("(nessuna risposta)", "(no answer)")}</pre>
                      </li>
                    ))}
                </ul>
              </details>
            ))}
          {card && (
            <div className="actions">
              <button type="button" className="action quiet" onClick={() => void copy()}>
                {copied ? t("Copiata", "Copied") : t("Copia la scheda da condividere", "Copy the card to share")}
              </button>
              <button type="button" className="tool" onClick={() => saveFile(t("kryptos-confronto.md", "kryptos-comparison.md"), card, "text/markdown;charset=utf-8")}>
                {t("Salva", "Save")}
              </button>
              <span className="hint">{t("Contiene scheda video, versioni, nomi dei modelli e risultati. Nessuna domanda né risposta.", "It holds graphics card, versions, model names and results. No questions or answers.")}</span>
            </div>
          )}
        </>
      )}
    </section>
  );
};
