import type { Messages } from "next-intl";
import type { Locale } from "@/i18n/config";

// Both sides keep the promise, because `use` needs the same one on each render.
const catalogs = new Map<string, Promise<Messages>>();

// The page cannot start without its catalog, so one dropped connection, or one
// request that reaches a server of the last release, must not end the load.
const RETRY_DELAYS_MS = [500, 2_000];

async function requestCatalog(url: string): Promise<Messages> {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Could not load ${url}: ${response.status}`);
  }
  return response.json();
}

async function fetchCatalog(url: string): Promise<Messages> {
  for (const delay of RETRY_DELAYS_MS) {
    try {
      return await requestCatalog(url);
    } catch (error) {
      console.warn("Loading the UI text again:", error);
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }
  return requestCatalog(url);
}

/**
 * The messages of a locale. The browser takes them from `url`, which it caches,
 * and not from the document. The server renders from the file itself.
 */
export function loadCatalog(locale: Locale, url: string): Promise<Messages> {
  const loaded = catalogs.get(url);
  if (loaded) return loaded;
  const catalog: Promise<Messages> =
    typeof window === "undefined"
      ? import(`@/i18n/messages/${locale}.json`).then(
          (module: { default: Messages }) => module.default
        )
      : fetchCatalog(url);
  catalogs.set(url, catalog);
  // A failure must not stay: the next render asks again.
  catalog.catch(() => catalogs.delete(url));
  return catalog;
}
