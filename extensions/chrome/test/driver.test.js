import assert from "node:assert/strict";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { call, forgetTab, handleEvent, isHumanControlled } from "../src/browser/driver.js";

for (const clockShift of [0, 30_000, -30_000]) {
  test(`delayed agent input and user takeover with a ${clockShift} ms wall-clock shift`, async (t) => {
    t.mock.timers.enable({ apis: ["Date", "setInterval"], now: 100_000 });
    const origin = 100_000;
    t.mock.getter(performance, "timeOrigin", () => origin - 1_000);
    let elapsed = 0;
    t.mock.method(performance, "now", () => 1_000 + elapsed);
    const advance = (ms) => {
      elapsed += ms;
      t.mock.timers.tick(ms);
    };
    const tabId = 1;
    const url = "https://example.com";
    const listeners = {};
    const world = {
      performance: { timeOrigin: performance.timeOrigin + 1_000 },
      addEventListener(type, listener) {
        listeners[type] = listener;
      },
      __onyxHumanInput: (payload) =>
        handleEvent({ tabId }, "Runtime.bindingCalled", { name: "__onyxHumanInput", payload }),
    };
    globalThis.chrome = {
      tabs: { get: async () => ({ id: tabId, url }) },
      debugger: {
        attach: async () => {},
        async sendCommand(_, method, params) {
          if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
          if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
          if (method === "Page.addScriptToEvaluateOnNewDocument") runInNewContext(params.source, world);
          if (method === "Input.dispatchKeyEvent" && params.type === "keyDown") {
            advance(1700);
            listeners.keydown({ isTrusted: true, timeStamp: 0 });
          }
          return { result: {} };
        },
      },
    };
    t.after(() => {
      forgetTab(tabId);
      delete globalThis.chrome;
    });
    t.mock.timers.setTime(Date.now() + clockShift);
    const grant = { current: tabId, origins: [url], expires_at: 300 };
    await call(grant, "act", { action: "press", key: "Enter" }, { setCurrent: async () => {} });
    assert.equal(isHumanControlled(tabId), false);
    advance(500);
    listeners.pointerdown({ isTrusted: true, timeStamp: 2200 });
    assert.equal(isHumanControlled(tabId), true);
    t.mock.timers.setTime(Date.now() + 30_000);
    assert.equal(isHumanControlled(tabId), true);
    advance(2999);
    assert.equal(isHumanControlled(tabId), true);
    advance(1);
    assert.equal(isHumanControlled(tabId), false);
  });
}

test("Page.domContentEventFired restores the glow while active", async (t) => {
  t.mock.timers.enable({ apis: ["Date", "setInterval"], now: 100_000 });
  const tabId = 2;
  const url = "https://example.com";
  let glowCalls = 0;
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Runtime.callFunctionOn" && params.arguments?.[0]?.value === "glow") {
          glowCalls += 1;
        }
        return { result: {} };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, origins: [url], expires_at: 300 };
  await call(grant, "act", { action: "press", key: "Enter" }, { setCurrent: async () => {} });
  const before = glowCalls;
  handleEvent({ tabId }, "Page.domContentEventFired", {});
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(glowCalls, before + 1);
});

