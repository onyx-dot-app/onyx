import { mermaidThemeConfig } from "@/lib/answerText/mermaidTheme";
import { readThemeTokens } from "@/lib/appearance/themeTokens";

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

interface RenderEntry {
  promise: Promise<MermaidRender>;
  result?: MermaidRender;
}

// Renders by source and theme, for the interface font they were drawn in.
const cache = {
  font: "",
  entries: new Map<string, RenderEntry>(),
};
// Mermaid keeps global state while it renders, so one render runs at a time.
let queue: Promise<unknown> = Promise.resolve();
// The latest `mermaid.render`, which can outlast our time limit: Mermaid
// runs its renders one at a time too, so the next one waits for it.
let mermaidRender: Promise<unknown> = Promise.resolve();
let renderCount = 0;
// A render that ran out of time: not a property of the source, so the next
// request tries again.
const TIMED_OUT = new Error("The diagram took too long to render");

/** The finished render of `source` in `theme`, if one is cached. Only reads. */
export function cachedMermaid(
  source: string,
  theme: MermaidTheme
): MermaidRender | undefined {
  return cache.entries.get(`${theme}\n${source}`)?.result;
}

function pageTheme(): MermaidTheme {
  return document.documentElement.classList.contains("dark") ? "dark" : "light";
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
  const theme = pageTheme();
  const token = readThemeTokens();
  // Token values can be any CSS colour (`gray`, `#fff9`): the browser
  // computes each one to rgb() on a probe. A theme error rejects, like a
  // failed import: it is not a property of the source.
  const probe = document.body.appendChild(document.createElement("span"));
  let config: ReturnType<typeof mermaidThemeConfig>;
  try {
    config = mermaidThemeConfig(
      (name) => {
        const value = token(name);
        if (!value) return "";
        probe.style.color = value;
        return getComputedStyle(probe).color;
      },
      { dark: theme === "dark", fontFamily }
    );
  } finally {
    probe.remove();
  }
  await mermaidRender;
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

  renderCount += 1;
  const id = `onyx-mermaid-${renderCount}`;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const rendering = mermaid.render(id, source);
    mermaidRender = rendering.catch(() => undefined);
    const { svg } = await Promise.race([
      rendering,
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(TIMED_OUT), MERMAID_RENDER_TIMEOUT_MS);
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
    // Best effort on Mermaid's markup, which can change: each fix applies
    // only where the markup has the shape it expects.
    const labelY = (label: Element) =>
      /^translate\([^,]*,\s*([^)]+)\)$/.exec(
        label.getAttribute("transform") ?? ""
      )?.[1];
    // Mermaid sets a state's label at the start of its box: centre it.
    for (const label of Array.from(
      element.querySelectorAll(".statediagram-state > g.label")
    )) {
      const y = labelY(label);
      if (y === undefined) continue;
      label.setAttribute("transform", `translate(0, ${y})`);
      for (const text of Array.from(label.querySelectorAll("text, tspan")))
        text.setAttribute("text-anchor", "middle");
    }
    // A subgraph's title sits at its top start, out of the way of the edges
    // that enter the subgraph's middle.
    for (const cluster of Array.from(element.querySelectorAll(".cluster"))) {
      const left = Number(
        cluster.querySelector(":scope > rect")?.getAttribute("x") ?? NaN
      );
      const label = cluster.querySelector(":scope > .cluster-label");
      const y = label && labelY(label);
      if (!label || y === undefined || Number.isNaN(left)) continue;
      label.setAttribute(
        "transform",
        `translate(${left + CLUSTER_TITLE_INSET}, ${y})`
      );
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
    if (error === TIMED_OUT) throw error;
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
    // Mermaid leaves its scratch nodes in the body when a render fails.
    for (const scratch of [id, `d${id}`, `i${id}`]) {
      document.getElementById(scratch)?.remove();
    }
  }
}

/**
 * Renders `source` to SVG with Mermaid, which loads on first use. Renders
 * run one at a time, each in its own task and for at most
 * `MERMAID_RENDER_TIMEOUT_MS` of its own time; one that runs out of time
 * rejects and is not cached. Renders are cached by source and theme, and
 * the cache empties when the interface font changes, so a remount or a
 * second view never renders again.
 */
export function renderMermaid(
  source: string,
  theme: MermaidTheme
): Promise<MermaidRender> {
  const fontFamily = readThemeTokens()("font-interface") || "sans-serif";
  if (fontFamily !== cache.font) {
    cache.entries.clear();
    cache.font = fontFamily;
  }
  const key = `${theme}\n${source}`;
  const cached = cache.entries.get(key);
  if (cached) {
    cache.entries.delete(key);
    cache.entries.set(key, cached);
    return cached.promise;
  }
  const task = () => renderNow(source, fontFamily);
  const run = queue.then(task, task);
  queue = run.catch(() => undefined);
  const entry: RenderEntry = {
    promise: run.then(({ render, theme: drawn }) => {
      if (drawn === theme) {
        entry.result = render;
      } else {
        forget();
        // A second switch can reuse this pending request. If its theme
        // is current again, draw with the current tokens before delivery.
        if (pageTheme() === theme) return renderMermaid(source, theme);
      }
      return render;
    }),
  };
  const forget = () => {
    if (cache.entries.get(key) === entry) cache.entries.delete(key);
  };
  cache.entries.set(key, entry);
  run.catch(forget);
  const oldest = cache.entries.keys().next().value;
  if (cache.entries.size > MERMAID_CACHE_LIMIT && oldest !== undefined) {
    cache.entries.delete(oldest);
  }
  return entry.promise;
}
