import React, { useState } from "react";
import { apiJson } from "../lib/api";
import { num, t } from "../lib/lang";
import type { TuningAdvisorResponse } from "../types";

interface TuningAdviceProps {
  quant: "q8_0" | "f16";
  onApply: (advice: TuningAdvisorResponse["recommended"]) => void;
}

export const TuningAdvice: React.FC<TuningAdviceProps> = ({ quant, onApply }) => {
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [advice, setAdvice] = useState<TuningAdvisorResponse | null>(null);

  const ask = async () => {
    setBusy(true);
    setFailed(false);
    try {
      const res = await apiJson<TuningAdvisorResponse>("/api/system/tuning-advisor", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, kv_quant: quant, use_llm: true }),
      });
      if (!res.ok || !res.data?.ok) throw new Error();
      setAdvice(res.data);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <details>
      <summary>{t("Chiedi un consiglio sulle impostazioni", "Ask for advice on the settings")}</summary>
      <form
        className="ask"
        onSubmit={(e) => {
          e.preventDefault();
          void ask();
        }}
      >
        <input
          aria-label={t("Domanda", "Question")}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder={t("Perché rallenta con i testi lunghi?", "Why does it slow down with long texts?")}
        />
        <button type="submit" className="action quiet" disabled={busy || !question.trim()}>
          {busy ? t("Un momento…", "One moment…") : t("Chiedi", "Ask")}
        </button>
      </form>
      {failed && (
        <div className="notice error" role="alert">
          {t("Il consiglio non è arrivato. Riprova.", "The advice did not arrive. Try again.")}
        </div>
      )}
      {advice && (
        <div className="advice" role="status">
          <p>{advice.explanation}</p>
          {advice.warnings.map((warning) => (
            <p key={warning} className="verdict" data-level="amber">
              {warning}
            </p>
          ))}
          <p className="verdict">
            {advice.mode === "llm+kb"
              ? t("Scritto dal modello locale, con i limiti calcolati da Kryptos Core.", "Written by the local model, within the limits computed by Kryptos Core.")
              : t("Preso dalla guida interna: nessun modello ha risposto.", "Taken from the built-in guide: no model answered.")}
          </p>
          <button type="button" className="action quiet" onClick={() => onApply(advice.recommended)}>
            {t("Porta il cursore a", "Move the slider to")} <span className="data">{num(advice.recommended.fast_ctx)} {t("token", "tokens")}</span>
          </button>
        </div>
      )}
    </details>
  );
};
