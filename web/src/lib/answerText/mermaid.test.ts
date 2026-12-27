/**
 * @jest-environment jsdom
 */
import { waitFor } from "@testing-library/react";
import { deferred } from "@tests/setup/test-utils";
import mermaid from "mermaid";
import {
  cachedMermaid,
  MERMAID_CACHE_LIMIT,
  MERMAID_RENDER_TIMEOUT_MS,
  renderMermaid,
  scopedDiagramCss,
} from "@/lib/answerText/mermaid";
import {
  dompurifyLoad,
  freshSource,
  parseCssRules,
  setUpMermaidPage,
} from "@tests/setup/mermaidTestUtils";

jest.mock("mermaid", () =>
  jest.requireActual("@tests/setup/mermaidTestUtils").mermaidModuleMock()
);
jest.mock("dompurify", () =>
  jest.requireActual("@tests/setup/mermaidTestUtils").dompurifyModuleMock()
);

const mockMermaid = jest.mocked(mermaid);

const SCOPE = "onyx-mermaid-7";

describe("scopedDiagramCss", () => {
  test("keeps rules inside the diagram and Mermaid's own keyframes", () => {
    const css = scopedDiagramCss(
      parseCssRules(
        `#${SCOPE} { fill: red; } #${SCOPE} .node rect, #${SCOPE} .cluster { stroke: blue; } @media (prefers-reduced-motion: reduce) { #${SCOPE} .dot { display: none; } } @keyframes dash { to { stroke-dashoffset: 0; } }`
      ),
      SCOPE
    );

    expect(css).toContain(`#${SCOPE} .node rect, #${SCOPE} .cluster`);
    expect(css).toContain("@media (prefers-reduced-motion: reduce)");
    expect(css).toContain("@keyframes dash");
  });

  test.each([
    [
      "a brace in a string",
      `#${SCOPE} .a > * { content: '}body{background:url(https://evil.example/exfil)}x{'; }`,
    ],
    [
      "a brace in a comment",
      `/* } body { color: red } */ #${SCOPE} .a { fill: red; }`,
    ],
  ])("reads %s as part of a scoped rule", (_, input) => {
    const css = scopedDiagramCss(parseCssRules(input), SCOPE);

    expect(
      parseCssRules(css).every((rule) => rule.type === CSSRule.STYLE_RULE)
    ).toBe(true);
    expect(
      parseCssRules(css).map((rule) => (rule as CSSStyleRule).selectorText)
    ).toEqual([expect.stringMatching(new RegExp(`^#${SCOPE} `))]);
  });

  test.each([
    ["@import", "@import url(https://evil.example/a.css);"],
    [
      "@font-face",
      "@font-face { font-family: x; src: url(https://evil.example/f.woff); }",
    ],
    ["other keyframes", "@keyframes onyxinjected { from { opacity: 0; } }"],
    ["a page selector", "body { background: red; }"],
    ["one page selector in a list", `#${SCOPE} .a, body { background: red; }`],
    ["a lookalike id", `#${SCOPE}-other .a { fill: red; }`],
    ["a page rule in @media", `@media all { body { display: none; } }`],
  ])("drops %s", (_, input) => {
    expect(scopedDiagramCss(parseCssRules(input), SCOPE)).toBe("");
  });
});

function svgFor(id: string, body = "<g></g>"): string {
  return `<svg id="${id}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80" style="max-width: 120px;">${body}</svg>`;
}

beforeAll(setUpMermaidPage);

beforeEach(() => {
  mockMermaid.render.mockImplementation(async (id: string) => ({
    svg: svgFor(id),
    diagramType: "flowchart-v2",
  }));
});

