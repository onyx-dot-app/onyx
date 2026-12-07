
import type { Plugin } from "@opencode-ai/plugin";

const SESSION_DIR_RE =
  /\/sessions\/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:\/|$)/;

function taggedProxyUrl(
  base: string | undefined,
  sessionId: string
): string | undefined {
  if (!base) return undefined;
  try {
    const url = new URL(base);
    return `${url.protocol}//${encodeURIComponent(sessionId)}:x@${url.host}`;
  } catch {
    return undefined;
  }
}

export default (async ({ directory }) => {
  const sessionId = directory.match(SESSION_DIR_RE)?.[1];
  if (!sessionId) return {};

  return {
    "shell.env": async (_input, output) => {
      const https = taggedProxyUrl(
        process.env.HTTPS_PROXY ?? process.env.https_proxy,
        sessionId
      );
      const http = taggedProxyUrl(
        process.env.HTTP_PROXY ?? process.env.http_proxy,
        sessionId
      );
      if (https) {
        output.env.HTTPS_PROXY = https;
        output.env.https_proxy = https;
      }
      if (http) {
        output.env.HTTP_PROXY = http;
        output.env.http_proxy = http;
      }
    },
  };
}) satisfies Plugin;
