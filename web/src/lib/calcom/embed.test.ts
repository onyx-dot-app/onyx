/**
 * @jest-environment jsdom
 */
import { getCalApi } from "@/lib/calcom/embed";

afterEach(() => {
  delete window.Cal;
  document.head
    .querySelectorAll("script[src*='cal.com']")
    .forEach((s) => s.remove());
});

describe("cal.com loader", () => {
  test("loads embed.js once and queues the namespace's calls", async () => {
    const api = await getCalApi("sales");
    api("inline", { calLink: "team/onyx/demo" });
    (await getCalApi("sales"))("ui", {});

    const scripts = document.head.querySelectorAll(
      "script[src='https://app.cal.com/embed/embed.js']"
    );
    expect(scripts).toHaveLength(1);
    const queued = window.Cal?.ns.sales as unknown as { q: unknown[] };
    expect(queued.q).toEqual([
      ["init", "sales"],
      ["inline", { calLink: "team/onyx/demo" }],
      ["ui", {}],
    ]);
    expect(window.Cal?.q).toContainEqual(["initNamespace", "sales"]);
  });

  test("keeps one API per namespace", async () => {
    expect(await getCalApi("sales")).toBe(await getCalApi("sales"));
  });
});
