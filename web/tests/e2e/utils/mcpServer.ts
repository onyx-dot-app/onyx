import { spawn, ChildProcessWithoutNullStreams } from "child_process";
import path from "path";
import net from "net";
import fs from "fs";

interface StartServerOptions {
  bindHost?: string;
  publicHost?: string;
  port?: number;
  pythonBinary?: string;
  scriptPath?: string;
  readyTimeoutMs?: number;
}

const BIND_HOST_OVERRIDE =
  process.env.MCP_TEST_SERVER_BIND_HOST || process.env.MCP_TEST_SERVER_HOST;
const DEFAULT_BIND_HOST = BIND_HOST_OVERRIDE || "127.0.0.1";
const DEFAULT_PUBLIC_HOST =
  process.env.MCP_TEST_SERVER_PUBLIC_HOST || DEFAULT_BIND_HOST;
const DEFAULT_PORT = Number(process.env.MCP_TEST_SERVER_PORT || "8004");
const READY_TIMEOUT_MS = 25_000;

export class McpServerProcess {
  private process: ChildProcessWithoutNullStreams;
  private bindHost: string;
  private publicHost: string;
  private port: number;
  private stopped = false;

  constructor(
    proc: ChildProcessWithoutNullStreams,
    bindHost: string,
    publicHost: string,
    port: number
  ) {
    this.process = proc;
    this.bindHost = bindHost;
    this.publicHost = publicHost;
    this.port = port;
  }

  get address(): { host: string; port: number } {
    return { host: this.publicHost, port: this.port };
  }

  get bindAddress(): { host: string; port: number } {
    return { host: this.bindHost, port: this.port };
  }

  async stop(signal: NodeJS.Signals = "SIGTERM"): Promise<void> {
    if (this.stopped) return;
    this.stopped = true;
    if (this.process.exitCode !== null || this.process.signalCode !== null)
      return;
    return new Promise((resolve) => {
      // `killed` turns true once any signal is sent, so check for an exit.
      const timeout = setTimeout(() => {
        if (
          this.process.exitCode === null &&
          this.process.signalCode === null
        ) {
          this.process.kill("SIGKILL");
        }
        resolve();
      }, 5_000);

      this.process.once("exit", () => {
        clearTimeout(timeout);
        resolve();
      });

      this.process.kill(signal);
    });
  }
}

/**
 * `port` after a check that no other process holds it, or a free port when
 * `port` is undefined. A held port would make the ready check pass on the
 * other process.
 */
function serverPort(host: string, port: number | undefined): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", (error: NodeJS.ErrnoException) => {
      reject(
        error.code === "EADDRINUSE"
          ? new Error(
              `Port ${port} on ${host} is in use, so the MCP test server cannot start. Choose a free port.`
            )
          : error
      );
    });
    probe.listen(port ?? 0, host, () => {
      const address = probe.address();
      probe.close(() => {
        if (address === null || typeof address === "string")
          reject(new Error(`Could not read the port of ${host}`));
        else resolve(address.port);
      });
    });
  });
}

/** The server once it listens on `port`. A server that does not get ready
 * is stopped, so a failed start leaves no process behind. */
async function readyServer(
  proc: ChildProcessWithoutNullStreams,
  bindHost: string,
  publicHost: string,
  port: number,
  timeoutMs: number
): Promise<McpServerProcess> {
  const server = new McpServerProcess(proc, bindHost, publicHost, port);
  const ready = new Promise<void>((resolve, reject) => {
    const start = Date.now();

    const connectHost =
      bindHost === "0.0.0.0" || bindHost === "::" ? "127.0.0.1" : bindHost;

    const check = () => {
      if (proc.exitCode !== null) {
        reject(
          new Error(
            `MCP server process exited with code ${proc.exitCode ?? "unknown"}`
          )
        );
        return;
      }

      const socket = net.createConnection({ host: connectHost, port });

      socket.once("connect", () => {
        socket.destroy();
        resolve();
      });

      socket.once("error", () => {
        socket.destroy();
        if (Date.now() - start >= timeoutMs) {
          reject(
            new Error(
              `Timed out waiting for the MCP test server to listen on ${bindHost}:${port}`
            )
          );
        } else {
          setTimeout(check, 250);
        }
      });
    };

    check();
  });
  try {
    await ready;
  } catch (error) {
    await server.stop("SIGKILL");
    throw error;
  }
  return server;
}

