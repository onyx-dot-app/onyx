import * as assert from "node:assert/strict";
import * as NodeChild from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { PROFILE_STAMP } from "../src/profile.ts";
import { chromeArgs, findChrome, ok, startSite } from "./helpers.ts";

const MAIN = fileURLToPath(new URL("../main.ts", import.meta.url));

test("main.ts --check exits cleanly", () => {
  const output = NodeChild.execFileSync(process.execPath, [MAIN, "--check"], { encoding: "utf8" });
  assert.equal(output.trim(), "browser-service ok");
});

const chromeProcesses = (profile: string) =>
  NodeChild.execFileSync("ps", ["-eo", "args"], { encoding: "utf8" })
    .split("\n")
    .filter((line) => line.includes(`--user-data-dir=${profile}`));

test("main.ts launches Chrome with no DevTools port, removes old download folders, serves calls and closes Chrome and stamps the profile on SIGTERM", async () => {
  const cleanups: Array<() => Promise<unknown>> = [];
  try {
    const site = await startSite();
    cleanups.unshift(() => site.stop());
    const dir = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-main-"));
    cleanups.unshift(() => NodeFSP.rm(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 }));
    const socketPath = NodePath.join(dir, "service.sock");
    const profile = NodePath.join(dir, "profile");
    const killedDownloads = NodePath.join(dir, "onyx-browser-downloads-killed");
    await NodeFSP.mkdir(killedDownloads);
    await NodeFSP.writeFile(NodePath.join(killedDownloads, "partial"), "x");
    const child = NodeChild.spawn(process.execPath, [MAIN], {
      env: {
        ...process.env,
        ONYX_BROWSER_BINARY: findChrome(),
        ONYX_BROWSER_PROFILE: profile,
        ONYX_BROWSER_ARGS: JSON.stringify(chromeArgs),
        ONYX_BROWSER_SOCKET: socketPath,
        ONYX_SESSIONS_ROOT: dir,
        ONYX_BROWSER_UPLOADS: NodePath.join(dir, "uploads"),
        TMPDIR: dir,
      },
      stdio: ["ignore", "ignore", "pipe"],
    });
    let ended: string | null = null;
    const exited = new Promise<void>((resolve) => {
      child.once("error", (error) => {
        ended = String(error);
        resolve();
      });
      child.once("exit", (code, signal) => {
        ended = `exit ${code ?? signal}`;
        resolve();
      });
    });
    cleanups.unshift(async () => {
      child.kill("SIGKILL");
      await exited;
    });
    let stderr = "";
    child.stderr.on("data", (chunk: Buffer) => (stderr += chunk.toString()));
    const deadline = Date.now() + 15_000;
    while (!stderr.includes('"event":"listening"')) {
      assert.equal(ended, null, `service stopped before it listened: ${stderr}`);
      assert.ok(Date.now() < deadline, `service did not start: ${stderr}`);
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    const chrome = chromeProcesses(profile);
    assert.ok(chrome.length > 0, "no Chrome runs with the profile");
    for (const line of chrome) {
      assert.doesNotMatch(line, /--remote-debugging-port/);
      if (!chromeArgs.includes("--no-sandbox")) assert.doesNotMatch(line, /--no-sandbox/);
    }
    assert.ok(chrome.some((line) => line.includes("--remote-debugging-pipe")), chrome.join("\n"));
    await assert.rejects(NodeFSP.stat(NodePath.join(profile, "DevToolsActivePort")));
    await assert.rejects(NodeFSP.stat(killedDownloads));

    const chat = NodeCrypto.randomUUID();
    const opened = await ok(socketPath, chat, "open", { url: `${site.url}/form` });
    assert.equal((opened.tab as { title: string }).title, "Form page");
    const snap = await ok(socketPath, chat, "snapshot");
    assert.match(snap.text as string, /button "Press me"/);
    const opens = await Promise.allSettled(
      Array.from({ length: 9 }, () => ok(socketPath, chat, "open", { newTab: true })),
    );
    const failures = opens.filter((each) => each.status === "rejected");
    assert.equal(failures.length, 2);
    for (const failure of failures) assert.match(String(failure.reason), /tab_limit/);

    child.kill("SIGTERM");
    await exited;
    assert.equal(ended, "exit 0", stderr);
    assert.deepEqual(chromeProcesses(profile), []);
    await NodeFSP.stat(NodePath.join(profile, "Default", "Cookies"));
    // A clean close stamps the profile.
    await NodeFSP.stat(NodePath.join(profile, PROFILE_STAMP));
    for (const line of stderr.trim().split("\n")) JSON.parse(line);
  } finally {
    for (const cleanup of cleanups) await cleanup().catch(() => {});
  }
});
