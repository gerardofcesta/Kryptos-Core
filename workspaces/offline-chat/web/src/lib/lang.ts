// Every text is written in both languages at the point where it is used: a missing translation does not compile.

export type Lang = "it" | "en";

let current: Lang = (typeof navigator !== "undefined" ? navigator.language : "it").toLowerCase().startsWith("it")
  ? "it"
  : "en";
if (typeof document !== "undefined") document.documentElement.lang = current;

export function getLang(): Lang {
  return current;
}

export function setLang(lang: Lang): void {
  current = lang;
  document.documentElement.lang = lang;
}

export function t(it: string, en: string): string {
  return current === "it" ? it : en;
}

export function num(value: number, digits = 0): string {
  return value.toLocaleString(current === "it" ? "it-IT" : "en-GB", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}