test("open observes the newly granted tab and withholds a snapshot after a site change", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval"] });
  const tabId = 3;
  const url = "https://example.com";
  let currentUrl = url;
  let leaveDuringRead = false;
  const watches = [];
  globalThis.chrome = {
    tabs: {
      create: async () => ({ id: tabId }),
      get: async () => ({ id: tabId, url: currentUrl, status: "complete" }),
    },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes("MutationObserver"))
          return { result: { objectId: "change" } };
        if (method === "Runtime.callFunctionOn" && params.objectId === "change") watches.push(params.arguments[0].value);
        if (method === "Runtime.releaseObject" && params.objectId === "change") watches.push("released");
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree") {
          if (leaveDuringRead) currentUrl = "https://other.example.com";
          return { nodes: [{ nodeId: "1", role: { value: "button" }, name: { value: "Save" }, backendDOMNodeId: 1 }] };
        }
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: null, tabs: [], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const hooks = {
    newTabOptions: async () => ({ active: true }),
    addTab: async (id) => assert.equal(id, tabId),
    setCurrent: async (id) => assert.equal(id, tabId),
  };
  const opened = await call(grant, "open", { url, observe: true }, hooks);
  assert.match(opened.text, /button "Save" \[ref=/);
  const target = { ...grant, current: tabId, tabs: [tabId] };
  const observed = await call(target, "act", { action: "press", key: "Enter", observe: true }, hooks);
  assert.match(observed.text, /button "Save"/);
  assert.deepEqual(watches, [900, "released"]);
  leaveDuringRead = true;
  const acted = await call(
    { ...grant, current: tabId, tabs: [tabId] },
    "act",
    { action: "press", key: "Enter", waitForText: "Saved" },
    hooks
  );
  assert.deepEqual(watches, [900, "released"]);
  assert.equal(acted.text, undefined);
  assert.match(acted.observationError, /completed/);
});

test("a text wait that expires still returns the page after the action", async (t) => {
  const tabId = 4;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Receipt"'))
          return { result: { value: false } };
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "alert" }, name: { value: "Check the address" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const hooks = { setCurrent: async () => {} };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Enter", waitForText: "Receipt", timeoutMs: 1500 },
    hooks
  );
  assert.equal(acted.observationStatus, "condition_timeout");
  assert.equal(acted.expectedTextFound, false);
  assert.match(acted.text, /alert "Check the address"/);
});

test("an observation that never answers keeps the completed action", async (t) => {
  const tabId = 5;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Accessibility.getFullAXTree") return new Promise(() => {});
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  // The relay passes its own deadline and ends the command there.
  const relayDeadline = Date.now() + 1500;
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Enter", observe: true },
    { setCurrent: async () => {} },
    relayDeadline
  );
  assert.ok(Date.now() < relayDeadline, "the result came after the relay deadline");
  assert.equal(acted.text, undefined);
  assert.match(acted.observationError, /completed/);
});

test("a text wait that never answers keeps the completed action", async (t) => {
  const tabId = 6;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Receipt"')) return new Promise(() => {});
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const relayDeadline = Date.now() + 1500;
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Enter", waitForText: "Receipt" },
    { setCurrent: async () => {} },
    relayDeadline
  );
  assert.ok(Date.now() < relayDeadline, "the result came after the relay deadline");
  assert.match(acted.observationError, /completed/);
});

