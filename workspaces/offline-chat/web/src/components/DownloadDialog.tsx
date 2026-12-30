import React, { useEffect, useRef, useState } from "react";
import { apiJson } from "../lib/api";
import { num, t } from "../lib/lang";
import type { PreparedDownloadInfo } from "../types";

export interface DownloadChoice {
  name: string;
  body: { model_id: string } | { ollama_tag: string } | { custom_url: string };
}

/** The server explains itself in English; the cases a person can act on have their own words. */
export function downloadError(code: string | undefined, message: string): string {
  const known: Record<string, string> = {
    stopped: t("Interrotto. La parte già scaricata resta: potrai continuare da lì.", "Stopped. The part already downloaded is kept: you can go on from there."),
    incomplete: t("Il collegamento è caduto. Riprova: continua da dove era arrivato.", "The connection dropped. Try again: it goes on from where it was."),
    insufficient_disk: t("Non c'è abbastanza spazio sul disco.", "There is not enough disk space."),
    sha256_mismatch: t(
      "Il file arrivato è diverso da quello pubblicato, quindi l'ho cancellato.",
      "The file that arrived differs from the published one, so it was deleted."
    ),
    size_mismatch: t("Il file arrivato non ha la dimensione dichiarata, quindi l'ho cancellato.", "The file that arrived does not have the declared size, so it was deleted."),
    already_downloading: t("Questo modello si sta già scaricando.", "This model is already being downloaded."),
    cloud_model_refused: t(
      "Questo modello gira sui computer di Ollama, non sul tuo: Kryptos Core non lo usa.",
      "This model runs on Ollama's computers, not on yours: Kryptos Core does not use it."
    ),
    blocked_host: t("Questo indirizzo non è tra quelli permessi.", "This address is not among the allowed ones."),
    invalid_token: t("È passato troppo tempo dalla conferma: ricomincia.", "Too much time passed since the check: start again."),
    target_exists: t("Il modello è già presente: ricomincia per confermare la sostituzione.", "The model is already here: start again to confirm the replacement."),
  };
  return known[code ?? ""] || message || t("Scaricamento non riuscito.", "The download failed.");
}

/** Why the check before the download was refused: the server tells it by the status and by what was asked. */
function refusal(status: number, body: DownloadChoice["body"], message: string): string {
  if (message.includes("Ollama's servers")) return downloadError("cloud_model_refused", message);
  if (status === 403 && "custom_url" in body) return downloadError("blocked_host", message);
  if ((status === 400 || status === 403) && !("model_id" in body))
    return t("Questo nome non è valido. Esempi: «qwen3:8b», «hf.co/autore/modello».", "This name is not valid. Examples: “qwen3:8b”, “hf.co/author/model”.");
  if (status === 502) return t("La fonte del modello non risponde o non ha questo file.", "The source of the model does not answer or does not have this file.");
  return message || t(`Non riuscito (errore ${status}).`, `Failed (error ${status}).`);
}

interface Props {
  choice: DownloadChoice;
  onClose: () => void;
  onStart: (prepared: PreparedDownloadInfo) => void;
}

/** Nothing reaches the network before the button that says so. */
export const DownloadDialog: React.FC<Props> = ({ choice, onClose, onStart }) => {
  const box = useRef<HTMLDialogElement>(null);
  const [prepared, setPrepared] = useState<PreparedDownloadInfo | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    box.current?.showModal();
    let current = true;
    apiJson<PreparedDownloadInfo & { error?: string }>("/api/models/download/prepare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(choice.body),
    })
      .then((res) => {
        if (!current) return;
        if (res.ok && res.data.ok) setPrepared(res.data);
        else setError(refusal(res.status, choice.body, res.data?.error ?? ""));
      })
      .catch(() => current && setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding.")));
    return () => {
      current = false;
    };
  }, [choice]);

  const size = prepared?.exact_gb ?? prepared?.estimated_gb;
  const from = prepared?.source_url.replace(/^ollama:\/\//, "Ollama, ").replace(/^https:\/\/([^/]+)\/.*$/, "$1");
  const fit = prepared?.hardware_fit;
  const facts: Array<[string, React.ReactNode]> = prepared
    ? [
        [t("Da dove", "From"), from],
        [
          t("Dimensione", "Size"),
          size == null ? t("la dirà la fonte all'inizio", "the source will tell at the start") : `${prepared.exact_gb == null ? t("circa ", "about ") : ""}${num(size, 1)} GB`,
        ],
        [t("Spazio libero", "Free space"), `${num(prepared.free_disk_gb, 0)} GB`],
        [t("Licenza", "Licence"), prepared.license_spdx === "unknown" ? t("non indicata: controllala alla fonte", "not stated: check it at the source") : prepared.license_spdx],
        [
          t("Memoria", "Memory"),
          !fit || fit.required_gb == null
            ? t("non si sa", "unknown")
            : `${num(fit.required_gb, 1)} GB, ${
                { fits: t("entra", "fits"), partly: t("entra in parte: più lento", "fits partly: slower"), does_not_fit: t("non entra", "does not fit"), unknown: "" }[fit.outcome]
              }`,
        ],
        [
          t("Controllo finale", "Final check"),
          prepared.backend === "ollama"
            ? t("lo fa Ollama", "done by Ollama")
            : prepared.expected_sha256
              ? t("con l'impronta pubblicata", "with the published digest")
              : t("non possibile: la fonte non pubblica un'impronta", "not possible: the source publishes no digest"),
        ],
      ]
    : [];

  return (
    <dialog ref={box} className="sheet" aria-labelledby="sheet-title" onClose={onClose}>
      <h2 id="sheet-title">{t("Scaricare questo modello?", "Download this model?")}</h2>
      <p className="code">{choice.name}</p>
      {!prepared && !error && <p role="status">{t("Leggo dimensione e licenza…", "Reading size and licence…")}</p>}
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      {prepared && (
        <>
          <dl>
            {facts.map(([name, value]) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          {prepared.resume_offset_bytes > 0 && (
            <p>
              {t("Continua da", "It goes on from")} <span className="data">{num(prepared.resume_offset_bytes / 1024 ** 3, 1)} GB</span>.
            </p>
          )}
          {prepared.target_exists && (
            <div className="notice">{t("Questo modello è già sul computer: verrà sostituito.", "This model is already on the computer: it will be replaced.")}</div>
          )}
          {prepared.sufficient_disk === false && <div className="notice error">{downloadError("insufficient_disk", "")}</div>}
          {prepared.backend !== "ollama" && (
            <p>{t("Finisce nella cartella dei modelli. Per usarlo aprilo con LM Studio o llama.cpp.", "It goes to the models folder. To use it, open it with LM Studio or llama.cpp.")}</p>
          )}
        </>
      )}
      <div className="actions">
        {!error && prepared?.sufficient_disk !== false && (
          <button type="button" className="action" disabled={!prepared} onClick={() => {
              if (!prepared) return;
              box.current?.close(); // Gives the keyboard back to the button that opened it.
              onStart(prepared);
            }}>
            {prepared?.target_exists ? t("Scarica e sostituisci", "Download and replace") : t("Collegati e scarica", "Connect and download")}
          </button>
        )}
        <button type="button" className="action quiet" onClick={() => box.current?.close()}>
          {error ? t("Chiudi", "Close") : t("Annulla", "Cancel")}
        </button>
      </div>
    </dialog>
  );
};
