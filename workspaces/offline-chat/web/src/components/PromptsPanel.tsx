import React, { useRef, useState } from "react";
import { Plus } from "lucide-react";
import { apiJson } from "../lib/api";
import { holdFocus } from "../lib/focus";
import { getLang, t } from "../lib/lang";
import type { PromptPreset } from "../types";

interface PromptsPanelProps {
  presets: PromptPreset[];
  onReloadPresets: () => Promise<void>;
  onUseInChat: (preset: PromptPreset) => void;
}

const EMPTY: PromptPreset = { id: "", name: "", description: "", recommended_temperature: 0.7, language: "it", version: "1.0", content: "" };

const fileName = (name: string) =>
  name
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60);

/** The server explains itself in English; the cases a person can act on have their own words. */
const refusal = (code: string | undefined, message: string | undefined, status: number): string =>
  ({
    invalid_id: t("Questo nome non va bene: servono almeno due lettere o numeri.", "This name does not work: it needs at least two letters or digits."),
    reserved_name: t("Windows non permette un file con questo nome: scegline un altro.", "Windows does not allow a file with this name: choose another one."),
    protected: t("Fa parte di Kryptos Core: salvane una copia con un altro nome.", "It is part of Kryptos Core: save a copy with another name."),
    invalid_text: t("Il testo contiene caratteri che non si possono salvare.", "The text contains characters that cannot be saved."),
    write_failed: t("Il file non si può modificare sul disco.", "The file cannot be changed on the disk."),
    not_found: t("Questa istruzione non c'è più sul disco.", "This instruction is no longer on the disk."),
  })[code ?? ""] || message || t(`Non riuscito (errore ${status}).`, `Failed (error ${status}).`);

export const PromptsPanel: React.FC<PromptsPanelProps> = ({ presets, onReloadPresets, onUseInChat }) => {
  const [saved, setSaved] = useState<PromptPreset>(EMPTY);
  const [draft, setDraft] = useState<PromptPreset>(EMPTY);
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const title = useRef<HTMLInputElement>(null);

  const listed = presets.filter((p) => !p.meta?.shown_in || p.meta.shown_in === getLang());
  const isNew = !saved.id;
  const id = saved.id || fileName(draft.name);
  const taken = isNew && presets.some((p) => p.id === id);
  const changed = JSON.stringify(draft) !== JSON.stringify(saved);
  const set = (part: Partial<PromptPreset>) => setDraft((d) => ({ ...d, ...part }));

  const open = (preset: PromptPreset) => {
    if (changed && !window.confirm(t("Le modifiche non salvate vanno perse. Continuare?", "Unsaved changes will be lost. Continue?"))) return;
    // Not the whole file as it was read: sent back, it would win over what is written here.
    const { raw: _raw, meta: _meta, ...fields } = preset as PromptPreset & { raw?: string; meta?: unknown };
    const full = { ...EMPTY, ...fields };
    setSaved(full);
    setDraft(full);
    setMessage(null);
  };

  const send = async (run: () => Promise<{ ok: boolean; status: number; data: { ok?: boolean; error?: string; code?: string } }>, done: string, next: PromptPreset) => {
    const back = holdFocus(() => title.current);
    setBusy(true);
    setMessage(null);
    try {
      const res = await run();
      if (!res.ok || res.data?.ok === false) {
        setMessage({ text: refusal(res.data?.code, res.data?.error, res.status), error: true });
        return;
      }
      await onReloadPresets();
      setSaved(next);
      setDraft(next);
      setMessage({ text: done });
    } catch {
      setMessage({ text: t("Kryptos Core non risponde.", "Kryptos Core is not responding."), error: true });
    } finally {
      setBusy(false);
      back();
    }
  };

  const save = () => {
    const next = { ...draft, id, name: draft.name.trim() || id };
    return send(
      () => apiJson("/api/prompts/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(next) }),
      t("Salvata.", "Saved."),
      next
    );
  };

  const remove = () => {
    if (!window.confirm(t(`Eliminare «${saved.name}»? Il file viene cancellato dal computer.`, `Delete “${saved.name}”? The file is removed from this computer.`))) return;
    return send(() => apiJson(`/api/prompts/${encodeURIComponent(saved.id)}`, { method: "DELETE" }), t("Eliminata.", "Deleted."), EMPTY);
  };

  return (
    <div className="split">
      <aside className="split-list" aria-label={t("Istruzioni salvate", "Saved instructions")}>
        <div className="split-head">
          <h1>{t("Istruzioni", "Instructions")}</h1>
          <button type="button" className="tool" onClick={() => open(EMPTY)}>
            <Plus aria-hidden="true" /> {t("Nuova", "New")}
          </button>
        </div>
        {listed.length === 0 && <p className="none">{t("Nessuna istruzione salvata.", "No saved instructions.")}</p>}
        <ul>
          {listed.map((p) => (
            <li key={p.id}>
              <button type="button" aria-current={saved.id === p.id ? "true" : undefined} onClick={() => open(p)}>
                <b>{p.name || p.id}</b>
                <span>{p.description || p.content.split("\n").find((line) => line.trim() && !line.startsWith("#")) || p.id}</span>
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <form
        className="split-main editor"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <label className="title-field">
          <span className="sr-only">{t("Nome", "Name")}</span>
          <input ref={title} value={draft.name} onChange={(e) => set({ name: e.target.value })} placeholder={t("Nome dell'istruzione", "Name of the instruction")} />
        </label>
        <label className="text-field">
          <span className="sr-only">{t("Testo dell'istruzione", "Instruction text")}</span>
          <textarea
            value={draft.content}
            onChange={(e) => set({ content: e.target.value })}
            placeholder={t(
              "Scrivi come deve comportarsi il modello. Per esempio: rispondi in tre frasi e cita sempre la pagina.",
              "Write how the model should behave. For example: answer in three sentences and always cite the page."
            )}
          />
        </label>
        <details>
          <summary>{t("Altri dati", "More details")}</summary>
          <div className="fields">
            <label className="wide">
              <span>{t("Descrizione", "Description")}</span>
              <input value={draft.description ?? ""} onChange={(e) => set({ description: e.target.value })} />
            </label>
            <label>
              <span>{t("Lingua", "Language")}</span>
              <input value={draft.language ?? ""} onChange={(e) => set({ language: e.target.value })} />
            </label>
            <label>
              <span>{t("Versione", "Version")}</span>
              <input value={draft.version ?? ""} onChange={(e) => set({ version: e.target.value })} />
            </label>
          </div>
        </details>
        <footer className="editor-foot">
          <button type="submit" className="action" disabled={busy || !id || taken || !draft.content.trim() || !changed || saved.protected}>
            {t("Salva", "Save")}
          </button>
          <button type="button" className="action quiet" disabled={!draft.content.trim()} onClick={() => onUseInChat({ ...draft, id: changed ? "" : id })}>
            {t("Usa nella conversazione", "Use in the conversation")}
          </button>
          {!isNew && !saved.protected && (
            <button type="button" className="tool danger" disabled={busy} onClick={() => void remove()}>
              {t("Elimina", "Delete")}
            </button>
          )}
          <p role="status" className={message?.error || taken ? "bad" : undefined}>
            {taken
              ? t("Esiste già un'istruzione con questo nome.", "An instruction with this name already exists.")
              : message?.text ||
                (saved.protected
                  ? t("Fa parte di Kryptos Core: si può usare, non modificare.", "It is part of Kryptos Core: you can use it, not change it.")
                  : id && <span className="code">{id}.md</span>)}
          </p>
        </footer>
      </form>
    </div>
  );
};
