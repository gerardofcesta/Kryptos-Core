import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { DownloadDialog, downloadError, type DownloadChoice } from "./DownloadDialog";
import { ModelCompare } from "./ModelCompare";
import { ModelFile } from "./ModelFile";
import { apiJson, streamSsePost } from "../lib/api";
import { canAnswer } from "../lib/models";
import { getLang, num, t } from "../lib/lang";
import type {
  DiscoveredLocalModel,
  FitOutcome,
  HardwareFitInfo,
  HardwareWizardResponse,
  ModelCatalogResponse,
  ModelInventoryItem,
  ModelInventoryResponse,
  ModelPullProgressEvent,
  PreparedDownloadInfo,
} from "../types";

interface OwnModel {
  key: string;
  name: string;
  gb?: number;
  place: string;
  fit?: HardwareFitInfo;
  file?: ModelInventoryItem;
}

type Registry = { ollama?: { online?: boolean; models?: Array<{ name?: string; size_gb?: number }> } };

const ROLES = [
  { id: "", name: () => t("tutti", "all") },
  { id: "fast_tools", name: () => t("conversazione e risposte strutturate", "chat and structured answers") },
  { id: "general", name: () => t("uso generale", "general use") },
  { id: "heavy_moe", name: () => t("lavori lunghi in coda", "long queued jobs") },
  { id: "embeddings", name: () => t("ricerca nei documenti", "search in documents") },
];

const fitWords = (outcome: FitOutcome) =>
  ({
    fits: t("entra", "fits"),
    partly: t("entra in parte, più lento", "fits partly, slower"),
    does_not_fit: t("non entra", "does not fit"),
    unknown: t("non si sa", "unknown"),
  })[outcome];

/** Every model is drawn on the same scale, and the mark is the memory of this computer. */
const Fit: React.FC<{ fit?: HardwareFitInfo; limit: number; scale: number }> = ({ fit, limit, scale }) => {
  if (!fit || fit.required_gb == null) return <span className="fit-text">{fitWords("unknown")}</span>;
  const width = Math.min(100, (fit.required_gb / scale) * 100);
  const mark = (limit / scale) * 100;
  return (
    <div className="fit">
      <svg viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">
        <rect className="room" y="2" width={mark} height="6" />
        <rect className="need" y="2" width={Math.min(width, mark)} height="6" />
        {width > mark && <rect className={fit.outcome === "partly" ? "outside" : "over"} x={mark} y="2" width={width - mark} height="6" />}
        <rect className="mark" x={mark - 0.4} width="0.8" height="10" />
      </svg>
      <span className="fit-text">
        <span className="data">{num(fit.required_gb, 1)} GB</span>, {fitWords(fit.outcome)}
      </span>
    </div>
  );
};