export async function startMcpOauthServer(
  options: StartServerOptions = {}
): Promise<McpServerProcess> {
  const bindHost = options.bindHost || DEFAULT_BIND_HOST;
  const publicHost = options.publicHost || DEFAULT_PUBLIC_HOST;
  const port = await serverPort(bindHost, options.port ?? DEFAULT_PORT);
  const pythonBinary = options.pythonBinary || "python3";
  const readyTimeout = options.readyTimeoutMs ?? READY_TIMEOUT_MS;

  const scriptPath =
    options.scriptPath ||
    path.resolve(
      __dirname,
      "../../../..",
      "backend/tests/integration/mock_services/mcp_test_server/run_mcp_server_oauth.py"
    );
  const scriptDir = path.dirname(scriptPath);

  const proc = spawn(pythonBinary, [scriptPath, port.toString()], {
    cwd: scriptDir,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      MCP_SERVER_PORT: port.toString(),
      MCP_SERVER_HOST: bindHost,
      MCP_SERVER_PUBLIC_HOST: publicHost,
    },
  });

  proc.stdout.on("data", (chunk) => {
    const message = chunk.toString();
    console.log(`[mcp-oauth-server] ${message.trimEnd()}`);
  });
  proc.stderr.on("data", (chunk) => {
    const message = chunk.toString();
    console.error(`[mcp-oauth-server:stderr] ${message.trimEnd()}`);
  });

  proc.on("error", (err) => {
    console.error("[mcp-oauth-server] failed to start", err);
  });

  return readyServer(proc, bindHost, publicHost, port, readyTimeout);
}

export async function startMcpApiKeyServer(
  options: StartServerOptions & { apiKey?: string } = {}
): Promise<McpServerProcess> {
  const bindHost = options.bindHost || DEFAULT_BIND_HOST;
  const publicHost = options.publicHost || DEFAULT_PUBLIC_HOST;
  const port = await serverPort(bindHost, options.port);
  const pythonBinary = options.pythonBinary || "python3";
  const readyTimeout = options.readyTimeoutMs ?? READY_TIMEOUT_MS;
  const apiKey = options.apiKey || "test-api-key-12345";

  const scriptPath =
    options.scriptPath ||
    path.resolve(
      __dirname,
      "../../../..",
      "backend/tests/integration/mock_services/mcp_test_server/run_mcp_server_api_key.py"
    );
  const scriptDir = path.dirname(scriptPath);

  const proc = spawn(pythonBinary, [scriptPath, apiKey, port.toString()], {
    cwd: scriptDir,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      MCP_SERVER_PORT: port.toString(),
      MCP_SERVER_HOST: bindHost,
      MCP_SERVER_PUBLIC_HOST: publicHost,
    },
  });

  proc.stdout.on("data", (chunk) => {
    const message = chunk.toString();
    console.log(`[mcp-api-key-server] ${message.trimEnd()}`);
  });
  proc.stderr.on("data", (chunk) => {
    const message = chunk.toString();
    console.error(`[mcp-api-key-server:stderr] ${message.trimEnd()}`);
  });

  proc.on("error", (err) => {
    console.error("[mcp-api-key-server] failed to start", err);
  });

  return readyServer(proc, bindHost, publicHost, port, readyTimeout);
}

/**
 * Start the MCP per-user API key test server.
 *
 * Each request must carry an `Authorization: Bearer mcp_live-<key_id>-<secret>`
 * header. When `requiredHeaders` is non-empty, every `/mcp/*` request must
 * also carry those headers (non-empty values), exercising the multi-field
 * per-user template flow in onyx.
 *
 * Pre-shared keys baked into the script:
 *   - `mcp_live-kid_alice_001-S3cr3tAlice`
 *   - `mcp_live-kid_bob_001-S3cr3tBob`
 */
