import { Fragment, type ReactNode } from "react";
import { t, type Key } from "./index";

/** Como t(), pero los parámetros pueden ser elementos (p. ej. <code>…</code> o <b>…</b>). */
export function tj(key: Key, params: Record<string, ReactNode>): ReactNode {
  const text = t(key);
  const parts = text.split(/\{(\w+)\}/g);
  return parts.map((p, i) => (i % 2 === 1 ? <Fragment key={i}>{p in params ? params[p] : `{${p}}`}</Fragment> : p));
}
