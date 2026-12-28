export interface ProxyConfig {
  port: number;
  /** Onyx API base URL, for example `https://cloud.onyx.app/api`. */
  onyxApiUrl: string;
  onyxApiKey: string;
  /** When set, every chat session uses this agent, whatever the widget asks for. */
  agentId: number | null;
  /** Origins of the pages that embed the widget. */
  allowedOrigins: string[];
  /** Path to the module that exports the auth and chat-context hooks. */
  hooksModule: string;
}

const REQUIRED = ["ONYX_API_URL", "ONYX_API_KEY", "ALLOWED_ORIGINS"] as const;

export function loadConfig(env: NodeJS.ProcessEnv): ProxyConfig {
  const missing = REQUIRED.filter((name) => !env[name]);
  if (missing.length > 0) {
    throw new Error(`Set these environment variables: ${missing.join(", ")}`);
  }
  const [onyxApiUrl, onyxApiKey, origins] = REQUIRED.map(
    (name) => env[name] as string
  ) as [string, string, string];

  const agentId = env.ONYX_AGENT_ID ? Number(env.ONYX_AGENT_ID) : null;
  if (agentId !== null && !Number.isInteger(agentId)) {
    throw new Error("ONYX_AGENT_ID must be an integer agent ID");
  }

  const allowedOrigins = origins
    .split(",")
    .map((origin) => origin.trim().replace(/\/+$/, ""))
    .filter((origin) => origin.length > 0);
  if (allowedOrigins.includes("*")) {
    throw new Error("ALLOWED_ORIGINS must list origins; '*' is not allowed");
  }

  return {
    port: Number(env.PORT ?? 8787),
    onyxApiUrl: onyxApiUrl.replace(/\/+$/, ""),
    onyxApiKey,
    agentId,
    allowedOrigins,
    hooksModule: env.PROXY_HOOKS_MODULE ?? "./src/hooks.ts",
  };
}
