import { useCallback, useEffect, useRef, useState } from "react";
import { apiJson, streamGatewayChat } from "./api";
import { sendFile } from "./documents";
import { t } from "./lang";
import { extractThinkSegments } from "./markdown";
import { canAnswer } from "./models";
import type { DocumentSearch, EphemeralDocMeta, RagHit, RagStatus } from "../types";

export type Stage = "searching" | "loading" | "reading" | "thinking" | "writing";

export interface Turn {
  id: string;
  question: string;
  answer: string;
  thinking: string;
  hits: RagHit[];
  /** Documents were attached, but the search found nothing to give to the model. */
  missed: boolean;
  /** How the passages were searched; empty when there were no documents. */
  search: "" | "words" | "meaning" | "preparing";
  /** The documents were deleted before the question: asking again would answer without them. */
  lost?: boolean;
  /** Documents that gave no passage, by name. */
  without: string[];
  /** Documents deleted for lack of use since the question before. */
  expired: number;
  /** Name of the archive on disk that was searched; empty for the documents in memory. */
  archive: string;
  model: string;
  escalated: boolean;
  /** How many personal data were hidden from the model; null when the filter was off. */
  hidden: number | null;
  /** How many of them were put back in the answer, on this screen only. */
  restored: number;
  seconds: number;
  tokens: number;
  end: "open" | "done" | "stopped" | "failed";
  error: string;
}

export interface Settings {
  model: string;
  filter: boolean;
  allowTierSwitch: boolean;
  /** Also search by meaning, when a model for it is installed. */
  meaning: boolean;
  /** Archive on disk to search in place of the documents in memory. */
  archive: string;
  json: boolean;
  temperature: number;
  maxTokens: number;
  appId: string;
  workflowId: string;
}

const DEFAULTS: Settings = {
  model: "auto",
  filter: false,
  allowTierSwitch: true,
  meaning: true,
  archive: "",
  json: false,
  temperature: 0.2, // answers on documents: higher values also make some small models start badly
  maxTokens: 4096,
  appId: "kryptos-core-ui",
  workflowId: "interactive-chat",
};

const DOCS = "/api/chat/ephemeral-docs";

