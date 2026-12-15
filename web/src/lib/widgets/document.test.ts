/**
 * @jest-environment jsdom
 */
import {
  buildWidgetDocument,
  partialWidgetMarkup,
} from "@/lib/widgets/document";
import type { WidgetTheme } from "@/lib/widgets/theme";

const ORIGIN = "https://onyx.example.com";
const SECRET = "frame-secret";
const THEME: WidgetTheme = {
  mode: "dark",
  variables: {
    "--color-text": "#ffffff",
    "--font-sans": '"Inter", sans-serif',
  },
};

const FULL = { complete: true, live: false, secret: SECRET };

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

describe("partialWidgetMarkup", () => {
  test("leaves out scripts, written in full or in part", () => {
    expect(
      partialWidgetMarkup(
        '<p>a</p><script>run()</script><p>b</p><script src="/widget-libs/d3.js"></script><script>half'
      )
    ).toBe("<p>a</p><p>b</p>");
  });

  test("leaves out inline event handlers, which bind on the final render", () => {
    expect(
      partialWidgetMarkup(
        `<button onclick="go()" class="primary">Go</button><img src="data:," onerror='x()' ONLOAD=y()><p>on the way</p>`
      )
    ).toBe(
      '<button class="primary">Go</button><img src="data:,"><p>on the way</p>'
    );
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
      origin: ORIGIN,
    });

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
        buildWidgetDocument({
          ...FULL,
          code: "<p></p>",
          theme: THEME,
          origin: ORIGIN,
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
        ...FULL,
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
      ...FULL,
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
    expect(scripts[0]!.textContent).toContain(`"secret":"${SECRET}"`);
  });

  test("SVG and HTML code both go in the body", () => {
    for (const code of [
      '<svg viewBox="0 0 4 4"><circle r="2"/></svg>',
      "<div>x</div>",
    ]) {
      const document = parse(
        buildWidgetDocument({ ...FULL, code, theme: THEME, origin: ORIGIN })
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
        complete: false,
        live: true,
        secret: SECRET,
        theme: THEME,
        origin: ORIGIN,
      })
    );
    expect(document.body.innerHTML).toBe("");
    expect(
      Array.from(document.head.querySelectorAll("script"), (script) =>
        script.getAttribute("src")
      )
    ).toEqual([`${ORIGIN}/widget-libs/morphdom.js`, null]);
  });

  test("a stopped visual's document shows its markup without scripts", () => {
    const document = parse(
      buildWidgetDocument({
        code: "<p>Rev</p><script>run()</script><div cl",
        complete: false,
        live: false,
        secret: SECRET,
        theme: THEME,
        origin: ORIGIN,
      })
    );
    expect(document.body.innerHTML).toBe("<p>Rev</p>");
    expect(document.head.querySelectorAll("script")).toHaveLength(1);
  });
});
