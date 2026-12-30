import React, { useCallback, useEffect, useRef, useState } from "react";
import { apiJson } from "../lib/api";
import { holdFocus } from "../lib/focus";
import { getLang, t } from "../lib/lang";
import type { AccessKey, AccessKeysResponse, DeveloperGatewayStatus, IdeConfigItem, IdeConfigsResponse } from "../types";

const PERMISSIONS = [
  { id: "chat", name: () => t("Conversare con i modelli", "Talk to the models"), short: () => t("conversazione", "chat") },
  { id: "documents", name: () => t("Cercare nei documenti, compresi quelli delle conversazioni e dell'archivio", "Search the documents, including those in conversations and in the archive"), short: () => t("documenti", "documents") },
  { id: "tools", name: () => t("Usare gli strumenti MCP", "Use the MCP tools"), short: () => t("strumenti", "tools") },
  {
    id: "tools:code_audit",
    name: () => t("Cercare password dimenticate nelle cartelle del computer", "Look for forgotten passwords in the computer's folders"),
    short: () => t("controllo cartelle", "folder check"),
  },
  {
    id: "tools:ask_documents",
    name: () => t("Fare domande sui documenti, archivio compreso: li legge il modello locale, il programma riceve la risposta con nomi dei file e pagine", "Ask about the documents, archive included: the local model reads them, the program gets the answer with file names and pages"),
    short: () => t("domande ai documenti", "questions on documents"),
  },
  { id: "tools:table", name: () => t("Sedersi al tavolo comune con altri assistenti", "Sit at the shared table with other assistants"), short: () => t("tavolo comune", "shared table") },
];

/** What a new key starts with. The documents are never included: that is for the user to choose. */
const startFor = (config: IdeConfigItem | undefined) => ({
  granted: config?.company ? ["chat", "tools", "tools:table"] : config?.id === "mcp" ? ["chat", "tools"] : ["chat"],
  filter: Boolean(config?.company) || config?.id === "mcp",
});

const describe = (key: AccessKey) => key.permissions.map((id) => PERMISSIONS.find((p) => p.id === id)?.short() ?? id).join(", ");
const day = (iso: string) => new Date(iso).toLocaleDateString(getLang() === "it" ? "it-IT" : "en-GB", { day: "numeric", month: "long", year: "numeric" });

