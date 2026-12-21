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