const post = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export function useConversation(systemPrompt: string) {
  const [settings, setSettings] = useState<Settings>(DEFAULTS);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [stage, setStage] = useState<Stage | null>(null);
  const [notice, setNotice] = useState("");
  const [models, setModels] = useState<string[]>([]);
  const [docs, setDocs] = useState<EphemeralDocMeta[]>([]);
  const [meaning, setMeaning] = useState<RagStatus["semantic"]>();
  const [reading, setReading] = useState("");
  const [docError, setDocError] = useState("");
  const abort = useRef<AbortController | null>(null);
  /** The server counts every document that expired: only those after this count are news. */
  const expiredSeen = useRef(0);

  const set = useCallback((part: Partial<Settings>) => setSettings((old) => ({ ...old, ...part })), []);

  const loadModels = useCallback(async () => {
    const res = await apiJson<{ data?: Array<{ id: string }> }>("/v1/models");
    const aliases = ["auto", "local-fast", "local-balanced", "local-heavy"];
    if (res.ok) setModels((res.data.data ?? []).map((m) => m.id).filter((id) => !aliases.includes(id) && canAnswer(id)));
  }, []);

  const loadDocs = useCallback(async () => {
    const list = await apiJson<{ documents?: EphemeralDocMeta[] }>(DOCS);
    if (list.ok) setDocs(list.data.documents ?? []);
  }, []);

  const loadMeaning = useCallback(async () => {
    const res = await apiJson<RagStatus>("/api/rag/status");
    if (res.ok) setMeaning(res.data.semantic);
  }, []);

  // The search by meaning is prepared after the upload: its progress is asked only while there is some.
  useEffect(() => {
    if (docs.length) void loadMeaning();
    else setMeaning(undefined);
  }, [docs, loadMeaning]);
  useEffect(() => {
    if (meaning?.status !== "indexing") return;
    const again = setTimeout(() => void loadMeaning(), 1500);
    return () => clearTimeout(again);
  }, [meaning, loadMeaning]);

  const stopMeaning = async () => {
    await apiJson("/api/rag/index/stop", { method: "POST" });
    await loadMeaning();
  };

  useEffect(() => {
    void loadModels();
    void loadDocs();
  }, [loadModels, loadDocs]);

  /** One file at a time: a file that cannot be read does not stop the others, and is named. */
  const addFiles = async (files: File[]) => {
    setDocError("");
    const failed: string[] = [];
    for (const file of files) {
      setReading(file.name);
      const refused = await sendFile(DOCS, file, (content_base64) => ({ files: [{ filename: file.name, content_base64 }] }));
      if (refused) failed.push(refused);
      await loadDocs().catch(() => undefined); // The file already says that the program does not answer.
    }
    setReading("");
    setDocError(failed.join("\n"));
  };

  const clearDocs = async () => {
    await apiJson(DOCS, { method: "DELETE" });
    expiredSeen.current = 0;
    await loadDocs();
  };

  const ask = async (question: string, before: Turn[] = turns) => {
    const id = `${Date.now()}`;
    const turn: Turn = {
      id,
      question,
      answer: "",
      thinking: "",
      hits: [],
      missed: false,
      search: "",
      without: [],
      expired: 0,
      archive: settings.archive,
      model: "",
      escalated: false,
      hidden: null,
      restored: 0,
      seconds: 0,
      tokens: 0,
      end: "open",
      error: "",
    };
    const patch = (part: Partial<Turn>) =>
      setTurns((old) => old.map((x) => (x.id === id ? { ...x, ...part } : x)));
    const ctrl = new AbortController();
    abort.current = ctrl;
    const t0 = performance.now();
    setTurns([...before, turn]);
    setNotice("");

    const messages: Array<{ role: string; content: string }> = [];
    if (systemPrompt.trim()) messages.push({ role: "system", content: systemPrompt.trim() });
    let raw = "";
    let reasoning = "";
    let error = "";
    let tokens = 0;
    let passages = "";
    try {
      if (docs.length > 0 || settings.archive) {
        setStage("searching");
        const wanted = { query: question, top_k: 4, semantic: settings.meaning };
        const found = await apiJson<DocumentSearch>(settings.archive ? "/api/rag/query" : `${DOCS}/query`, {
          ...post(settings.archive ? { ...wanted, mode: "vault", collection: settings.archive } : wanted),
          signal: ctrl.signal,
        });
        // An answer that looks based on the documents, and is not, is worse than no answer.
        if (!found.ok) throw new Error(found.data.error || `HTTP ${found.status}`);
        const expired = Math.max(0, found.data.coverage.expired - expiredSeen.current);
        if (!settings.archive) expiredSeen.current = found.data.coverage.expired;
        if (found.data.search_status === "expired" || found.data.search_status === "no_documents") {
          await loadDocs();
          if (settings.archive) throw new Error(t("Questo archivio è vuoto.", "This archive is empty."));
          patch({ lost: true });
          throw new Error(
            t(
              "I documenti non sono più in memoria: vengono cancellati dopo 45 minuti senza uso. Caricali di nuovo.",
              "The documents are no longer in memory: they are deleted after 45 minutes without use. Load them again."
            )
          );
        }
        patch({
          hits: found.data.results,
          missed: !found.data.context_message,
          search: found.data.search_mode === "hybrid" ? "meaning" : found.data.semantic.status === "indexing" ? "preparing" : "words",
          without: found.data.coverage.without_passages,
          expired,
        });
        if (expired) await loadDocs();
        passages = found.data.context_message?.content ?? "";
      }
      for (const old of before) {
        // Without its answer the question would be followed by another one, which some models refuse.
        if (!old.answer) continue;
        messages.push({ role: "user", content: old.question }, { role: "assistant", content: old.answer });
      }
      // In one message with the question: some models refuse two messages of the user in a row.
      messages.push({ role: "user", content: passages ? `${passages}\n\n${question}` : question });

      setStage("loading");
      const res = await streamGatewayChat(
        {
          model: settings.model,
          messages,
          stream_options: { include_usage: true }, // without it Ollama does not count the tokens
          temperature: settings.temperature,
          max_tokens: settings.maxTokens > 0 ? settings.maxTokens : undefined,
          ...(settings.json ? { response_format: { type: "json_object" } } : {}),
        },
        {
          "X-Allow-Tier-Switch": String(settings.allowTierSwitch),
          // Sent only when on: without the header the gateway follows KRYPTOS_PROMPT_FIREWALL.
          ...(settings.filter ? { "X-Prompt-Firewall": "true" } : {}),
          "X-Prompt-Firewall-Restore": "true",
          "X-App-Id": settings.appId.trim() || DEFAULTS.appId,
          "X-Workflow-Id": settings.workflowId.trim() || DEFAULTS.workflowId,
        },
        {
          onNotice: setNotice,
          onStage: (s) => {
            if (s === "loading-model") setStage("loading");
            else if (s === "prefilling") setStage("reading");
          },
          onChunk: (chunk) => {
            setNotice("");
            const delta = (
              chunk.choices as
                | Array<{ delta?: { content?: string; reasoning_content?: string; reasoning?: string; thinking?: string } }>
                | undefined
            )?.[0]?.delta;
            reasoning += delta?.reasoning_content ?? delta?.reasoning ?? delta?.thinking ?? "";
            raw += delta?.content ?? "";
            tokens = (chunk.usage as { completion_tokens?: number } | undefined)?.completion_tokens ?? tokens;
            const parts = extractThinkSegments(raw);
            const thinking = [reasoning, parts.thinking].filter(Boolean).join("\n\n");
            if (parts.visible) setStage("writing");
            else if (thinking) setStage("thinking");
            patch({
              answer: parts.visible,
              thinking,
              ...(typeof chunk.model === "string" ? { model: chunk.model } : {}),
            });
          },
          onRestored: (restored) => patch({ restored }),
          onError: (message) => {
            error = message;
          },
        },
        ctrl.signal
      );
      const hidden = res.headers.get("x-prompt-firewall-redactions");
      const resolved = res.headers.get("x-resolved-model");
      patch({
        ...(resolved ? { model: resolved } : {}),
        escalated: Boolean(res.headers.get("x-cascade-escalated-from")),
        hidden: hidden === null ? null : Number(hidden),
      });
      if (!error && !raw && !reasoning) error = t("Il modello non ha scritto nulla.", "The model wrote nothing.");
    } catch (err) {
      if ((err as Error).name !== "AbortError") error = (err as Error).message;
    } finally {
      abort.current = null;
      setStage(null);
      setNotice("");
      patch({
        seconds: (performance.now() - t0) / 1000,
        tokens,
        error,
        end: error ? "failed" : ctrl.signal.aborted ? "stopped" : "done",
      });
    }
  };

  return {
    settings,
    set,
    turns,
    stage,
    notice,
    models,
    docs,
    passages: docs.reduce((sum, d) => sum + (d.chunk_count ?? 0), 0),
    meaning,
    stopMeaning,
    reading,
    docError,
    dismissDocError: () => setDocError(""),
    loadModels,
    addFiles,
    clearDocs,
    ask,
    again: () => {
      const last = turns[turns.length - 1];
      if (last) void ask(last.question, turns.slice(0, -1));
    },
    stop: () => abort.current?.abort(),
    clear: () => setTurns([]),
  };
}

export type Conversation = ReturnType<typeof useConversation>;
