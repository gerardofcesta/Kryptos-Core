import React from "react";
import type { Conversation, Turn } from "../lib/conversation";
import { num, t } from "../lib/lang";

type State = "idle" | "active" | "done" | "skipped" | "error";

/** Where the data is, step by step. Every value comes from the gateway: what is not known is not shown. */
export const Trace: React.FC<{ talk: Conversation; turn: Turn | undefined }> = ({ talk, turn }) => {
  const { docs, passages, stage, reading, settings } = talk;
  const ended = turn && turn.end !== "open";
  const pages = docs.reduce((sum, d) => sum + (d.page_count || 0), 0);
  const inModel = stage === "loading" || stage === "reading" || stage === "thinking";

  const steps: Array<{ name: string; value: string; state: State }> = [
    {
      name: t("Documenti", "Documents"),
      value: reading
        ? t(`Leggo ${reading}`, `Reading ${reading}`)
        : settings.archive
          ? t(`archivio ${settings.archive}`, `archive ${settings.archive}`)
          : docs.length
          ? `${docs.length} · ${num(pages)} ${pages === 1 ? t("pagina", "page") : t("pagine", "pages")}`
          : t("nessuno", "none"),
      state: turn?.lost && !docs.length ? "error" : reading ? "active" : docs.length || settings.archive ? "done" : turn ? "skipped" : "idle",
    },
    {
      name: t("Passaggi", "Passages"),
      value:
        turn?.hits.length && stage !== "searching"
          ? turn.archive
            ? `${turn.hits.length} ${turn.hits.length === 1 ? t("scelto", "chosen") : t("scelti", "chosen")}`
            : `${turn.hits.length} ${turn.hits.length === 1 ? t("scelto su", "chosen of") : t("scelti su", "chosen of")} ${num(passages)}`
          : passages
            ? num(passages)
            : "–",
      state: stage === "searching" ? "active" : turn?.hits.length ? "done" : turn ? "skipped" : "idle",
    },
    {
      name: t("Dati personali", "Personal data"),
      value:
        turn?.hidden != null
          ? turn.hidden === 1 ? t("1 nascosto", "1 hidden") : t(`${turn.hidden} nascosti`, `${turn.hidden} hidden`)
          : settings.filter
            ? t("filtro acceso", "filter on")
            : t("filtro spento", "filter off"),
      state: !turn ? "idle" : turn.hidden != null ? "done" : stage && settings.filter ? "active" : "skipped",
    },
    {
      name: t("Modello", "Model"),
      value:
        stage === "loading"
          ? t("in preparazione", "getting ready")
          : stage === "reading"
            ? t("legge la domanda", "reading the question")
            : stage === "thinking"
              ? t("ragiona", "reasoning")
              : turn?.model || settings.model,
      state: inModel ? "active" : turn?.end === "failed" && !turn.lost ? "error" : stage === "writing" || (ended && turn.answer) ? "done" : "idle",
    },
    {
      name: t("Risposta", "Answer"),
      value:
        stage === "writing"
          ? t("in scrittura", "writing")
          : ended && turn.answer
            ? [`${num(turn.seconds, 1)} s`, turn.tokens ? `${num(turn.tokens)} ${t("token", turn.tokens === 1 ? "token" : "tokens")}` : ""].filter(Boolean).join(" · ")
            : "–",
      state: stage === "writing" ? "active" : ended && turn.answer ? "done" : "idle",
    },
  ];

  // Said by a screen reader: which step is running, then how it ended. An error is announced by its own notice.
  const running = steps.find((s) => s.state === "active");
  const spoken = running ? `${running.name}: ${running.value}` : turn?.end === "done" ? t("Risposta pronta", "Answer ready") : "";

  return (
    <>
    <ol className="trace" aria-label={t("Percorso dei dati", "Path of the data")}>
      {steps.map((s) => (
        <li key={s.name} data-state={s.state}>
          <i aria-hidden="true" />
          <span>{s.name}</span>
          <span className="data" title={s.value}>
            {s.value}
          </span>
        </li>
      ))}
    </ol>
    <p className="sr-only" role="status">
      {spoken}
    </p>
    </>
  );
};
