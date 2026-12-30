import React, { useCallback, useEffect, useRef, useState } from "react";
import { Cpu, Gauge, ListChecks, MessageSquareText, Moon, Plug, Power, ScrollText, Sun, Users } from "lucide-react";
import { ConversationView } from "./components/ConversationView";
import { EnginesPanel } from "./components/EnginesPanel";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Mark } from "./components/Mark";
import { ModelsPanel } from "./components/ModelsPanel";
import { ProgramsPanel } from "./components/ProgramsPanel";
import { PromptsPanel } from "./components/PromptsPanel";
import { QueuePanel } from "./components/QueuePanel";
import { TablePanel } from "./components/TablePanel";
import { apiFetch, apiJson, openSession, startAuthenticatedSseLoop } from "./lib/api";
import { getLang, num, setLang, t, type Lang } from "./lib/lang";
import type {
  AppTab,
  PromptPreset,
  TelemetryData,
} from "./types";

type Area = { id: AppTab; name: () => string; icon: typeof Cpu };

const AREAS: Area[] = [
  { id: "chat", name: () => t("Conversazioni", "Conversations"), icon: MessageSquareText },
  { id: "table", name: () => t("Tavolo comune", "Shared table"), icon: Users },
  { id: "models", name: () => t("Modelli", "Models"), icon: Cpu },
  { id: "prompts", name: () => t("Istruzioni", "Instructions"), icon: ScrollText },
  { id: "batch", name: () => t("Lavori in coda", "Queued jobs"), icon: ListChecks },
  { id: "programs", name: () => t("Programmi collegati", "Connected programs"), icon: Plug },
  { id: "engines", name: () => t("Motori e consumi", "Engines and usage"), icon: Gauge },
];