export const ProgramsPanel: React.FC = () => {
  const [keys, setKeys] = useState<AccessKey[] | null>(null);
  const [setup, setSetup] = useState<IdeConfigsResponse | null>(null);
  const [address, setAddress] = useState<DeveloperGatewayStatus | null>(null);
  const [program, setProgram] = useState("claude_code");
  const [name, setName] = useState("");
  const [chosenPermissions, setGranted] = useState<string[] | null>(null);
  const [chosenFilter, setFilter] = useState<boolean | null>(null);
  const [days, setDays] = useState("");
  const [created, setCreated] = useState<{ key: AccessKey; secret: string; program: string } | null>(null);
  const [copied, setCopied] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const title = useRef<HTMLHeadingElement>(null);

  const load = useCallback(async () => {
    try {
      const [keysRes, setupRes, addressRes] = await Promise.all([
        apiJson<AccessKeysResponse>("/api/keys"),
        apiJson<IdeConfigsResponse>("/api/system/ide-configs"),
        apiJson<DeveloperGatewayStatus>("/api/system/developer-gateway"),
      ]);
      if (keysRes.ok) setKeys(keysRes.data.keys);
      else setError(keysRes.data?.error || t("Non riesco a leggere le chiavi.", "The keys cannot be read."));
      if (setupRes.ok) setSetup(setupRes.data);
      if (addressRes.ok) setAddress(addressRes.data);
    } catch {
      setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding."));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const act = async (run: () => Promise<string | null>) => {
    const back = holdFocus(() => title.current);
    setBusy(true);
    setError("");
    try {
      setError((await run()) ?? "");
    } catch {
      setError(t("Kryptos Core non risponde.", "Kryptos Core is not responding."));
    } finally {
      setBusy(false);
      back();
    }
  };

  const config = setup?.configs.find((c) => c.id === program) ?? setup?.configs[0];
  // What the user has changed by hand stays when another program is chosen.
  const granted = chosenPermissions ?? startFor(config).granted;
  const filter = chosenFilter ?? startFor(config).filter;

  const create = () =>
    act(async () => {
      const res = await apiJson<{ key: AccessKey; secret: string; code?: string; error?: string }>("/api/keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), permissions: granted, expires_in_days: days ? Number(days) : null, always_filter: filter }),
      });
      if (!res.ok) {
        return (
          {
            name_taken: t("Esiste già una chiave con questo nome.", "A key with this name already exists."),
            invalid_name: t("Usa lettere senza accenti, numeri, spazi, punto e trattino.", "Use letters without accents, digits, spaces, dots and hyphens."),
          }[res.data?.code ?? ""] ||
          res.data?.error ||
          t(`Non riuscito (errore ${res.status}).`, `Failed (error ${res.status}).`)
        );
      }
      setCreated({ ...res.data, program: config?.id ?? "" });
      setName("");
      setGranted(null); // the next program starts from its own suggestions
      setFilter(null);
      await load();
      return null;
    });

  const revoke = (key: AccessKey) => {
    if (!window.confirm(t(`Revocare la chiave «${key.name}»? Quel programma perde l'accesso subito.`, `Revoke the key “${key.name}”? That program loses access at once.`))) return;
    void act(async () => {
      const res = await apiJson<{ error?: string }>(`/api/keys/${encodeURIComponent(key.id)}`, { method: "DELETE" });
      if (!res.ok) return res.data?.error || t("La chiave non è stata revocata.", "The key was not revoked.");
      if (created?.key.id === key.id) setCreated(null);
      await load();
      return null;
    });
  };

  const setFixed = (enabled: boolean) =>
    act(async () => {
      const res = await apiJson<DeveloperGatewayStatus>("/api/system/developer-gateway", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      if (!res.ok) return t("L'impostazione non è stata salvata.", "The setting was not saved.");
      setAddress(res.data);
      return null;
    });

  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(""), 2000);
    } catch {
      setError(t("Copia non riuscita: seleziona il testo e copialo a mano.", "Copy failed: select the text and copy it by hand."));
    }
  };

  // A key belongs to one program: two assistants with the same key would share one seat at the table.
  const withKey = created && created.program === config?.id ? created : null;
  const snippet = config && setup ? (withKey ? config.snippet.split(setup.tokenPlaceholder).join(withKey.secret) : config.snippet) : "";

  return (
    <div className="page">
      <header>
        <h1>{t("Programmi collegati", "Connected programs")}</h1>
      </header>

      <section aria-labelledby="new-key">
        <h2 id="new-key">{t("Collega un programma", "Connect a program")}</h2>
        <p>
          {t(
            "Ogni programma riceve la sua chiave, con i soli permessi che scegli. Puoi revocarla quando vuoi.",
            "Each program gets its own key, with only the permissions you choose. You can revoke it at any time."
          )}
        </p>
        <form
          className="connect"
          onSubmit={(e) => {
            e.preventDefault();
            void create();
          }}
        >
          <div className="fields">
            <label>
              <span>{t("Programma", "Program")}</span>
              <select
                value={config?.id ?? ""}
                onChange={(e) => setProgram(e.target.value)}
              >
                {setup?.configs.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>{t("Nome della chiave", "Name of the key")}</span>
              <input value={name} maxLength={48} onChange={(e) => setName(e.target.value)} placeholder={t("Editor del portatile", "Laptop editor")} />
            </label>
            <label>
              <span>{t("Durata", "Duration")}</span>
              <select value={days} onChange={(e) => setDays(e.target.value)}>
                <option value="">{t("finché non la revochi", "until you revoke it")}</option>
                <option value="7">{t("7 giorni", "7 days")}</option>
                <option value="90">{t("90 giorni", "90 days")}</option>
              </select>
            </label>
          </div>
          <fieldset className="grants">
            <legend>{t("Che cosa può fare", "What it can do")}</legend>
            {PERMISSIONS.map((p) => (
              <label key={p.id}>
                <input
                  type="checkbox"
                  checked={granted.includes(p.id)}
                  onChange={(e) => setGranted(e.target.checked ? [...granted, p.id] : granted.filter((id) => id !== p.id))}
                />
                {p.name()}
              </label>
            ))}
          </fieldset>
          <label className="switch">
            <input type="checkbox" checked={filter} onChange={(e) => setFilter(e.target.checked)} />
            {t("Nascondi sempre IBAN, codici fiscali, email e chiavi in ciò che legge", "Always hide IBANs, Italian tax codes, emails and keys in what it reads")}
          </label>
          {config?.company && (
            <div className="notice">
              <b>{t(`${config.name} lavora online`, `${config.name} works online`)}</b>
              {t(
                `Ciò che legge qui viene inviato a ${config.company}, con il tuo abbonamento. Il filtro non riconosce nomi, indirizzi o importi.`,
                `What it reads here is sent to ${config.company}, under your plan. The filter does not recognise names, addresses or amounts.`
              )}
              {granted.includes("documents") ? (
                <> {t("Con il permesso di cercare nei documenti riceve anche i passaggi trovati.", "With the permission to search the documents it also receives the passages found.")}</>
              ) : (
                granted.includes("tools:ask_documents") && (
                  <> {t("Le risposte sui documenti possono contenere nomi, importi e frasi dei tuoi file.", "The answers about the documents can contain names, amounts and sentences of your files.")}</>
                )
              )}
            </div>
          )}
          <div className="actions">
            <button type="submit" className="action" disabled={busy || !name.trim() || granted.length === 0}>
              {t("Crea la chiave", "Create the key")}
            </button>
          </div>
        </form>
        {error && (
          <div className="notice error" role="alert">
            {error}
          </div>
        )}

        {created && (
          <div className="secret" role="status">
            <b>{t(`La chiave di «${created.key.name}» si vede solo adesso`, `The key of “${created.key.name}” is shown only now`)}</b>
            <div>
              <code>{created.secret}</code>
              <button type="button" className="action quiet" onClick={() => void copy("secret", created.secret)}>
                {copied === "secret" ? t("Copiata", "Copied") : t("Copia la chiave", "Copy the key")}
              </button>
              <button type="button" className="tool" onClick={() => setCreated(null)}>
                {t("Nascondi", "Hide")}
              </button>
            </div>
          </div>
        )}
        {config && (
          <div className="snippet">
            <div>
              <span className="code">{config.filename}</span>
              <button type="button" className="tool" onClick={() => void copy("snippet", snippet)}>
                {copied === "snippet" ? t("Copiato", "Copied") : withKey ? t("Copia con la chiave", "Copy with the key") : t("Copia", "Copy")}
              </button>
            </div>
            <pre tabIndex={0} aria-label={t("Configurazione da copiare", "Configuration to copy")}>
              {snippet}
            </pre>
          </div>
        )}
        {config?.company && (
          <p className="hint">
            {created && !withKey && t("Crea una chiave anche per questo programma: ogni assistente deve avere la sua. ", "Create a key for this program too: each assistant needs its own. ")}
            {config.id === "codex"
              ? config.snippet.startsWith("setx")
                ? t(
                    "Incolla i comandi in un terminale, poi chiudilo, aprine uno nuovo e avvia Codex da lì. La chiave resta leggibile in una variabile del tuo account Windows.",
                    "Paste the commands in a terminal, then close it, open a new one and start Codex from there. The key stays readable in a variable of your Windows account."
                  )
                : t(
                    "Incolla i comandi in un terminale e avvia Codex da lì. La chiave vale solo in quel terminale: per tenerla, aggiungi la prima riga al suo file di avvio, dove resta leggibile.",
                    "Paste the commands in a terminal and start Codex from there. The key lasts only in that terminal: to keep it, add the first line to its startup file, where it stays readable."
                  )
              : t(
                  "Incolla il comando in un terminale, poi riapri il programma. La chiave resta scritta in chiaro nelle sue impostazioni: se il computer è condiviso, dalle una durata.",
                  "Paste the command in a terminal, then reopen the program. The key stays readable in its settings: if the computer is shared, give it a duration."
                )}
          </p>
        )}
      </section>

      <section aria-labelledby="keys-title">
        <h2 id="keys-title" ref={title} tabIndex={-1}>{t("Chiavi attive", "Active keys")}</h2>
        {keys?.length === 0 && <p>{t("Nessun programma collegato.", "No connected programs.")}</p>}
        {keys && keys.length > 0 && (
          <div className="scroll-x">
            <table className="rows">
              <thead>
                <tr>
                  <th>{t("Nome", "Name")}</th>
                  <th>{t("Permessi", "Permissions")}</th>
                  <th>{t("Ultimo uso", "Last used")}</th>
                  <th>{t("Scadenza", "Expires")}</th>
                  <th>
                    <span className="sr-only">{t("Azioni", "Actions")}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {keys.map((key) => (
                  <tr key={key.id}>
                    <td>{key.name}</td>
                    <td>
                      {describe(key)}
                      {key.always_filter && t(" · IBAN, codici fiscali, email e chiavi nascosti", " · IBANs, Italian tax codes, emails and keys hidden")}
                    </td>
                    <td>{key.last_used ? day(key.last_used) : t("mai", "never")}</td>
                    <td className={key.expired ? "bad" : undefined}>
                      {key.expired ? t("scaduta", "expired") : key.expires_at ? day(key.expires_at) : t("nessuna", "none")}
                    </td>
                    <td className="n">
                      <button type="button" className="tool danger" disabled={busy} onClick={() => revoke(key)}>
                        {t("Revoca", "Revoke")}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {address && (
        <section aria-labelledby="address-title">
          <h2 id="address-title">{t("Indirizzo", "Address")}</h2>
          <p>
            {t(
              "Aperto come finestra, Kryptos Core cambia indirizzo a ogni avvio. Un programma collegato ha bisogno che resti fisso.",
              "Opened as a window, Kryptos Core changes address at every start. A connected program needs it to stay fixed."
            )}
          </p>
          <label className="switch">
            <input type="checkbox" checked={address.enabled} disabled={busy} onChange={(e) => void setFixed(e.target.checked)} />
            {t("Usa sempre lo stesso indirizzo", "Always use the same address")}
            <span className="code">{setup?.gatewayUrl}</span>
          </label>
          {address.restart_required && (
            <p className="verdict" data-level="amber">
              {t("Vale dal prossimo avvio.", "It takes effect at the next start.")}
            </p>
          )}
        </section>
      )}
    </div>
  );
};
