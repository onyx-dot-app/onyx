/**
 * @jest-environment jsdom
 */
import {
  buildWidgetDocument,
  buildWidgetSvgDownload,
  widgetMode,
} from "@/lib/widgets/document";
import type { WidgetTheme } from "@/lib/widgets/theme";

const ORIGIN = "https://onyx.example.com";
const THEME: WidgetTheme = {
  mode: "dark",
  variables: {
    "--color-text": "#ffffff",
    "--font-sans": '"Inter", sans-serif',
  },
};

function parse(html: string): Document {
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

describe("widgetMode", () => {
  test("code that starts with <svg is SVG; other code is HTML", () => {
    expect(widgetMode('  \n<svg viewBox="0 0 10 10"></svg>')).toBe("svg");
    expect(widgetMode("<div><svg></svg></div>")).toBe("html");
    expect(widgetMode('<?xml version="1.0"?><svg></svg>')).toBe("html");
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
    const html = buildWidgetDocument({ code, theme: THEME, origin: ORIGIN });

    expect(html.startsWith("<!DOCTYPE html><html")).toBe(true);
    expect(html.indexOf("Content-Security-Policy")).toBeLessThan(
      html.indexOf(code)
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
        buildWidgetDocument({ code: "<p></p>", theme: THEME, origin: ORIGIN })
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
      "style-src": "'unsafe-inline'",
      "img-src": "data: blob:",
      "font-src": `data: ${ORIGIN}/fonts/ ${ORIGIN}/_next/static/media/`,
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
        code: "<p></p>",
        theme: THEME,
        origin: ORIGIN,
        fontFaces: `@font-face { font-family: "Inter"; src: url("${ORIGIN}/_next/static/media/inter.woff2"); }`,
      })
    );
    const css = document.head.querySelector("style")!.textContent!;
    expect(css).toContain(
      ':root { --color-text: #ffffff; --font-sans: "Inter", sans-serif; color-scheme: dark; }'
    );
    expect(css).toContain("@font-face");
    expect(css).toContain("background: transparent");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  test("runs the bridge with the theme, which cannot end its script", () => {
    const html = buildWidgetDocument({
      code: "<p></p>",
      theme: {
        mode: "light",
        variables: { "--font-sans": "</script><script>alert(1)</script>" },
      },
      origin: ORIGIN,
    });
    const scripts = parse(html).head.querySelectorAll("script");
    expect(scripts).toHaveLength(1);
    expect(scripts[0]!.textContent).toContain("sendPrompt");
    expect(scripts[0]!.textContent).toContain("\\u003c/script>");
  });

  test("SVG and HTML code both go in the body", () => {
    for (const code of [
      '<svg viewBox="0 0 4 4"><circle r="2"/></svg>',
      "<div>x</div>",
    ]) {
      const document = parse(
        buildWidgetDocument({ code, theme: THEME, origin: ORIGIN })
      );
      expect(document.body.firstElementChild?.outerHTML).toBe(
        parse(code).body.firstElementChild?.outerHTML
      );
    }
  });

  test("a downloaded file keeps the policy and loads libraries from the origin", () => {
    const code =
      "<script src=\"/widget-libs/chart.js\"></script><script src='/widget-libs/d3.js'></script>";
    const html = buildWidgetDocument({
      code,
      theme: THEME,
      origin: ORIGIN,
      download: true,
    });
    const document = parse(html);
    expect(policyOf(document)).toContain("connect-src 'none'");
    expect(
      Array.from(document.body.querySelectorAll("script"), (script) =>
        script.getAttribute("src")
      )
    ).toEqual([
      `${ORIGIN}/widget-libs/chart.js`,
      `${ORIGIN}/widget-libs/d3.js`,
    ]);
    // In the chat, the frame resolves the path against the page.
    expect(
      buildWidgetDocument({ code, theme: THEME, origin: ORIGIN })
    ).toContain('src="/widget-libs/chart.js"');
  });
});

describe("buildWidgetSvgDownload", () => {
  test("puts the resolved variables in a style as the root's first child", () => {
    const svg = buildWidgetSvgDownload(
      '\n<svg viewBox="0 0 10 10"><rect fill="var(--color-text)"/></svg>',
      { "--color-text": "#111111" }
    );
    const root = new DOMParser().parseFromString(
      svg,
      "image/svg+xml"
    ).documentElement;
    expect(root.tagName).toBe("svg");
    expect(root.getAttribute("xmlns")).toBe("http://www.w3.org/2000/svg");
    expect(root.firstElementChild?.tagName).toBe("style");
    expect(root.firstElementChild?.textContent).toBe(
      ":root { --color-text: #111111; }"
    );
  });

  test("keeps the drawing's own namespace", () => {
    const svg = buildWidgetSvgDownload(
      '<svg xmlns="http://www.w3.org/2000/svg"></svg>',
      {}
    );
    expect(svg.match(/xmlns=/g)).toHaveLength(1);
  });
});