const Meter: React.FC<{ name: string; used?: number; total?: number }> = ({ name, used, total }) => {
  if (used == null || !total) return null;
  const part = Math.min(1, used / total);
  return (
    <div className={part > 0.9 ? "tight" : undefined}>
      <dt>{name}</dt>
      <dd className="data">
        {num(used, 1)} / {num(total, 0)} GB
      </dd>
      <svg viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true">
        <rect width="100" height="4" />
        <rect width={part * 100} height="4" />
      </svg>
    </div>
  );
};

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<AppTab>("chat");
  const [lang, changeLang] = useState<Lang>(getLang());
  const [darkTheme, setDarkTheme] = useState<boolean>(true);
  const [telemetry, setTelemetry] = useState<TelemetryData | null>(null);
  const [presets, setPresets] = useState<PromptPreset[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string>("");
  const [systemPrompt, setSystemPrompt] = useState<string>("");
  const [shutdownDone, setShutdownDone] = useState<boolean>(false);
  const [sessionLocked, setSessionLocked] = useState<boolean>(false);

  const seen = useRef(new Set<AppTab>());
  seen.current.add(activeTab);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", darkTheme ? "dark" : "light");
  }, [darkTheme]);

  const fetchTelemetry = useCallback(async () => {
    const res = await apiJson<TelemetryData>("/api/system/telemetry");
    if (res.ok) setTelemetry(res.data);
  }, []);

  const loadPresets = useCallback(async () => {
    const res = await apiJson<{ prompts?: PromptPreset[] }>("/api/prompts");
    if (res.ok && Array.isArray(res.data?.prompts)) {
      setPresets(res.data.prompts);
      return res.data.prompts;
    }
    return null;
  }, []);

  /** An instruction in use follows its saved text, unless it was changed in the conversation. */
  const reloadPresets = async () => {
    const before = presets.find((p) => p.id === selectedPresetId);
    const list = await loadPresets();
    if (!before || !list) return;
    const now = list.find((p) => p.id === selectedPresetId);
    if (!now) setSelectedPresetId("");
    else if (systemPrompt.trim() === before.content.trim()) setSystemPrompt(now.content);
  };

  // A file dropped outside the conversation would open in place of the program, and the conversation would be lost.
  useEffect(() => {
    const keep = (e: DragEvent) => {
      if (e.defaultPrevented || !e.dataTransfer?.types.includes("Files")) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "none";
    };
    window.addEventListener("dragover", keep);
    window.addEventListener("drop", keep);
    return () => {
      window.removeEventListener("dragover", keep);
      window.removeEventListener("drop", keep);
    };
  }, []);

  useEffect(() => {
    let stopTel: (() => void) | undefined;
    let cancelled = false;

    const boot = async () => {
      const opened = await openSession(() => setSessionLocked(true));
      if (cancelled) return;
      if (!opened) {
        setSessionLocked(true);
        return;
      }
      await Promise.all([fetchTelemetry(), loadPresets()]);
      if (cancelled) return;

      stopTel = startAuthenticatedSseLoop("/api/system/telemetry/stream", (payload) => {
        setTelemetry(payload as TelemetryData);
      });
    };

    void boot();
    return () => {
      cancelled = true;
      stopTel?.();
    };
  }, [fetchTelemetry, loadPresets]);

  const listed = presets.filter((p) => !p.meta?.shown_in || p.meta.shown_in === lang || p.id === selectedPresetId);

  const handleSelectPreset = (id: string) => {
    setSelectedPresetId(id);
    const found = presets.find((p) => p.id === id);
    if (found || !id) setSystemPrompt(found?.content || "");
  };

  const handleShutdown = async () => {
    if (!window.confirm(
        t(
          "Spegnere Kryptos Core? I documenti in memoria e la conversazione vanno persi, i modelli vengono fermati.",
          "Turn off Kryptos Core? Documents in memory and the conversation are lost, models are stopped."
        )
      )) {
      return;
    }
    try {
      await apiFetch("/api/control/engine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "shutdown_app" }),
      });
    } catch {
      // Ignore connection close
    }
    setShutdownDone(true);
    setTimeout(() => {
      try {
        window.close();
      } catch {
        // Ignore
      }
    }, 400);
  };

  if (shutdownDone || sessionLocked) {
    return (
      <main className="grid h-screen place-items-center bg-bg p-6 text-fg">
        <div className="max-w-md">
          <div className="mb-6 w-10">
            <Mark />
          </div>
          {shutdownDone ? (
            <>
              <h1 className="text-2xl font-semibold">{t("Kryptos Core è spento", "Kryptos Core is off")}</h1>
              <p className="mt-3 text-fg-muted">{t("Puoi chiudere questa pagina.", "You can close this page.")}</p>
            </>
          ) : (
            <>
              <h1 className="text-2xl font-semibold">{t("Serve un nuovo collegamento", "A new link is needed")}</h1>
              <p className="mt-3 text-fg-muted">
                {t(
                  "Per proteggere i documenti, ogni collegamento apre Kryptos Core una sola volta. Riaprilo dalla sua icona, oppure scrivi in un terminale:",
                  "To protect your documents, each link opens Kryptos Core only once. Open it again from its icon, or type in a terminal:"
                )}
              </p>
              <pre className="code mt-4 border-l-2 border-primary py-2 pl-4">kryptos-core open</pre>
            </>
          )}
        </div>
      </main>
    );
  }

  const gpu = telemetry?.gpu;
  const areaButton = ({ id, name, icon: Icon }: Area) => (
    <button key={id} type="button" title={name()} aria-label={name()} aria-current={activeTab === id ? "page" : undefined} onClick={() => setActiveTab(id)}>
      <Icon aria-hidden="true" />
      <span>{name()}</span>
    </button>
  );

  return (
    <div className="shell">
      <nav className="rail" aria-label={t("Aree", "Areas")}>
        <div className="brand">
          <Mark />
          <span>Kryptos Core</span>
        </div>
        <div className="areas">
          {AREAS.map(areaButton)}
        </div>
        <div className="gauges">
          <dl>
            {gpu?.available && (
              <Meter name={t("Memoria video", "Video memory")} used={gpu.vramUsedGb ?? gpu.memoryUsedGb} total={gpu.vramTotalGb ?? gpu.memoryTotalGb} />
            )}
            <Meter
              name={t("Memoria", "Memory")}
              used={telemetry?.ram?.totalGb != null && telemetry.ram.freeGb != null ? telemetry.ram.totalGb - telemetry.ram.freeGb : undefined}
              total={telemetry?.ram?.totalGb}
            />
          </dl>
        </div>
        <div className="rail-foot">
          <button type="button" className="tool" onClick={() => setDarkTheme((d) => !d)} aria-label={darkTheme ? t("Tema chiaro", "Light theme") : t("Tema scuro", "Dark theme")}>
            {darkTheme ? <Sun /> : <Moon />}
          </button>
          <button
            type="button"
            className="tool data"
            aria-label={lang === "it" ? "Switch to English" : "Passa all'italiano"}
            onClick={() => {
              const next = lang === "it" ? "en" : "it";
              setLang(next);
              changeLang(next);
            }}
          >
            {lang === "it" ? "EN" : "IT"}
          </button>
          <button type="button" className="tool" onClick={() => void handleShutdown()} aria-label={t("Spegni", "Turn off")} title={t("Spegni", "Turn off")}>
            <Power />
          </button>
        </div>
      </nav>

      <main className="min-h-0 min-w-0">
        {/* The conversation stays mounted: leaving the area must not lose it, nor stop an answer. */}
        <div className="h-full" hidden={activeTab !== "chat"}>
          <ErrorBoundary>
          <ConversationView
            presets={listed}
            selectedPresetId={selectedPresetId}
            onSelectPreset={handleSelectPreset}
            systemPrompt={systemPrompt}
            onSystemPromptChange={setSystemPrompt}
          />
          </ErrorBoundary>
        </div>
        {/* So do these, once opened: a download goes on, and a text being written is still there. */}
        {seen.current.has("models") && (
          <div className="h-full" hidden={activeTab !== "models"}>
            <ErrorBoundary>
              <ModelsPanel active={activeTab === "models"} />
            </ErrorBoundary>
          </div>
        )}
        {seen.current.has("prompts") && (
          <div className="h-full" hidden={activeTab !== "prompts"}>
            <ErrorBoundary>
              <PromptsPanel
                presets={presets}
                onReloadPresets={reloadPresets}
                onUseInChat={(preset) => {
                  setSelectedPresetId(preset.id);
                  setSystemPrompt(preset.content);
                  setActiveTab("chat");
                }}
              />
            </ErrorBoundary>
          </div>
        )}
        {seen.current.has("batch") && (
          <div className="h-full" hidden={activeTab !== "batch"}>
            <ErrorBoundary>
              <QueuePanel active={activeTab === "batch"} />
            </ErrorBoundary>
          </div>
        )}
        {seen.current.has("table") && (
          <div className="h-full" hidden={activeTab !== "table"}>
            <ErrorBoundary>
              <TablePanel active={activeTab === "table"} onConnect={() => setActiveTab("programs")} />
            </ErrorBoundary>
          </div>
        )}
        <ErrorBoundary key={activeTab}>
        {activeTab === "engines" && <EnginesPanel telemetry={telemetry} onRefreshTelemetry={() => void fetchTelemetry()} />}
        {activeTab === "programs" && <ProgramsPanel />}
        </ErrorBoundary>
      </main>
    </div>
  );
};

export default App;
