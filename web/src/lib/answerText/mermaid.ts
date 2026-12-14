"use client";

export type MermaidTheme = "light" | "dark";

export interface MermaidDiagram {
  /** Sanitized SVG markup, sized to its view box. */
  svg: string;
  /** The source's `accTitle`. */
  title?: string;
  /** The source's `accDescr`. */
  description?: string;
  /** The view box size, in pixels. */
  width: number;
  height: number;
  /** The panel colour behind the diagram, for a downloaded copy. */
  background: string;
}

export type MermaidRender =
  | { ok: true; diagram: MermaidDiagram }
  | { ok: false; message: string };

type Tokens = Record<string, string | undefined>;

const HEX_COLOR = /^#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;

// Categorical fills for pie slices, mind map branches, timeline sections.
const CATEGORY_HUES = [
  "blue",
  "purple",
  "green",
  "amber",
  "orange",
  "red",
  "cyan",
  "lime",
  "yellow",
];

/**
 * Mermaid `base` theme variables built from Onyx design tokens (CSS custom
 * property names to `#hex` values), so diagrams use the app's surfaces,
 * borders, text colours and font.
 */
export function mermaidThemeVariables(
  tokens: Tokens,
  { dark, fontFamily }: { dark: boolean; fontFamily: string }
): Record<string, string | boolean> {
  const channels = (hex: string): number[] => {
    const digits = HEX_COLOR.exec(hex.trim())?.[1] ?? "808080";
    const full =
      digits.length <= 4
        ? digits
            .split("")
            .map((digit) => digit + digit)
            .join("")
        : digits;
    return (full.match(/../g) ?? []).map((pair) => parseInt(pair, 16));
  };
  // The surface of a code panel in answer text.
  const background =
    tokens[dark ? "--background-neutral-01" : "--background-tint-00"] ??
    (dark ? "#1a1a1a" : "#ffffff");
  const backdrop = channels(background);
  // Opaque, painted over the panel: Mermaid derives shades from its colours,
  // which goes wrong for translucent ones such as the text tokens.
  const color = (name: string): string => {
    const [r = 0, g = 0, b = 0, a = 255] = channels(
      tokens[`--${name}`] ?? "#808080"
    );
    const alpha = a / 255;
    return `#${[r, g, b]
      .map((channel, index) =>
        Math.round(channel * alpha + (backdrop[index] ?? 0) * (1 - alpha))
          .toString(16)
          .padStart(2, "0")
      )
      .join("")}`;
  };

  const text = color("text-05");
  const mutedText = color("text-04");
  const line = color("text-03");
  const node = color(dark ? "background-neutral-02" : "background-tint-01");
  const border = color("border-02");
  const group = color("background-tint-01");
  const strong = color("background-tint-03");

  const categories: Record<string, string> = {};
  for (let index = 0; index < 12; index++) {
    const hue = CATEGORY_HUES[index % CATEGORY_HUES.length];
    const fill = color(`theme-${hue}-02`);
    const accent = color(`theme-${hue}-05`);
    categories[`cScale${index}`] = fill;
    categories[`cScaleLabel${index}`] = text;
    categories[`cScalePeer${index}`] = accent;
    categories[`cScaleInv${index}`] = accent;
    categories[`pie${index + 1}`] = fill;
    categories[`fillType${index}`] = fill;
  }

  return {
    darkMode: dark,
    background,
    fontFamily,
    fontSize: "14px",
    dropShadow: "none",
    useGradient: false,

    primaryColor: node,
    primaryTextColor: text,
    primaryBorderColor: border,
    secondaryColor: strong,
    secondaryTextColor: text,
    secondaryBorderColor: border,
    tertiaryColor: group,
    tertiaryTextColor: text,
    tertiaryBorderColor: border,
    mainBkg: node,
    nodeBorder: border,
    nodeTextColor: text,
    textColor: mutedText,
    titleColor: text,
    lineColor: line,
    defaultLinkColor: line,
    arrowheadColor: line,
    edgeLabelBackground: background,
    clusterBkg: group,
    clusterBorder: border,

    noteBkgColor: color("theme-amber-01"),
    noteBorderColor: color("theme-amber-02"),
    noteTextColor: text,

    actorBkg: node,
    actorBorder: border,
    actorTextColor: text,
    actorLineColor: border,
    signalColor: mutedText,
    signalTextColor: text,
    labelBoxBkgColor: group,
    labelBoxBorderColor: border,
    labelTextColor: text,
    loopTextColor: mutedText,
    activationBkgColor: strong,
    activationBorderColor: border,
    sequenceNumberColor: background,

    classText: text,
    labelBackgroundColor: background,
    stateBkg: node,
    stateLabelColor: text,
    transitionColor: line,
    transitionLabelColor: mutedText,
    compositeBackground: group,
    compositeTitleBackground: strong,
    compositeBorder: border,
    altBackground: strong,
    innerEndBackground: border,
    specialStateColor: line,

    attributeBackgroundColorOdd: group,
    attributeBackgroundColorEven: background,
    rowOdd: group,
    rowEven: background,

    sectionBkgColor: group,
    altSectionBkgColor: background,
    sectionBkgColor2: node,
    gridColor: color("border-01"),
    taskBkgColor: color("theme-blue-02"),
    taskBorderColor: color("theme-blue-05"),
    taskTextColor: text,
    taskTextLightColor: text,
    taskTextDarkColor: text,
    taskTextOutsideColor: mutedText,
    activeTaskBkgColor: color("theme-blue-01"),
    activeTaskBorderColor: color("theme-blue-05"),
    doneTaskBkgColor: strong,
    doneTaskBorderColor: border,
    critBkgColor: color("theme-red-02"),
    critBorderColor: color("theme-red-05"),
    todayLineColor: color("theme-red-05"),

    ...categories,
    scaleLabelColor: text,
    pieTitleTextSize: "16px",
    pieSectionTextSize: "13px",
    pieLegendTextSize: "14px",
    pieTitleTextColor: text,
    pieSectionTextColor: text,
    pieLegendTextColor: mutedText,
    pieStrokeColor: background,
    pieStrokeWidth: "2px",
    pieOuterStrokeColor: border,
    pieOuterStrokeWidth: "1px",
    pieOpacity: "1",
  };
}

