/**
 * @jest-environment jsdom
 */
import { waitFor } from "@testing-library/react";
import mermaid from "mermaid";
import {
  cachedMermaid,
  MERMAID_CACHE_LIMIT,
  MERMAID_RENDER_TIMEOUT_MS,
  renderMermaid,
  scopedDiagramCss,
} from "@/lib/answerText/mermaid";
import { parseCssRules, setUpMermaidPage } from "@tests/setup/mermaidTestUtils";

jest.mock("mermaid", () => ({
  __esModule: true,
  default: { initialize: jest.fn(), render: jest.fn() },
}));

const mockDompurifyLoad = { fail: false };
jest.mock("dompurify", () => {
  const actual = jest.requireActual("dompurify");
  return {
    __esModule: true,
    get default() {
      if (mockDompurifyLoad.fail) {
        mockDompurifyLoad.fail = false;
        throw new Error("chunk failed to load");
      }
      return actual.default ?? actual;
    },
  };
});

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

let sourceCount = 0;
/** A source no other test rendered, so the shared cache misses. */
function freshSource(): string {
  sourceCount += 1;
  return `flowchart TD\n  A${sourceCount} --> B`;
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

  test("a render that hangs fails after the time limit and frees the queue", async () => {
    jest.useFakeTimers();
    try {
      mockMermaid.render.mockImplementationOnce(() => new Promise(() => {}));
      const hung = renderMermaid(freshSource(), "light");
      const next = renderMermaid(freshSource(), "light");

      await jest.advanceTimersByTimeAsync(MERMAID_RENDER_TIMEOUT_MS);
      expect(await hung).toEqual({ ok: false, message: "" });

      await jest.runAllTimersAsync();
      expect((await next).ok).toBe(true);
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
    expect(mockMermaid.initialize).toHaveBeenLastCalledWith(
      expect.objectContaining({
        securityLevel: "strict",
        startOnLoad: false,
        htmlLabels: false,
        theme: "base",
        secure: expect.arrayContaining([
          "securityLevel",
          "htmlLabels",
          "themeCSS",
          "themeVariables",
          "theme",
          "look",
          "fontFamily",
        ]),
      })
    );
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
    mockDompurifyLoad.fail = true;

    await expect(renderMermaid(source, "light")).rejects.toThrow(
      "chunk failed to load"
    );
    expect(cachedMermaid(source, "light")).toBeUndefined();

    expect((await renderMermaid(source, "light")).ok).toBe(true);
    expect((await renderMermaid(freshSource(), "light")).ok).toBe(true);
  });
});
