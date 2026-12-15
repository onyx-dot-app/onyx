export type MermaidTheme = "light" | "dark";

export interface MermaidDiagram {
  /** Sanitized SVG markup, sized to its view box, on the panel's colour. */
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

/** The text size of every diagram, in pixels. */
export const MERMAID_FONT_SIZE = 14;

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
 * Mermaid `base` theme variables built from Onyx design tokens: `token`
 * gives a token's value by name, without `--`. Diagrams use the app's
 * surfaces, borders, text colours and font.
 */
export function mermaidThemeVariables(
  token: (name: string) => string,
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
    token(dark ? "background-neutral-01" : "background-tint-00") ||
    (dark ? "#1a1a1a" : "#ffffff");
  const backdrop = channels(background);
  // Opaque, painted over the panel at `weight`: Mermaid derives shades from
  // its colours, which goes wrong for translucent ones such as the text
  // tokens.
  const color = (name: string, weight = 1): string => {
    const [r = 0, g = 0, b = 0, a = 255] = channels(token(name) || "#808080");
    const alpha = (a / 255) * weight;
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
  const node = color(dark ? "background-neutral-03" : "background-tint-01");
  const group = color(dark ? "background-neutral-02" : "background-tint-02");
  const strong = color(dark ? "background-neutral-04" : "background-tint-03");
  const border = color(dark ? "border-03" : "border-02");
  const subtleLine = color(dark ? "border-02" : "border-01");
  // Light pastels hold dark text; in the dark, a soft step of each hue
  // holds light text.
  const hue = (name: string) =>
    dark ? color(`theme-${name}-05`, 0.35) : color(`theme-${name}-02`);
  const accent = (name: string) => color(`theme-${name}-05`);

  const categories: Record<string, string> = {};
  for (let index = 0; index < 12; index++) {
    const name = CATEGORY_HUES[index % CATEGORY_HUES.length] ?? "blue";
    categories[`cScale${index}`] = hue(name);
    categories[`cScaleLabel${index}`] = text;
    categories[`cScalePeer${index}`] = accent(name);
    categories[`cScaleInv${index}`] = accent(name);
    categories[`pie${index + 1}`] = hue(name);
    categories[`fillType${index}`] = hue(name);
  }

  return {
    darkMode: dark,
    background,
    fontFamily,
    fontSize: `${MERMAID_FONT_SIZE}px`,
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

    noteBkgColor: node,
    noteBorderColor: accent("amber"),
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
    attributeBackgroundColorEven: node,
    rowOdd: group,
    rowEven: node,

    sectionBkgColor: group,
    altSectionBkgColor: background,
    sectionBkgColor2: group,
    gridColor: subtleLine,
    taskBkgColor: hue("blue"),
    taskBorderColor: accent("blue"),
    taskTextColor: text,
    taskTextLightColor: text,
    taskTextDarkColor: text,
    taskTextOutsideColor: mutedText,
    activeTaskBkgColor: hue("purple"),
    activeTaskBorderColor: accent("purple"),
    doneTaskBkgColor: strong,
    doneTaskBorderColor: border,
    critBkgColor: hue("red"),
    critBorderColor: accent("red"),
    todayLineColor: accent("red"),

    ...categories,
    git0: hue("blue"),
    scaleLabelColor: text,
    pieTitleTextSize: `${MERMAID_FONT_SIZE}px`,
    pieSectionTextSize: `${MERMAID_FONT_SIZE - 1}px`,
    pieLegendTextSize: `${MERMAID_FONT_SIZE}px`,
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

/** Renders past this many distinct diagrams render again when shown. */
export const MERMAID_CACHE_LIMIT = 64;

// Mermaid writes these keyframes; any other is a source's own and would
// apply to the whole page.
const MERMAID_KEYFRAMES = new Set(["dash", "edge-animation-frame"]);
// At-rules whose rules stay inside the diagram's scope.
const SCOPED_AT_RULES = new Set(["media", "supports"]);

const cache = new Map<
  string,
  { promise: Promise<MermaidRender>; result?: MermaidRender }
>();
// Mermaid keeps global state while it renders, so one render runs at a time.
let queue: Promise<unknown> = Promise.resolve();
let renderCount = 0;

function cacheKey(source: string, theme: MermaidTheme, font: string): string {
  return `${theme}\n${font}\n${source}`;
}

/** The interface font, which diagrams use and lay out their text with. */
function interfaceFont(): string {
  if (typeof document === "undefined") return "";
  return (
    getComputedStyle(document.documentElement)
      .getPropertyValue("--font-interface")
      .trim() || "sans-serif"
  );
}

/**
 * The finished render of `source` in `theme` and the current interface
 * font, if one is cached. A read keeps the entry in the cache longest.
 */
export function cachedMermaid(
  source: string,
  theme: MermaidTheme
): MermaidRender | undefined {
  const key = cacheKey(source, theme, interfaceFont());
  const entry = cache.get(key);
  if (!entry?.result) return undefined;
  cache.delete(key);
  cache.set(key, entry);
  return entry.result;
}

async function renderNow(
  source: string,
  theme: MermaidTheme,
  fontFamily: string
): Promise<MermaidRender> {
  // One render per task, so many diagrams never hold the page for long.
  await new Promise((resolve) => setTimeout(resolve));
  const [{ default: mermaid }, { default: DOMPurify }] = await Promise.all([
    import("mermaid"),
    import("dompurify"),
  ]);
  const dark = theme === "dark";
  // Read after the awaits: next-themes sets the theme class on the page in
  // an effect that runs after the effect that asked for this render.
  const style = getComputedStyle(document.documentElement);
  const themeVariables = mermaidThemeVariables(
    (name) => style.getPropertyValue(`--${name}`).trim(),
    { dark, fontFamily }
  );
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: "strict",
    suppressErrorRendering: true,
    // A source's `%%{init}%%` cannot change these: HTML labels and its own
    // CSS would reach the page.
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
      "fontFamily",
      "altFontFamily",
    ],
    // SVG text, so the sanitizer keeps every label.
    htmlLabels: false,
    theme: "base",
    look: "neo",
    themeVariables,
    fontFamily,
    fontSize: MERMAID_FONT_SIZE,
    themeCSS: [
      // Flowchart boxes rounded like state nodes and Onyx cards.
      `.node[id*="-flowchart-"] > rect.basic.label-container { rx: 6px; ry: 6px; }`,
      // One title style across diagram types.
      `.titleText, .pieTitleText, text[font-size="4ex"] { font-size: ${MERMAID_FONT_SIZE}px !important; font-weight: 600 !important; fill: ${themeVariables.titleColor} !important; }`,
      // Edge labels sit on the panel, as in flowcharts.
      `.edgeLabel .label rect, .edgeLabel rect.background { fill: ${themeVariables.background} !important; }`,
      // Thin grey branches and axis; the colour stays on the nodes.
      `.edge[class*="section-edge"], .lineWrapper line { stroke: ${themeVariables.lineColor} !important; stroke-width: 1.5px !important; }`,
      `.eventWrapper { filter: none !important; }`,
    ].join("\n"),
    flowchart: { subGraphTitleMargin: { top: 4, bottom: 12 } },
    sequence: {
      actorFontSize: MERMAID_FONT_SIZE,
      messageFontSize: MERMAID_FONT_SIZE,
      noteFontSize: MERMAID_FONT_SIZE - 1,
    },
    gantt: {
      // About the width of the chat column, so labels keep their size.
      useWidth: 720,
      fontSize: MERMAID_FONT_SIZE - 1,
      sectionFontSize: MERMAID_FONT_SIZE - 1,
    },
    er: { fontSize: MERMAID_FONT_SIZE },
    state: { fontSize: MERMAID_FONT_SIZE },
    timeline: { taskFontSize: MERMAID_FONT_SIZE },
  });

  renderCount += 1;
  const id = `onyx-mermaid-${renderCount}`;
  try {
    const { svg } = await mermaid.render(id, source);
    // The sanitizer drops HTML labels (math, some diagram types): showing
    // the diagram without them would leave out content.
    if (/<foreignObject/i.test(svg)) return { ok: false, message: "" };
    const element = DOMPurify.sanitize(svg, {
      USE_PROFILES: { svg: true, svgFilters: true },
      RETURN_DOM_FRAGMENT: true,
    }).querySelector("svg");
    if (!element) return { ok: false, message: "" };
    for (const sheet of Array.from(element.querySelectorAll("style"))) {
      const css = sheet.textContent ?? "";
      let kept = "";
      let depth = 0;
      for (let index = 0; index < css.length;) {
        if (css[index] !== "@" || depth > 0) {
          if (css[index] === "{") depth += 1;
          else if (css[index] === "}") depth = Math.max(0, depth - 1);
          kept += css[index];
          index += 1;
          continue;
        }
        let end = index;
        let braces = 0;
        for (; end < css.length; end++) {
          if (css[end] === ";" && braces === 0) break;
          if (css[end] === "{") braces += 1;
          if (css[end] === "}" && --braces === 0) break;
        }
        const rule = css.slice(index, end + 1);
        const [, name = "", ident = ""] =
          /^@([\w-]+)\s*([\w-]*)/.exec(rule) ?? [];
        if (
          SCOPED_AT_RULES.has(name) ||
          (name === "keyframes" && MERMAID_KEYFRAMES.has(ident))
        )
          kept += rule;
        index = end + 1;
      }
      sheet.textContent = kept;
    }
    const [, , width = 0, height = 0] = (element.getAttribute("viewBox") ?? "")
      .split(/[\s,]+/)
      .map(Number);
    element.removeAttribute("style");
    element.style.backgroundColor = String(themeVariables.background);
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
      },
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
      ok: false,
      message: (message.trim().split("\n")[0] ?? "")
        .replace(/:$/, "")
        .slice(0, 200),
    };
  } finally {
    // Mermaid leaves its scratch nodes in the body when a render fails.
    for (const scratch of [id, `d${id}`, `i${id}`]) {
      document.getElementById(scratch)?.remove();
    }
  }
}

/**
 * Renders `source` to SVG with Mermaid, which loads on first use. Renders
 * run one at a time, each in its own task, and are cached by source, theme
 * and interface font, so a remount or a second view never renders again.
 */
export function renderMermaid(
  source: string,
  theme: MermaidTheme
): Promise<MermaidRender> {
  const fontFamily = interfaceFont();
  const key = cacheKey(source, theme, fontFamily);
  const cached = cache.get(key);
  if (cached) {
    cache.delete(key);
    cache.set(key, cached);
    return cached.promise;
  }
  const task = () => renderNow(source, theme, fontFamily);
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
