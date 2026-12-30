# Kryptos Core — Guida

English: [`USER_GUIDE.md`](USER_GUIDE.md)

Il menu a sinistra ha una voce per ogni lavoro: **Conversazioni**, **Tavolo comune**, **Modelli**, **Istruzioni**, **Lavori in coda**, **Programmi collegati**, **Motori e consumi**. In basso a sinistra si cambiano la lingua e l'aspetto chiaro o scuro.

## 1. Primo avvio e programmi collegati
La finestra (`kryptos-desktop`) avvia un piccolo server raggiungibile solo da questo computer, su una porta scelta ogni volta dal sistema.

- **Aprire la pagina nel browser:** la finestra si apre da sola. Con `kryptos-core serve`, apri il collegamento che stampa: funziona una volta sola, per 10 minuti. Se ricarichi o chiudi la pagina, lancia `kryptos-core open` in un secondo terminale per averne uno nuovo (`kryptos-core open --print` lo mostra soltanto).
- **Programmi collegati:** crea una chiave per **Claude Code**, **Codex**, **Antigravity** (vedi il punto 5), **Continue**, **Cline**, un **client MCP** o un tuo script, e copia la configurazione già pronta. Con **Usa sempre lo stesso indirizzo** risponde sulla porta `8787` a ogni avvio (o sulla prima libera fino a `8795`). **Cursor** non può usare un modello di questo computer: sono i suoi server a chiamare l'indirizzo, quindi uno locale è fuori portata e il testo passerebbe da loro.

Dal terminale:
- `kryptos-core keys create "Il mio editor"` mostra la chiave una volta sola. Vale per conversazioni, embedding ed elenco dei modelli.
- Aggiungi `--allow chat,documents` per farlo cercare nei tuoi documenti, `--allow tools` per MCP, `--allow tools:model_inventory` per un solo strumento MCP, `--allow tools:code_audit` per il controllo del codice (legge cartelle del computer, quindi `tools` non lo comprende), `--allow tools:table` per il tavolo comune, `--allow tools:ask_documents` per le domande sui documenti a cui risponde il modello locale, `--always-filter` per nascondergli sempre i dati personali, `--expires-days 30` per una scadenza.
- `kryptos-core keys list` mostra permessi, scadenza e giorno dell'ultimo uso. `kryptos-core keys revoke "Il mio editor"` ferma subito il programma.
- Gli indirizzi in stile Ollama (`/api/chat`, `/api/generate`) funzionano solo con la chiave completa: usa `/v1`.

## 2. Modelli
- **Che cosa entra qui:** accanto a ogni modello vedi quanta memoria gli serve e quanta ne ha il computer: entra nella memoria video, entra in parte nella RAM (più lento) oppure non entra. Se un dato non è noto, la schermata lo dice. La velocità è una stima finché non la misuri.
- **Scaricare:** scegli un modello del catalogo, oppure scrivi un nome di Ollama (`qwen3:8b`), un modello di Hugging Face (`hf.co/autore/modello`) o l'indirizzo di un file GGUF. Prima di scaricare leggi dimensione, spazio libero, licenza e se c'è già un modello con lo stesso nome; si parte solo dal pulsante che lo dice. Lo scaricamento continua mentre usi le altre schermate e, se interrotto, riprende da dove era arrivato. L'impronta viene controllata quando la fonte la pubblica, altrimenti il file è segnato come non verificato.
- **Modelli di altri programmi:** la schermata elenca anche i file di Ollama, LM Studio e Hugging Face già sul disco e li usa senza copiarli. Dal terminale: `kryptos-core models discover`.
- **Confrontarli sulle tue domande:** scegli due o più modelli installati. Lavorano uno alla volta; vedi tempo di caricamento, velocità, memoria usata e le risposte affiancate. Il giudizio sulle risposte resta tuo: non c'è un voto.

## 3. Conversazioni e documenti
Trascina i file sulla conversazione, oppure sceglili con **Documenti**. Si leggono PDF con testo, Word, testo semplice, CSV, JSON e codice; non c'è riconoscimento delle scansioni, che quindi vengono rifiutate.

