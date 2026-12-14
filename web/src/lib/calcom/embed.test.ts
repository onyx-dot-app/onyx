/**
 * @jest-environment jsdom
 */
import type { CalApi } from "@/lib/calcom/embed";

const EMBED_JS = "script[src='https://app.cal.com/embed/embed.js']";

/** A fresh copy of the loader, since it remembers its one load. */
async function freshLoader(): Promise<(namespace: string) => Promise<CalApi>> {
  jest.resetModules();
  return (await import("@/lib/calcom/embed")).getCalApi;
}

function embedScript(): HTMLScriptElement | null {
  return document.head.querySelector<HTMLScriptElement>(EMBED_JS);
}

afterEach(() => {
  delete window.Cal;
  document.head.querySelectorAll(EMBED_JS).forEach((s) => s.remove());
});

describe("cal.com loader", () => {
  test("loads embed.js once, then queues the namespace's calls", async () => {
    const getCalApi = await freshLoader();
    const first = getCalApi("sales");
    const second = getCalApi("sales");
    expect(document.head.querySelectorAll(EMBED_JS)).toHaveLength(1);

    embedScript()?.dispatchEvent(new Event("load"));
    (await first)("inline", { calLink: "team/onyx/demo" });
    (await second)("ui", {});

    const queued = window.Cal?.ns.sales as unknown as { q: unknown[] };
    expect(queued.q).toEqual([
      ["init", "sales"],
      ["inline", { calLink: "team/onyx/demo" }],
      ["ui", {}],
    ]);
    expect(window.Cal?.q).toContainEqual(["initNamespace", "sales"]);
  });

  test("keeps one API per namespace", async () => {
    const getCalApi = await freshLoader();
    const first = getCalApi("sales");
    embedScript()?.dispatchEvent(new Event("load"));
    expect(await first).toBe(await getCalApi("sales"));
  });

  test("a failed load rejects, and the next call loads embed.js again", async () => {
    const getCalApi = await freshLoader();
    const failed = getCalApi("sales");
    embedScript()?.dispatchEvent(new Event("error"));

    await expect(failed).rejects.toThrow("did not load");
    expect(window.Cal).toBeUndefined();
    expect(embedScript()).toBeNull();

    const retried = getCalApi("sales");
    expect(embedScript()).not.toBeNull();
    embedScript()?.dispatchEvent(new Event("load"));
    await expect(retried).resolves.toEqual(expect.any(Function));
  });
});
