import assert from "node:assert/strict";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { call, forgetTab, handleEvent, isHumanControlled } from "../src/browser/driver.js";

test("a delayed agent keydown does not hand the tab to the user", async (t) => {
  t.mock.timers.enable({ apis: ["Date", "setInterval"], now: 10_000 });
  const tabId = 1;
  const url = "https://example.com";
  const listeners = {};
  const world = {
    performance: { timeOrigin: Date.now() },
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
          t.mock.timers.tick(1700);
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
  const grant = { current: tabId, origins: [url], expires_at: 60 };
  await call(grant, "act", { action: "press", key: "Enter" }, { setCurrent: async () => {} });
  assert.equal(isHumanControlled(tabId), false);
  t.mock.timers.tick(500);
  listeners.pointerdown({ isTrusted: true, timeStamp: 2200 });
  assert.equal(isHumanControlled(tabId), true);
  t.mock.timers.tick(8000);
  assert.equal(isHumanControlled(tabId), false);
});