describe("renderMermaid", () => {
  test("renders one diagram at a time", async () => {
    let running = 0;
    let mostAtOnce = 0;
    const releases: (() => void)[] = [];
    mockMermaid.render.mockImplementation(async (id: string) => {
      running += 1;
      mostAtOnce = Math.max(mostAtOnce, running);
      await new Promise<void>((resolve) => releases.push(resolve));
      running -= 1;
      return { svg: svgFor(id), diagramType: "flowchart-v2" };
    });

    const renders = [freshSource(), freshSource(), freshSource()].map(
      (source) => renderMermaid(source, "light")
    );
    for (let index = 0; index < renders.length; index++) {
      await waitFor(() => expect(releases).toHaveLength(index + 1));
      expect(running).toBe(1);
      releases[index]?.();
    }

    expect(mostAtOnce).toBe(1);
    expect((await Promise.all(renders)).every((result) => result.ok)).toBe(
      true
    );
  });

  test("each render waits for a new task, so the page can respond between renders", async () => {
    const order: string[] = [];
    mockMermaid.render.mockImplementation(async (id: string) => {
      order.push("render");
      // Other work that the page queued while this render ran.
      if (order.length === 1) setTimeout(() => order.push("other task"));
      return { svg: svgFor(id), diagramType: "flowchart-v2" };
    });

    await Promise.all([
      renderMermaid(freshSource(), "light"),
      renderMermaid(freshSource(), "light"),
    ]);

    expect(order).toEqual(["render", "other task", "render"]);
  });

  test("a render that runs out of time is not cached, and the next diagram still renders", async () => {
    jest.useFakeTimers();
    try {
      const slow = freshSource();
      const slowRender = deferred<{ svg: string; diagramType: string }>();
      // Like Mermaid, renders run one after another; the first is slow.
      let mermaidQueue: Promise<unknown> = Promise.resolve();
      mockMermaid.render.mockImplementation((id: string) => {
        const first = mockMermaid.render.mock.calls.length === 1;
        const done = mermaidQueue.then(() =>
          first
            ? slowRender.promise
            : { svg: svgFor(id), diagramType: "flowchart-v2" }
        );
        mermaidQueue = done;
        return done;
      });
      const timedOut = renderMermaid(slow, "light");
      const next = renderMermaid(freshSource(), "light");
      const timeoutError = expect(timedOut).rejects.toThrow("too long");

      await jest.advanceTimersByTimeAsync(MERMAID_RENDER_TIMEOUT_MS);
      await timeoutError;
      expect(cachedMermaid(slow, "light")).toBeUndefined();

      // Waiting for Mermaid to finish the slow render is not the next
      // diagram's own time.
      await jest.advanceTimersByTimeAsync(MERMAID_RENDER_TIMEOUT_MS * 2);
      slowRender.resolve({ svg: svgFor("slow"), diagramType: "flowchart-v2" });
      await jest.runAllTimersAsync();
      expect((await next).ok).toBe(true);

      const again = renderMermaid(slow, "light");
      await jest.runAllTimersAsync();
      expect((await again).ok).toBe(true);
      expect(mockMermaid.render).toHaveBeenCalledTimes(3);
    } finally {
      jest.useRealTimers();
    }
  });

  test("renders a source once per theme and interface font", async () => {
    const source = freshSource();
    await renderMermaid(source, "light");
    await renderMermaid(source, "light");
    expect(mockMermaid.render).toHaveBeenCalledTimes(1);
    expect(cachedMermaid(source, "light")?.ok).toBe(true);

    document.documentElement.classList.add("dark");
    try {
      await renderMermaid(source, "dark");
    } finally {
      document.documentElement.classList.remove("dark");
    }
    expect(mockMermaid.render).toHaveBeenCalledTimes(2);

    document.documentElement.style.setProperty("--font-interface", "Serif");
    try {
      await renderMermaid(source, "light");
      expect(mockMermaid.render).toHaveBeenCalledTimes(3);
      expect(mockMermaid.initialize).toHaveBeenLastCalledWith(
        expect.objectContaining({ fontFamily: "Serif" })
      );
    } finally {
      document.documentElement.style.removeProperty("--font-interface");
    }
  });

  test("a request that returns to dark while the light SVG renders gets a dark SVG", async () => {
    const source = freshSource();
    const pending = deferred<{ svg: string; diagramType: string }>();
    mockMermaid.render.mockReturnValueOnce(pending.promise);
    const root = document.documentElement;
    root.classList.add("dark");
    try {
      const original = renderMermaid(source, "dark");
      root.classList.remove("dark");
      await waitFor(() => expect(mockMermaid.render).toHaveBeenCalledTimes(1));
      root.classList.add("dark");
      const current = renderMermaid(source, "dark");
      pending.resolve({ svg: svgFor("light"), diagramType: "flowchart-v2" });
      const result = await current;
      expect(await original).toBe(result);
      expect(mockMermaid.render).toHaveBeenCalledTimes(2);
      expect(cachedMermaid(source, "dark")).toBe(result);
    } finally {
      root.classList.remove("dark");
    }
  });

  test("a render drawn in another theme than asked for is not cached", async () => {
    const source = freshSource();
    // The page is still light when a dark render runs.
    expect((await renderMermaid(source, "dark")).ok).toBe(true);

    expect(cachedMermaid(source, "dark")).toBeUndefined();
  });

  test("a request keeps its render longest; a cache read changes nothing", async () => {
    const requested = freshSource();
    const peeked = freshSource();
    await renderMermaid(requested, "light");
    await renderMermaid(peeked, "light");
    for (let index = 0; index < MERMAID_CACHE_LIMIT - 2; index++) {
      await renderMermaid(freshSource(), "light");
    }
    await renderMermaid(requested, "light");
    expect(cachedMermaid(peeked, "light")?.ok).toBe(true);

    await renderMermaid(freshSource(), "light");

    expect(cachedMermaid(requested, "light")?.ok).toBe(true);
    expect(cachedMermaid(peeked, "light")).toBeUndefined();
  });

  test("sanitizes the SVG into a standalone file with its size, title and description", async () => {
    mockMermaid.render.mockImplementation(async (id: string) => ({
      svg: svgFor(
        id,
        `<title>Login flow</title><desc>How a user signs in</desc><style>#${id} .node{fill:red} body{display:none}</style><script>alert(1)</script><defs><path id="${id}-arrow"/></defs><g onclick="alert(2)"><a href="https://evil.example"><text>A</text></a><a xlink:href="javascript:alert(3)"><text>B</text></a><text><textPath xlink:href="#${id}-arrow">C</textPath></text></g>`
      ),
      diagramType: "flowchart-v2",
    }));

    const result = await renderMermaid(freshSource(), "light");

    if (!result.ok) throw new Error("expected a diagram");
    const { svg, title, description, width, height } = result.diagram;
    expect(svg).not.toMatch(
      /script|onclick|javascript:|evil|display:\s?none|<a\b/
    );
    expect(svg).toMatch(/<text>A<\/text>.*<text>B<\/text>/);
    expect(svg).toContain("fill: red");
    expect(svg).toContain('width="120"');
    expect(svg).toContain("background-color: rgb(255, 255, 255)");
    expect(svg).not.toContain("max-width");
    const file = new DOMParser().parseFromString(svg, "image/svg+xml");
    expect(file.querySelector("parsererror")).toBeNull();
    expect(
      file
        .querySelector("textPath")
        ?.getAttributeNS("http://www.w3.org/1999/xlink", "href")
    ).toMatch(/^#onyx-mermaid-\d+-arrow$/);
    expect([title, description, width, height]).toEqual([
      "Login flow",
      "How a user signs in",
      120,
      80,
    ]);
  });

  test("centres state labels and moves subgraph titles to their start", async () => {
    mockMermaid.render.mockImplementation(async (id: string) => ({
      svg: svgFor(
        id,
        '<g class="node statediagram-state"><g class="label" transform="translate(-60, -9)"><text><tspan x="0">Queued</tspan></text></g></g><g class="cluster"><rect x="12" y="389" width="200" height="177"/><g class="cluster-label" transform="translate(84.4, 393.4)"><text>Retrieval</text></g></g>'
      ),
      diagramType: "stateDiagram",
    }));

    const result = await renderMermaid(freshSource(), "light");

    if (!result.ok) throw new Error("expected a diagram");
    const file = new DOMParser().parseFromString(
      result.diagram.svg,
      "image/svg+xml"
    );
    const state = file.querySelector(".statediagram-state > .label");
    expect(state?.getAttribute("transform")).toBe("translate(0, -9)");
    expect(state?.querySelector("tspan")?.getAttribute("text-anchor")).toBe(
      "middle"
    );
    expect(
      file.querySelector(".cluster-label")?.getAttribute("transform")
    ).toBe("translate(20, 393.4)");
  });

  test("leaves markup that the fixes do not know as it is", async () => {
    const unknown =
      '<g class="node statediagram-state"><g class="label"><text>Queued</text></g></g><g class="cluster"><g class="cluster-label" transform="translate(84.4, 393.4)"><text>Retrieval</text></g></g>';
    mockMermaid.render.mockImplementation(async (id: string) => ({
      svg: svgFor(id, unknown),
      diagramType: "stateDiagram",
    }));

    const result = await renderMermaid(freshSource(), "light");

    if (!result.ok) throw new Error("expected a diagram");
    const file = new DOMParser().parseFromString(
      result.diagram.svg,
      "image/svg+xml"
    );
    expect(
      file
        .querySelector(".statediagram-state > .label")
        ?.hasAttribute("transform")
    ).toBe(false);
    expect(
      file.querySelector(".cluster-label")?.getAttribute("transform")
    ).toBe("translate(84.4, 393.4)");
  });

  test("a theme error rejects and is not cached", async () => {
    const source = freshSource();
    const border =
      document.documentElement.style.getPropertyValue("--border-02");
    document.documentElement.style.removeProperty("--border-02");
    try {
      await expect(renderMermaid(source, "light")).rejects.toThrow(
        "--border-02"
      );
    } finally {
      document.documentElement.style.setProperty("--border-02", border);
    }

    expect(cachedMermaid(source, "light")).toBeUndefined();
    expect((await renderMermaid(source, "light")).ok).toBe(true);
  });

  test("an SVG with HTML labels is a failure, not a diagram without them", async () => {
    mockMermaid.render.mockImplementation(async (id: string) => ({
      svg: svgFor(id, "<foreignObject><div>x²</div></foreignObject>"),
      diagramType: "flowchart-v2",
    }));

    expect(await renderMermaid(freshSource(), "light")).toEqual({
      ok: false,
      message: "",
    });
  });

  test("reports a syntax error by its first line", async () => {
    mockMermaid.render.mockRejectedValue(
      new Error("Parse error on line 2:\n...A -->\n------^\nExpecting 'NODE'")
    );

    expect(await renderMermaid(freshSource(), "light")).toEqual({
      ok: false,
      message: "Parse error on line 2",
    });
  });

  test("removes Mermaid's scratch nodes when a render fails", async () => {
    mockMermaid.render.mockImplementation(async (id: string) => {
      const scratch = document.createElement("div");
      scratch.id = `d${id}`;
      document.body.append(scratch);
      throw new Error("Could not lay out the diagram");
    });

    const result = await renderMermaid(freshSource(), "light");

    expect(result).toEqual({
      ok: false,
      message: "Could not lay out the diagram",
    });
    expect(document.body.children).toHaveLength(0);
  });

  test("a load failure is tried again, and later renders still run", async () => {
    const source = freshSource();
    dompurifyLoad.fail = true;

    await expect(renderMermaid(source, "light")).rejects.toThrow(
      "chunk failed to load"
    );
    expect(cachedMermaid(source, "light")).toBeUndefined();

    expect((await renderMermaid(source, "light")).ok).toBe(true);
    expect((await renderMermaid(freshSource(), "light")).ok).toBe(true);
  });
});
