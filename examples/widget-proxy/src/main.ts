import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

import { loadConfig } from "./config.ts";
import { createProxyServer } from "./server.ts";
import type { ProxyHooks } from "./types.ts";

async function loadHooks(modulePath: string): Promise<ProxyHooks> {
  const hooks: Partial<ProxyHooks> = await import(
    pathToFileURL(resolve(modulePath)).href
  );
  if (typeof hooks.authenticate !== "function") {
    throw new Error(`${modulePath} must export an authenticate() function`);
  }
  return {
    authenticate: hooks.authenticate,
    getChatContext: hooks.getChatContext,
  };
}

const config = loadConfig(process.env);
const hooks = await loadHooks(config.hooksModule);
createProxyServer(config, hooks).listen(config.port, () => {
  console.log(
    `widget-proxy: listening on :${config.port}, forwarding to ${config.onyxApiUrl}`
  );
});
