import React, { useState } from "react";
import { apiJson } from "../lib/api";
import { t } from "../lib/lang";
import type { ModelInventoryItem, ModelPinShaResponse, ModelVerifyResponse } from "../types";

/** Check of a model file against the digest written down for it (SHA-256, all on this computer). */
export const ModelFile: React.FC<{ file: ModelInventoryItem; onPinned: () => void }> = ({ file, onPinned }) => {
  const [busy, setBusy] = useState(false);
  const [state, setState] = useState<"" | "same" | "changed" | "unknown" | "written">("");
  const [published, setPublished] = useState("");
  const [error, setError] = useState("");

  const send = async <T extends { error?: string }>(path: string, body: object, read: (data: T, status: number) => boolean) => {
    setBusy(true);
    setError("");
    try {
      const res = await apiJson<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!read(res.data, res.status)) setError(res.data?.error || t(`Non riuscito (errore ${res.status}).`, `Failed (error ${res.status}).`));
    } catch {
      setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding."));
    } finally {
      setBusy(false);
    }
  };

  const verify = () =>
    send<ModelVerifyResponse>("/api/models/verify", { path: file.rel_path }, (data) => {
      const next = { VERIFIED: "same", MISMATCH: "changed", UNVERIFIED_NO_MANIFEST: "unknown" }[data.status as string] as typeof state | undefined;
      if (next) setState(next);
      return Boolean(next);
    });

  const pin = () =>
    send<ModelPinShaResponse>("/api/models/pin-sha256", { path: file.rel_path, expected_sha256: published.trim() || null }, (data, status) => {
      if (status === 409) setState("changed");
      if (data.ok) {
        setState("written");
        onPinned();
      }
      return Boolean(data.ok) || status === 409;
    });

  return (
    <div className="file-check">
      {state === "" && (
        <button type="button" className="tool" disabled={busy} onClick={() => void verify()}>
          {busy ? t("Lettura del file…", "Reading the file…") : t("Controlla il file", "Check the file")}
        </button>
      )}
      <div role="status">
        {state === "same" && <span className="state" data-on="true">{t("identico all'impronta registrata", "identical to the recorded digest")}</span>}
        {state === "written" && <span className="state" data-on="true">{t("impronta registrata", "digest recorded")}</span>}
        {state === "changed" && <span className="bad">{t("Il file è diverso dall'impronta: non usarlo.", "The file differs from the digest: do not use it.")}</span>}
        {error && <span className="bad">{error}</span>}
      </div>
      {state === "unknown" && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void pin();
          }}
        >
          <label>
            <span>{t("Impronta SHA-256 pubblicata dalla fonte (facoltativa)", "SHA-256 digest published by the source (optional)")}</span>
            <input className="code" value={published} maxLength={128} spellCheck={false} onChange={(e) => setPublished(e.target.value)} />
          </label>
          <button type="submit" className="tool" disabled={busy}>
            {busy ? t("Lettura del file…", "Reading the file…") : t("Registra l'impronta", "Record the digest")}
          </button>
        </form>
      )}
    </div>
  );
};