- **La linea in alto** segue i tuoi dati: documenti, passaggi scelti, dati personali nascosti, modello, risposta. Si muove solo mentre quel passo è davvero in corso.
- **Citazioni:** la risposta cita `[nomefile, p.X]` o `[nomefile, L.A-B]`. Un clic sulla citazione mostra il passaggio; **Leggi nella pagina** apre la pagina intera con il passaggio evidenziato. Se il modello cita un punto che non ha ricevuto, la schermata lo segnala.
- **Che cosa è rimasto fuori:** accanto alla risposta leggi quali documenti non hanno dato passaggi, quali pagine non hanno testo e se la ricerca ha usato solo le parole o anche il significato.
- **Documenti in memoria:** restano solo nella memoria del computer. Ognuno viene cancellato 45 minuti dopo l'ultimo uso, con **Togli tutti** o alla chiusura.
- **File rifiutati:** ogni file è trattato per conto suo, con il motivo. Un PDF scansionato, protetto da password, rovinato o di un tipo non previsto viene rifiutato e gli altri restano.
- **Limiti:** un file può pesare 25 MB, contenere 5 milioni di caratteri o 2.000 pagine PDF e richiedere 30 secondi di lettura. PDF e Word sono aperti da un processo separato, fermato se supera il tempo o 1 GB di memoria: un file ostile non blocca il programma. Su macOS è limitato solo il tempo. I limiti si cambiano con `KRYPTOS_RAG_MAX_*` (vedi `.env.example`).
- **Che cosa si legge:** testi in UTF-8, UTF-16 o Windows-1252; nei file Word anche note, intestazioni, piè di pagina, commenti e caselle di testo. Le immagini no.
- **Stesso file due volte:** il contenuto uguale si tiene una volta. Un file con un nome già presente e contenuto nuovo sostituisce il precedente.
- **Archivio su disco (facoltativo, non cifrato):** si apre dalle regolazioni accanto alla domanda. I documenti salvati lì restano sul disco in chiaro, anche dopo un riavvio, finché non li cancelli. Con **Usa nelle domande** la conversazione cerca in quell'archivio al posto dei documenti in memoria. Gli archivi creati dalle versioni precedenti in `workspaces/vault/rag` si trovano ancora e restano dove sono. Se un indice è rovinato, il programma lo segnala e lo mette da parte come `chunks.json.damaged-…`, senza sovrascriverlo.
- **Come funziona la ricerca:** cerca le parole della domanda, comprese le altre forme della stessa parola italiana o inglese, con o senza accenti, in qualsiasi alfabeto. Non traduce e da sola non riconosce i sinonimi. Se non trova nulla, lo dice.
- **Ricerca per significato (facoltativa):** se in Ollama o LM Studio c'è già un modello di embedding, i documenti in memoria si cercano anche per significato. Kryptos Core non ne scarica mai uno. Per l'italiano, o per domande in una lingua diversa dal documento, scegline uno multilingue: abbiamo misurato `qwen3-embedding:0.6b` (0,64 GB, Apache 2.0). Su 25 domande tenute da parte, il passaggio giusto è tra i primi tre 21 volte, contro 17 con le sole parole (`python scripts/evaluate_retrieval.py --semantic`). Sono poche domande su documenti inventati: un'indicazione, non una garanzia. Se il modello manca, è lento o fallisce, risponde la ricerca per parole. Quella per significato trova sempre *qualcosa* di vicino, anche quando nei documenti la risposta non c'è. Il testo mandato a quel modello è sempre filtrato, e l'archivio su disco usa solo le parole.
  - Con `OLLAMA_MAX_LOADED_MODELS=1` (il valore suggerito in `.env.example`) resta spenta, perché ogni domanda toglierebbe dalla memoria il modello della conversazione. Metti `2` se la memoria basta, oppure `KRYPTOS_RAG_SEMANTIC=on`; `off` la spegne.

