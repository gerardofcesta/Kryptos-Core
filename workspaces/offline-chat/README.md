# Interface / Interfaccia

**English.** The window of Kryptos Core. The source is in `web/src` (React, TypeScript), the compiled files are in `web/dist` and are the ones the gateway serves. Fonts and scripts are local: the page loads nothing from the internet and its security policy forbids it. Conversations stay in the memory of the page until you close it or export them.

- Start it: `kryptos-core serve`, then open the link it prints.
- Change it: `npm ci` and `npm run build` in `web`, then commit `web/dist` too.
- `server.py` only starts the same gateway (`workspaces/local_llm_core`) for the scripts that still call it. New programs should use `kryptos-core serve`.

How to use each screen: [`docs/USER_GUIDE.md`](../../docs/USER_GUIDE.md). What is kept and where: [`docs/PRIVACY.md`](../../docs/PRIVACY.md).

**Italiano.** La finestra di Kryptos Core. Il codice è in `web/src` (React, TypeScript); i file compilati sono in `web/dist` e sono quelli che il programma mostra. Caratteri e script sono locali: la pagina non carica nulla da internet e le sue regole di sicurezza lo vietano. Le conversazioni restano nella memoria della pagina finché non la chiudi o non le esporti.

- Per avviarla: `kryptos-core serve`, poi apri il collegamento che compare.
- Per modificarla: `npm ci` e `npm run build` in `web`, poi salva nel commit anche `web/dist`.
- `server.py` avvia soltanto lo stesso programma (`workspaces/local_llm_core`) per gli script che ancora lo richiamano. Per il resto usa `kryptos-core serve`.

Come si usa ogni schermata: [`docs/GUIDA.md`](../../docs/GUIDA.md). Che cosa viene conservato e dove: [`docs/PRIVACY.md`](../../docs/PRIVACY.md).
