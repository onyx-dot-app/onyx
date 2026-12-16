import type { MermaidConfig } from "mermaid";
import {
  ANSWER_CATEGORY_TOKENS,
  ANSWER_ROLE_TOKENS,
  paletteTokenName,
} from "@/lib/appearance/answerPalette";

/** The text size of every diagram, in pixels. */
export const MERMAID_FONT_SIZE = 14;
/** Secondary text (axes, notes, edge ends), in pixels. */
const SMALL_FONT_SIZE = 13;
/** The width that wide diagram types lay out to: about the chat column. */
const COLUMN_WIDTH = 720;
/** Mermaid's categorical colour slots (cScale0…11, pie1…12). */
const PALETTE_SIZE = 12;
/**
 * Each category's fill is its colour at this share over the panel: a pastel
 * that holds dark text in the light, a deep tone that holds light text in the
 * dark, at 4.5:1.
 */
const CATEGORY_FILL_WEIGHT = { light: 0.3, dark: 0.42 } as const;

// Named categories of `ANSWER_CATEGORY_TOKENS`, for the Gantt and note roles.
const BLUE = 0;
const PURPLE = 1;
const AMBER = 3;
const RED = 4;

const HEX_COLOR = /^#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
// As a browser computes a colour: rgb(r, g, b) or rgba(r, g, b, a).
const RGB_COLOR =
  /^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)(?:[\s,/]+([\d.]+)(%?))?\s*\)$/i;

/**
 * Mermaid's theme, CSS and type settings for Onyx, built from the design
 * tokens: `token` gives a token's colour by name, without `--`, as `#hex`
 * or as a browser computes it (`rgb()`, `rgba()`); a missing token is an
 * error. Diagrams use the app's surfaces, borders, text colours and font,
 * one text size and one title style across diagram types, and wide types
 * lay out to the chat column.
 */
export function mermaidThemeConfig(
  token: (name: string) => string,
  { dark, fontFamily }: { dark: boolean; fontFamily: string }
) {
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
  // The surface of a code panel in answer text (`styles.css`).
  const backdrop = channels(value("answer-code-surface"));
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
  const mode = dark ? "dark" : "light";
  const role = (name: keyof typeof ANSWER_ROLE_TOKENS) =>
    color(paletteTokenName(ANSWER_ROLE_TOKENS[name], mode));
  const categoryToken = (index: number) =>
    ANSWER_CATEGORY_TOKENS[index % ANSWER_CATEGORY_TOKENS.length] ??
    ANSWER_CATEGORY_TOKENS[0];
  const hue = (index: number) =>
    color(categoryToken(index), CATEGORY_FILL_WEIGHT[mode]);
  const accent = (index: number) => color(categoryToken(index));

  const background = color("answer-code-surface");
  const text = role("text");
  const mutedText = role("mutedText");
  const line = role("line");
  const node = role("node");
  const group = role("surface");
  const strong = role("strong");
  const border = role("border");

  const categories: Record<string, string> = {};
  for (let index = 0; index < PALETTE_SIZE; index++) {
    categories[`cScale${index}`] = hue(index);
    categories[`cScaleLabel${index}`] = text;
    categories[`cScalePeer${index}`] = accent(index);
    categories[`cScaleInv${index}`] = accent(index);
    categories[`pie${index + 1}`] = hue(index);
    categories[`fillType${index}`] = hue(index);
  }

  const themeVariables: Record<string, string | boolean> = {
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
    noteBorderColor: accent(AMBER),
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
    gridColor: role("divider"),
    taskBkgColor: hue(BLUE),
    taskBorderColor: accent(BLUE),
    taskTextColor: text,
    taskTextLightColor: text,
    taskTextDarkColor: text,
    taskTextOutsideColor: mutedText,
    activeTaskBkgColor: hue(PURPLE),
    activeTaskBorderColor: accent(PURPLE),
    doneTaskBkgColor: strong,
    doneTaskBorderColor: border,
    critBkgColor: hue(RED),
    critBorderColor: accent(RED),
    todayLineColor: accent(RED),

    ...categories,
    git0: hue(BLUE),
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
  const { titleColor, lineColor, gridColor } = themeVariables;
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