export async function startMcpPerUserKeyServer(
  options: StartServerOptions & { requiredHeaders?: string[] } = {}
): Promise<McpServerProcess> {
  const bindHost = options.bindHost || DEFAULT_BIND_HOST;
  const publicHost = options.publicHost || DEFAULT_PUBLIC_HOST;
  const port = await serverPort(bindHost, options.port);
  const pythonBinary = options.pythonBinary || "python3";
  const readyTimeout = options.readyTimeoutMs ?? READY_TIMEOUT_MS;
  const requiredHeaders = options.requiredHeaders ?? [];

  const scriptPath =
    options.scriptPath ||
    path.resolve(
      __dirname,
      "../../../..",
      "backend/tests/integration/mock_services/mcp_test_server/run_mcp_server_per_user_key.py"
    );
  const scriptDir = path.dirname(scriptPath);

  const requiredHeaderArgs = requiredHeaders.flatMap((header) => [
    "--require-header",
    header,
  ]);
  const proc = spawn(
    pythonBinary,
    [scriptPath, port.toString(), ...requiredHeaderArgs],
    {
      cwd: scriptDir,
      stdio: ["pipe", "pipe", "pipe"],
      env: {
        ...process.env,
        MCP_SERVER_PORT: port.toString(),
        MCP_SERVER_HOST: bindHost,
        MCP_SERVER_PUBLIC_HOST: publicHost,
      },
    }
  );

  proc.stdout.on("data", (chunk) => {
    const message = chunk.toString();
    console.log(`[mcp-per-user-key-server] ${message.trimEnd()}`);
  });
  proc.stderr.on("data", (chunk) => {
    const message = chunk.toString();
    console.error(`[mcp-per-user-key-server:stderr] ${message.trimEnd()}`);
  });

  proc.on("error", (err) => {
    console.error("[mcp-per-user-key-server] failed to start", err);
  });

  return readyServer(proc, bindHost, publicHost, port, readyTimeout);
}

/** The name that the confirm server gives itself in `initialize`. A server
 * that answers when its integration is created keeps that name, and its tools
 * take it as their namespace. */
export const MCP_CONFIRM_SERVER_NAME = "Mock Confirm";

/**
 * Start the MCP server whose `send_message` tool confirms each call with a
 * form (MCP elicitation). Its MCP endpoint is `/mcp`, and
 * `/test/status` lists the requests of each call.
 */
export async function startMcpConfirmServer(
  options: StartServerOptions = {}
): Promise<McpServerProcess> {
  const bindHost = options.bindHost || DEFAULT_BIND_HOST;
  const publicHost = options.publicHost || DEFAULT_PUBLIC_HOST;
  const port = await serverPort(bindHost, options.port);
  const pythonBinary = options.pythonBinary || "python3";
  const readyTimeout = options.readyTimeoutMs ?? READY_TIMEOUT_MS;

  const scriptPath =
    options.scriptPath ||
    path.resolve(
      __dirname,
      "../../../..",
      "backend/tests/integration/mock_services/mcp_test_server/run_mcp_server_confirm.py"
    );

  const proc = spawn(pythonBinary, [scriptPath, port.toString()], {
    cwd: path.dirname(scriptPath),
    stdio: ["pipe", "pipe", "pipe"],
    env: process.env,
  });
  proc.stdout.on("data", (chunk) => {
    console.log(`[mcp-confirm-server] ${chunk.toString().trimEnd()}`);
  });
  proc.stderr.on("data", (chunk) => {
    console.error(`[mcp-confirm-server:stderr] ${chunk.toString().trimEnd()}`);
  });
  proc.on("error", (err) => {
    console.error("[mcp-confirm-server] failed to start", err);
  });

  return readyServer(proc, bindHost, publicHost, port, readyTimeout);
}

/**
 * Start the MCP Google OAuth Pass-Through test server.
 *
 * This server validates Google OAuth tokens that are passed through from Onyx.
 * It calls Google's tokeninfo endpoint to verify the token is valid.
 *
 * For testing pass-through OAuth scenarios where Onyx forwards the user's
 * Google OAuth access token to an MCP server.
 */
