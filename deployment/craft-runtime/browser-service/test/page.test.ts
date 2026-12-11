import * as assert from "node:assert/strict";
import { test } from "node:test";
import type { Page } from "playwright-core";
import { waitFor } from "../src/page.ts";

test("a wait whose pin check answers after the deadline times out", async () => {
  // The text check holds at once; the pin check answers only after the deadline.
  const page = {
    evaluate: (expression: unknown) =>
      typeof expression === "string"
        ? Promise.resolve(true)
        : new Promise((resolve) => setTimeout(() => resolve(true), 500)),
  } as unknown as Page;
  const started = Date.now();
  await assert.rejects(waitFor(page, { text: "ready", pin: "pin", timeoutMs: 100 }), { code: "timeout" });
  assert.ok(Date.now() - started < 400, `the wait took ${Date.now() - started}ms`);
});
