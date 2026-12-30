import React, { useCallback, useEffect, useRef, useState } from "react";
import { TuningAdvice } from "./TuningAdvice";
import { apiJson } from "../lib/api";
import { holdFocus } from "../lib/focus";
import { num, t } from "../lib/lang";
import type { LedgerSnapshot, TelemetryData, TuningBoundsResponse } from "../types";

interface EnginesPanelProps {
  telemetry: TelemetryData | null;
  onRefreshTelemetry: () => void;
}

type Level = "green" | "amber" | "red";
/** About 700 tokens fill a page of text; it is only an order of magnitude and is shown as such. */
const TOKENS_PER_PAGE = 700;

const levelOf = (value: number, zones: { green_max: number; amber_max: number }): Level =>
  value <= zones.green_max ? "green" : value <= zones.amber_max ? "amber" : "red";

const Space: React.FC<{ budget: TuningBoundsResponse["budget"]; memory: number }> = ({ budget, memory }) => {
  const total = budget.vram_total_gb;
  const system = Math.max(0, total - budget.usable_vram_gb);
  const parts = [
    { id: "system", name: t("già occupata", "already in use"), gb: system },
    { id: "weights", name: budget.weights_known && budget.model_name ? budget.model_name : t("modello (stima)", "model (estimate)"), gb: budget.model_weights_gb },
    { id: "memory", name: t("conversazione (stima)", "conversation (estimate)"), gb: memory },
  ];
  const used = parts.reduce((sum, p) => sum + p.gb, 0);
  const scale = Math.max(total, used);
  let x = 0;
  return (
    <div className="space">
      <svg viewBox="0 0 1000 56" preserveAspectRatio="none" aria-hidden="true">
        <rect className="free" width={(total / scale) * 1000} height="56" />
        {parts.map((p) => {
          const width = (p.gb / scale) * 1000;
          const bar = <rect key={p.id} className={p.id} x={x} width={Math.max(0, width - 2)} height="56" />;
          x += width;
          return bar;
        })}
        {used > total && <rect className="over" x={(total / scale) * 1000} width={((used - total) / scale) * 1000} height="56" />}
      </svg>
      <dl>
        {[...parts, { id: used > total ? "over" : "free", name: used > total ? t("mancano", "missing") : t("libera", "free"), gb: Math.abs(total - used) }].map((p) => (
          <div key={p.id}>
            <i className={p.id} />
            <dt>{p.name}</dt>
            <dd className="data">{num(p.gb, 1)} GB</dd>
          </div>
        ))}
      </dl>
    </div>
  );
};