export async function startMcpGoogleOAuthServer(
  options: StartServerOptions & { requiredScopes?: string[] } = {}
): Promise<McpServerProcess> {
  const bindHost = options.bindHost || DEFAULT_BIND_HOST;
  const publicHost = options.publicHost || DEFAULT_PUBLIC_HOST;
  const port = await serverPort(bindHost, options.port ?? 8006);
  const pythonBinary = options.pythonBinary || "python3";
  const readyTimeout = options.readyTimeoutMs ?? READY_TIMEOUT_MS;
  const requiredScopes = options.requiredScopes || [];

  const scriptPath =
    options.scriptPath ||
    path.resolve(
      __dirname,
      "../../../..",
      "backend/tests/integration/mock_services/mcp_test_server/run_mcp_server_google_oauth.py"
    );
  const scriptDir = path.dirname(scriptPath);

  const proc = spawn(pythonBinary, [scriptPath, port.toString()], {
    cwd: scriptDir,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      MCP_SERVER_PORT: port.toString(),
      MCP_SERVER_HOST: bindHost,
      MCP_SERVER_PUBLIC_HOST: publicHost,
      MCP_GOOGLE_REQUIRED_SCOPES: requiredScopes.join(","),
    },
  });

  proc.stdout.on("data", (chunk) => {
    const message = chunk.toString();
    console.log(`[mcp-google-oauth-server] ${message.trimEnd()}`);
  });
  proc.stderr.on("data", (chunk) => {
    const message = chunk.toString();
    console.error(`[mcp-google-oauth-server:stderr] ${message.trimEnd()}`);
  });

  proc.on("error", (err) => {
    console.error("[mcp-google-oauth-server] failed to start", err);
  });

  return readyServer(proc, bindHost, publicHost, port, readyTimeout);
}

/** The mock vendor of catalog integrations: an OAuth server with one
 * pre-registered client and two MCP servers, mail (`/mail/mcp`) and files
 * (`/files/mcp`). Its `/authorize` redirects back at once with a code. */
export class MockMcpVendor {
  readonly baseUrl: string;
  /** The local process, when this run started one. */
  readonly server: McpServerProcess | null;
  readonly clientId = "mock-vendor-client";
  readonly clientSecret = "mock-vendor-secret";

  constructor(baseUrl: string, server: McpServerProcess | null) {
    this.baseUrl = baseUrl;
    this.server = server;
  }

  url(product: "mail" | "files"): string {
    return `${this.baseUrl}/${product}/mcp`;
  }

  async stop(): Promise<void> {
    await this.server?.stop();
  }
}

/** The mock vendor at `MOCK_MCP_VENDOR_URL`, which CI runs as a compose
 * service, else a local process of the backend's script. */
export async function startMockMcpVendor(
  options: StartServerOptions = {}
): Promise<MockMcpVendor> {
  const running = process.env.MOCK_MCP_VENDOR_URL;
  if (running) return new MockMcpVendor(running.replace(/\/$/, ""), null);

  // The test catalog (docker-compose.mock-vendor-catalog-test.yml) names the
  // vendor at host.docker.internal:8096, so the backend containers reach it
  // only on all interfaces.
  const bindHost = options.bindHost || BIND_HOST_OVERRIDE || "0.0.0.0";
  const publicHost = options.publicHost || "host.docker.internal";
  const port = await serverPort(bindHost, options.port ?? 8096);
  const pythonBinary = options.pythonBinary || "python3";
  const readyTimeout = options.readyTimeoutMs ?? READY_TIMEOUT_MS;
  const baseUrl = `http://${publicHost}:${port}`;

  const scriptPath =
    options.scriptPath ||
    path.resolve(
      __dirname,
      "../../../..",
      "backend/tests/integration/mock_services/mcp_test_server/run_mock_mcp_vendor.py"
    );

  const proc = spawn(pythonBinary, [scriptPath], {
    cwd: path.dirname(scriptPath),
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      MOCK_MCP_VENDOR_PORT: port.toString(),
      MOCK_MCP_VENDOR_BIND_HOST: bindHost,
      MOCK_MCP_VENDOR_PUBLIC_URL: baseUrl,
    },
  });
  proc.stdout.on("data", (chunk) => {
    console.log(`[mock-mcp-vendor] ${chunk.toString().trimEnd()}`);
  });
  proc.stderr.on("data", (chunk) => {
    console.error(`[mock-mcp-vendor:stderr] ${chunk.toString().trimEnd()}`);
  });
  proc.on("error", (err) => {
    console.error("[mock-mcp-vendor] failed to start", err);
  });

  return new MockMcpVendor(
    baseUrl,
    await readyServer(proc, bindHost, publicHost, port, readyTimeout)
  );
}
