import type { MermaidConfig } from "mermaid";

/** The text size of every diagram, in pixels. */
export const MERMAID_FONT_SIZE = 14;
/** Secondary text (axes, notes, edge ends), in pixels. */
const SMALL_FONT_SIZE = 13;
/** The width that wide diagram types lay out to: about the chat column. */
const COLUMN_WIDTH = 720;
/** Mermaid's categorical colour slots (cScale0…11, pie1…12). */
const PALETTE_SIZE = 12;
/**
 * In the dark, each hue is this share of its strongest step over the panel:
 * clear colour that still holds light text at 4.5:1.
 */
const DARK_HUE_WEIGHT = 0.42;

/** Design tokens for each colour role, as `[light, dark]`. */
const ROLE_TOKENS = {
  // The code panel's surface (`styles.css`).
  surface: ["answer-code-surface", "answer-code-surface"],
  text: ["text-05", "text-05"],
  mutedText: ["text-04", "text-04"],
  line: ["text-03", "text-03"],
  node: ["background-tint-01", "background-neutral-03"],
  group: ["background-tint-02", "background-neutral-02"],
  strong: ["background-tint-03", "background-neutral-04"],
  border: ["border-02", "border-03"],
  grid: ["border-01", "border-02"],
} as const satisfies Record<string, readonly [string, string]>;

// Hues for categories, in order; each holds the panel's text at 4.5:1.
const CATEGORY_HUES = ["blue", "purple", "green", "amber", "orange", "red"];

const HEX_COLOR = /^#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
// As a browser computes a colour: rgb(r, g, b) or rgba(r, g, b, a).
const RGB_COLOR =
  /^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)(?:[\s,/]+([\d.]+)(%?))?\s*\)$/i;

/**
 * Mermaid `base` theme variables built from Onyx design tokens: `token`
 * gives a token's colour by name, without `--`, as `#hex` or as a browser
 * computes it (`rgb()`, `rgba()`). Diagrams use the app's surfaces, borders,
 * text colours and font. A missing token is an error.
 */
export function mermaidThemeVariables(
  token: (name: string) => string,
  { dark, fontFamily }: { dark: boolean; fontFamily: string }
): Record<string, string | boolean> {
  const value = (name: string): string => {
    const found = token(name).trim();
    if (!found) throw new Error(`The design token --${name} has no value`);
    return found;
  };
  // [red, green, blue, alpha], each 0 to 255.
  const channels = (colour: string): number[] => {
    const rgb = RGB_COLOR.exec(colour);
    if (rgb) {
      const [, r = "0", g = "0", b = "0", alpha, percent] = rgb;
      const opacity =
        alpha === undefined ? 1 : Number(alpha) / (percent ? 100 : 1);
      return [Number(r), Number(g), Number(b), Math.round(opacity * 255)];
    }
    const digits = HEX_COLOR.exec(colour)?.[1];
    if (!digits) throw new Error(`${colour} is not a colour`);
    const full =
      digits.length <= 4
        ? digits
            .split("")
            .map((digit) => digit + digit)
            .join("")
        : digits;
    return (full.match(/../g) ?? []).map((pair) => parseInt(pair, 16));
  };
  const backdrop = channels(value(ROLE_TOKENS.surface[dark ? 1 : 0]));
  // Opaque, painted over the panel at `weight`: Mermaid derives shades from
  // its colours, which goes wrong for translucent ones such as the text
  // tokens.
  const color = (name: string, weight = 1): string => {
    const [r = 0, g = 0, b = 0, a = 255] = channels(value(name));
    const alpha = (a / 255) * weight;
    return `#${[r, g, b]
      .map((channel, index) =>
        Math.round(channel * alpha + (backdrop[index] ?? 0) * (1 - alpha))
          .toString(16)
          .padStart(2, "0")
      )
      .join("")}`;
  };
  const role = (name: keyof typeof ROLE_TOKENS) =>
    color(ROLE_TOKENS[name][dark ? 1 : 0]);
  // Light pastels hold dark text; in the dark, a step of each hue holds
  // light text.
  const hue = (name: string) =>
    dark
      ? color(`theme-${name}-05`, DARK_HUE_WEIGHT)
      : color(`theme-${name}-02`);
  const accent = (name: string) => color(`theme-${name}-05`);

  const background = role("surface");
  const text = role("text");
  const mutedText = role("mutedText");
  const line = role("line");
  const node = role("node");
  const group = role("group");
  const strong = role("strong");
  const border = role("border");

  const categories: Record<string, string> = {};
  for (let index = 0; index < PALETTE_SIZE; index++) {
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
    innerEndBackground: line,
    specialStateColor: line,

    attributeBackgroundColorOdd: group,
    attributeBackgroundColorEven: node,
    rowOdd: group,
    rowEven: node,

    sectionBkgColor: group,
    altSectionBkgColor: background,
    sectionBkgColor2: group,
    gridColor: role("grid"),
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
    pieSectionTextSize: `${SMALL_FONT_SIZE}px`,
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

/**
 * Mermaid's theme, CSS and type settings for Onyx: colours from the design
 * tokens (see `mermaidThemeVariables`), the app's font, one text size and
 * one title style across diagram types, and wide types laid out to the chat
 * column.
 */
export function mermaidThemeConfig(
  token: (name: string) => string,
  { dark, fontFamily }: { dark: boolean; fontFamily: string }
) {
  const themeVariables = mermaidThemeVariables(token, { dark, fontFamily });
  const { background, titleColor, lineColor, gridColor } = themeVariables;
  return {
    theme: "base",
    look: "neo",
    themeVariables,
    fontFamily,
    fontSize: MERMAID_FONT_SIZE,
    themeCSS: [
      // Flowchart boxes rounded like state nodes and Onyx cards.
      `.node[id*="-flowchart-"] > rect.basic.label-container { rx: 6px; ry: 6px; }`,
      `.titleText, .pieTitleText, text[font-size="4ex"] { font-size: ${MERMAID_FONT_SIZE}px !important; font-weight: 600 !important; fill: ${titleColor} !important; }`,
      // Edge labels sit on the panel, as in flowcharts.
      `.edgeLabel .label rect, .edgeLabel rect.background { fill: ${background} !important; }`,
      `.edgeTerminals text { font-size: ${SMALL_FONT_SIZE}px !important; }`,
      // Thin grey branches and axis; the colour stays on the nodes.
      `.edge[class*="section-edge"], .lineWrapper line { stroke: ${lineColor} !important; stroke-width: 1.5px !important; }`,
      `.eventWrapper { filter: none !important; }`,
      // d3 draws each grid line in currentColor.
      `.grid .tick line { stroke: ${gridColor} !important; }`,
      // The end state, drawn faint by default.
      `[id*="_end-"] path { stroke: ${lineColor} !important; }`,
    ].join("\n"),
    flowchart: { subGraphTitleMargin: { top: 4, bottom: 12 } },
    sequence: {
      actorFontSize: MERMAID_FONT_SIZE,
      messageFontSize: MERMAID_FONT_SIZE,
      noteFontSize: SMALL_FONT_SIZE,
    },
    gantt: {
      useWidth: COLUMN_WIDTH,
      fontSize: SMALL_FONT_SIZE,
      sectionFontSize: SMALL_FONT_SIZE,
    },
    er: { fontSize: MERMAID_FONT_SIZE },
    state: { fontSize: MERMAID_FONT_SIZE },
    timeline: { taskFontSize: MERMAID_FONT_SIZE },
  } satisfies MermaidConfig;
}
