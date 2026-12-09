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

/** The queueing stand-in for `window.Cal`, and the script that replaces it. */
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

  const script = document.createElement("script");
  script.src = EMBED_JS_URL;
  document.head.appendChild(script);
  return cal;
}

/** One cal.com namespace's API, loading `embed.js` on first use. Resolves
 * once the namespace exists, as cal.com's own snippet waits for it. */
export function getCalApi(namespace: string): Promise<CalApi> {
  const cal = window.Cal ?? installCal();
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
