/**
 * @jest-environment jsdom
 */
import { waitFor } from "@testing-library/react";
import mermaid from "mermaid";
import { varsDark, varsLight } from "@onyx-ai/shared/native";
import {
  cachedMermaid,
  MERMAID_CACHE_LIMIT,
  mermaidThemeVariables,
  renderMermaid,
} from "@/lib/answerText/mermaid";

jest.mock("mermaid", () => ({
  __esModule: true,
  default: { initialize: jest.fn(), parse: jest.fn(), render: jest.fn() },
}));

const mockMermaid = jest.mocked(mermaid);

function svgFor(id: string, body = "<g></g>"): string {
  return `<svg id="${id}" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80" style="max-width: 120px;">${body}</svg>`;
}

let sourceCount = 0;
/** A source no other test rendered, so the shared cache starts empty. */
function freshSource(): string {
  sourceCount += 1;
  return `flowchart TD\n  A${sourceCount} --> B`;
}

beforeEach(() => {
  mockMermaid.parse.mockResolvedValue({
    diagramType: "flowchart-v2",
    config: {},
  });
  mockMermaid.render.mockImplementation(async (id: string) => ({
    svg: svgFor(id),
    diagramType: "flowchart-v2",
  }));
});

describe("mermaidThemeVariables", () => {
  test("builds opaque colours from the Onyx tokens of each theme", () => {
    const light = mermaidThemeVariables(varsLight, {
      dark: false,
      fontFamily: "Hanken Grotesk",
    });
    const dark = mermaidThemeVariables(varsDark, {
      dark: true,
      fontFamily: "Hanken Grotesk",
    });

    expect(light.background).toBe("#ffffff");
    expect(dark.background).toBe("#1a1a1a");
    // text-05 is translucent black or white, painted over the panel.
    expect(light.primaryTextColor).toBe("#1a1a1a");
    expect(dark.primaryTextColor).toBe("#f3f3f3");
    expect(light.darkMode).toBe(false);
    expect(dark.darkMode).toBe(true);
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

  test("gives neighbouring categories different colours", () => {
    const variables = mermaidThemeVariables(varsLight, {
      dark: false,
      fontFamily: "sans-serif",
    });
    const slices = Array.from(
      { length: 6 },
      (_, index) => variables[`pie${index + 1}`]
    );
    expect(new Set(slices).size).toBe(6);
  });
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
    const results = await Promise.all(renders);

    expect(mostAtOnce).toBe(1);
    expect(results.every((result) => result.ok)).toBe(true);
  });

  test("renders a source and theme once, and keeps a bounded cache", async () => {
    const first = freshSource();
    await renderMermaid(first, "light");
    await renderMermaid(first, "light");
    expect(mockMermaid.render).toHaveBeenCalledTimes(1);
    expect(cachedMermaid(first, "light")?.ok).toBe(true);

    await renderMermaid(first, "dark");
    expect(mockMermaid.render).toHaveBeenCalledTimes(2);

    for (let index = 0; index < MERMAID_CACHE_LIMIT; index++) {
      await renderMermaid(freshSource(), "light");
    }
    expect(cachedMermaid(first, "light")).toBeUndefined();
    mockMermaid.render.mockClear();
    await renderMermaid(first, "light");
    expect(mockMermaid.render).toHaveBeenCalledTimes(1);
  });

  test("sanitizes the SVG and reads its size, title and description", async () => {
    mockMermaid.render.mockImplementation(async (id: string) => ({
      svg: svgFor(
        id,
        '<title>Login flow</title><desc>How a user signs in</desc><style>#x .node{fill:red}</style><script>alert(1)</script><g onclick="alert(2)"><a href="javascript:alert(3)"><text>A</text></a></g>'
      ),
      diagramType: "flowchart-v2",
    }));

    const result = await renderMermaid(freshSource(), "light");

    if (!result.ok) throw new Error("expected a diagram");
    const { svg, title, description, width, height } = result.diagram;
    expect(svg).not.toMatch(/script|onclick|javascript:/);
    expect(svg).toContain("<text>A</text>");
    expect(svg).toContain("<style>#x .node{fill:red}</style>");
    expect(svg).toContain('width="120"');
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
        theme: "base",
      })
    );
  });

  test("reports a syntax error by its first line and renders nothing", async () => {
    mockMermaid.parse.mockRejectedValue(
      new Error("Parse error on line 2:\n...A -->\n------^\nExpecting 'NODE'")
    );

    const result = await renderMermaid(freshSource(), "light");

    expect(result).toEqual({ ok: false, message: "Parse error on line 2" });
    expect(mockMermaid.render).not.toHaveBeenCalled();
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
});
