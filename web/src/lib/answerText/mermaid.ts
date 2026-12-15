import { mermaidThemeConfig } from "@/lib/answerText/mermaidTheme";

export type MermaidTheme = "light" | "dark";

export interface MermaidDiagram {
  /** Sanitized, standalone SVG markup, sized to its view box, on the panel's colour. */
  svg: string;
  /** The source's `accTitle`. */
  title?: string;
  /** The source's `accDescr`. */
  description?: string;
  /** The view box size, in pixels. */
  width: number;
  height: number;
}

export type MermaidRender =
  | { ok: true; diagram: MermaidDiagram }
  | { ok: false; message: string };

/** Renders past this many distinct diagrams render again when shown. */
export const MERMAID_CACHE_LIMIT = 64;
/** A render that takes longer fails, so a stuck one frees the queue. */
export const MERMAID_RENDER_TIMEOUT_MS = 10_000;

// Mermaid writes these keyframes; any other is a source's own and would
// apply to the whole page.
const MERMAID_KEYFRAMES = new Set(["dash", "edge-animation-frame"]);
/** A subgraph title's distance from the subgraph's start edge, in px. */
const CLUSTER_TITLE_INSET = 8;

/** The parts of a `CSSRule` (and its subtypes) that the filter reads. */
interface ParsedCssRule {
  type: number;
  cssText: string;
  /** Style rules. */
  selectorText?: string;
  /** Keyframes rules. */
  name?: string;
  /** Grouping rules such as `@media`. */
  cssRules?: Iterable<ParsedCssRule>;
}

/**
 * The CSS of a diagram's `<style>`, from its parsed `rules`, without any
 * rule that could reach outside the diagram: style rules whose every
 * selector starts at `#scopeId`, `@media` and `@supports` rules that hold
 * only such rules, and Mermaid's own keyframes. Everything else (`@import`,
 * `@font-face`, other keyframes, page selectors) is dropped.
 */
export function scopedDiagramCss(
  rules: Iterable<ParsedCssRule>,
  scopeId: string
): string {
  const scope = `#${scopeId}`;
  const scoped = (selectorText: string): boolean => {
    // Selectors split at commas outside brackets, parentheses and quotes.
    const selectors: string[] = [];
    let depth = 0;
    let quote = "";
    let current = "";
    for (const character of selectorText) {
      if (quote) {
        if (character === quote) quote = "";
      } else if (character === '"' || character === "'") quote = character;
      else if (character === "(" || character === "[") depth += 1;
      else if (character === ")" || character === "]") depth -= 1;
      else if (character === "," && depth === 0) {
        selectors.push(current.trim());
        current = "";
        continue;
      }
      current += character;
    }
    selectors.push(current.trim());
    return selectors.every(
      (selector) =>
        selector.startsWith(scope) &&
        !/[\w-]/.test(selector.charAt(scope.length))
    );
  };
  const keep = (rule: ParsedCssRule): boolean => {
    if (rule.type === CSSRule.STYLE_RULE)
      return scoped(rule.selectorText ?? "");
    if (rule.type === CSSRule.MEDIA_RULE || rule.type === CSSRule.SUPPORTS_RULE)
      return Array.from(rule.cssRules ?? []).every(keep);
    return (
      rule.type === CSSRule.KEYFRAMES_RULE &&
      MERMAID_KEYFRAMES.has(rule.name ?? "")
    );
  };
  return Array.from(rules)
    .filter(keep)
    .map((rule) => rule.cssText)
    .join("\n");
}

const cache = new Map<
  string,
  { promise: Promise<MermaidRender>; result?: MermaidRender }
>();
// Mermaid keeps global state while it renders, so one render runs at a time.
let queue: Promise<unknown> = Promise.resolve();
let renderCount = 0;
// The interface font of the latest render request.
let lastFont = "";

function cacheKey(source: string, theme: MermaidTheme, font: string): string {
  return `${theme}\n${font}\n${source}`;
}

