import * as assert from "node:assert/strict";
import * as NodeChild from "node:child_process";
import * as NodeCrypto from "node:crypto";
import { constants as FSConstants } from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import { after, before, describe, test } from "node:test";
import { encodeJson, FrameDecoder, MAX_FRAME_LENGTH } from "../src/framing.ts";
import { HUMAN_CONTROL_MESSAGE } from "../src/errors.ts";
import { normalizeUrl } from "../src/paths.ts";
import { launchContext } from "../src/launch.ts";
import { prepareProfile, PROFILE_STAMP, SIGN_IN_MARKER, stampProfile } from "../src/profile.ts";
import { SERVICE_PROTOCOL } from "../src/service.ts";
import {
  call,
  chromeArgs,
  findChrome,
  launchTestContext,
  ok,
  rawSocket,
  startService,
  startSite,
  ViewerClient,
  waitUntil,
} from "./helpers.ts";
import type { Service, Site } from "./helpers.ts";

type TabJson = {
  id: string;
  url: string;
  title: string;
  controller: string;
  dialog?: { type: string; message: string; origin: string | null } | null;
  redacted?: true;
  redactedReason?: string;
};

const newChat = () => NodeCrypto.randomUUID();

// The guest daemon copies an upload's chat files into a new folder in the chat's folder of the
// uploads root (BrowserStageUpload) and passes the paths of the copies.
const stage = async (uploadsRoot: string, chat: string, files: Record<string, string>): Promise<Array<string>> => {
  const dir = NodePath.join(uploadsRoot, chat, NodeCrypto.randomUUID());
  const paths: Array<string> = [];
  for (const [name, content] of Object.entries(files)) {
    const path = NodePath.join(dir, String(paths.length), name);
    await NodeFSP.mkdir(NodePath.dirname(path), { recursive: true });
    await NodeFSP.writeFile(path, content);
    paths.push(path);
  }
  return paths;
};

/** A takeover and release in the live view, which marks the profile as signed in. */
const takeOverOnce = async (socketPath: string, chat: string) => {
  const viewer = await ViewerClient.connect(socketPath, chat);
  viewer.autoAck = true;
  try {
    viewer.send({ type: "takeControl" });
    await viewer.message("control", (m) => m.controller === "you");
    viewer.send({ type: "releaseControl" });
    await viewer.waitFor(() =>
      viewer.messages.findLast((m) => m.type === "control")?.controller !== "you" ? true : undefined,
    );
  } finally {
    viewer.close();
  }
};

const errorCode = (reply: Awaited<ReturnType<typeof call>>) => (reply.ok ? "ok" : reply.error.code);

const refFor = (text: string, label: string) => {
  const line = text.split("\n").find((each) => each.includes(label) && each.includes("[ref="));
  const ref = line ? /\[ref=([^\]]+)\]/.exec(line)?.[1] : undefined;
  assert.ok(ref, `no ref for ${label} in:\n${text}`);
  return ref;
};

const boxOf = async (socketPath: string, chat: string, selector: string) => {
  const result = await ok(socketPath, chat, "evaluate", {
    expression: `(() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()`,
  });
  return result.value as { x: number; y: number };
};

const clickAt = (viewer: ViewerClient, x: number, y: number) => {
  viewer.send({ type: "mouse", action: "move", x, y, button: "none", buttons: 0, clickCount: 0, modifiers: 0 });
  viewer.send({ type: "mouse", action: "down", x, y, button: "left", buttons: 1, clickCount: 1, modifiers: 0 });
  viewer.send({ type: "mouse", action: "up", x, y, button: "left", buttons: 0, clickCount: 1, modifiers: 0 });
};

describe("framing", () => {
  test("decoder splits frames", () => {
    const decoder = new FrameDecoder();
    const bytes = Buffer.concat([encodeJson({ a: 1 }), encodeJson({ b: 2 })]);
    assert.deepEqual(
      [...decoder.push(bytes.subarray(0, 7)), ...decoder.push(bytes.subarray(7))].map((m) =>
        m.kind === 1 ? m.value : null,
      ),
      [{ a: 1 }, { b: 2 }],
    );
  });
});

