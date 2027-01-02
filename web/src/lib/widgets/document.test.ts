/**
 * @jest-environment jsdom
 */
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { BASE_STYLE, PAGE_STYLE } from "@/lib/widgets/baseStyle";
import {
  buildWidgetDocument,
  compatibleWidgetCode,
  partialWidgetMarkup,
} from "@onyx-ai/shared/widgets";
import type { WidgetTheme } from "@onyx-ai/shared/widgets";

const ORIGIN = "https://onyx.example.com";
const SECRET = "frame-secret";
const THEME: WidgetTheme = {
  mode: "dark",
  reducedMotion: false,
  variables: {
    "--color-text": "#ffffff",
    "--font-sans": '"Inter", sans-serif',
  },
};

const FULL = { live: false, secret: SECRET };

function parse(html: string): Document {
  // DOMParser does not run scripts. Expand the body written after startup.
  const written = /document\.write\((.*)\);<\/script>/.exec(html);
  if (written)
    html = html.replace(
      "</script></body>",
      () => "</script>" + JSON.parse(written[1]!) + "</body>"
    );
  return new DOMParser().parseFromString(html, "text/html");
}

/** The policy that the browser applies: the first CSP meta in the head. */
function policyOf(document: Document): string | null {
  return (
    document.head
      .querySelector('meta[http-equiv="Content-Security-Policy"]')
      ?.getAttribute("content") ?? null
  );
}

describe("partialWidgetMarkup", () => {
  test("leaves out scripts, written in full or in part", () => {
    expect(
      partialWidgetMarkup(
        '<p>a</p><script>run()</script><p>b</p><script src="/widget-libs/d3.js"></script><script>half'
      )
    ).toBe("<p>a</p><p>b</p>");
  });

  test("drops a last tag that is not closed yet", () => {
    expect(partialWidgetMarkup('<div class="card"><p>Rev')).toBe(
      '<div class="card"><p>Rev'
    );
    expect(partialWidgetMarkup('<div class="card"><p cla')).toBe(
      '<div class="card">'
    );
    expect(partialWidgetMarkup('<svg viewBox="0 0 4 4"><rect x="1"')).toBe(
      '<svg viewBox="0 0 4 4">'
    );
  });
});