/**
 * The finished render of `source` in `theme`, if one is cached for the
 * interface font of the latest request. Only reads.
 */
export function cachedMermaid(
  source: string,
  theme: MermaidTheme
): MermaidRender | undefined {
  return cache.get(cacheKey(source, theme, lastFont))?.result;
}

async function renderNow(
  source: string,
  fontFamily: string
): Promise<{ render: MermaidRender; theme: MermaidTheme }> {
  // One render per task, so many diagrams never hold the page for long.
  await new Promise((resolve) => setTimeout(resolve));
  const [{ default: mermaid }, { default: DOMPurify }] = await Promise.all([
    import("mermaid"),
    import("dompurify"),
  ]);
  // The page's theme now. next-themes sets its class in an effect that runs
  // after the effect that asked for this render, so it can differ.
  const theme: MermaidTheme = document.documentElement.classList.contains(
    "dark"
  )
    ? "dark"
    : "light";
  const style = getComputedStyle(document.documentElement);
  // Token values can be any CSS colour (`gray`, `#fff9`): the browser
  // computes each one to rgb() on a probe.
  const probe = document.body.appendChild(document.createElement("span"));

  renderCount += 1;
  const id = `onyx-mermaid-${renderCount}`;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const config = mermaidThemeConfig(
      (name) => {
        const value = style.getPropertyValue(`--${name}`).trim();
        if (!value) return "";
        probe.style.color = value;
        return getComputedStyle(probe).color;
      },
      { dark: theme === "dark", fontFamily }
    );
    probe.remove();
    mermaid.initialize({
      ...config,
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      // SVG text, so the sanitizer keeps every label.
      htmlLabels: false,
      // A source's `%%{init}%%` cannot change these: script, HTML labels and
      // its own CSS would reach the page, and the rest keeps the Onyx look.
      secure: [
        "secure",
        "securityLevel",
        "startOnLoad",
        "maxTextSize",
        "suppressErrorRendering",
        "maxEdges",
        "htmlLabels",
        "themeCSS",
        "themeVariables",
        "theme",
        "look",
        "fontFamily",
        "altFontFamily",
      ],
    });
    const { svg } = await Promise.race([
      mermaid.render(id, source),
      new Promise<never>((_, reject) => {
        timer = setTimeout(
          () => reject(new Error("")),
          MERMAID_RENDER_TIMEOUT_MS
        );
      }),
    ]);
    // The sanitizer drops HTML labels (math, some diagram types): showing
    // the diagram without them would leave out content.
    if (/<foreignObject/i.test(svg))
      return { render: { ok: false, message: "" }, theme };
    const element = DOMPurify.sanitize(svg, {
      USE_PROFILES: { svg: true, svgFilters: true },
      RETURN_DOM_FRAGMENT: true,
    }).querySelector("svg");
    if (!element) return { render: { ok: false, message: "" }, theme };
    // No link leaves the chat or takes a tab stop: links keep their text,
    // and only references inside the diagram stay.
    for (const link of Array.from(element.querySelectorAll("a"))) {
      link.replaceWith(...Array.from(link.childNodes));
    }
    for (const node of [
      element,
      ...Array.from(element.querySelectorAll("*")),
    ]) {
      for (const attribute of Array.from(node.attributes)) {
        if (attribute.localName === "href" && !attribute.value.startsWith("#"))
          node.removeAttributeNode(attribute);
      }
    }
    const labelY = (label: Element) =>
      /translate\([^,]*,\s*([^)]+)\)/.exec(
        label.getAttribute("transform") ?? ""
      )?.[1] ?? "0";
    // Mermaid sets a state's label at the start of its box: centre it.
    for (const label of Array.from(
      element.querySelectorAll(".statediagram-state > g.label")
    )) {
      label.setAttribute("transform", `translate(0, ${labelY(label)})`);
      for (const text of Array.from(label.querySelectorAll("text, tspan")))
        text.setAttribute("text-anchor", "middle");
    }
    // A subgraph's title sits at its top start, out of the way of the edges
    // that enter the subgraph's middle.
    for (const cluster of Array.from(element.querySelectorAll(".cluster"))) {
      const box = cluster.querySelector(":scope > rect");
      const label = cluster.querySelector(":scope > .cluster-label");
      if (!box || !label) continue;
      const x = Number(box.getAttribute("x") ?? 0) + CLUSTER_TITLE_INSET;
      label.setAttribute("transform", `translate(${x}, ${labelY(label)})`);
    }
    for (const sheet of Array.from(element.querySelectorAll("style"))) {
      const parsed = new CSSStyleSheet();
      parsed.replaceSync(sheet.textContent ?? "");
      sheet.textContent = scopedDiagramCss(parsed.cssRules, id);
    }
    const [, , width = 0, height = 0] = (element.getAttribute("viewBox") ?? "")
      .split(/[\s,]+/)
      .map(Number);
    element.removeAttribute("style");
    element.style.backgroundColor = String(config.themeVariables.background);
    // The element that shows it is the image, labelled with this title.
    element.setAttribute("aria-hidden", "true");
    element.setAttribute("width", String(width));
    element.setAttribute("height", String(height));
    return {
      render: {
        ok: true,
        diagram: {
          // XML, so a download is a valid file with its namespaces.
          svg: new XMLSerializer().serializeToString(element),
          title:
            element.querySelector(":scope > title")?.textContent?.trim() ||
            undefined,
          description:
            element.querySelector(":scope > desc")?.textContent?.trim() ||
            undefined,
          width,
          height,
        },
      },
      theme,
    };
  } catch (error) {
    const message =
      error instanceof Error
        ? error.message
        : typeof error === "string"
          ? error
          : "";
    // Its first line, such as "Parse error on line 2".
    return {
      render: {
        ok: false,
        message: (message.trim().split("\n")[0] ?? "")
          .replace(/:$/, "")
          .slice(0, 200),
      },
      theme,
    };
  } finally {
    clearTimeout(timer);
    probe.remove();
    // Mermaid leaves its scratch nodes in the body when a render fails.
    for (const scratch of [id, `d${id}`, `i${id}`]) {
      document.getElementById(scratch)?.remove();
    }
  }
}