describe("prepareProfile", () => {
  const exists = (path: string) => NodeFSP.access(path).then(() => true, () => false);
  const withProfile = async (run: (profile: string, parent: string) => Promise<void>) => {
    const parent = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-profile-"));
    try {
      await run(NodePath.join(parent, "chrome"), parent);
    } finally {
      await NodeFSP.rm(parent, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
    }
  };
  /** A Chrome run on the profile; `signIn` sets a cookie, as a sign-in does. */
  const runChrome = async (profile: string, signIn: boolean) => {
    const context = await launchContext({ binary: findChrome(), profile, args: chromeArgs });
    if (signIn) await context.addCookies([{ name: "session", value: "1", url: "https://example.com/" }]);
    await context.close();
  };

  test("a profile with data and no stamp can hold sign-ins, so it gets the marker", async () => {
    await withProfile(async (profile) => {
      await NodeFSP.mkdir(NodePath.join(profile, "Default"), { recursive: true });
      await NodeFSP.writeFile(NodePath.join(profile, "Default", "Cookies"), "x");
      await prepareProfile(profile);
      assert.equal(await exists(NodePath.join(profile, SIGN_IN_MARKER)), true);
    });
  });

  test("a new profile gets no marker, and keeps none after this service closed Chrome cleanly", async () => {
    await withProfile(async (profile) => {
      await prepareProfile(profile);
      assert.equal(await exists(NodePath.join(profile, SIGN_IN_MARKER)), false);
      await runChrome(profile, false);
      await stampProfile(profile);
      await prepareProfile(profile);
      assert.equal(await exists(NodePath.join(profile, SIGN_IN_MARKER)), false);
      // The stamp goes at start: a service that stops before it closes Chrome leaves none.
      assert.equal(await exists(NodePath.join(profile, PROFILE_STAMP)), false);
    });
  });

  test("a stamped profile that an older service used after the stamp gets the marker", async () => {
    await withProfile(async (profile) => {
      await prepareProfile(profile);
      await runChrome(profile, false);
      await stampProfile(profile);
      // An older service restores the save with its stamp, signs in and does not touch the stamp.
      await runChrome(profile, true);
      await prepareProfile(profile);
      assert.equal(await exists(NodePath.join(profile, SIGN_IN_MARKER)), true);
    });
  });
});

describe("normalizeUrl", () => {
  test("adds a scheme to bare hosts", () => {
    assert.equal(normalizeUrl("  localhost:3000 "), "http://localhost:3000/");
    assert.equal(normalizeUrl("127.0.0.1:8080/x"), "http://127.0.0.1:8080/x");
    assert.equal(normalizeUrl("example.com"), "https://example.com/");
    assert.equal(normalizeUrl("example.com:8443/a"), "https://example.com:8443/a");
    assert.equal(normalizeUrl("http://example.com/a"), "http://example.com/a");
    assert.equal(normalizeUrl("about:blank"), "about:blank");
  });

  test("rejects other schemes", () => {
    for (const url of ["data:text/html,hi", "javascript:alert(1)", "file:///etc/passwd", "mailto:a:b@example.com", ""])
      assert.throws(() => normalizeUrl(url), (error: Error & { code?: string }) => error.code === "invalid_argument");
  });
});

describe("browser service", () => {
  let service: Service;
  let site: Site;
  const cleanups: Array<() => Promise<void>> = [];

  before(async () => {
    service = await startService();
    cleanups.unshift(() => service.stop());
    site = await startSite();
    cleanups.unshift(() => site.stop());
  });

  after(async () => {
    const errors: Array<unknown> = [];
    for (const cleanup of cleanups) await cleanup().catch((error: unknown) => errors.push(error));
    if (errors.length > 0) throw errors[0];
  });

  test("server closes a connection that sends an oversize length", async () => {
    const socket = await rawSocket(service.socketPath);
    const header = Buffer.alloc(5);
    header.writeUInt32BE(MAX_FRAME_LENGTH + 1, 0);
    header.writeUInt8(1, 4);
    const received: Array<Buffer> = [];
    socket.on("data", (chunk: Buffer) => received.push(chunk));
    const closed = new Promise((resolve) => socket.on("close", resolve));
    socket.write(header);
    await closed;
    assert.equal(Buffer.concat(received).length, 0);
    const reply = await call(service.socketPath, newChat(), "status");
    assert.equal(reply.ok, true);
  });

  test("a call client that half-closes still gets its reply", async () => {
    const socket = await rawSocket(service.socketPath);
    const decoder = new FrameDecoder();
    const replies: Array<Record<string, unknown>> = [];
    socket.on("data", (chunk: Buffer) => {
      for (const message of decoder.push(chunk)) if (message.kind === 1) replies.push(message.value);
    });
    const closed = new Promise((resolve) => socket.on("close", resolve));
    socket.end(encodeJson({ op: "call", chat: newChat(), method: "status", params: {} }));
    await closed;
    assert.deepEqual(replies, [{ ok: true, result: { tabs: [], current: null } }]);
  });

  test("observe returns actionable refs and waits on the same tab after the click", async () => {
    const chat = newChat();
    const opened = await ok(service.socketPath, chat, "open", { url: `${site.url}/form`, observe: true });
    const ref = refFor(String(opened.text), 'button "Press me"');
    const tab = (opened.tab as TabJson).id;
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
    const clicked = await ok(service.socketPath, chat, "act", { tab, action: "click", ref, waitForText: "clicked 1" });
    assert.equal(clicked.actionCompleted, true);
    assert.equal(clicked.observationStatus, "observed");
    assert.match(String(clicked.text), /clicked 1/);
    assert.equal((clicked.tab as TabJson).id, tab);
    const moved = await ok(service.socketPath, chat, "navigate", {
      tab, url: `${site.url}/second`, observe: true, timeoutMs: 1800,
    });
    assert.match(String(moved.text), /heading "Second"/);
  });

  test("observe follows delayed changes and skips intermediate progress", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<button>Review</button>';
        document.querySelector('button').onclick = () => {
          setTimeout(() => {
            document.body.innerHTML = '<button>Save</button>';
            document.querySelector('button').onclick = () => {
              document.body.innerHTML = '<div aria-busy="true">Processing</div>';
              setTimeout(() => document.body.textContent = 'Receipt 123', 250);
            };
          }, 200);
        }; true`,
    });
    const review = await ok(service.socketPath, chat, "act", { action: "click", selector: "button", observe: true });
    const save = refFor(String(review.text), 'button "Save"');
    const result = await ok(service.socketPath, chat, "act", { action: "click", ref: save, observe: true });
    assert.match(String(result.text), /Receipt 123/);
  });

  test("inline wait finds the expected text in a child frame", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<main><input><button>Continue</button></main><aside></aside>';
        document.querySelector('button').onclick = () => {
          const frame = document.createElement('iframe');
          frame.srcdoc = '<p>Receipt 123</p>';
          document.querySelector('aside').append(frame);
        }; true`,
    });
    const result = await ok(service.socketPath, chat, "act", {
      action: "click", selector: "button", waitForText: "Receipt 123", timeoutMs: 2500,
    });
    assert.equal(result.observationStatus, "observed");
    assert.equal(result.expectedTextFound, true);
  });

  test("a site refusal after an observed click keeps the completed action", async () => {
    const chat = newChat();
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form`, origins: approved });
    await ok(service.socketPath, chat, "evaluate", {
      origins: approved,
      expression: `document.body.innerHTML = '<button>Continue</button>';
        document.querySelector('button').onclick = () => {
          window.clicks = (window.clicks ?? 0) + 1;
          setTimeout(() => location.href = ${JSON.stringify(`${site.crossUrl}/second`)}, 200);
        }; true`,
    });
    const result = await ok(service.socketPath, chat, "act", {
      action: "click", selector: "button", observe: true, origins: approved, timeoutMs: 3000,
    });
    assert.equal(result.actionCompleted, true);
    assert.equal(result.observationStatus, "unavailable");
  });

  test("a takeover during an observed click keeps the completed action", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(own.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<button>Continue</button>';
        document.querySelector('button').onclick = () => { window.clicks = (window.clicks ?? 0) + 1; }; true`,
    });
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    cleanups.unshift(async () => viewer.close());
    // Checked before the takeover: no origins and no anySite.
    const clicked = call(own.socketPath, chat, "act", { action: "click", selector: "button", observe: true, timeoutMs: 4000 }, { raw: true });
    // The click is done before the page-change wait ends.
    await waitUntil(async () => (await ok(own.socketPath, chat, "evaluate", { expression: "window.clicks ?? 0" })).value === 1);
    viewer.send({ type: "takeControl" });
    await viewer.message("control", (m) => m.controller === "you");
    const reply = await clicked;
    assert.ok(reply.ok, JSON.stringify(reply));
    const result = reply.result as Record<string, unknown>;
    assert.equal(result.actionCompleted, true);
    assert.equal(result.observationStatus, "unavailable");
    const tab = result.tab as TabJson;
    assert.equal(tab.redacted, true);
    assert.equal(tab.url, "about:blank");
    assert.equal(tab.title, "");
  });

  test("a text wait matches the page while a child frame does not answer", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.insertAdjacentHTML('beforeend', '<p>Ready now</p><iframe src="${site.crossUrl}/hang"></iframe>'); true`,
    });
    await ok(service.socketPath, chat, "waitFor", { text: "Ready now", timeoutMs: 600 });
  });

  test("a text wait does not match text that the snapshot masks", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `const frame = document.createElement('iframe');
        frame.srcdoc = '<p>Shown 77</p><div contenteditable style="-webkit-text-security: disc">Hidden 4821</div>';
        document.body.append(frame); true`,
    });
    await ok(service.socketPath, chat, "waitFor", { text: "Shown 77", timeoutMs: 2000 });
    assert.equal(errorCode(await call(service.socketPath, chat, "waitFor", { text: "Hidden 4821", timeoutMs: 800 })), "timeout");
  });

  test("expected text that only the snapshot shows counts as found", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    // A text wait reads innerText, which leaves out shadow roots; the snapshot shows them.
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<main><input><button>Continue</button></main><aside></aside>';
        document.querySelector('button').onclick = () => {
          document.querySelector('aside').attachShadow({ mode: 'open' }).innerHTML = '<p>Receipt</p>';
        }; true`,
    });
    const result = await ok(service.socketPath, chat, "act", {
      action: "click", selector: "button", waitForText: "Receipt", timeoutMs: 2000,
    });
    assert.match(String(result.text), /Receipt/);
    assert.equal(result.observationStatus, "observed");
    assert.equal(result.expectedTextFound, true);
  });

  test("a snapshot role or attribute does not count as the expected text", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<div role=alert>Check the address</div><button>Continue</button>'; true`,
    });
    for (const waitForText of ["alert", "ref="]) {
      const result = await ok(service.socketPath, chat, "act", {
        action: "press", key: "Tab", waitForText, timeoutMs: 1200,
      });
      assert.equal(result.observationStatus, "condition_timeout");
      assert.equal(result.expectedTextFound, false);
    }
  });

  test("square brackets in page text are not removed before the match", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<p>Sa[not]ved</p><button>Continue</button>'; true`,
    });
    const result = await ok(service.socketPath, chat, "act", {
      action: "press", key: "Tab", waitForText: "Saved", timeoutMs: 1200,
    });
    assert.match(String(result.text), /Sa\[not\]ved/);
    assert.equal(result.observationStatus, "condition_timeout");
  });

  test("a failed observation keeps the completed action and does not repeat it", async () => {
    const chat = newChat();
    const opened = await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    assert.equal(opened.text, undefined);
    const result = await ok(service.socketPath, chat, "act", {
      action: "click", selector: "#btn", waitForText: "never present", timeoutMs: 1000,
    });
    assert.equal(result.actionCompleted, true);
    assert.equal(result.observationStatus, "condition_timeout");
    assert.match(String(result.text), /clicked 1/);
    assert.match(String(result.observationError), /completed/);
    assert.equal((await ok(service.socketPath, chat, "evaluate", { expression: "window.n" })).value, 1);
  });

  test("agent opens, snapshots, clicks and types with refs", async () => {
    const chat = newChat();
    const missing = await call(service.socketPath, chat, "snapshot");
    assert.equal(missing.ok, false);
    if (!missing.ok) assert.equal(missing.error.code, "tab_required");

    const opened = await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const tab = opened.tab as TabJson;
    assert.match(tab.id, /^t\d+$/);
    assert.equal(tab.title, "Form page");
    assert.equal(tab.controller, "agent");

    const snap = await ok(service.socketPath, chat, "snapshot");
    const text = snap.text as string;
    assert.match(text, /^Title: Form page\nURL: http:\/\/127\.0\.0\.1:\d+\/form\n/);
    const button = refFor(text, 'button "Press me"');
    assert.match(button, /^e[0-9a-z]+_\d+$/);

    await ok(service.socketPath, chat, "act", { action: "click", ref: button });
    await ok(service.socketPath, chat, "waitFor", { text: "clicked 1" });

    const input = refFor(text, "textbox");
    await ok(service.socketPath, chat, "act", { action: "type", ref: input, text: "Ada" });
    const value = await ok(service.socketPath, chat, "evaluate", {
      expression: "document.getElementById('name').value",
    });
    assert.equal(value.value, "Ada");

    // The screenshot comes back as data: the browser user may not write in the chat's folder.
    const screenshot = await ok(service.socketPath, chat, "snapshot", { screenshot: true });
    assert.ok(screenshot.text);
    assert.equal(Buffer.from(screenshot.screenshot as string, "base64").subarray(1, 4).toString(), "PNG");
    assert.equal((await ok(service.socketPath, chat, "snapshot")).screenshot, undefined);
  });

  test("a ref from an older snapshot is stale", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const first = (await ok(service.socketPath, chat, "snapshot")).text as string;
    const old = refFor(first, 'button "Press me"');
    await ok(service.socketPath, chat, "snapshot");
    const reply = await call(service.socketPath, chat, "act", { action: "click", ref: old });
    assert.equal(reply.ok, false);
    if (!reply.ok) assert.equal(reply.error.code, "stale_ref");
  });

  test("a ref survives an iframe that navigates", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/busy-frame` });
    const ref = refFor((await ok(service.socketPath, chat, "snapshot")).text as string, 'button "Go"');
    // The ad frame reloads once after the snapshot
    await new Promise((resolve) => setTimeout(resolve, 600));
    await ok(service.socketPath, chat, "act", { action: "click", ref });
    await ok(service.socketPath, chat, "waitFor", { text: "clicked", timeoutMs: 5_000 });
  });

  test("a ref survives a history rewrite of the page's URL", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/rewrite` });
    const ref = refFor((await ok(service.socketPath, chat, "snapshot")).text as string, 'button "Go"');
    await ok(service.socketPath, chat, "waitFor", { urlIncludes: "ready", timeoutMs: 5_000 });
    await ok(service.socketPath, chat, "act", { action: "click", ref });
    await ok(service.socketPath, chat, "waitFor", { text: "clicked", timeoutMs: 5_000 });
  });

  test("a ref dies when the page loads a new document", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const ref = refFor((await ok(service.socketPath, chat, "snapshot")).text as string, 'button "Press me"');
    await ok(service.socketPath, chat, "navigate", { url: `${site.url}/form` });
    const reply = await call(service.socketPath, chat, "act", { action: "click", ref });
    assert.equal(reply.ok, false);
    if (!reply.ok) assert.equal(reply.error.code, "stale_ref");
  });

  test("human control refuses agent writes until released", async () => {
    const chat = newChat();
    const opened = await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const tabId = (opened.tab as TabJson).id;
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");

      const refused = await call(service.socketPath, chat, "act", { action: "click", selector: "#btn" });
      assert.equal(refused.ok, false);
      if (!refused.ok) {
        assert.equal(refused.error.code, "human_control");
        assert.equal(refused.error.message, HUMAN_CONTROL_MESSAGE);
      }
      const reopen = await call(service.socketPath, chat, "open", { url: `${site.url}/second` });
      assert.equal(reopen.ok, false);
      if (!reopen.ok) assert.equal(reopen.error.code, "human_control");

      const snap = await ok(service.socketPath, chat, "snapshot");
      assert.match(snap.text as string, /Press me/);
      const status = await ok(service.socketPath, chat, "status");
      assert.equal((status.tabs as Array<TabJson>)[0]?.controller, "human");

      // A new tab keeps the agent working, and the controlling viewer stays on its tab.
      const other = await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
      const otherId = (other.tab as TabJson).id;
      assert.notEqual(otherId, tabId);
      await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>).some((tab) => tab.id === otherId));
      assert.equal(viewer.messages.findLast((m) => m.type === "tabs")?.selected, tabId);

      viewer.send({ type: "releaseControl" });
      await viewer.waitFor(() =>
        viewer.messages.findLast((m) => m.type === "control")?.controller !== "you" ? true : undefined,
      );
      await ok(service.socketPath, chat, "act", { tab: tabId, action: "click", selector: "#btn" });
      await ok(service.socketPath, chat, "waitFor", { text: "clicked 1" });
    } finally {
      viewer.close();
    }
  });

  test("after a takeover, origins keep agent calls on approved sites", async () => {
    // A service of its own, so no earlier takeover set its flag.
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const at = (method: string, params: Record<string, unknown>) => call(own.socketPath, chat, method, params);
    const refusedCode = async (method: string, params: Record<string, unknown>) => {
      const reply = await at(method, params);
      return reply.ok ? "ok" : reply.error.code;
    };
    const approved = [site.url];

    assert.deepEqual(await ok(own.socketPath, chat, "site", { url: `${site.url}/form` }), {
      signedIn: false,
      origin: site.url,
    });
    await ok(own.socketPath, chat, "open", { url: `${site.crossUrl}/form` });
    await takeOverOnce(own.socketPath, chat);
    await NodeFSP.access(own.signInMarker);
    assert.deepEqual(await ok(own.socketPath, chat, "site", {}), {
      signedIn: true,
      origin: site.crossUrl,
      page: { url: `${site.crossUrl}/form`, title: "Form page" },
    });
    // The site check names the element that a call acts on.
    assert.equal((await ok(own.socketPath, chat, "site", { selector: "#btn" })).target, '- button "Press me"');
    const observed = await ok(own.socketPath, chat, "navigate", {
      url: `${site.crossUrl}/form`,
      observe: true,
      origins: [site.crossUrl],
    });
    const pressRef = refFor(observed.text as string, 'button "Press me"');
    assert.equal((await ok(own.socketPath, chat, "site", { ref: pressRef })).target, '- button "Press me"');
    // A link keeps its URL; a field's value and a child's text stay out.
    assert.equal(
      (await ok(own.socketPath, chat, "site", { selector: "a" })).target,
      '- link "Second page"\n  - /url: /second',
    );
    const cross = [site.crossUrl];
    await ok(own.socketPath, chat, "act", { action: "type", selector: "#name", text: "secret", origins: cross });
    assert.equal((await ok(own.socketPath, chat, "site", { selector: "#name" })).target, '- textbox "Name"');
    // A masked field's value stays out of a label, also when a name repeats it.
    await own.context.pages().at(-1)!.evaluate(`(() => {
      const secret = document.createElement("input");
      secret.type = "password";
      secret.value = "hunter22";
      const button = document.createElement("button");
      button.id = "leak";
      button.textContent = "Send hunter22";
      document.body.append(secret, button);
    })()`);
    assert.equal(
      (await ok(own.socketPath, chat, "site", { selector: "#leak" })).target,
      '- button "Send ••••••••"',
    );
    // A navigation names the page that it goes to, without query strings or fragments.
    assert.deepEqual(
      await ok(own.socketPath, chat, "site", { url: `${site.url}/second?token=secret#frag` }),
      {
        signedIn: true,
        origin: site.url,
        page: { url: `${site.url}/second`, title: null },
      },
    );
    // A call checked before the takeover has neither origins nor anySite, so it does not run.
    assert.equal(errorCode(await call(own.socketPath, chat, "snapshot", {}, { raw: true })), "site_not_allowed");
    assert.equal(errorCode(await call(own.socketPath, chat, "status", {}, { raw: true })), "site_not_allowed");

    // A tab on another site: no act, no read, and status shows its origin only.
    assert.equal(await refusedCode("act", { action: "click", selector: "#btn", origins: approved }), "site_not_allowed");
    assert.equal(await refusedCode("snapshot", { origins: approved }), "site_not_allowed");
    const status = await ok(own.socketPath, chat, "status", { origins: approved });
    const [hidden] = status.tabs as Array<TabJson>;
    assert.equal(hidden?.url, site.crossUrl);
    assert.equal(hidden?.title, "");
    // Marked, so the model does not take the empty title for a page that still loads.
    assert.equal(hidden?.redacted, true);
    assert.match(hidden?.redactedReason ?? "", new RegExp(`may not read ${new URL(site.crossUrl).host} yet`));

    // An approved site runs; a redirect to another site is refused after it opens.
    assert.equal(await refusedCode("navigate", { url: `${site.url}/form`, origins: approved }), "ok");
    assert.equal(await refusedCode("act", { action: "click", selector: "#btn", origins: approved }), "ok");
    const redirect = `${site.url}/redirect?to=${encodeURIComponent(`${site.crossUrl}/second`)}`;
    assert.equal(await refusedCode("open", { url: redirect, origins: approved }), "site_not_allowed");
  });

  test("with origins, a redirect to another site stops before its request", async () => {
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const redirectTo = (to: string) => `${site.url}/redirect?to=${encodeURIComponent(to)}`;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`));
    const before = crossRequests().length;

    // A new tab and the current tab: the other site never gets the document request.
    const opened = await call(service.socketPath, chat, "open", { url: redirectTo(`${site.crossUrl}/second`), origins: approved });
    assert.equal(errorCode(opened), "site_not_allowed");
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form`, origins: approved });
    const moved = await call(service.socketPath, chat, "navigate", {
      url: redirectTo(`${site.crossUrl}/second`),
      origins: approved,
    });
    assert.equal(errorCode(moved), "site_not_allowed");
    assert.equal(crossRequests().length, before);

    // A redirect to an approved site works, and frames from another site still load.
    const same = await ok(service.socketPath, chat, "navigate", { url: redirectTo(`${site.url}/second`), origins: approved });
    assert.equal((same.tab as TabJson).url, `${site.url}/second`);
    await ok(service.socketPath, chat, "navigate", { url: `${site.url}/cross-frame?inner=second`, origins: approved });
    await waitUntil(() => crossRequests().length > before);

    // A call without origins, such as one before a takeover, is not blocked.
    const free = await ok(service.socketPath, chat, "navigate", { url: redirectTo(`${site.crossUrl}/second`) });
    assert.equal((free.tab as TabJson).url, `${site.crossUrl}/second`);
  });

  test("a protocol hello gets the protocol of the service", async () => {
    const socket = await rawSocket(service.socketPath);
    const decoder = new FrameDecoder();
    const replies: Array<Record<string, unknown>> = [];
    socket.on("data", (chunk: Buffer) => {
      for (const message of decoder.push(chunk)) if (message.kind === 1) replies.push(message.value);
    });
    const closed = new Promise((resolve) => socket.on("close", resolve));
    socket.end(encodeJson({ op: "protocol" }));
    await closed;
    assert.deepEqual(replies, [{ protocol: SERVICE_PROTOCOL }]);
  });

  test("a takeover while open makes a new tab stops the tab's request", async () => {
    const dir = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-service-"));
    const context = await launchTestContext(dir);
    let beforeNewPage: (() => Promise<void>) | null = null;
    const newPage = context.newPage.bind(context);
    Object.assign(context, {
      newPage: async () => {
        const hook = beforeNewPage;
        beforeNewPage = null;
        if (hook) await hook();
        return newPage();
      },
    });
    const own = await startService({ dir, context });
    cleanups.unshift(() => own.stop());
    const viewerChat = newChat();
    await ok(own.socketPath, viewerChat, "open", { url: `${site.url}/form` });
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    const before = crossRequests();
    // The call was checked before the takeover, so it has neither origins nor anySite.
    beforeNewPage = () => takeOverOnce(own.socketPath, viewerChat);
    const opened = await call(own.socketPath, newChat(), "open", { url: `${site.crossUrl}/second`, newTab: true }, { raw: true });
    assert.equal(errorCode(opened), "site_not_allowed");
    assert.equal(crossRequests(), before);
  });

  test("a tab on an approved site does not show the title of the site before it", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.crossUrl}/second` });
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      // The new page blocks its main thread, so the service cannot read its title for a time.
      viewer.send({ type: "navigate", url: `${site.url}/hang` });
      const approved = { origins: [site.url] };
      let tab: TabJson | undefined;
      await waitUntil(async () => {
        tab = ((await ok(own.socketPath, chat, "status", approved)).tabs as Array<TabJson>)[0];
        return tab?.url === `${site.url}/hang`;
      });
      assert.equal(tab?.title, "");
      assert.equal(tab?.redacted, undefined);
    } finally {
      viewer.close();
    }
  });

  test("with origins, a popup that a write opens does not load another site", async () => {
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    const opener = (to: string) => `${site.url}/popup-to?to=${encodeURIComponent(to)}`;
    const tabs = async () => (await ok(service.socketPath, chat, "status", { origins: approved })).tabs as Array<TabJson>;
    const before = crossRequests();

    await ok(service.socketPath, chat, "open", { url: opener(`${site.crossUrl}/file.txt`), origins: approved });
    await call(service.socketPath, chat, "act", { action: "click", selector: "#pop", origins: approved });
    // The popup stays on its error page. Without the check, the file downloads and the popup closes.
    await waitUntil(async () => crossRequests() > before || (await tabs()).length === 2);
    await new Promise((resolve) => setTimeout(resolve, 500));
    assert.equal(crossRequests(), before);

    // A popup to an approved site loads.
    await ok(service.socketPath, chat, "open", { url: opener(`${site.url}/second`), origins: approved });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#pop", origins: approved });
    await waitUntil(async () => (await tabs()).some((tab) => tab.url === `${site.url}/second`));
  });

  /** Opens a blank popup from the chat's current tab with `expression`, and returns the popup's tab. */
  const openBlankPopup = async (socketPath: string, chat: string, params: Record<string, unknown>) => {
    const tabs = async () => (await ok(socketPath, chat, "status")).tabs as Array<TabJson>;
    const opener = (await tabs()).map((tab) => tab.id);
    await ok(socketPath, chat, "evaluate", params);
    let popup: TabJson | undefined;
    await waitUntil(async () => {
      popup = (await tabs()).find((tab) => !opener.includes(tab.id));
      return popup !== undefined;
    });
    assert.ok(popup);
    return popup;
  };

  test("a blank popup acts as its opener's site, and a new blank tab as no site", async () => {
    const chat = newChat();
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.crossUrl}/second` });
    const popup = await openBlankPopup(service.socketPath, chat, {
      expression:
        "(() => { const w = window.open(''); w.document.title = 'Secret'; w.document.body.textContent = 'secret text'; " +
        "w.eval(\"Object.defineProperty(window, 'origin', { get: () => 'null' })\"); return 1; })()",
    });

    assert.equal((await ok(service.socketPath, chat, "site", { tab: popup.id })).origin, site.crossUrl);
    for (const [method, params] of [
      ["snapshot", {}],
      ["evaluate", { expression: "document.body.textContent" }],
      ["act", { action: "press", key: "Tab" }],
    ] as const)
      assert.equal(
        errorCode(await call(service.socketPath, chat, method, { ...params, tab: popup.id, origins: approved })),
        "site_not_allowed",
        method,
      );
    const status = await ok(service.socketPath, chat, "status", { origins: approved });
    const hidden = (status.tabs as Array<TabJson>).find((tab) => tab.id === popup.id);
    assert.equal(hidden?.url, site.crossUrl);
    assert.equal(hidden?.title, "");
    assert.equal(hidden?.redacted, true);

    // A new blank tab has an opaque origin of its own, so a call with origins can use it.
    const blank = await ok(service.socketPath, chat, "open", { newTab: true, origins: approved });
    const blankId = (blank.tab as TabJson).id;
    assert.equal((await ok(service.socketPath, chat, "site", { tab: blankId })).origin, null);
    await ok(service.socketPath, chat, "snapshot", { tab: blankId, origins: approved });
  });

  test("a viewer that takes control of a popup from a guarded write goes to any site", async () => {
    const chat = newChat();
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const popup = await openBlankPopup(service.socketPath, chat, { expression: "window.open('') && 1", origins: approved });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "selectTab", tab: popup.id });
      await viewer.message("tabs", (m) => m.selected === popup.id);
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      viewer.send({ type: "navigate", url: `${site.crossUrl}/second` });
      await waitUntil(async () => {
        const tabs = (await ok(service.socketPath, chat, "status")).tabs as Array<TabJson>;
        return tabs.some((tab) => tab.id === popup.id && tab.url === `${site.crossUrl}/second`);
      });
    } finally {
      viewer.close();
    }
  });

  test("a popup of a guarded write keeps the write's sites while the write runs, also after it loads", async () => {
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const before = crossRequests();
    const cross = JSON.stringify(`${site.crossUrl}/second`);
    const reply = await call(service.socketPath, chat, "evaluate", {
      origins: approved,
      expression: `(async () => {
        const w = window.open('/second');
        await new Promise((resolve) => {
          const timer = setInterval(() => {
            if (w.location.pathname === '/second' && w.document.readyState === 'complete') {
              clearInterval(timer);
              resolve();
            }
          }, 20);
        });
        w.location.href = ${cross};
        await new Promise((resolve) => setTimeout(resolve, 1500));
        return 1;
      })()`,
    });
    assert.equal(errorCode(reply), "site_not_allowed");
    assert.equal(crossRequests(), before);
  });

  test("a later agent write to a popup of a guarded write uses its own sites", async () => {
    const chat = newChat();
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const popup = await openBlankPopup(service.socketPath, chat, { expression: "window.open('') && 1", origins: approved });
    const moved = await ok(service.socketPath, chat, "navigate", {
      tab: popup.id,
      url: `${site.crossUrl}/second`,
      origins: [site.url, site.crossUrl],
    });
    assert.equal((moved.tab as TabJson).url, `${site.crossUrl}/second`);
  });

  test("an agent write to a popup while its opener's guarded write runs keeps the opener's sites", async () => {
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    const opened = await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const openerId = (opened.tab as TabJson).id;
    const before = crossRequests();
    const cross = JSON.stringify(`${site.crossUrl}/second`);
    const write = call(service.socketPath, chat, "evaluate", {
      origins: approved,
      expression: `(async () => {
        const w = window.open('');
        await new Promise((resolve) => setTimeout(resolve, 2000));
        w.location.href = ${cross};
        await new Promise((resolve) => setTimeout(resolve, 1000));
        return 1;
      })()`,
    });
    let popupId: string | undefined;
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status");
      popupId = (tabs as Array<TabJson>).find((tab) => tab.id !== openerId)?.id;
      return popupId !== undefined;
    });
    // A short approved call in the popup ends before the opener's script moves the popup.
    await ok(service.socketPath, chat, "evaluate", { tab: popupId, expression: "1", origins: approved });
    assert.equal(errorCode(await write), "site_not_allowed");
    assert.equal(crossRequests(), before);
  });

  /**
   * A service whose CDP sessions run a hook once before they send a method. A hook key is
   * `page:<method>` for a tab's session or `browser:<method>` for the browser session. A hook gets the
   * method's params and can set itself again.
   */
  const startHookedService = async () => {
    const dir = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-service-"));
    const context = await launchTestContext(dir);
    const hooks = new Map<string, (params: unknown) => Promise<unknown>>();
    const hook = <S extends object>(kind: string, session: S): S => {
      const send = (session as unknown as { send: (method: string, params?: unknown) => Promise<unknown> }).send.bind(
        session,
      );
      return Object.assign(session, {
        send: async (method: string, params?: unknown) => {
          const run = hooks.get(`${kind}:${method}`);
          if (run) {
            hooks.delete(`${kind}:${method}`);
            await run(params);
          }
          return send(method, params);
        },
      });
    };
    const newCDPSession = context.newCDPSession.bind(context);
    Object.assign(context, {
      newCDPSession: async (page: Parameters<typeof newCDPSession>[0]) => hook("page", await newCDPSession(page)),
    });
    const browser = context.browser();
    assert.ok(browser);
    const newBrowserCDPSession = browser.newBrowserCDPSession.bind(browser);
    Object.assign(browser, { newBrowserCDPSession: async () => hook("browser", await newBrowserCDPSession()) });
    const own = await startService({ dir, context });
    cleanups.unshift(() => own.stop());
    return { own, context, hooks };
  };

  test("with origins, a snapshot whose page loads another document meanwhile is refused", async () => {
    const { own, context, hooks } = await startHookedService();
    const chat = newChat();
    const approved = [site.url];
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form`, origins: approved });
    // The tab leaves and comes back to the approved site while the screenshot is taken.
    hooks.set("page:Page.captureScreenshot", async () => {
      const [page] = context.pages();
      assert.ok(page);
      await page.goto(`${site.crossUrl}/second`);
      await page.goto(`${site.url}/second`);
    });
    const reply = await call(own.socketPath, chat, "snapshot", { screenshot: true, origins: approved });
    assert.equal(errorCode(reply), "failed");
    await ok(own.socketPath, chat, "snapshot", { screenshot: true, origins: approved });
  });

  test("with origins, a dialog in a blank popup shows its site and can be answered", async () => {
    const chat = newChat();
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const popup = await openBlankPopup(service.socketPath, chat, {
      expression: "(window.w = window.open('')) && 1",
      origins: approved,
    });
    await ok(service.socketPath, chat, "evaluate", {
      expression: "setTimeout(() => window.w.alert('from popup'), 50); 1",
      origins: approved,
    });
    let shown: TabJson | undefined;
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status", { origins: approved });
      shown = (tabs as Array<TabJson>).find((tab) => tab.id === popup.id);
      return shown?.dialog != null;
    });
    // The site check cannot run a page script while the dialog is open.
    assert.deepEqual(shown?.dialog, { type: "alert", message: "from popup", origin: site.url });
    const answered = await ok(service.socketPath, chat, "dialog", { tab: popup.id, accept: true, origins: approved });
    assert.equal((answered.tab as TabJson).dialog, null);
  });

  /**
   * Opens an approved page whose `confirm()` runs `then` when accepted, after the guarded write that
   * set it up ends, and waits for the dialog.
   */
  const confirmThen = async (chat: string, then: string) => {
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `setTimeout(() => { if (confirm('Continue?')) { ${then} } }, 50); 1`,
      origins: approved,
    });
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status", { origins: approved });
      return (tabs as Array<TabJson>)[0]?.dialog != null;
    });
  };
  const crossRequests = () =>
    site.requests.filter((request) => request.startsWith(`${new URL(site.crossUrl).host}/`)).length;

  test("with origins, a dialog answer that goes to another site is refused before its request", async () => {
    const chat = newChat();
    await confirmThen(chat, `location.href = ${JSON.stringify(`${site.crossUrl}/second`)};`);
    const before = crossRequests();
    const reply = await call(service.socketPath, chat, "dialog", { accept: true, origins: [site.url] });
    assert.equal(errorCode(reply), "site_not_allowed");
    assert.equal(crossRequests(), before);
  });

  test("with origins, a dialog answer that goes to another site later is refused", async () => {
    const chat = newChat();
    const approved = [site.url];
    await confirmThen(
      chat,
      `setTimeout(() => { location.href = ${JSON.stringify(`${site.crossUrl}/second`)}; }, 300);`,
    );
    const before = crossRequests();
    await ok(service.socketPath, chat, "dialog", { accept: true, origins: approved });
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal(crossRequests(), before);
    // The tab can still go to an approved site, and then the check of the answer ends.
    await ok(service.socketPath, chat, "evaluate", {
      expression: `(location.href = ${JSON.stringify(`${site.url}/form`)}) && 1`,
      origins: approved,
    });
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status", { origins: approved });
      return (tabs as Array<TabJson>)[0]?.url === `${site.url}/form`;
    });
    const free = await ok(service.socketPath, chat, "navigate", { url: `${site.crossUrl}/second` });
    assert.equal((free.tab as TabJson).url, `${site.crossUrl}/second`);
  });

  test("with origins, a dialog answer that moves another page of the chat later is refused", async () => {
    const chat = newChat();
    const approved = [site.url];
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    await ok(service.socketPath, chat, "evaluate", { expression: "(window.w = window.open('/second')) && 1", origins: approved });
    await waitUntil(async () => {
      const { value } = await ok(service.socketPath, chat, "evaluate", {
        expression: "window.w.location.pathname === '/second' && window.w.document.readyState === 'complete'",
        origins: approved,
      });
      return value === true;
    });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `setTimeout(() => { if (confirm('Continue?')) setTimeout(() => {
        window.w.location.href = ${JSON.stringify(`${site.crossUrl}/second`)};
      }, 300); }, 50); 1`,
      origins: approved,
    });
    let opener: TabJson | undefined;
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status", { origins: approved });
      opener = (tabs as Array<TabJson>).find((tab) => tab.dialog != null);
      return opener !== undefined;
    });
    const before = crossRequests();
    await ok(service.socketPath, chat, "dialog", { tab: opener?.id, accept: true, origins: approved });
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal(crossRequests(), before);
  });

  /** Answers `confirmThen` with approved origins and waits for the resumed script to finish its work. */
  const answerThen = async (then: string) => {
    const chat = newChat();
    await confirmThen(chat, then);
    const before = crossRequests();
    await ok(service.socketPath, chat, "dialog", { accept: true, origins: [site.url] });
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return { chat, crossSent: crossRequests() - before };
  };
  const crossTarget = () => JSON.stringify(`${site.crossUrl}/second`);

  test("with origins, a popup that a dialog answer opens later does not load another site", async () => {
    const { crossSent } = await answerThen(`setTimeout(() => { window.open(${crossTarget()}); }, 300);`);
    assert.equal(crossSent, 0);
  });

  test("with origins, a blank popup that a dialog answer opens and moves later does not load another site", async () => {
    const { crossSent } = await answerThen(
      `setTimeout(() => { const w = window.open(''); setTimeout(() => { w.location.href = ${crossTarget()}; }, 300); }, 100);`,
    );
    assert.equal(crossSent, 0);
  });

  test("with origins, a nested popup of a dialog answer's popup does not load another site", async () => {
    const { crossSent } = await answerThen(
      `setTimeout(() => { const w = window.open(''); setTimeout(() => { w.open(${crossTarget()}); }, 300); }, 100);`,
    );
    assert.equal(crossSent, 0);
  });

  test("with origins, a popup that a dialog answer opens later loads an approved site", async () => {
    const { chat } = await answerThen(
      `setTimeout(() => { window.open(${JSON.stringify(`${site.url}/form`)}); }, 300);`,
    );
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status", { origins: [site.url] });
      return (tabs as Array<TabJson>).some((tab) => tab.url === `${site.url}/form`);
    });
  });

  test("with origins, a dialog answer that later moves a popup that is not a tab yet is refused", async () => {
    const { own, context } = await startHookedService();
    const chat = newChat();
    const approved = [site.url];
    await ok(own.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    // The popup does not become a tab until the test ends.
    const adopt = Promise.withResolvers<void>();
    cleanups.unshift(async () => adopt.resolve());
    const newCDPSession = context.newCDPSession.bind(context);
    Object.assign(context, {
      newCDPSession: async (page: Parameters<typeof newCDPSession>[0]) => {
        await adopt.promise;
        return newCDPSession(page);
      },
    });
    await ok(own.socketPath, chat, "evaluate", { expression: "(window.w = window.open('/second')) && 1", origins: approved });
    await waitUntil(async () => {
      const { value } = await ok(own.socketPath, chat, "evaluate", {
        expression: "window.w.location.pathname === '/second' && window.w.document.readyState === 'complete'",
        origins: approved,
      });
      return value === true;
    });
    await ok(own.socketPath, chat, "evaluate", {
      expression: `setTimeout(() => { if (confirm('Continue?')) setTimeout(() => {
        window.w.location.href = ${crossTarget()};
      }, 300); }, 50); 1`,
      origins: approved,
    });
    await waitUntil(async () => {
      const { tabs } = await ok(own.socketPath, chat, "status", { origins: approved });
      return (tabs as Array<TabJson>)[0]?.dialog != null;
    });
    const before = crossRequests();
    await ok(own.socketPath, chat, "dialog", { accept: true, origins: approved });
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal(crossRequests(), before);
  });

  test("with origins, a dialog answer that goes to an approved site works", async () => {
    const chat = newChat();
    await confirmThen(chat, `location.href = ${JSON.stringify(`${site.url}/form`)};`);
    await ok(service.socketPath, chat, "dialog", { accept: true, origins: [site.url] });
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status", { origins: [site.url] });
      return (tabs as Array<TabJson>)[0]?.url === `${site.url}/form`;
    });
  });

  test("without origins, a dialog answer goes to any site", async () => {
    const chat = newChat();
    await confirmThen(chat, `location.href = ${JSON.stringify(`${site.crossUrl}/second`)};`);
    await ok(service.socketPath, chat, "dialog", { accept: true });
    await waitUntil(async () => {
      const { tabs } = await ok(service.socketPath, chat, "status");
      return (tabs as Array<TabJson>)[0]?.url === `${site.crossUrl}/second`;
    });
  });

  test("a takeover while a guarded write runs keeps the write's sites until it ends", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    await ok(own.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      const before = crossRequests();
      const cross = JSON.stringify(`${site.crossUrl}/second`);
      const write = call(own.socketPath, chat, "evaluate", {
        origins: approved,
        expression: `new Promise((resolve) => setTimeout(() => {
          location.href = ${cross};
          setTimeout(() => resolve(1), 1000);
        }, 1000))`,
      });
      await new Promise((resolve) => setTimeout(resolve, 300));
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      assert.equal(errorCode(await write), "site_not_allowed");
      assert.equal(crossRequests(), before);
      // After the write, the viewer goes to any site.
      viewer.send({ type: "navigate", url: `${site.crossUrl}/second` });
      await waitUntil(async () => {
        const { tabs } = await ok(own.socketPath, chat, "status");
        return (tabs as Array<TabJson>).some((tab) => tab.url === `${site.crossUrl}/second`);
      });
    } finally {
      viewer.close();
    }
  });

  test("a takeover while an agent write runs tells the viewer that its input waits until the write ends", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const approved = [site.url];
    await ok(own.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      const write = call(own.socketPath, chat, "evaluate", {
        origins: approved,
        expression: "new Promise((resolve) => setTimeout(() => resolve(1), 1500))",
      });
      await new Promise((resolve) => setTimeout(resolve, 300));
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      const waitingAt = performance.now();
      assert.equal(viewer.messages.find((m) => m.type === "control" && m.controller === "you")?.waiting, true);
      await viewer.message("control", (m) => m.controller === "you" && m.waiting === undefined);
      // The write had about 1200 ms left when the viewer took control.
      assert.ok(performance.now() - waitingAt > 800);
      assert.equal((await write).ok, true);
    } finally {
      viewer.close();
    }
  });

  test("a takeover of a popup while its guarded write runs keeps the write's sites until it ends", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    const opened = await ok(own.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const openerId = (opened.tab as TabJson).id;
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      const before = crossRequests();
      const cross = JSON.stringify(`${site.crossUrl}/second`);
      const write = call(own.socketPath, chat, "evaluate", {
        origins: approved,
        expression: `(async () => {
          const w = window.open('/second');
          await new Promise((resolve) => setTimeout(resolve, 1500));
          w.location.href = ${cross};
          await new Promise((resolve) => setTimeout(resolve, 1000));
          return 1;
        })()`,
      });
      const tabs = await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>).length === 2);
      const popupId = (tabs.tabs as Array<TabJson>).find((tab) => tab.id !== openerId)?.id;
      assert.ok(popupId);
      viewer.send({ type: "selectTab", tab: popupId });
      await viewer.message("tabs", (m) => m.selected === popupId);
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      assert.equal(errorCode(await write), "site_not_allowed");
      assert.equal(crossRequests(), before);
    } finally {
      viewer.close();
    }
  });

  test("with origins, a wait does not hold on a page of another site", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const approved = { origins: [site.url] };
    await ok(own.socketPath, chat, "open", { url: `${site.url}/download-page`, ...approved });
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      const navigate = async (url: string) => {
        await new Promise((resolve) => setTimeout(resolve, 300));
        viewer.send({ type: "navigate", url });
      };
      // The text shows on the other site only.
      const [refused] = await Promise.all([
        call(own.socketPath, chat, "waitFor", { text: "Second", timeoutMs: 5000, ...approved }),
        navigate(`${site.crossUrl}/second`),
      ]);
      assert.equal(errorCode(refused), "site_not_allowed");
      // A wait across a load of an approved page still holds.
      viewer.send({ type: "navigate", url: `${site.url}/download-page` });
      await waitUntil(async () => {
        const { tabs } = await ok(own.socketPath, chat, "status");
        return (tabs as Array<TabJson>)[0]?.url === `${site.url}/download-page`;
      });
      await Promise.all([
        ok(own.socketPath, chat, "waitFor", { text: "Second", timeoutMs: 5000, ...approved }),
        navigate(`${site.url}/second`),
      ]);
    } finally {
      viewer.close();
    }
  });

  test("a guarded write fails when the browser cannot start its site check, and the next one tries again", async () => {
    const { own, hooks } = await startHookedService();
    const chat = newChat();
    const approved = [site.url];
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    hooks.set("browser:Fetch.enable", () => Promise.reject(new Error("injected failure")));
    const failed = await call(own.socketPath, chat, "act", { action: "press", key: "a", origins: approved });
    assert.equal(errorCode(failed), "failed");
    await ok(own.socketPath, chat, "act", { action: "press", key: "a", origins: approved });
  });

  test("a guarded write whose site check setup uses up its time does not act", async () => {
    const { own, hooks } = await startHookedService();
    const chat = newChat();
    const approved = [site.url];
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(own.socketPath, chat, "evaluate", {
      expression: "window.keys = 0; addEventListener('keydown', () => window.keys++); 1",
    });
    hooks.set("browser:Fetch.enable", () => new Promise((resolve) => setTimeout(resolve, 800)));
    const reply = await call(own.socketPath, chat, "act", { action: "press", key: "a", origins: approved, timeoutMs: 300 });
    assert.equal(errorCode(reply), "timeout");
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal((await ok(own.socketPath, chat, "evaluate", { expression: "window.keys" })).value, 0);
  });

  test("a blank popup of a guarded write keeps the write's sites after the write, until its first document", async () => {
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    const opened = await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const openerId = (opened.tab as TabJson).id;
    await openBlankPopup(service.socketPath, chat, { expression: "(window.w = window.open('')) && 1", origins: approved });
    const before = crossRequests();
    // A call with no origins, as before a sign-in, from the popup's opener.
    await ok(service.socketPath, chat, "evaluate", {
      tab: openerId,
      expression: `(window.w.location.href = ${JSON.stringify(`${site.crossUrl}/second`)}) && 1`,
    });
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal(crossRequests(), before);
  });

  test("a blank popup of a guarded write with no sites allows no site after the write", async () => {
    const chat = newChat();
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    // A chat with no saved site grants sends an empty list.
    const opened = await ok(service.socketPath, chat, "open", { newTab: true, origins: [] });
    const openerId = (opened.tab as TabJson).id;
    await openBlankPopup(service.socketPath, chat, {
      tab: openerId,
      expression: "(window.w = window.open('')) && 1",
      origins: [],
    });
    const before = crossRequests();
    await ok(service.socketPath, chat, "evaluate", {
      tab: openerId,
      expression: `(window.w.location.href = ${JSON.stringify(`${site.crossUrl}/second`)}) && 1`,
    });
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal(crossRequests(), before);
  });

  test("a failed takeover by a second viewer leaves the owner free to go to any site", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const approved = [site.url];
    await ok(own.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    const popup = await openBlankPopup(own.socketPath, chat, { expression: "window.open('') && 1", origins: approved });
    const owner = await ViewerClient.connect(own.socketPath, chat);
    const other = await ViewerClient.connect(own.socketPath, chat);
    owner.autoAck = true;
    other.autoAck = true;
    try {
      owner.send({ type: "selectTab", tab: popup.id });
      await owner.message("tabs", (m) => m.selected === popup.id);
      owner.send({ type: "takeControl" });
      await owner.message("control", (m) => m.controller === "you");
      other.send({ type: "selectTab", tab: popup.id });
      await other.message("tabs", (m) => m.selected === popup.id);
      other.send({ type: "takeControl" });
      await other.message("error");
      // The blank popup still has its opener's sites, so only a free owner loads another site.
      owner.send({ type: "navigate", url: `${site.crossUrl}/second` });
      await waitUntil(async () => {
        const tabs = (await ok(own.socketPath, chat, "status")).tabs as Array<TabJson>;
        return tabs.some((tab) => tab.id === popup.id && tab.url === `${site.crossUrl}/second`);
      });
    } finally {
      owner.close();
      other.close();
    }
  });

  test("a later guarded write cannot move a loaded popup of an earlier write to another site", async () => {
    const chat = newChat();
    const approved = [site.url];
    const crossHost = new URL(site.crossUrl).host;
    const crossRequests = () => site.requests.filter((request) => request.startsWith(`${crossHost}/`)).length;
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, origins: approved });
    await ok(service.socketPath, chat, "evaluate", { expression: "(window.w = window.open('/second')) && 1", origins: approved });
    await waitUntil(async () => {
      const { value } = await ok(service.socketPath, chat, "evaluate", {
        expression: "window.w.location.pathname === '/second' && window.w.document.readyState === 'complete'",
        origins: approved,
      });
      return value === true;
    });
    const before = crossRequests();
    const reply = await call(service.socketPath, chat, "evaluate", {
      origins: approved,
      expression: `(async () => {
        window.w.location.href = ${JSON.stringify(`${site.crossUrl}/second`)};
        await new Promise((resolve) => setTimeout(resolve, 1000));
        return 1;
      })()`,
    });
    assert.equal(errorCode(reply), "site_not_allowed");
    assert.equal(crossRequests(), before);
  });

  test("a guarded write of one chat does not check the pages of another chat", async () => {
    const approved = [site.url];
    const guarded = newChat();
    const other = newChat();
    await ok(service.socketPath, guarded, "open", { url: `${site.url}/second`, origins: approved });
    await ok(service.socketPath, other, "open", { url: `${site.url}/second` });
    const write = ok(service.socketPath, guarded, "evaluate", {
      origins: approved,
      expression: "new Promise((resolve) => setTimeout(() => resolve(1), 3000))",
    });
    await new Promise((resolve) => setTimeout(resolve, 300));
    const moved = await ok(service.socketPath, other, "navigate", { url: `${site.crossUrl}/second` });
    assert.equal((moved.tab as TabJson).url, `${site.crossUrl}/second`);
    await write;
  });

  /** A blank popup whose tab session gets no page context events, so its site check reads the page. */
  const openUntrackedBlankPopup = async (
    own: Service,
    hooks: Map<string, (params: unknown) => Promise<unknown>>,
    chat: string,
    expression: string,
  ) => {
    hooks.set("page:Runtime.enable", () => Promise.reject(new Error("injected failure")));
    const popup = await openBlankPopup(own.socketPath, chat, { expression });
    assert.ok(own.events.some(({ event }) => event === "runtime_enable_failed"));
    return popup;
  };

  /** Runs `run` once before the site check reads the page's origin. */
  const beforeSiteRead = (hooks: Map<string, (params: unknown) => Promise<unknown>>, run: () => Promise<unknown>) => {
    const hook = async (params: unknown) => {
      if ((params as { worldName?: string }).worldName === "onyx-site-check") await run();
      else hooks.set("page:Page.createIsolatedWorld", hook);
    };
    hooks.set("page:Page.createIsolatedWorld", hook);
  };

  test("a guarded write whose site lookup uses up its time does not act", async () => {
    const { own, hooks } = await startHookedService();
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/second` });
    const popup = await openUntrackedBlankPopup(
      own,
      hooks,
      chat,
      "(window.w = window.open('')) && w.eval(\"window.keys = 0; addEventListener('keydown', () => window.keys++)\") === undefined && 1",
    );
    beforeSiteRead(hooks, () => new Promise((resolve) => setTimeout(resolve, 800)));
    const reply = await call(own.socketPath, chat, "act", {
      tab: popup.id,
      action: "press",
      key: "a",
      origins: [site.url],
      timeoutMs: 300,
    });
    assert.equal(errorCode(reply), "timeout");
    await new Promise((resolve) => setTimeout(resolve, 1000));
    assert.equal((await ok(own.socketPath, chat, "evaluate", { tab: popup.id, expression: "window.keys" })).value, 0);
  });

  test("with origins, status shows no content of a document that the tab left during the site lookup", async () => {
    const { own, context, hooks } = await startHookedService();
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.crossUrl}/second` });
    const popup = await openUntrackedBlankPopup(
      own,
      hooks,
      chat,
      "(window.w = window.open('')) && (w.document.title = 'Secret') && 1",
    );
    // The blank popup acts as the opener's site, which is not approved. It loads an approved page
    // while the service looks up its site.
    beforeSiteRead(hooks, async () => {
      const page = context.pages().find((candidate) => candidate.url() === "about:blank");
      assert.ok(page);
      await page.goto(`${site.url}/second`);
    });
    const { tabs } = await ok(own.socketPath, chat, "status", { origins: [site.url] });
    const shown = (tabs as Array<TabJson>).find((tab) => tab.id === popup.id);
    assert.notEqual(shown?.title, "Secret");
    assert.equal(shown?.redacted, true);
    assert.match(shown?.redactedReason ?? "", /another document/);
  });

  test("a call that waits in the tab's queue is checked again after a takeover", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      const busy = ok(own.socketPath, chat, "evaluate", {
        expression: "new Promise((resolve) => setTimeout(() => resolve(1), 1500))",
      });
      // Checked before the takeover: no sign-in then, so the backend sent no origins.
      const read = call(own.socketPath, chat, "snapshot", {}, { raw: true });
      await new Promise((resolve) => setTimeout(resolve, 300));
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      assert.equal((await busy).value, 1);
      assert.equal(errorCode(await read), "site_not_allowed");
    } finally {
      viewer.close();
    }
  });

  test("an approved call acts only on the elements that its site check found", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    await takeOverOnce(own.socketPath, chat);
    const page = own.context.pages().at(-1)!;
    const origins = [site.url];
    const check = (params: Record<string, unknown>) => ok(own.socketPath, chat, "site", params);
    const act = async (params: Record<string, unknown>) =>
      errorCode(await call(own.socketPath, chat, "act", { origins, timeoutMs: 5_000, ...params }));
    const click = { action: "click", selector: "#btn" };

    const pressed = await check({ selector: "#btn" });
    assert.equal(await act({ ...click, binding: pressed.binding }), "ok");
    assert.equal(await act({ ...click, binding: "unknown" }), "stale_ref");

    // The check keeps the agent's refs, also those of other elements.
    const refs = (await ok(own.socketPath, chat, "snapshot", { origins })).text as string;
    const press = refFor(refs, 'button "Press me"');
    const byRef = await check({ ref: press });
    assert.equal(byRef.target, '- button "Press me"');
    assert.equal(await act({ action: "click", ref: press, binding: byRef.binding }), "ok");
    assert.equal(await act({ action: "type", ref: refFor(refs, "textbox"), text: "Ada" }), "ok");
    await ok(own.socketPath, chat, "waitFor", { text: "clicked 2", origins });

    // The page puts another button with the same name in its place.
    const swapped = await check({ selector: "#btn" });
    await page.evaluate(`(() => { const b = document.querySelector("#btn"); b.replaceWith(b.cloneNode(true)); })()`);
    assert.equal((await check({ selector: "#btn" })).target, swapped.target);
    assert.equal(await act({ ...click, binding: swapped.binding }), "stale_ref");

    // The same button gets another name.
    const renamed = await check({ selector: "#btn" });
    await page.evaluate(`document.querySelector("#btn").textContent = "Delete all"`);
    assert.equal(await act({ ...click, binding: renamed.binding }), "stale_ref");

    // An element that the check did not find, and that shows up later.
    const missing = await check({ selector: "#later" });
    assert.equal(missing.target, null);
    await page.evaluate(`document.body.insertAdjacentHTML("beforeend", '<button id="later">Later</button>')`);
    assert.equal(await act({ action: "click", selector: "#later", binding: missing.binding }), "stale_ref");

    // A drag is bound to the element that it drops onto too.
    await page.evaluate(`document.body.insertAdjacentHTML("beforeend",
      '<button id="from">From</button><div id="drops"><button>Drop here</button></div>')`);
    const text = (await ok(own.socketPath, chat, "snapshot", { origins })).text as string;
    const drag = { action: "drag", selector: "#from", targetRef: refFor(text, 'button "Drop here"') };
    const dragged = await check({ selector: drag.selector, targetRef: drag.targetRef });
    assert.deepEqual([dragged.target, dragged.dropTarget], ['- button "From"', '- button "Drop here"']);
    assert.equal(await act({ ...drag, binding: dragged.binding }), "ok");
    await page.evaluate(`document.querySelector("#drops button").textContent = "Drop elsewhere"`);
    assert.equal(await act({ ...drag, binding: dragged.binding }), "stale_ref");
  });

  test("an approved drag never presses or drops on an element that covers its own", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    await takeOverOnce(own.socketPath, chat);
    const page = own.context.pages().at(-1)!;
    const origins = [site.url];
    const drag = async (setup: string) => {
      await page.evaluate(`(() => {
        document.body.innerHTML = \`<div style="height: 1200px"></div>
          <div style="position: relative; width: 90px"><button id="from">From</button></div>
          <div style="position: relative; width: 90px; margin-top: 200px"><button id="to">To</button></div>
          <div style="height: 2000px"></div>\`;
        scrollTo(0, 1190);
        const events = (window.dragEvents = []);
        const cover = (id) => document.getElementById(id).insertAdjacentHTML("afterend",
          '<div class="cover" style="position: absolute; inset: 0"></div>');
        document.onmousedown = (event) => events.push("down " + event.target.id);
        document.onmouseup = (event) => events.push("up " + (event.target.id || event.target.className));
        ${setup}
      })()`);
      const text = (await ok(own.socketPath, chat, "snapshot", { origins })).text as string;
      const ends = { selector: "#from", targetRef: refFor(text, 'button "To"') };
      const { binding } = await ok(own.socketPath, chat, "site", ends);
      const params = { action: "drag", ...ends, binding, origins, timeoutMs: 1_500 };
      const code = errorCode(await call(own.socketPath, chat, "act", params));
      return [code, ...((await page.evaluate("window.dragEvents")) as Array<string>)];
    };

    assert.deepEqual(await drag(""), ["ok", "down from", "up to"]);
    // The drag scrolls the source out from under a fixed header.
    const header = `document.body.insertAdjacentHTML("beforeend",
      '<div class="cover" style="position: fixed; inset: 0 0 auto; height: 120px"></div>');`;
    assert.deepEqual(await drag(header), ["ok", "down from", "up to"]);
    // A preview that follows the pointer does not count as a cover.
    const preview = `document.addEventListener("mousedown", () => {
      document.querySelector("#from").insertAdjacentHTML("afterend",
        '<div class="preview" style="position: fixed; z-index: 1; width: 40px; height: 20px"></div>');
      document.addEventListener("mousemove", (event) => {
        const { style } = document.querySelector(".preview");
        style.left = event.clientX - 20 + "px";
        style.top = event.clientY - 10 + "px";
      });
    }, { once: true });`;
    assert.deepEqual(await drag(preview), ["ok", "down from", "up preview"]);
    // The preview starts beside a drop target that the page cannot scroll away from it.
    const near = `document.body.innerHTML = '<div><button id="from">From</button></div><div><button id="to">To</button></div>';
      for (const id of ["from", "to"])
        document.getElementById(id).style.cssText = "display: block; width: 80px; height: 12px; padding: 0; border: 0";`;
    assert.deepEqual(await drag(near + preview), ["ok", "down from", "up preview"]);
    // A handle that shows only while the pointer is on its row stays visible until the press.
    const handle = `document.body.insertAdjacentHTML("beforeend",
      "<style>div:not(:hover) > #from { visibility: hidden }</style>");`;
    await page.mouse.move(20, 14);
    assert.deepEqual(await drag(near + handle), ["ok", "down from", "up to"]);
    // The drop lands on the part in view when the center of the target is offscreen.
    const tall = `document.getElementById("to").style.height = "3000px";`;
    assert.deepEqual(await drag(near + tall), ["ok", "down from", "up to"]);
    assert.deepEqual(await drag(`cover("from");`), ["timeout"]);
    // The drop target is checked after the press: the drag releases outside the page.
    assert.deepEqual(await drag(`cover("to");`), ["timeout", "down from", "up "]);
    const late = await drag(`document.addEventListener("mousedown", () => cover("to"), { once: true });`);
    assert.deepEqual(late, ["timeout", "down from", "up "]);
  });

  test("an element label masks the values of its own frame, and a frozen page gives no label", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    await takeOverOnce(own.socketPath, chat);
    const page = own.context.pages().at(-1)!;
    // The secret is only in the frame, not in the main document.
    await page.evaluate(`new Promise((resolve) => {
      const frame = document.createElement("iframe");
      frame.onload = resolve;
      frame.srcdoc = '<input type="password" value="hunter22"><button>Send hunter22</button>';
      document.body.append(frame);
    })`);
    const text = (await ok(own.socketPath, chat, "snapshot", { origins: [site.url] })).text as string;
    const send = refFor(text, 'button "Send');
    assert.equal((await ok(own.socketPath, chat, "site", { ref: send })).target, '- button "Send ••••••••"');

    void page.evaluate(`(() => { const end = Date.now() + 8000; while (Date.now() < end) {} })()`).catch(() => {});
    const started = performance.now();
    assert.equal((await ok(own.socketPath, chat, "site", { selector: "#btn" })).target, null);
    assert.ok(performance.now() - started < 7_000);
  });

  test("back and forward check the history destination before the tab moves", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(own.socketPath, chat, "navigate", { url: `${site.crossUrl}/second` });
    await takeOverOnce(own.socketPath, chat);
    assert.deepEqual(await ok(own.socketPath, chat, "site", { history: "back" }), {
      signedIn: true,
      origin: site.url,
      page: { url: `${site.url}/form`, title: "Form page" },
    });
    const onlyCross = [site.crossUrl];
    assert.equal(
      errorCode(await call(own.socketPath, chat, "navigate", { history: "back", origins: onlyCross })),
      "site_not_allowed",
    );
    const status = await ok(own.socketPath, chat, "status", { origins: onlyCross });
    assert.equal((status.tabs as Array<TabJson>)[0]?.url, `${site.crossUrl}/second`);
    // A granted destination still works.
    const back = await ok(own.socketPath, chat, "navigate", { history: "back", origins: [site.url] });
    assert.equal((back.tab as TabJson).url, `${site.url}/form`);
  });

  test("a viewer that selects another tab while the marker is written does not get the tab it left", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const first = await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    const tabA = (first.tab as TabJson).id;
    const second = await ok(own.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
    const tabB = (second.tab as TabJson).id;
    // A FIFO holds the marker write until the test reads it.
    NodeChild.execFileSync("mkfifo", [own.signInMarker]);
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "selectTab", tab: tabA });
      await viewer.message("tabs", (m) => m.selected === tabA);
      viewer.messages.length = 0;
      viewer.send({ type: "takeControl" });
      viewer.send({ type: "selectTab", tab: tabB });
      await viewer.message("tabs", (m) => m.selected === tabB);
      await NodeFSP.readFile(own.signInMarker);
      await waitUntil(async () => (await ok(own.socketPath, chat, "site", {})).signedIn === true);
      const act = await call(own.socketPath, chat, "act", { tab: tabA, action: "click", selector: "#btn" });
      assert.equal(errorCode(act), "ok");
    } finally {
      viewer.close();
      // A reader that opens and closes releases a marker write that still waits, so the test can end.
      await NodeFSP.open(own.signInMarker, FSConstants.O_RDONLY | FSConstants.O_NONBLOCK)
        .then((handle) => handle.close())
        .catch(() => {});
    }
  });

  test("a new tab from the live view that cannot write the marker leaves no tab", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await NodeFSP.mkdir(own.signInMarker);
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "newTab" });
      await viewer.message("error");
      const status = await ok(own.socketPath, chat, "status");
      assert.deepEqual(status.tabs, []);
    } finally {
      viewer.close();
    }
  });

  test("a new tab from the live view also marks the profile as signed in", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "newTab" });
      await viewer.message("control", (m) => m.controller === "you");
    } finally {
      viewer.close();
    }
    await NodeFSP.access(own.signInMarker);
    assert.equal((await ok(own.socketPath, chat, "site", {})).signedIn, true);
  });

  test("a takeover that cannot write the sign-in marker fails, and the next one tries again", async () => {
    const own = await startService();
    cleanups.unshift(() => own.stop());
    const chat = newChat();
    await ok(own.socketPath, chat, "open", { url: `${site.url}/form` });
    // A folder in its place makes the write fail.
    await NodeFSP.mkdir(own.signInMarker);
    const viewer = await ViewerClient.connect(own.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      viewer.send({ type: "takeControl" });
      await viewer.message("error");
      assert.notEqual(viewer.messages.findLast((m) => m.type === "control")?.controller, "you");
      assert.equal((await ok(own.socketPath, chat, "site", {})).signedIn, false);

      await NodeFSP.rmdir(own.signInMarker);
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
    } finally {
      viewer.close();
    }
    assert.equal((await NodeFSP.stat(own.signInMarker)).isFile(), true);
    assert.equal((await ok(own.socketPath, chat, "site", {})).signedIn, true);
  });

  test("a takeover fails queued agent writes, but queued reads still run", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      const busy = ok(service.socketPath, chat, "evaluate", {
        expression: "new Promise((resolve) => setTimeout(() => resolve(1), 1500))",
      });
      const read = call(service.socketPath, chat, "snapshot");
      const write = call(service.socketPath, chat, "act", { action: "click", selector: "#btn" });
      await new Promise((resolve) => setTimeout(resolve, 300));
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      assert.equal((await busy).value, 1);
      const snap = await read;
      assert.ok(snap.ok, JSON.stringify(snap));
      assert.match(snap.result.text as string, /Press me/);
      const refused = await write;
      assert.equal(refused.ok, false);
      if (!refused.ok) {
        assert.equal(refused.error.code, "human_control");
        assert.equal(refused.error.message, HUMAN_CONTROL_MESSAGE);
      }
    } finally {
      viewer.close();
    }
  });

  test("viewers see the agent take over a tab and follow the agent's new tab", async () => {
    const chat = newChat();
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "newTab", url: `${site.url}/form` });
      const tabs = await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>).length === 1);
      const tabId = (tabs.tabs as Array<TabJson>)[0]!.id;
      await viewer.message("control", (m) => m.controller === "you");
      viewer.messages.length = 0;
      viewer.send({ type: "releaseControl" });
      await viewer.message("control", (m) => m.controller === "none");
      viewer.messages.length = 0;
      await ok(service.socketPath, chat, "evaluate", { tab: tabId, expression: "1" });
      await viewer.message("control", (m) => m.controller === "agent");
      await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>)[0]?.controller === "agent");
      const opened = await ok(service.socketPath, chat, "open", { newTab: true });
      const newId = (opened.tab as TabJson).id;
      await viewer.message("tabs", (m) => m.selected === newId);
    } finally {
      viewer.close();
    }
  });

  test("a disconnect releases control", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    try {
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
    } finally {
      viewer.close();
    }
    const deadline = Date.now() + 5_000;
    for (;;) {
      const reply = await call(service.socketPath, chat, "act", { action: "click", selector: "#btn" });
      if (reply.ok) break;
      assert.ok(Date.now() < deadline, "control was not released");
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  });

  test("two chats see only their own tabs", async () => {
    const chatA = newChat();
    const chatB = newChat();
    const opened = await ok(service.socketPath, chatA, "open", { url: `${site.url}/form` });
    const tabA = (opened.tab as TabJson).id;
    const statusB = await ok(service.socketPath, chatB, "status");
    assert.deepEqual(statusB.tabs, []);
    assert.equal(statusB.current, null);
    const cross = await call(service.socketPath, chatB, "snapshot", { tab: tabA });
    assert.equal(cross.ok, false);
    if (!cross.ok) assert.equal(cross.error.code, "tab_not_found");
    const viewer = await ViewerClient.connect(service.socketPath, chatB);
    try {
      const tabs = await viewer.message("tabs");
      assert.deepEqual(tabs.tabs, []);
      assert.equal(tabs.selected, null);
    } finally {
      viewer.close();
    }
  });

  test("viewer frames wait for acks", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/animated` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    try {
      const viewport = await viewer.message("viewport");
      assert.equal(viewport.width, 1280);
      assert.equal(viewport.height, 800);
      await viewer.waitFor(() => viewer.frames.length >= 1);
      const first = viewer.frames[0]!;
      assert.equal(first.readUInt16BE(0), 0xffd8);
      // Without an ack no other frame arrives on an animated page.
      await new Promise((resolve) => setTimeout(resolve, 700));
      assert.equal(viewer.frames.length, 1);
      viewer.send({ type: "ack" });
      await viewer.waitFor(() => viewer.frames.length >= 2);
      viewer.autoAck = true;
      viewer.send({ type: "ack" });
      const start = viewer.frames.length;
      await new Promise((resolve) => setTimeout(resolve, 2_000));
      const count = viewer.frames.length - start;
      assert.ok(count >= 3, `too few frames: ${count}`);
      // 100 ms ack pacing with three frames in Chromium's window caps near 30 fps.
      assert.ok(count <= 70, `ack pacing missing: ${count} frames in 2 s`);
    } finally {
      viewer.close();
    }
  });

  test("viewer input reaches the page and the agent cursor reaches the viewer", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const center = await boxOf(service.socketPath, chat, "#btn");
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("viewport");
      await ok(service.socketPath, chat, "act", { action: "click", selector: "#btn" });
      const move = await viewer.message("pointer", (m) => m.phase === "move");
      const click = await viewer.message("pointer", (m) => m.phase === "click");
      assert.equal(move.x, center.x);
      assert.equal(click.y, center.y);
      assert.ok((click.sequence as number) > (move.sequence as number));

      clickAt(viewer, center.x, center.y);
      await viewer.message("error");
      viewer.messages.length = 0;

      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      clickAt(viewer, center.x, center.y);
      await ok(service.socketPath, chat, "waitFor", { text: "clicked 2", timeoutMs: 5_000 });
      const status = await ok(service.socketPath, chat, "status");
      assert.equal((status.tabs as Array<TabJson>)[0]?.controller, "human");
    } finally {
      viewer.close();
    }
  });

  test("a title that the page sets later reaches the viewer", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/retitle` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>)[0]?.title === "After");
    } finally {
      viewer.close();
    }
  });

  test("viewer opens a tab, navigates and closes it", async () => {
    const chat = newChat();
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("tabs");
      viewer.send({ type: "newTab", url: `${site.url}/form` });
      const tabs = await viewer.message("tabs", (m) =>
        (m.tabs as Array<TabJson>).some((tab) => tab.title === "Form page"),
      );
      const tab = (tabs.tabs as Array<TabJson>)[0]!;
      assert.equal(tabs.selected, tab.id);
      await viewer.message("control", (m) => m.controller === "you");
      const second = await ViewerClient.connect(service.socketPath, chat);
      second.autoAck = true;
      try {
        await second.message("tabs", (m) => m.selected === tab.id);
        await second.message("control", (m) => m.controller === "another-viewer");
      } finally {
        second.close();
      }
      viewer.send({ type: "navigate", url: `${site.url}/second` });
      await viewer.message("tabs", (m) =>
        (m.tabs as Array<TabJson>).some((each) => each.title === "Second page"),
      );
      viewer.send({ type: "closeTab", tab: tab.id });
      await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>).length === 0 && m.selected === null);
    } finally {
      viewer.close();
    }
  });

  test("the file chooser goes to the controlling viewer", async () => {
    const chat = newChat();
    const [notes] = await stage(service.uploadsRoot, chat, { "notes.txt": "hello" });
    await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
    const center = await boxOf(service.socketPath, chat, "#file");
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      clickAt(viewer, center.x, center.y);
      const chooser = await viewer.message("fileChooser");
      assert.equal(chooser.multiple, false);
      // A refused answer names the picker, which stays open, so the viewer can pick again.
      viewer.send({ type: "fileChooser", id: chooser.id, paths: ["../escape.txt"] });
      const failed = await viewer.message("fileChooserFailed", (m) => m.id === chooser.id);
      assert.match(String(failed.message), /not a file that the sandbox staged/);
      viewer.send({ type: "fileChooser", id: chooser.id, paths: [notes] });
      await viewer.message("fileChooserClosed", (m) => m.id === chooser.id);
      await ok(service.socketPath, chat, "waitFor", { text: "picked notes.txt", timeoutMs: 5_000 });
    } finally {
      viewer.close();
    }
  });

  test("a file chooser answer sent before a release does not set files", async () => {
    const chat = newChat();
    const [notes] = await stage(service.uploadsRoot, chat, { "notes.txt": "hello" });
    await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
    const center = await boxOf(service.socketPath, chat, "#file");
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      clickAt(viewer, center.x, center.y);
      const chooser = await viewer.message("fileChooser");
      viewer.sendAll([
        { type: "fileChooser", id: chooser.id, paths: [notes] },
        { type: "releaseControl" },
      ]);
      await viewer.message("fileChooserFailed", (m) => m.id === chooser.id);
      const text = await ok(service.socketPath, chat, "evaluate", {
        expression: "document.getElementById('picked').textContent",
      });
      assert.notEqual(text.value, "picked notes.txt");

      // The refused answer kept the stage. The picker is still open, and the retake offers it
      // again: the same paths answer it.
      await NodeFSP.access(notes!);
      const seen = viewer.messages.length;
      const after = (m: unknown) => viewer.messages.indexOf(m as (typeof viewer.messages)[number]) >= seen;
      viewer.send({ type: "takeControl" });
      const again = await viewer.message("fileChooser", after);
      viewer.send({ type: "fileChooser", id: again.id, paths: [notes] });
      await viewer.message("fileChooserClosed", (m) => m.id === again.id && after(m));
      await ok(service.socketPath, chat, "waitFor", { text: "picked notes.txt", timeoutMs: 5_000 });
      assert.deepEqual(await NodeFSP.readdir(NodePath.join(service.uploadsRoot, chat)), []);
    } finally {
      viewer.close();
    }
  });

  test("a file chooser closes on a new document but stays on a history rewrite", async () => {
    const chat = newChat();
    const [notes] = await stage(service.uploadsRoot, chat, { "notes.txt": "hello" });
    await ok(service.socketPath, chat, "open", { url: `${site.url}/upload-rewrite` });
    const center = await boxOf(service.socketPath, chat, "#file");
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      clickAt(viewer, center.x, center.y);
      const first = await viewer.message("fileChooser");
      await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>)[0]?.url.endsWith("?rewritten") ?? false);
      assert.ok(!viewer.messages.some((m) => m.type === "fileChooserClosed" && m.id === first.id));
      viewer.send({ type: "fileChooser", id: first.id, paths: [notes] });
      await viewer.message("fileChooserClosed", (m) => m.id === first.id);
      await ok(service.socketPath, chat, "waitFor", { text: "picked notes.txt", timeoutMs: 5_000 });

      clickAt(viewer, center.x, center.y);
      const second = await viewer.message("fileChooser", (m) => m.id !== first.id);
      viewer.send({ type: "navigate", url: `${site.url}/upload-rewrite` });
      await viewer.message("fileChooserClosed", (m) => m.id === second.id);
    } finally {
      viewer.close();
    }
  });

  test("agent upload sets the files that the daemon staged, once", async () => {
    const chat = newChat();
    const paths = await stage(service.uploadsRoot, chat, { "data.csv": "a,b" });
    await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
    const result = await ok(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths });
    assert.equal(result.message, "Uploaded 1 file.");
    await ok(service.socketPath, chat, "waitFor", { text: "picked data.csv" });
    // The service deletes the stage folder when it takes the files.
    assert.deepEqual(await NodeFSP.readdir(NodePath.join(service.uploadsRoot, chat)), []);
    const again = await call(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths });
    assert.equal(again.ok ? "ok" : again.error.code, "invalid_argument");
  });

  // The reply of a timed-out call does not stop it, so a read that uses up the time starts no upload.
  test("an upload whose staged read uses up its time sets no files", async () => {
    const chat = newChat();
    const paths = await stage(service.uploadsRoot, chat, { "data.csv": "a,b" });
    await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
    const probe = await NodeFSP.open(paths[0]!, "r");
    const proto = Object.getPrototypeOf(probe) as { read: (...args: Array<unknown>) => Promise<unknown> };
    await probe.close();
    const read = proto.read;
    proto.read = async function (this: unknown, ...args: Array<unknown>) {
      await new Promise((resolve) => setTimeout(resolve, 800));
      return read.apply(this, args);
    };
    try {
      const reply = await call(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths, timeoutMs: 300 });
      assert.equal(reply.ok ? "ok" : reply.error.code, "timeout");
      await new Promise((resolve) => setTimeout(resolve, 1200));
    } finally {
      proto.read = read;
    }
    const files = await ok(service.socketPath, chat, "evaluate", { expression: "document.getElementById('file').files.length" });
    assert.equal(files.value, 0);
  });

  // Chrome gets the checked bytes, never the path: a link in its place later reaches nothing.
  test("an upload sends the bytes that it checked, within the size limit", async () => {
    const chat = newChat();
    const outside = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-outside-"));
    try {
      await NodeFSP.writeFile(NodePath.join(outside, "Cookies"), "secret");
      const paths = await stage(service.uploadsRoot, chat, { "data.csv": "a,b" });
      await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
      await ok(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths });
      await NodeFSP.mkdir(NodePath.dirname(paths[0]!), { recursive: true });
      await NodeFSP.symlink(NodePath.join(outside, "Cookies"), paths[0]!);
      const read = await ok(service.socketPath, chat, "evaluate", {
        expression:
          "(async () => { const f = document.getElementById('file').files[0]; return f.type + ' ' + await f.text().catch((e) => e.name); })()",
      });
      assert.equal(read.value, "text/csv a,b");

      const [big] = await stage(service.uploadsRoot, chat, { "big.bin": "" });
      await NodeFSP.truncate(big!, 50 * 1024 * 1024 + 1);
      const refused = await call(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths: [big] });
      assert.equal(refused.ok ? "ok" : refused.error.code, "invalid_argument");
    } finally {
      await NodeFSP.rm(outside, { recursive: true, force: true });
    }
  });

  test("a download lands in the chat's downloads folder", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/download-page` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("viewport");
      await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
      const first = await viewer.message("download");
      assert.equal(first.fileName, "report.txt");
      const saved = await NodeFSP.readFile(
        NodePath.join(service.sessionsRoot, chat, "downloads", "report.txt"),
        "utf8",
      );
      assert.equal(saved, "downloaded content");
      await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
      await viewer.message("download", (m) => m.fileName === "report (1).txt");
    } finally {
      viewer.close();
    }
  });

  test("a page cannot save more than the chat's download budget", async () => {
    const chat = newChat();
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await ok(service.socketPath, chat, "open", { url: `${site.url}/download-storm` });
      await viewer.waitFor(() => viewer.messages.filter((m) => m.type === "download").length >= 20);
      await new Promise((resolve) => setTimeout(resolve, 4_000));
      assert.equal(viewer.messages.filter((m) => m.type === "download").length, 20);
      const saved = await NodeFSP.readdir(NodePath.join(service.sessionsRoot, chat, "downloads"));
      assert.equal(saved.length, 20);
    } finally {
      viewer.close();
    }
  });

  test("the download budget counts the downloads that the chat already saved", async () => {
    const chat = newChat();
    const dir = NodePath.join(service.sessionsRoot, chat, "downloads");
    await NodeFSP.mkdir(dir, { recursive: true });
    for (let n = 0; n < 20; n += 1) await NodeFSP.writeFile(NodePath.join(dir, `saved-${n}.txt`), "x");
    await ok(service.socketPath, chat, "open", { url: `${site.url}/download-page` });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
    await waitUntil(() => service.events.some((e) => e.event === "download_refused" && e.chat === chat));
    assert.equal((await NodeFSP.readdir(dir)).length, 20);
  });

  // A failed save removes its file, so an empty file in the folder is a saved empty download.
  test("the download budget counts the empty downloads that the chat saved", async () => {
    const chat = newChat();
    const dir = NodePath.join(service.sessionsRoot, chat, "downloads");
    await NodeFSP.mkdir(dir, { recursive: true });
    for (let n = 0; n < 20; n += 1) await NodeFSP.writeFile(NodePath.join(dir, `saved-${n}.txt`), n % 2 ? "x" : "");
    await ok(service.socketPath, chat, "open", { url: `${site.url}/download-page` });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
    await waitUntil(() => service.events.some((e) => e.event === "download_refused" && e.chat === chat));
    assert.equal((await NodeFSP.readdir(dir)).length, 20);
  });

  test("a popup joins its opener's chat", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/popup` });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#pop" });
    const deadline = Date.now() + 5_000;
    let tabs: Array<TabJson> = [];
    while (Date.now() < deadline) {
      tabs = (await ok(service.socketPath, chat, "status")).tabs as Array<TabJson>;
      if (tabs.length === 2) break;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.equal(tabs.length, 2);
    assert.ok(tabs[1]?.url.endsWith("/second"));
    const otherChat = await ok(service.socketPath, newChat(), "status");
    assert.deepEqual(otherChat.tabs, []);
  });

  test("keys that open a dialog return at once and leave the dialog pending", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/key-alert` });
    for (const params of [
      { action: "press", key: "a" },
      { action: "type", text: "abc" },
    ]) {
      const started = Date.now();
      await ok(service.socketPath, chat, "act", { ...params, timeoutMs: 5_000 });
      assert.ok(Date.now() - started < 3_000, `${params.action} waited for the dialog`);
      const status = await ok(service.socketPath, chat, "status");
      assert.deepEqual((status.tabs as Array<{ dialog: unknown }>)[0]?.dialog, {
        type: "alert",
        message: "key",
        origin: site.url,
      });
      await ok(service.socketPath, chat, "dialog", { accept: true });
    }
  });

  test("dialogs block agent writes until answered", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    await ok(service.socketPath, chat, "act", {
      action: "click",
      selector: "#btn",
    });
    void call(service.socketPath, chat, "evaluate", { expression: "setTimeout(() => alert('hi'), 0); 1" });
    const deadline = Date.now() + 5_000;
    let dialog: unknown = null;
    while (Date.now() < deadline && dialog === null) {
      const status = await ok(service.socketPath, chat, "status");
      dialog = (status.tabs as Array<{ dialog: unknown }>)[0]?.dialog ?? null;
      if (dialog === null) await new Promise((resolve) => setTimeout(resolve, 50));
    }
    assert.deepEqual(dialog, { type: "alert", message: "hi", origin: site.url });
    const blocked = await call(service.socketPath, chat, "act", { action: "click", selector: "#btn" });
    assert.equal(blocked.ok, false);
    if (!blocked.ok) assert.equal(blocked.error.code, "dialog_pending");
    await ok(service.socketPath, chat, "dialog", { accept: true });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#btn" });
  });

  test("a viewer that leaves while its new tab opens holds no control", async () => {
    const chat = newChat();
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    try {
      await viewer.message("tabs");
      viewer.send({ type: "newTab" });
      await new Promise((resolve) => setTimeout(resolve, 5));
    } finally {
      viewer.close();
    }
    let tabs: Array<TabJson> = [];
    const deadline = Date.now() + 5_000;
    while (Date.now() < deadline && tabs.length === 0) {
      tabs = (await ok(service.socketPath, chat, "status")).tabs as Array<TabJson>;
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    assert.equal(tabs.length, 1);
    assert.equal(tabs[0]?.controller, "none");
    await ok(service.socketPath, chat, "evaluate", { tab: tabs[0]?.id, expression: "1" });
  });

  test("a dialog that a viewer navigation dismisses stops blocking the agent", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/alert` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("tabs", (m) => (m.tabs as Array<{ dialog: unknown }>)[0]?.dialog !== null);
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      viewer.send({ type: "navigate", url: `${site.url}/second` });
      await viewer.message("tabs", (m) => {
        const tab = (m.tabs as Array<TabJson & { dialog: unknown }>)[0];
        return tab?.title === "Second page" && tab.dialog === null;
      });
      viewer.send({ type: "releaseControl" });
      await viewer.message("control", (m) => m.controller === "agent");
      await ok(service.socketPath, chat, "evaluate", { expression: "1" });
    } finally {
      viewer.close();
    }
  });

  test("a crashed tab closes so the agent can open another", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second?crash` });
    const page = service.context.pages().find((each) => each.url().endsWith("?crash"))!;
    const session = await service.context.newCDPSession(page);
    void session.send("Page.crash").catch(() => {});
    try {
      const deadline = Date.now() + 5_000;
      let status = await ok(service.socketPath, chat, "status");
      while (Date.now() < deadline && (status.tabs as Array<TabJson>).length > 0) {
        await new Promise((resolve) => setTimeout(resolve, 100));
        status = await ok(service.socketPath, chat, "status");
      }
      assert.deepEqual(status, { tabs: [], current: null });
      await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    } finally {
      await session.detach().catch(() => {});
    }
  });

  test("a download with a long unicode name is saved", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("viewport");
      const reply = await call(service.socketPath, chat, "navigate", { url: `${site.url}/long-name` });
      assert.equal(reply.ok, false);
      // The budget can refuse the save, so the reply does not promise one.
      if (!reply.ok) assert.match(reply.error.message, /started a download instead of a page; a saved download appears in the chat.s downloads\/ folder/);
      const saved = await viewer.message("download");
      const name = saved.fileName as string;
      assert.ok(name.endsWith(".txt"), name);
      assert.ok(Buffer.byteLength(name) <= 255, name);
      const content = await NodeFSP.readFile(NodePath.join(service.sessionsRoot, chat, "downloads", name), "utf8");
      assert.equal(content, "long");
    } finally {
      viewer.close();
    }
  });

  test("a page with a huge title cannot cut the browser connection", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    // Over Playwright's CDP message limit, if the title came back whole.
    await ok(service.socketPath, chat, "evaluate", { expression: "document.title = 'x'.repeat(3e8); 1" });
    // A status read gives up after 250 ms, and this page is slow to answer.
    const deadline = Date.now() + 10_000;
    let title = "";
    while (title.length !== 512 && Date.now() < deadline) {
      title = ((await ok(service.socketPath, chat, "status")).tabs as Array<TabJson>)[0]?.title ?? "";
    }
    assert.equal(title.length, 512);
    const snap = await ok(service.socketPath, chat, "snapshot");
    assert.match(snap.text as string, /^Title: x{512}\n/);
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
  });

  test("a viewer navigation that fails sends the viewer an error", async () => {
    const chat = newChat();
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "newTab", url: `${site.url}/second` });
      await viewer.message("control", (m) => m.controller === "you");
      await viewer.message("tabs", (m) => (m.tabs as Array<TabJson>)[0]?.title === "Second page");
      viewer.send({ type: "navigate", url: "http://127.0.0.1:1/" });
      const error = await viewer.message("error");
      assert.match(error.message as string, /^Navigation to http:\/\/127\.0\.0\.1:1\/ failed: ERR_/);
    } finally {
      viewer.close();
    }
  });

  test("an agent upload by selector closes the pending file chooser", async () => {
    const chat = newChat();
    const a = await stage(service.uploadsRoot, chat, { "a.csv": "a" });
    const b = await stage(service.uploadsRoot, chat, { "b.csv": "b" });
    await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
    const center = await boxOf(service.socketPath, chat, "#file");
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      clickAt(viewer, center.x, center.y);
      const chooser = await viewer.message("fileChooser");
      viewer.send({ type: "releaseControl" });
      await viewer.message("control", (m) => m.controller === "agent");
      await ok(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths: a });
      await viewer.message("fileChooserClosed", (m) => m.id === chooser.id);
      const untargeted = await call(service.socketPath, chat, "act", { action: "upload", paths: b });
      assert.equal(untargeted.ok, false);
      await ok(service.socketPath, chat, "waitFor", { text: "picked a.csv" });
    } finally {
      viewer.close();
    }
  });

  // The browser never opens a chat file, and a link never takes an upload out of the chat's stages.
  test("an upload takes only regular files that the daemon staged for the chat", async () => {
    const chat = newChat();
    const dir = NodePath.join(service.sessionsRoot, chat);
    const outside = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-outside-"));
    try {
      await NodeFSP.writeFile(NodePath.join(outside, "secret.txt"), "secret");
      await NodeFSP.mkdir(dir, { recursive: true });
      await NodeFSP.writeFile(NodePath.join(dir, "data.csv"), "a,b");
      await ok(service.socketPath, chat, "open", { url: `${site.url}/upload` });
      // A refused file removes its stage, so each case gets a new one.
      const newStage = async () => {
        const stageDir = NodePath.join(service.uploadsRoot, chat, NodeCrypto.randomUUID());
        await NodeFSP.mkdir(stageDir, { recursive: true });
        return stageDir;
      };
      const linkStage = await newStage();
      await NodeFSP.symlink(NodePath.join(outside, "secret.txt"), NodePath.join(linkStage, "link.txt"));
      const dirLinkStage = await newStage();
      await NodeFSP.symlink(outside, NodePath.join(dirLinkStage, "out"));
      const [otherChat] = await stage(service.uploadsRoot, newChat(), { "other.csv": "c" });
      for (const [path, message] of [
        ["data.csv", /not a file that the sandbox staged/],
        [NodePath.join(dir, "data.csv"), /not a file that the sandbox staged/],
        [NodePath.join(linkStage, "link.txt"), /not a file that the sandbox staged/],
        [NodePath.join(dirLinkStage, "out", "secret.txt"), /not a file that the sandbox staged/],
        [otherChat!, /staged for another chat/],
      ] as const) {
        const reply = await call(service.socketPath, chat, "act", { action: "upload", selector: "#file", paths: [path] });
        assert.equal(reply.ok ? "ok" : reply.error.code, "invalid_argument", path);
        assert.match(reply.ok ? "" : reply.error.message, message, path);
      }
      assert.deepEqual(await NodeFSP.readdir(outside), ["secret.txt"]);
      assert.equal(await NodeFSP.readFile(otherChat!, "utf8"), "c");
    } finally {
      await NodeFSP.rm(outside, { recursive: true, force: true });
    }
  });

  test("a download that passes the budget stops while it downloads", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("viewport");
      const stopped = site.bigDownloadsStopped;
      await call(service.socketPath, chat, "navigate", { url: `${site.url}/big-download` });
      await viewer.waitFor(() => site.bigDownloadsStopped > stopped, 30_000);
      const saved = await NodeFSP.readdir(NodePath.join(service.sessionsRoot, chat, "downloads")).catch(() => []);
      assert.deepEqual(saved, []);
      assert.ok(!viewer.messages.some((m) => m.type === "download"));
    } finally {
      viewer.close();
    }
  });

  test("downloads that run at the same time share the budget", async () => {
    const chat = newChat();
    const stopped = site.bigDownloadsStopped;
    await Promise.all(
      [1, 2].map((n) =>
        call(service.socketPath, chat, "open", {
          url: `${site.url}/big-download?chunkMiB=4&chunks=50&n=${n}`,
          newTab: true,
        }),
      ),
    );
    await waitUntil(() => site.bigDownloadsStopped > stopped, 30_000);
    assert.ok(site.bigDownloadsPeak >= 2, "the downloads did not overlap");
    const dir = NodePath.join(service.sessionsRoot, chat, "downloads");
    const size = async (name: string) => (await NodeFSP.stat(NodePath.join(dir, name))).size;
    const saved = async () => await NodeFSP.readdir(dir).catch((): Array<string> => []);
    await waitUntil(async () => {
      const names = await saved();
      return names.length === 1 && (await size(names[0]!)) === 200 * 1024 * 1024;
    }, 30_000);
    assert.equal((await saved()).length, 1);
  });

  test("a download that starts in a popup counts against the chat budget", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/popup-download` });
    const stopped = site.bigDownloadsStopped;
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#pop" });
    await waitUntil(() => site.bigDownloadsStopped > stopped, 30_000);
    assert.ok(service.events.some((each) => each.event === "download_too_large" && each.chat === chat));
    const saved = await NodeFSP.readdir(NodePath.join(service.sessionsRoot, chat, "downloads")).catch(() => []);
    assert.deepEqual(saved, []);
  });

  test("select by label picks that option when two options share a value", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<select id="s"><option value="delivery">Standard</option><option value="delivery">Express</option></select>'; 1`,
    });
    await ok(service.socketPath, chat, "act", { action: "select", selector: "#s", values: ["Express"] });
    const index = await ok(service.socketPath, chat, "evaluate", { expression: "document.getElementById('s').selectedIndex" });
    assert.equal(index.value, 1);
  });

  test("a reply over the frame limit becomes an error the agent can read", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<select id="s"><option>None</option><option>Big</option></select>'; document.querySelectorAll('option')[1].value = 'x'.repeat(${MAX_FRAME_LENGTH}); 1`,
    });
    const reply = await call(service.socketPath, chat, "act", { action: "select", selector: "#s", values: ["Big"] });
    assert.equal(reply.ok, false);
    if (!reply.ok) {
      assert.equal(reply.error.code, "failed");
      assert.equal(reply.error.message, "The browser finished, but its reply was too large to return.");
    }
  });

  test("select by label waits for an option the page adds later", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<select id="s"><option value="standard">Standard</option></select>'; setTimeout(() => document.getElementById('s').add(new Option('Express', 'delivery')), 300); 1`,
    });
    await ok(service.socketPath, chat, "act", { action: "select", selector: "#s", values: ["Express"], timeoutMs: 5_000 });
    const value = await ok(service.socketPath, chat, "evaluate", { expression: "document.getElementById('s').value" });
    assert.equal(value.value, "delivery");
  });

  test("type with clear through a label types into its field", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<label for="a">Name</label><input id="a" value="old">'; 1`,
    });
    await ok(service.socketPath, chat, "act", { action: "type", selector: "label", text: "new", clear: true });
    const value = await ok(service.socketPath, chat, "evaluate", { expression: "document.getElementById('a').value" });
    assert.equal(value.value, "new");
  });

  test("status hides a password that the page puts in its title", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<input id="p" type="password" value="hunter22">'; document.title = 'Login hunter22'; 1`,
    });
    const status = await ok(service.socketPath, chat, "status");
    assert.equal((status.tabs as Array<TabJson>)[0]?.title, "Login ••••••••");
    const snap = await ok(service.socketPath, chat, "snapshot");
    assert.equal((snap.tab as TabJson).title, "Login ••••••••");
    assert.doesNotMatch(JSON.stringify(snap), /hunter22/);
    await ok(service.socketPath, chat, "evaluate", { expression: `document.title = "x".repeat(508) + "hunter22"; 1` });
    const cut = await ok(service.socketPath, chat, "status");
    assert.doesNotMatch((cut.tabs as Array<TabJson>)[0]?.title ?? "", /hunt$/);
  });

  test("a write refused by human control does not change the current tab", async () => {
    const chat = newChat();
    const first = await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const tabA = (first.tab as TabJson).id;
    const second = await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
    const tabB = (second.tab as TabJson).id;
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    try {
      viewer.send({ type: "selectTab", tab: tabA });
      await viewer.message("tabs", (m) => m.selected === tabA);
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      const refused = await call(service.socketPath, chat, "act", { tab: tabA, action: "click", selector: "#btn" });
      assert.equal(refused.ok, false);
      if (!refused.ok) assert.equal(refused.error.code, "human_control");
      const status = await ok(service.socketPath, chat, "status");
      assert.equal(status.current, tabB);
    } finally {
      viewer.close();
    }
  });

  test("an observation does not take back the current tab from a later call", async () => {
    const chat = newChat();
    const first = await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const tabA = (first.tab as TabJson).id;
    const second = await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
    const tabB = (second.tab as TabJson).id;
    const observed = ok(service.socketPath, chat, "act", {
      tab: tabA, action: "click", selector: "#btn", waitForText: "never present", timeoutMs: 1500,
    });
    await waitUntil(async () => (await ok(service.socketPath, chat, "status")).current === tabA);
    await ok(service.socketPath, chat, "evaluate", { tab: tabB, expression: "1" });
    const clicked = await observed;
    assert.equal(clicked.actionCompleted, true);
    assert.notEqual(clicked.observationStatus, "unavailable");
    const status = await ok(service.socketPath, chat, "status");
    assert.equal(status.current, tabB);
  });

  test("a viewer that switches tabs gives up control of the old tab", async () => {
    const chat = newChat();
    const first = await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const tabA = (first.tab as TabJson).id;
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    try {
      await viewer.message("tabs", (m) => m.selected === tabA);
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      const second = await ok(service.socketPath, chat, "open", { url: `${site.url}/second`, newTab: true });
      const tabB = (second.tab as TabJson).id;
      viewer.send({ type: "selectTab", tab: tabB });
      await viewer.message("tabs", (m) => m.selected === tabB);
      await ok(service.socketPath, chat, "act", { tab: tabA, action: "click", selector: "#btn" });
    } finally {
      viewer.close();
    }
  });

  test("type with clear types into the field when the page moves focus on clear", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    await ok(service.socketPath, chat, "evaluate", {
      expression: `document.body.innerHTML = '<input id="a" value="old"><input id="b">'; document.getElementById('a').addEventListener('input', (e) => { if (e.target.value === '') document.getElementById('b').focus(); }); 1`,
    });
    await ok(service.socketPath, chat, "act", { action: "type", selector: "#a", text: "new", clear: true });
    const values = await ok(service.socketPath, chat, "evaluate", {
      expression: "[document.getElementById('a').value, document.getElementById('b').value]",
    });
    assert.deepEqual(values.value, ["new", ""]);
  });

  test("time spent queued counts against an evaluation's timeout", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/second` });
    const busy = ok(service.socketPath, chat, "evaluate", {
      expression: "new Promise((resolve) => setTimeout(() => resolve(1), 1500))",
    });
    await new Promise((resolve) => setTimeout(resolve, 200));
    const queued = await call(service.socketPath, chat, "evaluate", {
      expression: "new Promise((resolve) => setTimeout(() => resolve(2), 1000))",
      timeoutMs: 2_000,
    });
    assert.equal((await busy).value, 1);
    assert.equal(queued.ok, false);
    if (!queued.ok) assert.equal(queued.error.code, "timeout");
  });

  test("a queued read runs after a viewer takes and releases control", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/form` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("control", (m) => m.controller === "agent");
      const busy = ok(service.socketPath, chat, "evaluate", {
        expression: "new Promise((resolve) => setTimeout(() => resolve(1), 1500))",
      });
      await new Promise((resolve) => setTimeout(resolve, 200));
      const read = call(service.socketPath, chat, "snapshot");
      await new Promise((resolve) => setTimeout(resolve, 200));
      viewer.send({ type: "takeControl" });
      await viewer.message("control", (m) => m.controller === "you");
      viewer.messages.length = 0;
      viewer.send({ type: "releaseControl" });
      await viewer.message("control", (m) => m.controller !== "you");
      assert.equal((await busy).value, 1);
      const snap = await read;
      assert.ok(snap.ok, JSON.stringify(snap));
    } finally {
      viewer.close();
    }
  });

  test("a download that does not save gives its slot back", async () => {
    const chat = newChat();
    const dir = NodePath.join(service.sessionsRoot, chat, "downloads");
    await NodeFSP.mkdir(dir, { recursive: true });
    for (let n = 0; n < 19; n += 1) await NodeFSP.writeFile(NodePath.join(dir, `saved-${n}.txt`), "x");
    await ok(service.socketPath, chat, "open", { url: `${site.url}/download-page` });
    const stopped = site.bigDownloadsStopped;
    await ok(service.socketPath, chat, "evaluate", { expression: "document.getElementById('dl').href = '/big-download'; 1" });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
    await waitUntil(() => site.bigDownloadsStopped > stopped, 30_000);
    await ok(service.socketPath, chat, "evaluate", { expression: "document.getElementById('dl').href = '/file.txt'; 1" });
    await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
    await waitUntil(async () => (await NodeFSP.readdir(dir)).includes("report.txt"));
  });

  test("a downloads folder that links outside the chat gets no file", async () => {
    const chat = newChat();
    const outside = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-outside-"));
    try {
      await NodeFSP.mkdir(NodePath.join(service.sessionsRoot, chat), { recursive: true });
      await NodeFSP.symlink(outside, NodePath.join(service.sessionsRoot, chat, "downloads"));
      await ok(service.socketPath, chat, "open", { url: `${site.url}/download-page` });
      await ok(service.socketPath, chat, "act", { action: "click", selector: "#dl" });
      await waitUntil(() => service.events.some((e) => e.event === "download_failed" && e.chat === chat));
      assert.deepEqual(await NodeFSP.readdir(outside), []);
    } finally {
      await NodeFSP.rm(outside, { recursive: true, force: true });
    }
  });

  test("dialogs and file choosers report the origin of the frame that opened them", async () => {
    const chat = newChat();
    await ok(service.socketPath, chat, "open", { url: `${site.url}/cross-frame?inner=frame-alert` });
    const viewer = await ViewerClient.connect(service.socketPath, chat);
    viewer.autoAck = true;
    try {
      await viewer.message("tabs", (m) => {
        const dialog = (m.tabs as Array<{ dialog: { origin: unknown } | null }>)[0]?.dialog;
        return dialog?.origin === site.crossUrl;
      });
      const status = await ok(service.socketPath, chat, "status");
      assert.deepEqual((status.tabs as Array<{ dialog: unknown }>)[0]?.dialog, {
        type: "alert",
        message: "from frame",
        origin: site.crossUrl,
      });
      await ok(service.socketPath, chat, "dialog", { accept: true });

      await ok(service.socketPath, chat, "navigate", { url: `${site.url}/cross-frame?inner=frame-upload` });
      await ok(service.socketPath, chat, "act", {
        action: "click",
        selector: "iframe >> internal:control=enter-frame >> #file",
      });
      viewer.send({ type: "takeControl" });
      const chooser = await viewer.message("fileChooser");
      assert.equal(chooser.origin, site.crossUrl);
    } finally {
      viewer.close();
    }
  });

  test("bad requests get invalid_argument", async () => {
    const chat = newChat();
    const bad = await call(service.socketPath, chat, "open", { url: "javascript:alert(1)" });
    assert.equal(bad.ok, false);
    if (!bad.ok) assert.equal(bad.error.code, "invalid_argument");
    const unknown = await call(service.socketPath, chat, "fly");
    assert.equal(unknown.ok, false);
    const badChat = await call(service.socketPath, "NOT-A-UUID", "status");
    assert.equal(badChat.ok, false);
    if (!badChat.ok) assert.equal(badChat.error.code, "invalid_argument");
  });
});

describe("browser service restart", () => {
  test("start closes pages and downloads left by an earlier service", async () => {
    const dir = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "onyx-browser-restart-"));
    const context = await launchTestContext(dir);
    let service: Service | null = null;
    try {
      await context.newPage();
      await context.newPage();
      const stale = NodePath.join(dir, "downloads", "partial");
      await NodeFSP.mkdir(NodePath.dirname(stale), { recursive: true });
      await NodeFSP.writeFile(stale, "x");
      service = await startService({ dir, context });
      await waitUntil(() => context.pages().length === 0);
      assert.deepEqual(await NodeFSP.readdir(NodePath.dirname(stale)), []);
    } finally {
      if (service) await service.stop();
      else {
        await context.close();
        await NodeFSP.rm(dir, { recursive: true, force: true });
      }
    }
  });
});
