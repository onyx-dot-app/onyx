import type { Locale } from "@/i18n/config";

/**
 * Where the browser loads each catalog from. The build copies the file under a
 * name that holds a hash of its content, and serves it as immutable: a browser
 * downloads a catalog one time, until its text changes. The bundler resolves
 * these at build time, so each one must be a literal.
 */
export const CATALOG_URLS = {
  en: new URL("./messages/en.json", import.meta.url),
  es: new URL("./messages/es.json", import.meta.url),
  pt: new URL("./messages/pt.json", import.meta.url),
  fr: new URL("./messages/fr.json", import.meta.url),
  de: new URL("./messages/de.json", import.meta.url),
  ja: new URL("./messages/ja.json", import.meta.url),
  zh: new URL("./messages/zh.json", import.meta.url),
  ko: new URL("./messages/ko.json", import.meta.url),
  ar: new URL("./messages/ar.json", import.meta.url),
} satisfies Record<Locale, URL>;