/** The first line of a Mermaid error, such as "Parse error on line 2". */
function shortMessage(error: unknown): string {
  const message =
    error instanceof Error
      ? error.message
      : typeof error === "string"
        ? error
        : "";
  return (message.trim().split("\n")[0] ?? "").replace(/:$/, "").slice(0, 200);
}

/** Renders past this many distinct diagrams render again when shown. */
export const MERMAID_CACHE_LIMIT = 64;

const cache = new Map<
  string,
  { promise: Promise<MermaidRender>; result?: MermaidRender }
>();
// Mermaid keeps global state while it renders, so one render runs at a time.
let queue: Promise<unknown> = Promise.resolve();
let renderCount = 0;

function cacheKey(source: string, theme: MermaidTheme): string {
  return `${theme}\n${source}`;
}

/** The finished render of `source`, if one is cached. */
export function cachedMermaid(
  source: string,
  theme: MermaidTheme
): MermaidRender | undefined {
  return cache.get(cacheKey(source, theme))?.result;
}

async function renderNow(
  source: string,
  theme: MermaidTheme
): Promise<MermaidRender> {
  const [{ default: mermaid }, { default: DOMPurify }, tokens] =
    await Promise.all([
      import("mermaid"),
      import("dompurify"),
      import("@onyx-ai/shared/native"),
    ]);
  const dark = theme === "dark";
  const fontFamily =
    getComputedStyle(document.documentElement)
      .getPropertyValue("--font-interface")
      .trim() || "sans-serif";
  const themeVariables = mermaidThemeVariables(
    dark ? tokens.varsDark : tokens.varsLight,
    { dark, fontFamily }
  );
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: "strict",
    theme: "base",
    look: "neo",
    themeVariables,
    // Rounded like Onyx cards: flowchart boxes are square in every look.
    themeCSS:
      '.node[id*="-flowchart-"] > rect.basic.label-container { rx: 6px; ry: 6px; }',
    fontFamily,
    // SVG text, so the sanitizer can keep labels without HTML in the SVG.
    htmlLabels: false,
    suppressErrorRendering: true,
  });

  try {
    await mermaid.parse(source);
  } catch (error) {
    return { ok: false, message: shortMessage(error) };
  }

  renderCount += 1;
  const id = `onyx-mermaid-${renderCount}`;
  try {
    const { svg } = await mermaid.render(id, source);
    const fragment = DOMPurify.sanitize(svg, {
      USE_PROFILES: { svg: true, svgFilters: true },
      RETURN_DOM_FRAGMENT: true,
    });
    const element = fragment.querySelector("svg");
    if (!element) return { ok: false, message: "" };
    const [, , width = 0, height = 0] = (element.getAttribute("viewBox") ?? "")
      .split(/[\s,]+/)
      .map(Number);
    element.removeAttribute("style");
    // The element that shows it is the image, labelled with this title.
    element.setAttribute("aria-hidden", "true");
    element.setAttribute("width", String(width));
    element.setAttribute("height", String(height));
    if (!element.hasAttribute("xmlns")) {
      element.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    }
    return {
      ok: true,
      diagram: {
        svg: element.outerHTML,
        title:
          element.querySelector(":scope > title")?.textContent?.trim() ||
          undefined,
        description:
          element.querySelector(":scope > desc")?.textContent?.trim() ||
          undefined,
        width,
        height,
        background: String(themeVariables.background),
      },
    };
  } catch (error) {
    return { ok: false, message: shortMessage(error) };
  } finally {
    // Mermaid leaves its scratch nodes in the body when a render fails.
    for (const scratch of [id, `d${id}`, `i${id}`]) {
      document.getElementById(scratch)?.remove();
    }
  }
}

/**
 * Renders `source` to SVG with Mermaid, which loads on first use. Renders
 * run one at a time and are cached by source and theme, so a remount or a
 * second view never renders again.
 */
export function renderMermaid(
  source: string,
  theme: MermaidTheme
): Promise<MermaidRender> {
  const key = cacheKey(source, theme);
  const cached = cache.get(key);
  if (cached) {
    cache.delete(key);
    cache.set(key, cached);
    return cached.promise;
  }
  const task = () => renderNow(source, theme);
  const promise = queue.then(task, task);
  queue = promise.catch(() => undefined);
  const entry: { promise: Promise<MermaidRender>; result?: MermaidRender } = {
    promise,
  };
  cache.set(key, entry);
  promise.then(
    (result) => {
      entry.result = result;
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
  return promise;
}