describe("buildWidgetDocument", () => {
  test("starts with a fixed prologue: the policy comes before any code", () => {
    const code = [
      "<!DOCTYPE html>",
      "<html><head>",
      '<meta http-equiv="Content-Security-Policy" content="default-src *">',
      '<base href="https://evil.test/">',
      "</head><body><p id=widget>Hi</p></body></html>",
    ].join("");
    const html = buildWidgetDocument({
      ...FULL,
      code,
      theme: THEME,
      assetBase: ORIGIN,
    });

    expect(html.startsWith("<!DOCTYPE html><html")).toBe(true);
    expect(html.indexOf("Content-Security-Policy")).toBeLessThan(
      html.indexOf("document.write(")
    );
    const document = parse(html);
    const metas = document.querySelectorAll(
      'meta[http-equiv="Content-Security-Policy"]'
    );
    // The code's own policy lands in the body, where it does nothing.
    expect(metas[0]!.parentElement).toBe(document.head);
    expect(document.head.contains(metas[1]!)).toBe(false);
    expect(document.getElementById("widget")?.textContent).toBe("Hi");
  });

  test("the policy names the absolute origin and blocks the network", () => {
    const policy = policyOf(
      parse(
        buildWidgetDocument({
          ...FULL,
          code: "<p></p>",
          theme: THEME,
          assetBase: ORIGIN,
        })
      )
    )!;
    const directives = Object.fromEntries(
      policy.split(";").map((directive) => {
        const [name = "", ...values] = directive.trim().split(/\s+/);
        return [name, values.join(" ")];
      })
    );
    expect(directives).toEqual({
      "default-src": "'none'",
      "script-src": `'unsafe-inline' ${ORIGIN}/widget-libs/`,
      "style-src": `'unsafe-inline' ${ORIGIN}/widget-libs/tabler-icons.css`,
      "img-src": "data: blob:",
      "font-src": `data: ${ORIGIN}/fonts/ ${ORIGIN}/_next/static/media/ ${ORIGIN}/widget-libs/`,
      "media-src": "data: blob:",
      "connect-src": "'none'",
      "frame-src": "'none'",
      "worker-src": "'none'",
      "form-action": "'none'",
      "base-uri": "'none'",
    });
    expect(policy).not.toContain("'self'");
  });

  test("sets the theme's variables, mode and fonts before the code", () => {
    const document = parse(
      buildWidgetDocument({
        ...FULL,
        code: "<p></p>",
        theme: THEME,
        assetBase: ORIGIN,
        fontFaces: `@font-face { font-family: "Inter"; src: url("${ORIGIN}/_next/static/media/inter.woff2"); }`,
      })
    );
    const css = document.head.querySelector("style")!.textContent!;
    expect(css).toContain(
      ':root { --color-text: #ffffff; --font-sans: "Inter", sans-serif; color-scheme: dark; }'
    );
    expect(css).toContain("@font-face");
    expect(BASE_STYLE).toContain("background: transparent");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  test("runs the bridge with the theme, which cannot end its script", () => {
    const html = buildWidgetDocument({
      ...FULL,
      code: "<p></p>",
      theme: {
        mode: "light",
        variables: { "--font-sans": "</script><script>alert(1)</script>" },
        reducedMotion: false,
      },
      assetBase: ORIGIN,
    });
    const scripts = parse(html).head.querySelectorAll("script");
    expect(scripts).toHaveLength(2);
    expect(scripts[0]!.src).toBe(ORIGIN + "/widget-libs/frame.js");
    expect(scripts[1]!.textContent).toContain("\\u003c/script>");
    expect(scripts[1]!.textContent).toContain(`"secret":"${SECRET}"`);
  });

  test("SVG and HTML code both go in the body", () => {
    for (const code of [
      '<svg viewBox="0 0 4 4"><circle r="2"/></svg>',
      "<div>x</div>",
    ]) {
      const document = parse(
        buildWidgetDocument({ ...FULL, code, theme: THEME, assetBase: ORIGIN })
      );
      expect(document.body.firstElementChild?.outerHTML).toBe(
        parse(code).body.firstElementChild?.outerHTML
      );
    }
  });

  test("a live document starts empty and loads the morph library", () => {
    const document = parse(
      buildWidgetDocument({
        code: "<p>Rev",
        live: true,
        secret: SECRET,
        theme: THEME,
        assetBase: ORIGIN,
      })
    );
    expect(document.body.innerHTML).toBe("");
    expect(
      Array.from(document.head.querySelectorAll("script"), (script) =>
        script.getAttribute("src")
      )
    ).toEqual([
      `${ORIGIN}/widget-libs/morphdom.js`,
      `${ORIGIN}/widget-libs/frame.js`,
      null,
    ]);
  });
});

describe("the base style sheet", () => {
  test("gives tone colours only to the eight tone classes", () => {
    const style = document.createElement("style");
    style.textContent = BASE_STYLE;
    document.head.appendChild(style);
    // The rules that read a tone: a class that only contains "tone-"
    // defines none, and its box would paint black.
    const toneRules = Array.from(style.sheet!.cssRules).filter(
      (rule): rule is CSSStyleRule =>
        rule instanceof CSSStyleRule && rule.cssText.includes("var(--tone)")
    );
    expect(toneRules.length).toBeGreaterThan(0);
    const node = (className: string) => {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.innerHTML = `<g class="node ${className}"><rect/><text/></g>`;
      document.body.appendChild(svg);
      return [svg.querySelector("g")!, svg.querySelector("rect")!];
    };
    const matched = (className: string) =>
      node(className).some((element) =>
        toneRules.some((rule) => element.matches(rule.selectorText))
      );
    expect(matched("tone-3")).toBe(true);
    expect(matched("milestone-done")).toBe(false);
    expect(matched("keystone-")).toBe(false);
    expect(matched("tone-9")).toBe(false);
    style.remove();
    document.body.innerHTML = "";
  });

  test("draws all text in two weights, 400 and 500", () => {
    const css = BASE_STYLE;
    // Each weight that a rule sets, in `font-weight` or the `font` shorthand.
    const weights = new Set(
      Array.from(
        css.matchAll(/font(?:-weight)?"?:\s*"?(\d{3})\b/g),
        ([, weight]) => weight
      )
    );
    expect([...weights].sort()).toEqual(["400", "500"]);
  });
});

describe("names for compatibility with Claude models", () => {
  test("alias the theme variables and mark the mode", () => {
    const html = buildWidgetDocument({
      ...FULL,
      code: "",
      theme: THEME,
      assetBase: ORIGIN,
    });
    const document = parse(html);
    expect(document.documentElement.getAttribute("data-mode")).toBe("dark");
    const css = BASE_STYLE;
    for (const [alias, source] of [
      ["--text-primary", "var(--color-text)"],
      ["--text-secondary", "var(--color-text-muted)"],
      ["--surface-1", "var(--color-background)"],
      ["--border", "var(--color-border)"],
      ["--p", "var(--text-primary)"],
      ["--b", "var(--border)"],
    ])
      expect(css).toContain(`${alias}: ${source};`);
    for (const rule of [
      ":where(.c-teal) { --tone: var(--color-series-6); }",
      ":where(svg .ts:not([fill])) {",
      ":where(svg .arr:not([stroke])) {",
      ":where(svg .leader:not([stroke])) {",
      ":where(svg .node[onclick]) {",
    ])
      expect(css).toContain(rule);
    for (const alias of [
      "--bg-accent",
      "--border-strong",
      "--pad-md",
      "--gap-xl",
      "--fill-ghost-hover",
      "--s",
      "--t",
      "--bg2",
    ])
      expect(css).toContain(`${alias}:`);
  });
});

describe("compatibleWidgetCode", () => {
  test("resolves library paths without a document base URL", () => {
    expect(
      compatibleWidgetCode('<script src="/widget-libs/d3.js"></script>', ORIGIN)
    ).toBe(
      '<script src="https://onyx.example.com/widget-libs/d3.js"></script>'
    );
  });
  test("loads Chart.js and D3 from the frame instead of a public CDN", () => {
    const code = [
      '<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>',
      '<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>',
      "<script src='https://unpkg.com/chart.js@3.9.1/dist/chart.min.js'></script>",
      '<script src="https://cdnjs.cloudflare.com/ajax/libs/d3/7.8.5/d3.min.js"></script>',
      '<script src="https://cdn.jsdelivr.net/npm/d3@7/dist/d3.min.js"></script>',
      '<script src="https://unpkg.com/d3-sankey@0.12"></script>',
      '<script src="https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns@3/dist/chartjs-adapter-date-fns.bundle.min.js"></script>',
      '<link href="https://fonts.googleapis.com/css2?family=Inter" rel="stylesheet">',
    ].join("\n");
    expect(compatibleWidgetCode(code, ORIGIN).split("\n")).toEqual([
      '<script src="https://onyx.example.com/widget-libs/chart.js"></script>',
      '<script src="https://onyx.example.com/widget-libs/chart.js"></script>',
      "<script src='https://onyx.example.com/widget-libs/chart.js'></script>",
      '<script src="https://onyx.example.com/widget-libs/d3.js"></script>',
      '<script src="https://onyx.example.com/widget-libs/d3.js"></script>',
      // Not a library the frame serves: the policy blocks it, as before.
      '<script src="https://unpkg.com/d3-sankey@0.12"></script>',
      '<script src="https://onyx.example.com/widget-libs/chartjs-adapter-date-fns.js"></script>',
      "",
    ]);
  });

  test("drops the CDN file's integrity hash and CORS mode from a remapped script", () => {
    expect(
      compatibleWidgetCode(
        '<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js" integrity="sha512-abc==" crossorigin="anonymous" referrerpolicy="no-referrer"></script>' +
          '<script src="https://unpkg.com/d3-sankey@0.12" integrity="sha384-x" crossorigin></script>',
        ORIGIN
      )
    ).toBe(
      '<script src="https://onyx.example.com/widget-libs/chart.js" referrerpolicy="no-referrer"></script>' +
        '<script src="https://unpkg.com/d3-sankey@0.12" integrity="sha384-x" crossorigin></script>'
    );
  });
});

test("a native document reports a missing runtime without writing the visual", () => {
  const html = buildWidgetDocument({
    ...FULL,
    code: "<p>Visual</p>",
    theme: THEME,
    assetBase: ORIGIN,
    native: true,
  });
  const doc = new DOMParser().parseFromString(html, "text/html");
  const init = doc.scripts[doc.scripts.length - 1]!.text;
  const postMessage = jest.fn();
  const write = jest.fn();
  new Function("window", "document", init)(
    { ReactNativeWebView: { postMessage } },
    { currentScript: doc.scripts[0], write }
  );
  expect(postMessage).toHaveBeenCalledWith(
    JSON.stringify({ type: "unavailable", secret: SECRET })
  );
  expect(write).not.toHaveBeenCalled();
});

test.each([
  ["mermaid", "mermaid-frame.js", false],
  ["dil", "dil-frame.js", true],
] as const)(
  "a %s document loads %s and allows WebAssembly only for cards",
  (diagram, library, wasm) => {
    const doc = parse(
      buildWidgetDocument({
        ...FULL,
        code: "<card/>",
        theme: THEME,
        assetBase: ORIGIN,
        native: true,
        diagram,
      })
    );
    expect(doc.scripts[0]!.getAttribute("src")).toBe(
      `${ORIGIN}/widget-libs/${library}`
    );
    expect(policyOf(doc)?.includes("'wasm-unsafe-eval'")).toBe(wasm);
    expect(doc.body.innerHTML).toBe("");
  }
);

describe("the page look", () => {
  // The frame's runtime, as the build writes it to /widget-libs/frame.js.
  function frameStyle(init: { page: boolean }): string {
    const runtime = spawnSync(
      "bun",
      ["run", path.join(__dirname, "../../../tools/widgetFrame.ts")],
      { encoding: "utf8" }
    ).stdout;
    const style = { textContent: "" };
    const frame: { onyxFrame?: (init: object) => void } = {};
    const page = {
      createElement: () => style,
      head: {
        // The style is in place before the bridge starts, which this stops.
        appendChild() {
          throw new Error("styled");
        },
      },
    };
    new Function("window", "document", runtime)(frame, page);
    expect(() => frame.onyxFrame!(init)).toThrow("styled");
    return style.textContent;
  }

  test("is in a hosted page's frame only, after the base styles", () => {
    expect(frameStyle({ page: false })).toBe(BASE_STYLE);
    expect(frameStyle({ page: true })).toBe(BASE_STYLE + PAGE_STYLE);
  });

  test("puts a card's list and table under its description, on the fixture's own markup", () => {
    const style = document.createElement("style");
    style.textContent = BASE_STYLE + PAGE_STYLE;
    document.head.appendChild(style);
    document.body.innerHTML = /<body>([\s\S]*)<\/body>/.exec(
      readFileSync(
        path.join(__dirname, "__fixtures__/hosted-page-tabs.html"),
        "utf8"
      )
    )![1]!;
    const marginTop = (selector: string) => {
      const element = document.querySelector(selector)!;
      expect(element.previousElementSibling).toHaveClass("label");
      return getComputedStyle(element).marginTop;
    };
    expect(marginTop("#overview .card > .list")).toBe("14px");
    expect(marginTop("#orders .card:last-child > table")).toBe("8px");
    style.remove();
    document.body.innerHTML = "";
  });

  test("adds no specificity, takes every colour from the theme, and adds one weight for emphasis", () => {
    const rules = PAGE_STYLE.split("\n").filter((line) => line.includes("{"));
    expect(rules.length).toBeGreaterThan(40);
    expect(
      rules.filter((rule) => !/^(:where\(|:root \{|body \{|\.onyx-)/.test(rule))
    ).toEqual([]);
    expect(PAGE_STYLE).not.toMatch(/#[0-9a-f]{3,8}\b|\brgba?\(|\bhsla?\(/i);
    const weights = new Set(
      Array.from(
        PAGE_STYLE.matchAll(/font(?:-weight)?:\s*(\d{3})\b/g),
        ([, weight]) => weight
      )
    );
    expect([...weights].sort()).toEqual(["400", "500", "600"]);
  });
});
