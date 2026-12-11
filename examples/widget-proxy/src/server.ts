import {
  createServer,
  type IncomingMessage,
  type Server,
  type ServerResponse,
} from "node:http";
import { pipeline } from "node:stream/promises";

import type { ProxyConfig } from "./config.ts";
import {
  BadRequestError,
  findRoute,
  type JsonObject,
  type Route,
} from "./routes.ts";
import type { ChatContext, EndUser, ProxyHooks } from "./types.ts";

const MAX_BODY_BYTES = 1024 * 1024;
// Response headers worth passing back to the widget. Hop-by-hop headers and
// anything Onyx sets for its own origin (cookies, CORS) stay behind.
const FORWARDED_RESPONSE_HEADERS = ["content-type", "cache-control"];

class HttpError extends Error {
  readonly status: number;

  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

function sendJson(
  response: ServerResponse,
  status: number,
  body: Record<string, string>
): void {
  response.writeHead(status, { "content-type": "application/json" });
  response.end(JSON.stringify(body));
}

function bearerToken(request: IncomingMessage): string | null {
  const header = request.headers.authorization;
  if (!header?.startsWith("Bearer ")) return null;
  return header.slice("Bearer ".length).trim() || null;
}

/** Sets CORS headers. Returns false when the page's origin is not allowed. */
function applyCors(
  request: IncomingMessage,
  response: ServerResponse,
  config: ProxyConfig
): boolean {
  const origin = request.headers.origin;
  // Requests without an Origin come from servers, not browsers. They still
  // need to pass authenticate().
  if (!origin) return true;
  if (!config.allowedOrigins.includes(origin)) return false;
  response.setHeader("access-control-allow-origin", origin);
  response.setHeader("vary", "Origin");
  return true;
}

/** The request body. Past the size limit it rejects with a 413 and reads
 * and drops the rest, so the client gets the response. Node's request
 * timeout bounds how long that takes. */
function readBody(request: IncomingMessage): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    let tooLarge = false;
    request.on("data", (chunk: Buffer | string) => {
      if (tooLarge) return;
      const buffer = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      size += buffer.length;
      if (size > MAX_BODY_BYTES) {
        tooLarge = true;
        chunks.length = 0;
        reject(new HttpError(413, "Request body is too large"));
        return;
      }
      chunks.push(buffer);
    });
    request.on("end", () => {
      if (!tooLarge) resolve(Buffer.concat(chunks));
    });
    request.on("error", reject);
    // A client that leaves mid-upload ends no body.
    request.on("close", () => {
      if (!request.complete) reject(new HttpError(400, "Request body ended early"));
    });
  });
}

async function readJsonBody(request: IncomingMessage): Promise<JsonObject> {
  const body = await readBody(request);
  if (body.length === 0) return {};
  let parsed: unknown;
  try {
    parsed = JSON.parse(body.toString("utf8"));
  } catch {
    throw new HttpError(400, "Request body is not valid JSON");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new HttpError(400, "Request body must be a JSON object");
  }
  return parsed as JsonObject;
}

async function buildUpstreamBody(
  request: IncomingMessage,
  route: Route,
  config: ProxyConfig,
  chatContext: ChatContext
): Promise<string | undefined> {
  if (!route.rewriteBody) return undefined;
  const body = await readJsonBody(request);
  try {
    return JSON.stringify(route.rewriteBody({ body, config, chatContext }));
  } catch (error) {
    if (error instanceof BadRequestError) {
      throw new HttpError(400, error.message);
    }
    throw error;
  }
}

async function forward(
  request: IncomingMessage,
  response: ServerResponse,
  url: URL,
  route: Route,
  body: string | undefined,
  config: ProxyConfig,
  extraHeaders: Record<string, string>,
  upstreamAbort: AbortController
): Promise<void> {
  // The widget went away while the hooks ran.
  if (upstreamAbort.signal.aborted) return;

  // The proxy's own headers win over the hook's.
  const headers: Record<string, string> = {
    ...Object.fromEntries(
      Object.entries(extraHeaders).map(([name, value]) => [
        name.toLowerCase(),
        value,
      ])
    ),
    authorization: `Bearer ${config.onyxApiKey}`,
  };
  if (body !== undefined) headers["content-type"] = "application/json";

  let upstream: Response;
  try {
    upstream = await fetch(`${config.onyxApiUrl}${url.pathname}${url.search}`, {
      method: route.method,
      headers,
      body,
      signal: upstreamAbort.signal,
    });
  } catch (error) {
    if (upstreamAbort.signal.aborted) return;
    console.error("widget-proxy: Onyx request failed", error);
    throw new HttpError(502, "Onyx is unreachable");
  }

  const responseHeaders: Record<string, string> = {};
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders[name] = value;
  }
  response.writeHead(upstream.status, responseHeaders);
  if (!upstream.body) {
    response.end();
    return;
  }
  // Chat replies stream as NDJSON. Pipe them through without buffering.
  try {
    await pipeline(upstream.body, response);
  } catch {
    // The widget went away or Onyx dropped the stream; the widget retries.
    response.destroy();
  }
}

async function handle(
  request: IncomingMessage,
  response: ServerResponse,
  config: ProxyConfig,
  hooks: ProxyHooks
): Promise<void> {
  const url = new URL(request.url ?? "/", "http://proxy.invalid");

  if (!applyCors(request, response, config)) {
    throw new HttpError(403, "This origin may not use the proxy");
  }
  if (request.method === "OPTIONS") {
    response.writeHead(204, {
      "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
      "access-control-allow-headers": "Authorization, Content-Type",
      "access-control-max-age": "600",
    });
    response.end();
    return;
  }
  if (request.method === "GET" && url.pathname === "/healthz") {
    sendJson(response, 200, { status: "ok" });
    return;
  }

  const route = findRoute(request.method ?? "", url.pathname);
  if (!route) throw new HttpError(404, "Not found");

  // Stop the Onyx request when the widget goes away, also while the hooks run.
  const upstreamAbort = new AbortController();
  response.on("close", () => {
    if (!response.writableFinished) upstreamAbort.abort();
  });

  let user: EndUser | null;
  try {
    user = await hooks.authenticate(request, bearerToken(request));
  } catch (error) {
    // Fail closed: an error in the auth code never lets a request through.
    console.error("widget-proxy: authenticate() threw", error);
    throw new HttpError(500, "Authentication check failed");
  }
  if (!user) throw new HttpError(401, "Not authenticated");

  const chatContext: ChatContext =
    route.usesChatContext && hooks.getChatContext
      ? await hooks.getChatContext(user)
      : {};
  const body = await buildUpstreamBody(request, route, config, chatContext);
  console.log(`widget-proxy: ${request.method} ${url.pathname} user=${user.id}`);
  await forward(
    request,
    response,
    url,
    route,
    body,
    config,
    chatContext.requestHeaders ?? {},
    upstreamAbort
  );
}

export function createProxyServer(
  config: ProxyConfig,
  hooks: ProxyHooks
): Server {
  return createServer((request, response) => {
    handle(request, response, config, hooks).catch((error: unknown) => {
      if (response.headersSent) {
        response.destroy();
        return;
      }
      if (error instanceof HttpError) {
        sendJson(response, error.status, { detail: error.message });
        return;
      }
      console.error("widget-proxy: unexpected error", error);
      sendJson(response, 500, { detail: "Proxy error" });
    });
  });
}
