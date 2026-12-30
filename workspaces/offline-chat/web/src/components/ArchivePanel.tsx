import React, { useCallback, useEffect, useRef, useState } from "react";
import { FileUp, X } from "lucide-react";
import { apiJson } from "../lib/api";
import type { Conversation } from "../lib/conversation";
import { sendFile } from "../lib/documents";
import { holdFocus } from "../lib/focus";
import { num, t } from "../lib/lang";
import type { RagStatus } from "../types";

const NAME = /^[A-Za-z0-9_-]{1,64}$/;

/** Documents kept on the disk between one start and the next. They are not encrypted, and this panel says so. */
export const ArchivePanel: React.FC<{ talk: Conversation; accept: string; open: boolean; onClose: () => void }> = ({ talk, accept, open, onClose }) => {
  const [status, setStatus] = useState<RagStatus["vault"]>();
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState("");
  const [asking, setAsking] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const using = talk.settings.archive;

  const load = useCallback(async () => {
    const res = await apiJson<RagStatus & { error?: string }>("/api/rag/status");
    if (res.ok) setStatus(res.data.vault);
    else setError(res.data.error || t("L'archivio non risponde.", "The archive is not responding."));
  }, []);

  useEffect(() => {
    if (open) void load().catch(() => undefined);
  }, [load, open]);

  const add = async (files: File[]) => {
    const back = holdFocus(() => title.current);
    setError("");
    const failed: string[] = [];
    for (const file of files) {
      setBusy(file.name);
      const refused = await sendFile("/api/rag/ingest", file, (content_base64) => ({
        filename: file.name,
        content_base64,
        mode: "vault",
        collection: name.trim(),
      }));
      if (refused) failed.push(refused);
    }
    setBusy("");
    setError(failed.join("\n"));
    back();
    await load().catch(() => undefined);
  };

  const remove = async (collection: string) => {
    const back = holdFocus(() => title.current);
    setAsking("");
    setError("");
    const res = await apiJson<{ error?: string }>("/api/rag/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "vault", collection }),
    });
    if (!res.ok) setError(res.data.error || t("Non cancellato.", "Not deleted."));
    else if (using === collection) talk.set({ archive: "" });
    await load();
    back();
  };

  const archives = Object.entries(status?.collections ?? {});
  return (
    <aside className="sources archive" hidden={!open} aria-label={t("Archivio su disco", "Archive on disk")}>
      <div className="sources-head">
        <h2 ref={title} tabIndex={-1}>{t("Archivio su disco", "Archive on disk")}</h2>
        <button type="button" className="tool" onClick={onClose} aria-label={t("Chiudi", "Close")}>
          <X />
        </button>
      </div>
      <div className="archive-body">
        <p className="warn">
          {t(
            "I documenti messi qui restano sul disco senza cifratura: li può leggere ogni programma che usi con il tuo account. Per quelli riservati usa la conversazione, che li tiene solo in memoria.",
            "Documents placed here stay on the disk without encryption: any program you use with your account can read them. For confidential ones use the conversation, which keeps them in memory only."
          )}
        </p>
        {error && (
          <div className="notice error" role="alert">
            {error.split("\n").map((line) => (
              <div key={line}>{line}</div>
            ))}
          </div>
        )}
        <ul className="archive-list" ref={list}>
          {archives.map(([id, c]) => (
            <li key={id} data-archive={id}>
              <div>
                <b>{id}</b>
                <span className="data">
                  {num(c.documents ?? 0)} {c.documents === 1 ? t("documento", "document") : t("documenti", "documents")}
                </span>
              </div>
              {c.code && <p className="warn">{t("Questo archivio è rovinato e non si può leggere.", "This archive is damaged and cannot be read.")}</p>}
              {asking === id ? (
                <div key="asking">
                  <button type="button" className="tool danger" onClick={() => void remove(id)}>
                    {t("Cancella dal disco", "Delete from the disk")}
                  </button>
                  <button
                    type="button"
                    className="tool"
                    autoFocus
                    onClick={() => {
                      setAsking("");
                      setTimeout(() => list.current?.querySelector<HTMLElement>(`[data-archive="${id}"] [data-delete]`)?.focus(), 0);
                    }}
                  >
                    {t("Tieni", "Keep")}
                  </button>
                </div>
              ) : (
                <div key="actions">
                  <button type="button" className="tool" aria-pressed={using === id} disabled={!c.documents} onClick={() => talk.set({ archive: using === id ? "" : id })}>
                    {using === id ? t("In uso nelle domande", "Used for the questions") : t("Usa nelle domande", "Use for the questions")}
                  </button>
                  <button type="button" className="tool" onClick={() => setName(id)}>
                    {t("Aggiungi qui", "Add here")}
                  </button>
                  <button type="button" className="tool" data-delete onClick={() => setAsking(id)}>
                    {t("Cancella", "Delete")}
                  </button>
                </div>
              )}
            </li>
          ))}
          {status && !archives.length && <li className="none">{t("Nessun archivio.", "No archives.")}</li>}
        </ul>
        <div className="fields">
          <label className="wide">
            <span>{t("Nome dell'archivio", "Name of the archive")}</span>
            <input
              value={name}
              maxLength={64}
              placeholder={t("fornitori", "suppliers")}
              aria-invalid={Boolean(name) && !NAME.test(name)}
              aria-describedby="archive-name-rule"
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <p id="archive-name-rule" className="wide hint">
            {t("Lettere senza accento, numeri, trattini. Con un nome nuovo si crea un archivio nuovo.", "Unaccented letters, numbers, hyphens. A new name creates a new archive.")}
          </p>
          <input
            ref={picker}
            type="file"
            multiple
            hidden
            accept={accept}
            onChange={(e) => {
              void add(Array.from(e.target.files ?? []));
              e.target.value = "";
            }}
          />
          <button type="button" className="action quiet" disabled={!NAME.test(name) || Boolean(busy)} onClick={() => picker.current?.click()}>
            <FileUp size={17} /> {busy ? t("Lettura in corso", "Reading") : t("Salva documenti", "Save documents")}
          </button>
        </div>
        {status?.location && (
          <p className="hint">
            {t("Cartella", "Folder")}: <span className="code">{status.location}</span>
          </p>
        )}
      </div>
    </aside>
  );
};
