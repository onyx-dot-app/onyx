/**
 * @jest-environment jsdom
 */
import { waitFor } from "@testing-library/react";
import mermaid from "mermaid";
import {
  cachedMermaid,
  MERMAID_CACHE_LIMIT,
  mermaidThemeVariables,
  renderMermaid,
} from "@/lib/answerText/mermaid";

jest.mock("mermaid", () => ({
  __esModule: true,
  default: { initialize: jest.fn(), render: jest.fn() },
}));

const mockMermaid = jest.mocked(mermaid);

// Values of the web tokens (`tokens.css`) that the theme reads.
const LIGHT_TOKENS: Record<string, string> = {
  "text-05": "#000000e5",
  "text-04": "#000000bf",
  "text-03": "#0000008c",
  "background-tint-00": "#ffffff",
  "background-tint-01": "#fafafa",
  "background-tint-02": "#f0f0f1",
  "background-tint-03": "#e6e6e9",
  "border-01": "#e6e6e6",
  "border-02": "#cccccc",
  "theme-blue-02": "#9bbeff",
  "theme-blue-05": "#286df8",
  "theme-purple-02": "#ccaef2",
  "theme-purple-05": "#9948e3",
  "theme-green-02": "#91d099",
  "theme-green-05": "#008933",
  "theme-amber-02": "#ffd985",
  "theme-amber-05": "#ecb400",
  "theme-orange-02": "#f5a88b",
  "theme-orange-05": "#ce4b05",
  "theme-red-02": "#f8a59b",
  "theme-red-05": "#dc2626",
  "theme-cyan-02": "#62fefd",
  "theme-cyan-05": "#00ebea",
  "theme-lime-02": "#a8ff94",
  "theme-lime-05": "#53cd32",
  "theme-yellow-02": "#fcfa8f",
  "theme-yellow-05": "#ece600",
};
const DARK_TOKENS: Record<string, string> = {
  "text-05": "#fffffff2",
  "text-04": "#ffffffd9",
  "text-03": "#ffffff99",
  "background-neutral-01": "#1a1a1a",
  "background-neutral-02": "#262626",
  "background-neutral-03": "#333333",
  "background-neutral-04": "#404040",
  "border-02": "#555555",
  "border-03": "#808080",
  "theme-blue-05": "#397bff",
  "theme-purple-05": "#a361e6",
  "theme-green-05": "#00a43f",
  "theme-amber-05": "#ffc733",
  "theme-orange-05": "#e1642f",
  "theme-red-05": "#f23a36",
  "theme-cyan-05": "#00f9f9",
  "theme-lime-05": "#6dff46",
  "theme-yellow-05": "#fef800",
};