/**
 * Renders `source` to SVG with Mermaid, which loads on first use. Renders
 * run one at a time, each in its own task and for at most
 * `MERMAID_RENDER_TIMEOUT_MS`. They are cached by source, theme and
 * interface font, so a remount or a second view never renders again.
 */
export function renderMermaid(
  source: string,
  theme: MermaidTheme
): Promise<MermaidRender> {
  const fontFamily =
    getComputedStyle(document.documentElement)
      .getPropertyValue("--font-interface")
      .trim() || "sans-serif";
  lastFont = fontFamily;
  const key = cacheKey(source, theme, fontFamily);
  const cached = cache.get(key);
  if (cached) {
    cache.delete(key);
    cache.set(key, cached);
    return cached.promise;
  }
  const task = () => renderNow(source, fontFamily);
  const run = queue.then(task, task);
  queue = run.catch(() => undefined);
  const entry: { promise: Promise<MermaidRender>; result?: MermaidRender } = {
    promise: run.then(({ render }) => render),
  };
  cache.set(key, entry);
  run.then(
    (done) => {
      entry.result = done.render;
      // Drawn in another theme than asked for: not this key's render.
      if (done.theme !== theme && cache.get(key) === entry) cache.delete(key);
    },
    // A failed import is not a property of the source: try again next time.
    () => {
      if (cache.get(key) === entry) cache.delete(key);
    }
  );
  const oldest = cache.keys().next().value;
  if (cache.size > MERMAID_CACHE_LIMIT && oldest !== undefined) {
    cache.delete(oldest);
  }
  return entry.promise;
}