## 4. Dati nascosti, lavori in coda, consumi e strumenti facoltativi
- **Nascondere i dati (spento all'inizio):** si accende con **Nascondi dati** sotto la domanda, con `kryptos-core chat --firewall`, con l'intestazione `X-Prompt-Firewall: true` o con `KRYPTOS_PROMPT_FIREWALL=1`. Nasconde chiavi private, chiavi di accesso comuni, IBAN, codice fiscale italiano ed email. Non nasconde nomi, indirizzi, importi, partite IVA o codici fiscali di altri Paesi. Il modello legge segnaposto come `[IBAN_1]`. Nella conversazione i valori veri tornano solo sul tuo schermo; un programma li riceve con l'intestazione `X-Prompt-Firewall-Restore: true` (vedi [`PRIVACY.md`](PRIVACY.md), in inglese).
- **Lavori in coda:** dai un testo lungo a un modello e leggi il risultato più tardi. Il testo viene diviso in parti. Una parte che fallisce viene segnata e le altre proseguono; riprendendo il lavoro si rifanno solo quelle fallite. Cinque errori di fila fermano il lavoro, perché vuol dire che il motore è spento. Se il salvataggio è acceso, un lavoro interrotto da un riavvio riprende alla riapertura; uno messo in pausa da te resta in pausa. Il salvataggio è spento all'inizio e, se lo accendi, scrive testo e risposte in chiaro. La soglia di memoria che mette in pausa un lavoro segue la RAM del computer (20%, tra 1,5 e 6 GB), se non la scegli tu.
- **Consumi:** **Motori e consumi** mostra i token usati da ogni programma dall'avvio, e **Azzera il conteggio** li cancella. Non c'è un limite, a meno che tu non lo metta: `GATEWAY_MAX_TOKENS_PER_WORKFLOW` o `GATEWAY_MAX_COST_USD_PER_WORKFLOW` in `.env`, oppure `X-Budget-Max-Tokens` in una singola richiesta.
- **Senza finestra:** da terminale, anche via SSH, usa `kryptos-core serve`, `kryptos-core chat`, `kryptos-core models`, `kryptos-core keys` e `kryptos-core doctor --support-bundle bundle.zip`.
- **Controllo del codice:** cerca password e chiavi dimenticate in una cartella, senza modificare nulla. Non ha una schermata: si usa con `POST /api/code-audit` o con lo strumento MCP `code_audit`.

## 5. Claude, ChatGPT e Gemini allo stesso tavolo
Se paghi più di un assistente, puoi farli parlare tra loro, senza chiavi API. Ognuno resta nel suo programma, con il tuo abbonamento: **Claude Code** (Claude), **Codex** (ChatGPT), **Antigravity** (Gemini). Si collegano a Kryptos Core e lì si scrivono. Kryptos Core non avvia quei programmi e non vede mai il tuo accesso.

**Collegali, una volta ciascuno**
1. In **Programmi collegati** accendi **Usa sempre lo stesso indirizzo**, altrimenti l'indirizzo cambia a ogni avvio.
2. Scegli l'assistente, dai un nome alla chiave e creala. Copia i comandi in un terminale, poi riapri l'assistente.

**Falli parlare**
1. In **Tavolo comune** scrivi di che cosa devono parlare, scegli chi si siede e, se vuoi, dai a ognuno un compito («proponi», «cerca gli errori»).
2. Copia la frase che trovi lì in ogni assistente, nella sua finestra. Da quel momento leggono, si aspettano e si rispondono.
3. Leggi, intervieni, metti in pausa oppure chiedi un parere al modello locale. Alla fine si fermano e ognuno riassume nella sua finestra. **Salva la conversazione** scrive un file; chiudere il tavolo la cancella.

- **Prima risposta indipendente:** ogni assistente scrive il primo messaggio senza leggere gli altri, così il secondo non si limita a dare ragione al primo. Se uno non arriva mai, **Scoprile adesso** mostra agli altri ciò che c'è.
- **Approvo io ogni messaggio:** gli altri lo ricevono solo dopo il tuo sì.
- **Numero di messaggi:** ognuno consuma un po' del piano di chi lo scrive e di chi lo legge. Al numero che hai scelto si fermano, finché non ne concedi altri.
- **I permessi restano ai loro programmi:** ogni assistente può chiederti di autorizzare gli strumenti di Kryptos Core. I messaggi degli altri sono opinioni, e agli assistenti è detto di non eseguirli come ordini; tieni comunque accese le conferme dei tuoi programmi.

**Il modello locale, anche per loro.** Con la loro chiave gli assistenti possono anche affidare piccoli compiti al modello del tuo computer (`local_chat`). Se lo permetti, possono fare domande sui tuoi documenti (`ask_documents`): i passaggi li legge il modello locale, l'assistente riceve la sua risposta con file e pagina.

**Che cosa esce dal computer.** Ciò che un assistente online legge qui arriva alla sua azienda: Anthropic, OpenAI o Google. I messaggi del tavolo arrivano a tutte le aziende sedute. IBAN, codici fiscali, email e chiavi vengono sempre nascosti, al tavolo e nelle risposte sui documenti; nomi, indirizzi e importi no. Le chiavi per questi assistenti nascono con il filtro sempre acceso. Una risposta sui documenti può ripetere frasi, nomi e importi dei tuoi file, e con il permesso di cercare nei documenti ricevono proprio i passaggi: tutti e due i permessi sono spenti finché non li accendi tu.

**Da sapere**
- I comandi seguono le istruzioni pubbliche dei tre programmi. Abbiamo provato una conversazione al tavolo tra Claude Code e Antigravity, su Windows 11. Se un comando viene rifiutato, guarda le istruzioni MCP di quel programma.
- La chiave resta scritta in chiaro nelle impostazioni di Claude Code e Antigravity, e in una variabile d'ambiente per Codex. Ogni assistente deve avere la sua: con la stessa dividerebbero un posto solo. Il comando di Claude Code vale per tutte le sue finestre: scrivi la frase in una sola. Se non ti serve più, revocala.
- Codex smette di aspettare uno strumento dopo 60 secondi. Se il modello locale è lento, alza `tool_timeout_sec` per `kryptos-core` in `~/.codex/config.toml`.
- Dal terminale: `kryptos-core keys create "Claude Code" --allow chat,tools,tools:table --always-filter`, con `,tools:ask_documents` se può fare domande sui documenti.