/** WCAG contrast ratio of two `#rrggbb` colours. */
function contrast(a: string, b: string): number {
  const luminance = (hex: string) => {
    const [r = 0, g = 0, bl = 0] = (hex.slice(1).match(/../g) ?? []).map(
      (pair) => {
        const value = parseInt(pair, 16) / 255;
        return value <= 0.03928
          ? value / 12.92
          : ((value + 0.055) / 1.055) ** 2.4;
      }
    );
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return ((light ?? 0) + 0.05) / ((dark ?? 0) + 0.05);
}

function svgFor(id: string, body = "<g></g>"): string {
  return `<svg id="${id}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80" style="max-width: 120px;">${body}</svg>`;
}

let sourceCount = 0;
/** A source no other test rendered, so the shared cache misses. */
function freshSource(): string {
  sourceCount += 1;
  return `flowchart TD\n  A${sourceCount} --> B`;
}

beforeEach(() => {
  mockMermaid.render.mockImplementation(async (id: string) => ({
    svg: svgFor(id),
    diagramType: "flowchart-v2",
  }));
});

describe("mermaidThemeVariables", () => {
  const light = mermaidThemeVariables((name) => LIGHT_TOKENS[name] ?? "", {
    dark: false,
    fontFamily: "Hanken Grotesk",
  });
  const dark = mermaidThemeVariables((name) => DARK_TOKENS[name] ?? "", {
    dark: true,
    fontFamily: "Hanken Grotesk",
  });

  test("paints translucent tokens over the panel as opaque colours", () => {
    expect(light.background).toBe("#ffffff");
    expect(dark.background).toBe("#1a1a1a");
    expect(light.primaryTextColor).toBe("#1a1a1a");
    expect(dark.primaryTextColor).toBe("#f3f3f3");
    expect([light.darkMode, dark.darkMode]).toEqual([false, true]);
    expect(light.fontFamily).toBe("Hanken Grotesk");
    for (const variables of [light, dark]) {
      for (const [name, value] of Object.entries(variables)) {
        if (/color|bkg|background|border|^pie\d|^cScale\d/i.test(name)) {
          expect([name, value]).toEqual([
            name,
            expect.stringMatching(/^#[0-9a-f]{6}$/),
          ]);
        }
      }
    }
  });

  test.each([
    ["light", light],
    ["dark", dark],
  ])("every fill that holds text keeps 4.5:1 contrast in %s", (_, vars) => {
    const pairs: [string, string][] = [
      ["primaryColor", "primaryTextColor"],
      ["clusterBkg", "primaryTextColor"],
      ["noteBkgColor", "noteTextColor"],
      ["taskBkgColor", "taskTextColor"],
      ["activeTaskBkgColor", "taskTextColor"],
      ["critBkgColor", "taskTextColor"],
      ["doneTaskBkgColor", "taskTextColor"],
      ...Array.from({ length: 9 }, (_, index): [string, string] => [
        `cScale${index}`,
        `cScaleLabel${index}`,
      ]),
      ...Array.from({ length: 9 }, (_, index): [string, string] => [
        `pie${index + 1}`,
        "pieSectionTextColor",
      ]),
    ];
    expect(
      pairs.filter(
        ([fill, text]) => contrast(String(vars[fill]), String(vars[text])) < 4.5
      )
    ).toEqual([]);
  });

  test("gives neighbouring categories different colours", () => {
    const slices = Array.from(
      { length: 6 },
      (_, index) => light[`pie${index + 1}`]
    );
    expect(new Set(slices).size).toBe(6);
  });
});

describe("renderMermaid", () => {
  test("renders one diagram at a time, each in its own task", async () => {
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

  test("renders a source once per theme and interface font", async () => {
    const source = freshSource();
    await renderMermaid(source, "light");
    await renderMermaid(source, "light");
    expect(mockMermaid.render).toHaveBeenCalledTimes(1);
    expect(cachedMermaid(source, "light")?.ok).toBe(true);

    await renderMermaid(source, "dark");
    expect(mockMermaid.render).toHaveBeenCalledTimes(2);

    document.documentElement.style.setProperty("--font-interface", "Serif");
    try {
      expect(cachedMermaid(source, "light")).toBeUndefined();
      await renderMermaid(source, "light");
      expect(mockMermaid.render).toHaveBeenCalledTimes(3);
      expect(mockMermaid.initialize).toHaveBeenLastCalledWith(
        expect.objectContaining({ fontFamily: "Serif" })
      );
    } finally {
      document.documentElement.style.removeProperty("--font-interface");
    }
  });

  test("keeps the most recently used renders, up to the limit", async () => {
    const kept = freshSource();
    const dropped = freshSource();
    await renderMermaid(kept, "light");
    await renderMermaid(dropped, "light");
    for (let index = 0; index < MERMAID_CACHE_LIMIT - 2; index++) {
      await renderMermaid(freshSource(), "light");
    }
    // A read makes `kept` the most recent; the next render drops `dropped`.
    expect(cachedMermaid(kept, "light")?.ok).toBe(true);
    await renderMermaid(freshSource(), "light");

    expect(cachedMermaid(kept, "light")?.ok).toBe(true);
    expect(cachedMermaid(dropped, "light")).toBeUndefined();
  });

  test("sanitizes the SVG and reads its size, title and description", async () => {
    mockMermaid.render.mockImplementation(async (id: string) => ({
      svg: svgFor(
        id,
        '<title>Login flow</title><desc>How a user signs in</desc><style>@import url(https://x.test/a.css); @font-face{font-family:x;src:url(x)} @keyframes evil{from{opacity:0}} @keyframes dash{to{stroke-dashoffset:0}} @media (prefers-reduced-motion: reduce){#x .a{display:none}} #x .node{fill:red}</style><script>alert(1)</script><g onclick="alert(2)"><a href="javascript:alert(3)"><text>A</text></a></g>'
      ),
      diagramType: "flowchart-v2",
    }));

    const result = await renderMermaid(freshSource(), "light");

    if (!result.ok) throw new Error("expected a diagram");
    const { svg, title, description, width, height } = result.diagram;
    expect(svg).not.toMatch(
      /script|onclick|javascript:|@import|@font-face|evil/
    );
    expect(svg).toContain("<text>A</text>");
    expect(svg).toContain("@keyframes dash{to{stroke-dashoffset:0}}");
    expect(svg).toContain("@media (prefers-reduced-motion: reduce)");
    expect(svg).toContain("#x .node{fill:red}");
    expect(svg).toContain('width="120"');
    expect(svg).toContain("background-color: rgb(255, 255, 255)");
    expect(svg).not.toContain("max-width");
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
          "fontFamily",
        ]),
      })
    );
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
    mockMermaid.initialize.mockImplementationOnce(() => {
      throw new Error("chunk failed to load");
    });

    await expect(renderMermaid(source, "light")).rejects.toThrow(
      "chunk failed to load"
    );
    expect(cachedMermaid(source, "light")).toBeUndefined();

    expect((await renderMermaid(source, "light")).ok).toBe(true);
    expect((await renderMermaid(freshSource(), "light")).ok).toBe(true);
  });
});
