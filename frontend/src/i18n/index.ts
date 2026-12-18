// Traducción de la interfaz (español e inglés).
// El idioma es global para la instalación (Configuración → General); con «Automático»
// se usa el idioma del navegador. Al cambiarlo se recarga la página.
import en from "./en";
import es, { type Messages } from "./es";

export type Lang = "es" | "en";
export const LANGS: Lang[] = ["es", "en"];
const DICTS: Record<Lang, Messages> = { es, en };

// Claves válidas: rutas "a.b.c" hasta un texto. Las de plural terminan en _one/_other.
type Leaves<T, P extends string = ""> = {
  [K in keyof T & string]: T[K] extends string ? `${P}${K}` : Leaves<T[K], `${P}${K}.`>;
}[keyof T & string];
export type Key = Leaves<Messages>;
type PluralBase<K> = K extends `${infer B}_one` ? B : never;
export type PluralKey = PluralBase<Key>;
export type Params = Record<string, string | number | null | undefined>;

export function browserLang(): Lang {
  for (const l of navigator.languages ?? [navigator.language]) {
    const code = (l || "").slice(0, 2).toLowerCase();
    if (code === "es" || code === "en") return code;
  }
  return "en";
}

export function resolveLang(setting: string | null | undefined): Lang {
  return setting === "es" || setting === "en" ? setting : browserLang();
}

let current: Lang = browserLang();

export function setLang(l: Lang) {
  current = l;
  document.documentElement.lang = l;
}

export function getLang(): Lang {
  return current;
}

/** Configuración regional para fechas y números: la del navegador si coincide con el idioma. */
export function locale(): string {
  const nav = navigator.language || "";
  return nav.slice(0, 2).toLowerCase() === current ? nav : current === "es" ? "es-ES" : "en-US";
}

function lookup(dict: Messages, key: string): string | undefined {
  let v: unknown = dict;
  for (const part of key.split(".")) {
    if (v && typeof v === "object" && part in (v as object)) v = (v as Record<string, unknown>)[part];
    else return undefined;
  }
  return typeof v === "string" ? v : undefined;
}

function fill(text: string, params?: Params): string {
  if (!params) return text;
  return text.replace(/\{(\w+)\}/g, (m, name: string) => {
    const v = params[name];
    if (v === undefined || v === null) return m;
    return typeof v === "number" ? fmtNum(v) : v;
  });
}

export function t(key: Key, params?: Params): string {
  const text = lookup(DICTS[current], key) ?? lookup(DICTS.es, key) ?? key;
  return fill(text, params);
}

/** Texto en singular o plural según `n` (claves base_one / base_other). */
export function tn(base: PluralKey, n: number, params?: Params): string {
  const form = new Intl.PluralRules(current).select(n) === "one" ? "one" : "other";
  return t(`${base}_${form}` as Key, { n, ...params });
}

/** Traducción de una clave construida en tiempo de ejecución (p. ej. un estado que llega del servidor). */
export function tDyn(prefix: string, code: string | null | undefined, fallback?: string): string {
  if (!code) return fallback ?? "";
  return lookup(DICTS[current], `${prefix}.${code}`) ?? lookup(DICTS.es, `${prefix}.${code}`) ?? fallback ?? code;
}

export function fmtNum(n: number, opts?: Intl.NumberFormatOptions): string {
  return n.toLocaleString(locale(), opts);
}