export const EnginesPanel: React.FC<EnginesPanelProps> = ({ telemetry, onRefreshTelemetry }) => {
  const [bounds, setBounds] = useState<TuningBoundsResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [ctx, setCtx] = useState(16384);
  const [heavyRam, setHeavyRam] = useState(12);
  const [quant, setQuant] = useState<"q8_0" | "f16">("q8_0");
  const [running, setRunning] = useState("");
  const [output, setOutput] = useState<{ text: string; details?: string; error?: boolean } | null>(null);
  const controls = useRef<HTMLHeadingElement>(null);
  const [ledger, setLedger] = useState<LedgerSnapshot | null>(null);

  const loadBounds = useCallback(async (kv: "q8_0" | "f16", first = false) => {
    try {
      const res = await apiJson<TuningBoundsResponse>(`/api/system/tuning-bounds?kv_quant=${kv}`);
      if (!res.ok || !res.data?.ok) throw new Error();
      setFailed(false);
      setBounds(res.data);
      if (first) {
        setCtx(res.data.fast_ctx.active || res.data.fast_ctx.recommended);
        setHeavyRam(res.data.heavy_ram_limit_gb.active || res.data.heavy_ram_limit_gb.recommended);
      }
    } catch {
      setFailed(true);
    }
  }, []);

  useEffect(() => {
    void loadBounds("q8_0", true);
    void apiJson<LedgerSnapshot>("/api/ledger").then((res) => res.ok && setLedger(res.data));
  }, [loadBounds]);

  const clearUsage = async () => {
    if (!window.confirm(t("Azzerare il conteggio di tutti i programmi?", "Clear the count of all programs?"))) return;
    const res = await apiJson<LedgerSnapshot>("/api/ledger", { method: "DELETE" }).catch(() => null);
    if (res?.ok) setLedger(res.data);
  };

  const run = async (action: string, name: string, restart = false, warning = "") => {
    if (warning && !window.confirm(warning)) return;
    const back = holdFocus(() => controls.current);
    setRunning(name);
    setOutput(null);
    try {
      const res = await apiJson<{ ok?: boolean; code?: string; error?: string; output?: string; unloaded?: string[] }>("/api/control/engine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ram_limit_gb: heavyRam, ctx, restart }),
      });
      const ok = res.ok && res.data?.ok !== false;
      setOutput({
        text: ok
          ? action === "unload_vram" && res.data.unloaded?.length === 0
            ? t("Nessun modello di Ollama occupava la memoria video.", "No Ollama model was using the video memory.")
            : t("Fatto.", "Done.")
          : {
              ollama_not_found: t("Ollama non è installato, o il sistema non lo trova.", "Ollama is not installed, or the system does not find it."),
              colibri_not_found: t("Il programma «llama-server», che serve a Colibrì, non è installato.", "The “llama-server” program, which Colibri needs, is not installed."),
              colibri_model_not_found: t("Manca il file .gguf del modello per Colibrì.", "The .gguf file of the model for Colibri is missing."),
            }[res.data?.code ?? ""] ||
            res.data?.error ||
            t("Il comando non è riuscito.", "The command failed."),
        details: res.data?.code || action === "unload_vram" && ok ? undefined : res.data?.output,
        error: !ok,
      });
    } catch {
      setOutput({ text: t("Kryptos Core non risponde.", "Kryptos Core is not responding."), error: true });
    } finally {
      setRunning("");
      back();
      onRefreshTelemetry();
      void loadBounds(quant);
    }
  };

  const steps = bounds?.fast_ctx.steps ?? [];
  const step = steps.reduce((best, s, i) => (Math.abs(s - ctx) < Math.abs(steps[best] - ctx) ? i : best), 0);
  const level = bounds ? levelOf(ctx, bounds.fast_ctx.zones) : "green";
  const verdict = {
    green: t("Entra nella memoria video.", "It fits in video memory."),
    amber: t("Entra di misura: se apri altri programmi può rallentare.", "It barely fits: it may slow down if you open other programs."),
    red: t("Non entra: il modello rallenterebbe molto o si fermerebbe.", "It does not fit: the model would become very slow or stop."),
  }[level];

  const backends = telemetry?.backends;
  const heavy = backends?.heavy ?? backends?.heavyMoe;
  const heavyLevel = bounds ? levelOf(heavyRam, bounds.heavy_ram_limit_gb.zones) : "green";
  const engines = [
    { name: "Ollama", data: backends?.ollama },
    { name: "LM Studio", data: backends?.lmstudio },
    { name: t("Colibrì", "Colibri"), data: heavy },
  ];
  const programs = ledger?.entries ?? ledger?.workflows ?? [];
  const gpu = telemetry?.gpu;
  const temperature = gpu?.tempC ?? gpu?.temperatureC;
  const stopsOllama = t(
    "Ollama viene chiuso, anche per gli altri programmi che lo stanno usando. Continuare?",
    "Ollama is closed, also for the other programs that are using it. Continue?"
  );

  return (
    <div className="page">
      <header>
        <h1>{t("Motori e consumi", "Engines and usage")}</h1>
      </header>

      <section aria-labelledby="space-title">
        <h2 id="space-title">{t("Quanto può ricordare il modello", "How much the model can remember")}</h2>
        <p>
          {t(
            "Più testo tiene a mente, più memoria video occupa. Sposta il cursore e guarda se entra.",
            "The more text it keeps in mind, the more video memory it takes. Move the slider and see if it fits."
          )}
        </p>
        {failed && !bounds && (
          <div className="notice error" role="alert">
            {t("Non riesco a leggere le misure di questo computer.", "The measures of this computer cannot be read.")}
            <div>
              <button type="button" className="action quiet" onClick={() => void loadBounds(quant, true)}>
                {t("Riprova", "Try again")}
              </button>
            </div>
          </div>
        )}
        {bounds && (
          <>
            {bounds.budget.vram_total_gb > 0 ? (
              <Space budget={bounds.budget} memory={(ctx / 1024) * bounds.budget.kv_gb_per_1k} />
            ) : (
              <div className="notice">
                {t(
                  "Nessuna scheda video rilevata: i modelli usano la memoria del computer e sono più lenti.",
                  "No graphics card found: models use the computer's memory and are slower."
                )}
              </div>
            )}
            <label className="length">
              <span>{t("Testo tenuto a mente", "Text kept in mind")}</span>
              <span className="figure">
                {num(ctx)}
                <small>
                  {t("token", "tokens")}, {t("circa", "about")} {num(Math.round(ctx / TOKENS_PER_PAGE))} {t("pagine", "pages")}
                </small>
              </span>
              <input
                type="range"
                min={0}
                max={steps.length - 1}
                value={step}
                aria-valuetext={`${num(ctx)} ${t("token", "tokens")}. ${verdict}`}
                onChange={(e) => setCtx(steps[Number(e.target.value)])}
              />
            </label>
            <p className="verdict" data-level={level} role="status">
              {verdict}
            </p>
            <div className="actions">
              <button
                type="button"
                className="action"
                disabled={Boolean(running) || level === "red"}
                onClick={() =>
                  void run(
                    "start_fast",
                    t("Riavvio di Ollama", "Restarting Ollama"),
                    true,
                    t(
                      "Per applicare la modifica Ollama viene riavviato: una risposta in corso si interrompe. Continuare?",
                      "To apply the change Ollama is restarted: an answer in progress stops. Continue?"
                    )
                  )
                }
              >
                {t("Applica e riavvia Ollama", "Apply and restart Ollama")}
              </button>
              {ctx !== bounds.fast_ctx.recommended && (
                <button type="button" className="action quiet" onClick={() => setCtx(bounds.fast_ctx.recommended)}>
                  {t("Usa il valore consigliato", "Use the recommended value")}
                </button>
              )}
            </div>
            <TuningAdvice
              quant={quant}
              onApply={(advice) => {
                setCtx(advice.fast_ctx);
                setHeavyRam(advice.heavy_ram_limit_gb);
              }}
            />
          </>
        )}
      </section>

      <section aria-labelledby="engines-title">
        <h2 id="engines-title" ref={controls} tabIndex={-1}>{t("Motori su questo computer", "Engines on this computer")}</h2>
        <div className="scroll-x">
          <table className="rows">
            <thead>
              <tr>
                <th>{t("Motore", "Engine")}</th>
                <th>{t("Stato", "State")}</th>
                <th>{t("Modello caricato", "Loaded model")}</th>
                <th className="n">{t("Modelli", "Models")}</th>
              </tr>
            </thead>
            <tbody>
              {engines.map(({ name, data }) => (
                <tr key={name}>
                  <td>{name}</td>
                  <td>
                    <span className="state" data-on={Boolean(data?.online)}>
                      {!telemetry ? t("lettura in corso", "reading") : data?.online ? t("acceso", "on") : t("spento", "off")}
                    </span>
                  </td>
                  <td className="code">{data?.activeModel || "–"}</td>
                  <td className="n">{data?.online ? data.models?.length ?? 0 : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="actions">
          {!backends?.ollama?.online && telemetry && (
            <button type="button" className="action" disabled={Boolean(running)} onClick={() => void run("start_fast", t("Avvio di Ollama", "Starting Ollama"))}>
              {t("Avvia Ollama", "Start Ollama")}
            </button>
          )}
          <button
            type="button"
            className="action quiet"
            disabled={Boolean(running)}
            onClick={() => void run("unload_vram", t("Libero la memoria video", "Freeing video memory"))}
          >
            {t("Libera la memoria video", "Free video memory")}
          </button>
          <button
            type="button"
            className="tool danger"
            disabled={Boolean(running)}
            onClick={() => void run("stop_all", t("Arresto dei motori", "Stopping the engines"), false, stopsOllama)}
          >
            {t("Ferma tutti i motori", "Stop all engines")}
          </button>
          {temperature != null && (
            <span className="data">
              {gpu?.name} {num(temperature)} °C
            </span>
          )}
        </div>
        <div role="status">
          {running && <p className="verdict">{running}…</p>}
          {output && (
            <>
              <p className={output.error ? "bad" : "verdict"}>{output.text}</p>
              {output.details && (
                <details open={output.error}>
                  <summary>{t("Che cosa ha risposto il motore", "What the engine answered")}</summary>
                  <pre className="console">{output.details}</pre>
                </details>
              )}
            </>
          )}
        </div>

        {bounds && (
          <details>
            <summary>{t("Modelli molto grandi con Colibrì", "Very large models with Colibri")}</summary>
            <div className="fields">
              <label>
                <span>
                  {t("Memoria del computer da usare", "Computer memory to use")}: <span className="data">{num(heavyRam)} GB</span>
                </span>
                <input
                  type="range"
                  min={bounds.heavy_ram_limit_gb.min}
                  max={bounds.heavy_ram_limit_gb.zones.hard_max}
                  value={heavyRam}
                  onChange={(e) => setHeavyRam(Number(e.target.value))}
                />
              </label>
              <label>
                <span>{t("Precisione della memoria di conversazione", "Precision of the conversation memory")}</span>
                <select
                  value={quant}
                  onChange={(e) => {
                    const next = e.target.value === "f16" ? "f16" : "q8_0";
                    setQuant(next);
                    void loadBounds(next);
                  }}
                >
                  <option value="q8_0">{t("ridotta, occupa la metà", "reduced, takes half the space")} (q8_0)</option>
                  <option value="f16">{t("piena", "full")} (f16)</option>
                </select>
              </label>
            </div>
            <p className="verdict" data-level={heavyLevel}>
              {heavyLevel === "green"
                ? t("Resta memoria per il resto del computer.", "Enough memory is left for the rest of the computer.")
                : t(
                    `Il massimo prudente è ${num(bounds.heavy_ram_limit_gb.max_safe)} GB: oltre, il computer può rallentare molto.`,
                    `The prudent maximum is ${num(bounds.heavy_ram_limit_gb.max_safe)} GB: beyond it the computer may become very slow.`
                  )}
            </p>
            <div className="actions">
              <button
                type="button"
                className="action quiet"
                disabled={Boolean(running) || heavyLevel === "red" || levelOf(ctx, bounds.heavy_ctx.zones) === "red"}
                onClick={() => void run("start_heavy", t("Avvio di Colibrì", "Starting Colibri"), Boolean(heavy?.online), stopsOllama)}
              >
                {heavy?.online ? t("Applica e riavvia Colibrì", "Apply and restart Colibri") : t("Avvia Colibrì", "Start Colibri")}
              </button>
            </div>
          </details>
        )}
      </section>

      <section aria-labelledby="usage-title">
        <h2 id="usage-title">{t("Consumi da quando è acceso", "Usage since it was turned on")}</h2>
        <p>{t("Il conteggio resta in memoria e sparisce allo spegnimento.", "The count stays in memory and disappears when you turn it off.")}</p>
        {programs.length === 0 ? (
          <p className="verdict">{t("Ancora nessuna richiesta.", "No requests yet.")}</p>
        ) : (
          <>
            <div className="scroll-x">
              <table className="rows">
                <thead>
                  <tr>
                    <th>{t("Programma", "Program")}</th>
                    <th className="n">{t("Richieste", "Requests")}</th>
                    <th className="n">{t("Token letti", "Tokens read")}</th>
                    <th className="n">{t("Token scritti", "Tokens written")}</th>
                  </tr>
                </thead>
                <tbody>
                  {programs.map((p) => (
                    <tr key={`${p.app_id}-${p.workflow_id}`}>
                      <td className="code">{p.app_id === "kryptos-core-ui" ? t("Questa finestra", "This window") : `${p.app_id} / ${p.workflow_id}`}</td>
                      <td className="n">{num(p.requests)}</td>
                      <td className="n">{num(p.prompt_tokens)}</td>
                      <td className="n">{num(p.completion_tokens)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="actions">
              <button type="button" className="action quiet" onClick={() => void clearUsage()}>
                {t("Azzera il conteggio", "Clear the count")}
              </button>
            </div>
          </>
        )}
      </section>
    </div>
  );
};
