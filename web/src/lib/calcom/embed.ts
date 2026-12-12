/**
 * cal.com's embed loader, as cal.com publishes it for sites without a
 * bundler: until `embed.js` loads, `window.Cal` queues calls, and `embed.js`
 * replays them. The onyx.app contact page loads the same booking page this
 * way.
 */

const EMBED_JS_URL = "https://app.cal.com/embed/embed.js";
const NAMESPACE_POLL_MS = 50;

type CalArgs = unknown[];

/** One namespace's API: `api("inline", {...})`, `api("ui", {...})`,
 * `api("on", {...})`, `api("off", {...})`. */
export type CalApi = (...args: CalArgs) => void;

interface CalQueue extends CalApi {
  q: CalArgs[];
}

interface CalGlobal extends CalQueue {
  loaded?: boolean;
  ns: Record<string, CalApi>;
}

declare global {
  interface Window {
    Cal?: CalGlobal;
  }
}

/** The queueing stand-in for `window.Cal`, which `embed.js` replaces. */
function installCal(): CalGlobal {
  const cal = ((...args: CalArgs) => {
    const [command, namespace] = args;
    if (command === "init" && typeof namespace === "string") {
      const api = ((...nsArgs: CalArgs) => {
        api.q.push(nsArgs);
      }) as CalQueue;
      api.q = [args];
      cal.ns[namespace] = api;
      cal.q.push(["initNamespace", namespace]);
      return;
    }
    cal.q.push(args);
  }) as CalGlobal;
  cal.q = [];
  cal.ns = {};
  cal.loaded = true;
  window.Cal = cal;
  return cal;
}

let embedLoad: Promise<void> | null = null;

/** Loads `embed.js` once. A failed load removes the script and the stand-in,
 * so the next call tries again. */
function loadEmbed(): Promise<void> {
  if (embedLoad) return embedLoad;
  if (window.Cal) return Promise.resolve();
  const cal = installCal();
  embedLoad = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = EMBED_JS_URL;
    script.onload = () => resolve();
    script.onerror = () => {
      script.remove();
      if (window.Cal === cal) delete window.Cal;
      embedLoad = null;
      reject(new Error("cal.com's embed.js did not load"));
    };
    document.head.appendChild(script);
  });
  return embedLoad;
}

/** One cal.com namespace's API, once `embed.js` has loaded. Rejects when the
 * script does not load. */
export async function getCalApi(namespace: string): Promise<CalApi> {
  await loadEmbed();
  const cal = window.Cal;
  if (!cal) throw new Error("cal.com's embed.js did not load");
  if (!cal.ns[namespace]) cal("init", namespace);
  return new Promise((resolve) => {
    const ready = () => {
      const api = window.Cal?.ns[namespace];
      if (api) resolve(api);
      else setTimeout(ready, NAMESPACE_POLL_MS);
    };
    ready();
  });
}
