import * as NodeFSP from "node:fs/promises";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { chromium } from "playwright-core";
import { launchContext } from "./src/launch.ts";
import { prepareProfile, SIGN_IN_MARKER, stampProfile } from "./src/profile.ts";
import { BrowserService } from "./src/service.ts";
import type { Log } from "./src/service.ts";

const log: Log = (event, fields = {}) => {
  process.stderr.write(`${JSON.stringify({ time: new Date().toISOString(), event, ...fields })}\n`);
};

const required = (name: string) => {
  const value = process.env[name];
  if (!value) {
    log("missing_env", { name });
    process.exit(2);
  }
  return value;
};

const main = async () => {
  if (process.argv.includes("--check")) {
    if (typeof chromium.launchPersistentContext !== "function") throw new Error("playwright-core is broken");
    process.stdout.write("browser-service ok\n");
    return;
  }
  const binary = required("ONYX_BROWSER_BINARY");
  const profile = required("ONYX_BROWSER_PROFILE");
  const socketPath = required("ONYX_BROWSER_SOCKET");
  const sessionsRoot = required("ONYX_SESSIONS_ROOT");
  const uploadsRoot = required("ONYX_BROWSER_UPLOADS");
  const args = JSON.parse(process.env.ONYX_BROWSER_ARGS ?? "[]") as Array<string>;

  // One page must never take the process down; log and keep serving.
  process.on("unhandledRejection", (reason) => log("unhandled_rejection", { error: String(reason) }));
  process.on("uncaughtException", (error) =>
    log("uncaught_exception", { error: String(error), stack: error.stack?.split("\n").slice(0, 5).join(" | ") }),
  );

  await prepareProfile(profile);
  const context = await launchContext({ binary, profile, args });
  let stopping = false;
  context.on("close", () => {
    if (stopping) return;
    log("browser_closed");
    process.exit(1);
  });
  // A new directory, so no other user can make it first in the shared /tmp.
  const downloadPrefix = "onyx-browser-downloads-";
  // A killed service leaves its directory, so remove the ones that this user owns.
  for (const name of await NodeFSP.readdir(NodeOS.tmpdir())) {
    if (!name.startsWith(downloadPrefix)) continue;
    const path = NodePath.join(NodeOS.tmpdir(), name);
    const stat = await NodeFSP.lstat(path).catch(() => null);
    if (stat?.isDirectory() && stat.uid === process.getuid?.()) await NodeFSP.rm(path, { recursive: true, force: true });
  }
  const downloadDir = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), downloadPrefix));
  const signInMarker = NodePath.join(profile, SIGN_IN_MARKER);
  const service = new BrowserService({ context, sessionsRoot, uploadsRoot, downloadDir, log, signInMarker });
  await service.start();

  await NodeFSP.rm(socketPath, { force: true });
  const server = NodeNet.createServer({ allowHalfOpen: true }, (socket) => service.handleConnection(socket));
  server.on("error", (error) => {
    log("server_error", { error: error.message });
    process.exit(1);
  });
  await new Promise<void>((resolve) => server.listen(socketPath, resolve));
  await NodeFSP.chmod(socketPath, 0o600);
  log("listening", { socket: socketPath, profile });

  const stop = (signal: string) => {
    if (stopping) return;
    stopping = true;
    log("stopping", { signal });
    server.close();
    void context
      .close()
      .then(
        // Only a clean close stamps the profile: Chrome wrote all its files.
        () => stampProfile(profile).catch((error: unknown) => log("profile_stamp_failed", { error: String(error) })),
        (error: unknown) => log("browser_close_failed", { error: String(error) }),
      )
      .then(() => NodeFSP.rm(socketPath, { force: true }))
      .then(() => NodeFSP.rm(downloadDir, { recursive: true, force: true }))
      .finally(() => process.exit(0));
  };
  process.on("SIGTERM", () => stop("SIGTERM"));
  process.on("SIGINT", () => stop("SIGINT"));
};

main().catch((error: unknown) => {
  log("fatal", { error: String(error) });
  process.exit(1);
});