export const ModelsPanel: React.FC<{ active: boolean }> = ({ active }) => {
  const [catalog, setCatalog] = useState<ModelCatalogResponse | null>(null);
  const [registry, setRegistry] = useState<Registry | null>(null);
  const [inventory, setInventory] = useState<ModelInventoryResponse | null>(null);
  const [found, setFound] = useState<DiscoveredLocalModel[]>([]);
  const [advice, setAdvice] = useState<HardwareWizardResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const [role, setRole] = useState("");
  const [other, setOther] = useState("");
  const [choice, setChoice] = useState<DownloadChoice | null>(null);
  const [download, setDownload] = useState<{ name: string; event: ModelPullProgressEvent | null; error: string } | null>(null);
  const [downloading, setDownloading] = useState(false);
  const stop = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    try {
      const [cat, reg, inv, disc, wiz] = await Promise.all([
        apiJson<ModelCatalogResponse>("/api/models/catalog"),
        apiJson<Registry>("/api/registry/local"),
        apiJson<ModelInventoryResponse>("/api/models/inventory"),
        apiJson<{ models?: DiscoveredLocalModel[] }>("/api/models/discover-local"),
        apiJson<HardwareWizardResponse>("/api/system/hardware-wizard"),
      ]);
      setFailed(!cat.ok || !reg.ok || !inv.ok);
      if (cat.ok) setCatalog(cat.data);
      if (reg.ok) setRegistry(reg.data);
      if (inv.ok) setInventory(inv.data);
      if (disc.ok) setFound(disc.data.models ?? []);
      if (wiz.ok) setAdvice(wiz.data);
    } catch {
      setFailed(true);
    }
  }, []);

  // Read again at every visit: engines are turned on and models installed elsewhere too.
  useEffect(() => {
    if (active) void load();
  }, [load, active]);

  const online = Boolean(registry?.ollama?.online);
  const lang = getLang();
  const own = useMemo<OwnModel[]>(() => {
    const byName = new Map(found.filter((m) => m.source === "ollama").map((m) => [m.name.toLowerCase(), m]));
    const fromOllama: OwnModel[] = online
      ? (registry?.ollama?.models ?? []).flatMap((m) =>
          m.name ? [{ key: `ollama:${m.name}`, name: m.name, gb: m.size_gb, place: "Ollama", fit: byName.get(m.name.toLowerCase())?.hardware_fit }] : []
        )
      : [...byName.values()].map((m) => ({ key: m.path, name: m.name, gb: m.size_gb, place: "Ollama", fit: m.hardware_fit }));
    return [
      ...fromOllama,
      ...(inventory?.models ?? []).map((m) => ({ key: m.rel_path, name: m.rel_path, gb: m.size_gb, place: t("cartella dei modelli", "models folder"), file: m })),
      ...found
        .filter((m) => m.source !== "ollama")
        .map((m) => ({
          key: m.path,
          name: m.name,
          gb: m.size_gb,
          place: m.source.startsWith("lm") ? "LM Studio" : "Hugging Face",
          fit: m.hardware_fit,
        })),
    ];
    // The names of the places follow the language.
  }, [found, inventory, lang, online, registry]);

  const hardware = catalog?.hardware;
  const limit = hardware?.vram_total_gb || hardware?.ram_total_gb || 0;
  const needs = (catalog?.models ?? []).map((m) => m.hardware_fit?.required_gb ?? 0);
  const scale = Math.max(limit * 1.25, Math.min(Math.max(0, ...needs), limit * 2)) || 1;
  const advised = [advice?.recommended_models.fast, advice?.recommended_models.balanced].filter(Boolean);
  const listed = (catalog?.models ?? []).filter((m) => !role || m.role === role);

  const start = async (prepared: PreparedDownloadInfo, name: string) => {
    setChoice(null);
    setDownloading(true);
    setDownload({ name, event: null, error: "" });
    const control = new AbortController();
    stop.current = control;
    const fail = (message: string, code?: string) => setDownload((d) => d && { ...d, error: downloadError(code, message) });
    let last: ModelPullProgressEvent | null = null;
    try {
      await streamSsePost(
        "/api/models/download/start",
        { download_token: prepared.download_token, confirm_authorize: true, confirm_overwrite: prepared.target_exists },
        (raw) => {
          last = raw as unknown as ModelPullProgressEvent;
          if (last.stage === "error") fail(last.error || "", last.code);
          else setDownload((d) => d && { ...d, event: last });
        },
        fail,
        control.signal
      );
      if (!last) fail("", "incomplete");
    } catch {
      fail("", control.signal.aborted ? "stopped" : "incomplete");
    } finally {
      stop.current = null;
      setDownloading(false);
      void load();
    }
  };

  const event = download?.event;
  const done = event?.stage === "completed" && !download?.error;

  return (
    <div className="page">
      <header>
        <h1>{t("Modelli", "Models")}</h1>
      </header>

      {failed && (
        <div className="notice error" role="alert">
          {t("Non riesco a leggere i modelli di questo computer.", "The models on this computer cannot be read.")}
          <div>
            <button type="button" className="action quiet" onClick={() => void load()}>
              {t("Riprova", "Try again")}
            </button>
          </div>
        </div>
      )}

      {download && (
        <section aria-labelledby="download-title">
          <h2 id="download-title">
            {download.error
              ? t("Scaricamento interrotto", "Download stopped")
              : done
                ? t("Modello pronto", "Model ready")
                : event?.stage === "verifying"
                  ? t("Controllo del file", "Checking the file")
                  : t("Scaricamento in corso", "Downloading")}
            : <span className="code">{download.name}</span>
          </h2>
          <progress className="line" value={done ? 100 : event?.pct ?? 0} max={100} aria-label={download.name} />
          <div role="status">
            {download.error ? (
              <p className="verdict" data-level="red">
                {download.error}
              </p>
            ) : done ? (
              <p className="verdict">
                {event.backend === "ollama"
                  ? t("Ollama ha controllato i suoi file. Puoi già sceglierlo nelle conversazioni.", "Ollama checked its own files. You can already choose it in conversations.")
                  : event.verified
                    ? t("Il file è identico a quello pubblicato.", "The file is identical to the published one.")
                    : t("La fonte non pubblica un'impronta: non posso dire se il file è identico.", "The source publishes no digest: there is no way to check that the file is identical.")}
              </p>
            ) : (
              <p className="verdict data">
                {event?.total ? `${num((event.completed ?? 0) / 1024 ** 3, 1)} / ${num(event.total / 1024 ** 3, 1)} GB` : t("collegamento", "connecting")}
              </p>
            )}
          </div>
          <div className="actions">
            {downloading ? (
              <button type="button" className="action quiet" onClick={() => stop.current?.abort()}>
                {t("Interrompi", "Stop")}
              </button>
            ) : (
              <button type="button" className="action quiet" onClick={() => setDownload(null)}>
                {t("Chiudi", "Close")}
              </button>
            )}
          </div>
        </section>
      )}

      <section aria-labelledby="own-title">
        <h2 id="own-title">{t("Su questo computer", "On this computer")}</h2>
        {registry && !online && (
          <p>{t("Ollama è spento: i suoi modelli si possono vedere ma non usare.", "Ollama is off: its models can be seen but not used.")}</p>
        )}
        {inventory && registry && own.length === 0 && (
          <p>{t("Ancora nessun modello. Scegline uno qui sotto.", "No models yet. Choose one below.")}</p>
        )}
        {own.length > 0 && (
          <div className="scroll-x">
            <table className="rows">
              <thead>
                <tr>
                  <th>{t("Modello", "Model")}</th>
                  <th className="wide-only">{t("Dove si trova", "Where it is")}</th>
                  <th className="n">{t("Su disco", "On disk")}</th>
                  <th>{t("Memoria", "Memory")}</th>
                </tr>
              </thead>
              <tbody>
                {own.map((m) => (
                  <tr key={m.key}>
                    <td className="code">{m.name}</td>
                    <td className="wide-only">{m.place}</td>
                    <td className="n">{m.gb == null ? "–" : `${num(m.gb, 1)} GB`}</td>
                    <td>{m.file ? <ModelFile file={m.file} onPinned={() => void load()} /> : <Fit fit={m.fit} limit={limit} scale={scale} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <ModelCompare models={online ? (registry?.ollama?.models ?? []).flatMap((m) => (m.name && canAnswer(m.name) ? [m.name] : [])) : []} online={online} />

      <section aria-labelledby="catalog-title">
        <h2 id="catalog-title">{t("Da scaricare", "To download")}</h2>
        <p>
          {limit > 0 &&
            (hardware?.vram_total_gb
              ? t(`Il segno sulla barra è la memoria della tua scheda video: ${num(limit)} GB. `, `The mark on the bar is the memory of your graphics card: ${num(limit)} GB. `)
              : t(`Il segno sulla barra è la memoria del computer: ${num(limit)} GB. `, `The mark on the bar is the memory of the computer: ${num(limit)} GB. `))}
          {t("Le misure sono stime, per una conversazione di circa sei pagine.", "The figures are estimates, for a conversation of about six pages.")}
        </p>
        {advice && !advice.recommended_models.fast && (
          <div className="notice">{t("Nessun modello dell'elenco entra bene in questo computer.", "No model in the list fits well in this computer.")}</div>
        )}
        <div className="fields narrow">
          <label>
            <span>{t("A che cosa serve", "What it is for")}</span>
            <select value={role} onChange={(e) => setRole(e.target.value)}>
              {ROLES.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name()}
                </option>
              ))}
            </select>
          </label>
        </div>
        <ul className="models">
          {listed.map((m) => (
            <li key={m.id}>
              <div>
                <b>{m.name}</b>
                {m.ollama_tag && advised.includes(m.ollama_tag) && <span className="tag">{t("consigliato qui", "advised here")}</span>}
                <p>{(getLang() === "it" && m.summary_it) || m.summary}</p>
              </div>
              <Fit fit={m.hardware_fit} limit={limit} scale={scale} />
              {m.installed ? (
                <span className="state" data-on="true">
                  {t("già presente", "already here")}
                </span>
              ) : (
                <button type="button" className="action quiet" disabled={downloading || !m.has_download_source} onClick={() => setChoice({ name: m.name, body: { model_id: m.id } })}>
                  {t("Scarica", "Download")}
                </button>
              )}
            </li>
          ))}
        </ul>
        <form
          className="other"
          onSubmit={(e) => {
            e.preventDefault();
            const wanted = other.trim();
            const known = catalog?.models.find((m) => m.ollama_tag === wanted);
            setChoice({
              name: wanted,
              body: known ? { model_id: known.id } : /^https?:/i.test(wanted) ? { custom_url: wanted } : { ollama_tag: wanted },
            });
          }}
        >
          <label htmlFor="other-model">{t("Un altro modello", "Another model")}</label>
          <p id="other-hint">
            {t(
              "Il nome che ha in Ollama, «hf.co/autore/modello» per uno di Hugging Face, oppure l'indirizzo https di un file .gguf.",
              "Its name in Ollama, “hf.co/author/model” for one on Hugging Face, or the https address of a .gguf file."
            )}
          </p>
          <div className="ask">
            <input id="other-model" className="code" value={other} maxLength={512} spellCheck={false} aria-describedby="other-hint" onChange={(e) => setOther(e.target.value)} />
            <button type="submit" className="action quiet" disabled={downloading || !other.trim()}>
              {t("Controlla", "Check")}
            </button>
          </div>
        </form>
      </section>

      {choice && <DownloadDialog choice={choice} onClose={() => setChoice(null)} onStart={(prepared) => void start(prepared, choice.name)} />}
    </div>
  );
};