test("an observed action that closes its tab keeps the completed action", async (t) => {
  const tabId = 7;
  const url = "https://example.com";
  let closed = false;
  globalThis.chrome = {
    tabs: {
      get: async () => {
        if (closed) throw new Error(`No tab with id: ${tabId}.`);
        return { id: tabId, url, status: "complete" };
      },
    },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Input.dispatchKeyEvent" && params.type === "keyUp") closed = true;
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(grant, "act", { action: "press", key: "Enter", observe: true }, { setCurrent: async () => {} });
  assert.equal(closed, true);
  assert.equal(acted.tab, undefined);
  assert.match(acted.observationError, /completed/);
});

test("a text wait finds the text in a shared child frame", async (t) => {
  const tabId = 8;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Receipt 123"'))
          return { result: { value: params.contextId === 2 } };
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree")
          return {
            frameTree: {
              frame: { id: "main", url },
              childFrames: [{ frame: { id: "child", parentId: "main", url: "about:srcdoc" } }],
            },
          };
        if (method === "Page.createIsolatedWorld") return { executionContextId: params.frameId === "child" ? 2 : 1 };
        if (method === "Accessibility.getFullAXTree") return { nodes: [] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Enter", waitForText: "Receipt 123", timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.equal(acted.observationStatus, "observed");
  assert.equal(acted.expectedTextFound, true);
  assert.equal(acted.actionCompleted, true);
  assert.equal(acted.observationError, undefined);
});

test("an observed action selects its tab once and its observation selects none", async (t) => {
  const tabId = 9;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression === "document.readyState")
          return { result: { value: "complete" } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "button" }, name: { value: "Save" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const selected = [];
  const hooks = { setCurrent: async (id) => selected.push(id) };
  const acted = await call(grant, "act", { action: "press", key: "Enter", waitForText: "Save" }, hooks);
  assert.match(acted.text, /button "Save"/);
  assert.deepEqual(selected, [tabId]);
});

test("a child frame that does not answer does not hold a text wait past its time", async (t) => {
  const tabId = 10;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Receipt"'))
          return params.contextId === 2 ? new Promise(() => {}) : { result: { value: false } };
        if (method === "Page.getFrameTree")
          return {
            frameTree: {
              frame: { id: "main", url },
              childFrames: [{ frame: { id: "child", parentId: "main", url: "about:srcdoc" } }],
            },
          };
        if (method === "Page.createIsolatedWorld") return { executionContextId: params.frameId === "child" ? 2 : 1 };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const started = Date.now();
  await assert.rejects(
    call(grant, "waitFor", { text: "Receipt", timeoutMs: 500 }, { setCurrent: async () => {} }),
    (error) => error.code === "timeout"
  );
  assert.ok(Date.now() - started < 2500);
});

test("expected text that only the snapshot shows counts as found", async (t) => {
  const tabId = 11;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Receipt"')) return { result: { value: false } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "paragraph" }, name: { value: "Receipt 42" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Enter", waitForText: "Receipt", timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.equal(acted.observationStatus, "observed");
  assert.equal(acted.expectedTextFound, true);
});

test("a snapshot role or attribute does not count as the expected text", async (t) => {
  const tabId = 12;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"alert"')) return { result: { value: false } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "alert" }, name: { value: "Check the address" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Tab", waitForText: "alert", timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.match(acted.text, /alert/);
  assert.equal(acted.observationStatus, "condition_timeout");
});

test("square brackets in page text are not removed before the match", async (t) => {
  const tabId = 13;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Saved"')) return { result: { value: false } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "StaticText" }, name: { value: "Sa[not]ved" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Tab", waitForText: "Saved", timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.match(acted.text, /Sa\[not\]ved/);
  assert.equal(acted.observationStatus, "condition_timeout");
});

test("a quote that only the snapshot format adds does not count as the expected text", async (t) => {
  const tabId = 14;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('.includes("\\"")')) return { result: { value: false } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "StaticText" }, name: { value: "Go" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Tab", waitForText: '"', timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.match(acted.text, /"Go"/);
  assert.equal(acted.observationStatus, "condition_timeout");
});

test("bracketed text that only the snapshot shows counts as found", async (t) => {
  const tabId = 15;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Receipt 42"')) return { result: { value: false } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "StaticText" }, name: { value: "[Receipt 42]" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Tab", waitForText: "Receipt 42", timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.equal(acted.observationStatus, "observed");
});

test("a backslash in page text is kept before the match", async (t) => {
  const tabId = 16;
  const url = "https://example.com";
  globalThis.chrome = {
    tabs: { get: async () => ({ id: tabId, url, status: "complete" }) },
    debugger: {
      attach: async () => {},
      async sendCommand(_, method, params) {
        if (method === "Runtime.evaluate" && params.expression.includes('"Saved"')) return { result: { value: false } };
        if (method === "Page.getFrameTree") return { frameTree: { frame: { id: "main", url } } };
        if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
        if (method === "Accessibility.getFullAXTree")
          return { nodes: [{ nodeId: "1", role: { value: "StaticText" }, name: { value: "Sa\\ved" }, backendDOMNodeId: 1 }] };
        return { result: { value: true } };
      },
    },
  };
  t.after(() => {
    forgetTab(tabId);
    delete globalThis.chrome;
  });
  const grant = { current: tabId, tabs: [tabId], origins: [url], expires_at: Date.now() / 1000 + 60 };
  const acted = await call(
    grant,
    "act",
    { action: "press", key: "Tab", waitForText: "Saved", timeoutMs: 1500 },
    { setCurrent: async () => {} }
  );
  assert.match(acted.text, /Sa\\ved/);
  assert.equal(acted.observationStatus, "condition_timeout");
});
