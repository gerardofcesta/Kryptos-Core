import { apiFetch, apiJson } from "./api";
import { num, t } from "./lang";
import type { RagHit } from "../types";

/** Why a file was not read, in words a person can act on. The code is stable, the message of the server is in English. */
export function refusalOf(code: string | undefined, message: string): string {
  const big = t("è troppo grande: dividilo in più file", "is too large: split it into several files");
  const known: Record<string, string> = {
    no_selectable_text: t(
      "non contiene testo: è una scansione o un'immagine, che il programma non sa leggere",
      "contains no text: it is a scan or an image, which the program cannot read"
    ),
    password_protected: t("è protetto da una password: salvane una copia senza", "is protected by a password: save a copy without it"),
    damaged_file: t("è rovinato o non è del tipo indicato dal nome", "is damaged or is not of the type its name says"),
    unsafe_content: t("contiene parti che potrebbero essere pericolose", "contains parts that could be dangerous"),
    empty_file: t("è vuoto", "is empty"),
    file_too_large: big,
    text_too_long: big,
    too_many_pages: t("ha troppe pagine: dividilo in più file", "has too many pages: split it into several files"),
    too_many_chunks: big,
    archive_too_large: t("si espande troppo quando viene aperto", "expands too much when it is opened"),
    too_many_documents: t("non entra: ci sono già troppi documenti in memoria", "does not fit: there are already too many documents in memory"),
    memory_full: t("non entra: togli qualche documento e riprova", "does not fit: remove some documents and try again"),
    reading_timed_out: t("richiede troppo tempo per essere letto", "takes too long to read"),
    too_heavy: t("richiede troppa memoria per essere letto", "needs too much memory to be read"),
    unsupported_format: t("è di un tipo che non si può leggere: servono PDF, Word o testo", "is of a type that cannot be read: use PDF, Word or text"),
    vault_damaged: t("non si può salvare: l'archivio è rovinato", "cannot be saved: the archive is damaged"),
  };
  return known[code ?? ""] ?? message;
}

export function toBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
    reader.onerror = () => reject(reader.error ?? new Error(file.name));
    reader.readAsDataURL(file);
  });
}

/** Send one file and say why when it is refused; null when it went well. */
export async function sendFile(url: string, file: File, body: (content: string) => object): Promise<string | null> {
  try {
    const res = await apiJson<{ code?: string; error?: string; rejected?: Array<{ code: string; error: string }> }>(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body(await toBase64(file))),
    });
    const refused = res.data.rejected?.[0] ?? (res.ok ? undefined : res.data);
    if (!refused) return null;
    const code = refused.code ?? (res.status === 413 ? "file_too_large" : undefined);
    return `${file.name}: ${refusalOf(code, refused.error || t(`errore ${res.status}`, `error ${res.status}`))}`;
  } catch {
    return `${file.name}: ${t("Kryptos Core non risponde", "Kryptos Core is not responding")}`;
  }
}

/** The whole text of a page, read in parts when it is very long. */
export async function readPage(docId: string, page: number, place: { mode: string; collection: string }): Promise<string> {
  let text = "";
  let offset: number | null = 0;
  // A plain text file is one page: the first million characters are more than anyone reads here.
  while (offset !== null && text.length < 1_000_000) {
    const query: string = new URLSearchParams({ ...place, offset: String(offset) }).toString();
    const res: Response = await apiFetch(`/api/rag/documents/${encodeURIComponent(docId)}/pages/${page}?${query}`);
    if (!res.ok) throw new Error(String(res.status));
    const part = (await res.json()) as { text: string; next_offset: number | null };
    text += part.text;
    offset = part.next_offset;
  }
  return text;
}

export const pagesWords = (count: number) => `${num(count)} ${count === 1 ? t("pagina", "page") : t("pagine", "pages")}`;

/** The place of a passage, written as the model is asked to cite it. */
export function whereOf(hit: RagHit): string {
  const last = hit.line_end && hit.line_end > (hit.line_start ?? 0) ? `-${hit.line_end}` : "";
  const place = hit.line_start ? `L.${hit.line_start}${last}` : `p.${hit.page_start ?? hit.page ?? 1}`;
  return `[${hit.source_file || hit.filename}, ${place}]`;
}
