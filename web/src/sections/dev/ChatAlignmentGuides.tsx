"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { SvgColumn } from "@opal/icons";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";

const STORAGE_KEY = "onyx.chatAlignmentGuides";

const railKinds = [
  "edge",
  "flow",
  "content",
  "indent",
  "action",
  "header",
] as const;
const layers = [...railKinds, "textLines", "textPadding", "iconBoxes"] as const;
type RailKind = (typeof railKinds)[number];
type Layer = (typeof layers)[number];

interface Rail {
  kind: RailKind;
  /** Vertical rails run at `x`; the header rule runs across at `y`. */
  axis: "x" | "y";
  at: number;
  /** The text's own padding inside a text rail, shown as a band. */
  band?: number;
  /** An end rail draws its line, band and label before it, toward the
   * text. */
  end?: boolean;
  /** An indent rail's nesting level, from 1. */
  level?: number;
}

/** Text keeps 2px of its own padding inside its rails; icons sit on the
 * rail itself. */
const TEXT_PADDING_PX = 2;

const RAIL_COLORS = {
  edge: "bg-status-info-05",
  flow: "bg-status-success-05",
  content: "bg-status-warning-05",
  indent: "bg-theme-green-05",
  action: "bg-status-error-05",
  header: "bg-theme-primary-05",
} satisfies Record<RailKind, string>;

/** A text's own start padding, drawn as a block before its first glyph. */
interface TextPad {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** Text padding comes in 2px steps up to 6px; any other size is a bug and
 * shows in the error colour. */
function textPadColor(width: number): string {
  switch (width) {
    case 2:
      return "bg-status-warning-05";
    case 4:
      return "bg-status-info-05";
    case 6:
      return "bg-theme-purple-05";
    default:
      return "bg-status-error-05";
  }
}

/** Marks the guides' own overlays and toggles, which they skip. */
const GUIDES_ATTR = "data-chat-guides";

/** The page's visible text nodes, past the guides' own. */
function* pageTextNodes(): Generator<Node> {
  const walker = document.createTreeWalker(
    document.body,
    NodeFilter.SHOW_TEXT,
    {
      acceptNode: (node) =>
        node.parentElement?.closest(`[${GUIDES_ATTR}]`)
          ? NodeFilter.FILTER_REJECT
          : NodeFilter.FILTER_ACCEPT,
    }
  );
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    yield node;
  }
}

/** The viewport box an element shows in, cut by its scrolling or clipping
 * ancestors. Memoised for one frame's measurement. */
type Clip = [left: number, top: number, right: number, bottom: number];

function clipOf(element: Element, cache: Map<Element, Clip>): Clip {
  const known = cache.get(element);
  if (known) return known;
  const parent = element.parentElement;
  let clip: Clip = parent
    ? clipOf(parent, cache)
    : [0, 0, window.innerWidth, window.innerHeight];
  const style = getComputedStyle(element);
  const clipsX = style.overflowX !== "visible";
  const clipsY = style.overflowY !== "visible";
  if (clipsX || clipsY) {
    const rect = element.getBoundingClientRect();
    clip = [
      clipsX ? Math.max(clip[0], rect.left) : clip[0],
      clipsY ? Math.max(clip[1], rect.top) : clip[1],
      clipsX ? Math.min(clip[2], rect.right) : clip[2],
      clipsY ? Math.min(clip[3], rect.bottom) : clip[3],
    ];
  }
  cache.set(element, clip);
  return clip;
}

/** Whether a box of an element shows: inside its clip and not under
 * something painted on top, such as the composer or the header. */
function isShown(element: Element, rect: DOMRect, clip: Clip): boolean {
  if (
    !element.checkVisibility({
      opacityProperty: true,
      visibilityProperty: true,
    })
  )
    return false;
  const left = Math.max(rect.left, clip[0]);
  const right = Math.min(rect.right, clip[2]);
  const top = Math.max(rect.top, clip[1]);
  const bottom = Math.min(rect.bottom, clip[3]);
  if (right - left < 1 || bottom - top < 1) return false;
  // See-through layers on top, such as a row's click target, do not hide it.
  for (const hit of document.elementsFromPoint(
    (left + right) / 2,
    (top + bottom) / 2
  )) {
    if (element.contains(hit) || hit.contains(element)) return true;
    if (!isSeeThrough(hit)) return false;
  }
  return false;
}

function isSeeThrough(element: Element): boolean {
  if (element instanceof SVGElement || element instanceof HTMLImageElement)
    return false;
  const style = getComputedStyle(element);
  return (
    style.backgroundImage === "none" &&
    /^(transparent|rgba\(.*,\s*0\))$/.test(style.backgroundColor) &&
    !Array.from(element.childNodes).some(
      (node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim()
    )
  );
}

/** Caps the work per frame on long chats. */
const MAX_TEXT_PADS = 400;

function textPaddingStart(owner: Element): number {
  const boundary = owner.closest(".opal-line-card-title-text, li");
  for (
    let element: Element | null = owner;
    element;
    element = element.parentElement
  ) {
    const style = getComputedStyle(element);
    if (
      style.backgroundColor !== "rgba(0, 0, 0, 0)" ||
      parseFloat(style.borderInlineStartWidth) > 0
    )
      return 0;
    const width = parseFloat(style.paddingInlineStart);
    if (width > 0) return width;
    if (element === boundary || (!boundary && style.display !== "inline"))
      break;
  }
  return 0;
}

/** The start padding of each visible text on the page. */
function measureTextPads(): TextPad[] {
  const pads: TextPad[] = [];
  const seen = new Set<Element>();
  const rtl = getComputedStyle(document.documentElement).direction === "rtl";
  const clips = new Map<Element, Clip>();
  for (const node of pageTextNodes()) {
    if (pads.length >= MAX_TEXT_PADS) return pads;
    const owner = node.parentElement;
    if (!owner || seen.has(owner) || !node.textContent?.trim()) continue;
    seen.add(owner);
    const width = textPaddingStart(owner);
    if (!(width > 0)) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const line = range.getClientRects()[0];
    if (!line || !isShown(owner, line, clipOf(owner, clips))) continue;
    const glyph = rtl ? line.right : line.left;
    pads.push({
      left: rtl ? glyph : glyph - width,
      top: line.top,
      width,
      height: line.height,
    });
  }
  // List bullets and numbers are drawn ::before the item, with their own
  // padding.
  for (const item of Array.from(document.body.querySelectorAll("li"))) {
    if (pads.length >= MAX_TEXT_PADS) return pads;
    const marker = getComputedStyle(item, "::before");
    if (marker.content === "none" || marker.position !== "absolute") continue;
    const width = parseFloat(marker.paddingInlineStart);
    const inset = parseFloat(marker.insetInlineStart);
    if (!(width > 0) || !Number.isFinite(inset)) continue;
    const range = document.createRange();
    range.selectNodeContents(item);
    const line = range.getClientRects()[0];
    if (!line || !isShown(item, line, clipOf(item, clips))) continue;
    const box = item.getBoundingClientRect();
    pads.push({
      left: rtl ? box.right - inset - width : box.left + inset,
      top: line.top,
      width,
      height: line.height,
    });
  }
  return pads;
}

/** An icon's three boxes: its own frame (the content, usually 16px), the
 * base box its wrapper gives it (usually 20px) and the outer box of the button
 * that holds it (up to 36px). */
interface IconBox {
  content: Box;
  base: Box;
  outer: Box | null;
}

interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** Caps the icons drawn per frame on long chats. */
const MAX_ICON_BOXES = 300;

function boxOf(rect: DOMRect): Box {
  return {
    left: rect.left,
    top: rect.top,
    width: rect.width,
    height: rect.height,
  };
}

/** Base boxes are at most this size; bigger wrappers are buttons or rows. */
const MAX_BASE_PX = 24.5;

/** The outermost label-free wrapper of an icon, up to the base size. */
function baseOf(svg: SVGSVGElement, stop: Element | null): DOMRect {
  let base = svg.getBoundingClientRect();
  for (
    let element = svg.parentElement;
    element && element !== stop;
    element = element.parentElement
  ) {
    const rect = element.getBoundingClientRect();
    if (
      rect.width > MAX_BASE_PX ||
      rect.height > MAX_BASE_PX ||
      element.textContent?.trim()
    )
      break;
    base = rect;
  }
  return base;
}

function sameBox(a: Box, b: Box): boolean {
  return (
    Math.abs(a.left - b.left) < 0.5 &&
    Math.abs(a.top - b.top) < 0.5 &&
    Math.abs(a.width - b.width) < 0.5 &&
    Math.abs(a.height - b.height) < 0.5
  );
}

/** The content, base and outer box of each visible icon on the page. */
function measureIconBoxes(): IconBox[] {
  const boxes: IconBox[] = [];
  const clips = new Map<Element, Clip>();
  for (const svg of Array.from(document.body.querySelectorAll("svg"))) {
    if (boxes.length >= MAX_ICON_BOXES) return boxes;
    // Nested svgs belong to the outer icon.
    if (svg.parentElement?.closest(`svg, [${GUIDES_ATTR}]`)) continue;
    const frame = svg.getBoundingClientRect();
    if (frame.width === 0 || frame.height === 0) continue;
    if (!isShown(svg, frame, clipOf(svg, clips))) continue;
    const button = svg.closest('button, [role="button"], a');
    const base = boxOf(baseOf(svg, button));
    const outer = button ? boxOf(button.getBoundingClientRect()) : null;
    boxes.push({
      content: boxOf(frame),
      base,
      outer: outer && !sameBox(outer, base) ? outer : null,
    });
  }
  return boxes;
}

/** One line of text: its baseline and its x-height and cap-height lines. */
interface TextLine {
  left: number;
  width: number;
  baseline: number;
  xHeight: number;
  capHeight: number;
}

/** Caps the line fragments drawn per frame on long chats. */
const MAX_TEXT_LINES = 1500;

let metricsCanvas: CanvasRenderingContext2D | null = null;
const fontMetrics = new Map<
  string,
  { ascent: number; descent: number; xHeight: number; capHeight: number }
>();

/** The ascent, descent, x-height and cap height of a font, from canvas metrics. */
function metricsOf(style: CSSStyleDeclaration) {
  const font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const known = fontMetrics.get(font);
  if (known) return known;
  metricsCanvas ??= document.createElement("canvas").getContext("2d");
  if (!metricsCanvas) return null;
  metricsCanvas.font = font;
  const box = metricsCanvas.measureText("x");
  const metrics = {
    ascent: box.fontBoundingBoxAscent,
    descent: box.fontBoundingBoxDescent,
    xHeight: box.actualBoundingBoxAscent,
    capHeight: metricsCanvas.measureText("H").actualBoundingBoxAscent,
  };
  fontMetrics.set(font, metrics);
  return metrics;
}

/** The baseline, x-height and cap-height lines of visible page text. */
function measureTextLines(): TextLine[] {
  const lines: TextLine[] = [];
  const clips = new Map<Element, Clip>();
  for (const node of pageTextNodes()) {
    if (lines.length >= MAX_TEXT_LINES) return lines;
    const owner = node.parentElement;
    if (!owner || !node.textContent?.trim()) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const clip = clipOf(owner, clips);
    const rects = Array.from(range.getClientRects()).filter((rect) =>
      isShown(owner, rect, clip)
    );
    if (rects.length === 0) continue;
    const metrics = metricsOf(getComputedStyle(owner));
    if (!metrics) continue;
    for (const rect of rects) {
      // The font's ascent and descent are centred in the fragment's box.
      const baseline =
        rect.top +
        (rect.height - metrics.ascent - metrics.descent) / 2 +
        metrics.ascent;
      lines.push({
        left: rect.left,
        width: rect.width,
        baseline,
        xHeight: baseline - metrics.xHeight,
        capHeight: baseline - metrics.capHeight,
      });
    }
  }
  return lines;
}

function rectOf(selector: string): DOMRect | null {
  return document.querySelector(selector)?.getBoundingClientRect() ?? null;
}

/** Where an element's first glyph starts, past any icon or indent. */
function textStart(element: Element | null | undefined): number | undefined {
  if (!element) return undefined;
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!node.textContent?.trim()) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    const rect = range.getClientRects()[0];
    if (rect) return rect.left;
  }
  return undefined;
}

/** Where an element's text box ends, its padding included. */
function textEnd(element: Element | null | undefined): number | undefined {
  return element?.getBoundingClientRect().right;
}

/** The answer's elements outside any step. */
/** Whether an element lies in the chat column, not in an off-screen or
 * peeking multi-model panel. */
function inColumn(element: Element, column: DOMRect | null): boolean {
  if (!column) return true;
  const rect = element.getBoundingClientRect();
  return rect.left >= column.left - 1 && rect.right <= column.right + 1;
}

function firstInColumn(
  selector: string,
  column: DOMRect | null
): Element | undefined {
  return Array.from(document.querySelectorAll(selector)).find((element) =>
    inColumn(element, column)
  );
}

function answerElements(selector: string, column: DOMRect | null): Element[] {
  return Array.from(
    document.querySelectorAll(`[data-testid="onyx-ai-message"] ${selector}`)
  ).filter(
    (element) =>
      !element.closest("[data-run-step-id]") && inColumn(element, column)
  );
}

/** The key rails of the chat container, measured from the live layout. */
function measureRails(): Rail[] {
  const rails: Rail[] = [];
  const round = (value: number) => Math.round(value);
  const add = (kind: RailKind, at: number | undefined, end?: boolean) => {
    if (at !== undefined) rails.push({ kind, axis: "x", at: round(at), end });
  };
  // A text rail sits the text's padding before its first glyph.
  const addText = (
    kind: RailKind,
    glyph: number | undefined,
    level?: number
  ) => {
    if (glyph === undefined) return;
    const at = round(glyph - TEXT_PADDING_PX);
    const known = rails.some(
      (rail) => rail.kind === kind && rail.at === at && rail.level === level
    );
    if (!known) {
      rails.push({ kind, axis: "x", at, band: TEXT_PADDING_PX, level });
    }
  };
  const addContentEnd = (at: number | undefined) => {
    if (at === undefined) return;
    rails.push({
      kind: "content",
      axis: "x",
      at: round(at),
      band: TEXT_PADDING_PX,
      end: true,
    });
  };
  const composer = rectOf('[data-testid="app-composer-row"] > div');
  const column = composer?.width
    ? composer
    : (Array.from(document.querySelectorAll("[data-chat-transcript-column]"))
        .map((row) => row.getBoundingClientRect())
        .find((rect) => rect.width > 0) ?? null);
  add("edge", column?.left);
  add("edge", column?.right, true);
  const step = firstInColumn(
    "[data-run-step-id]",
    column
  )?.getBoundingClientRect();
  const bubble = firstInColumn(
    '[data-testid="human-message-bubble"]',
    column
  )?.getBoundingClientRect();
  add("flow", step?.left ?? bubble?.left);
  add("flow", bubble?.right ?? step?.right, true);
  const paragraph = answerElements(".response-text p", column).find(
    (element) => !element.closest("blockquote, ul, ol, [data-alert]")
  );
  if (paragraph) {
    addText("content", textStart(paragraph));
    addContentEnd(textEnd(paragraph));
  } else {
    // No answer yet, as on the new chat page: the composer's text box sits
    // on the content rails too.
    const textbox = rectOf("#onyx-chat-input-textbox");
    if (textbox) {
      rails.push({
        kind: "content",
        axis: "x",
        at: round(textbox.left),
        band: TEXT_PADDING_PX,
      });
      addContentEnd(textbox.right);
    }
  }
  // Level 1: a step's text past its icon, list items and quotes; each
  // nested list adds a level.
  addText(
    "indent",
    textStart(
      firstInColumn("[data-run-step-id] .opal-line-card-title-text", column)
    ),
    1
  );
  addText("indent", textStart(answerElements("blockquote p", column)[0]), 1);
  for (const item of answerElements("li", column)) {
    let level = 0;
    for (
      let list = item.parentElement?.closest("ul, ol");
      list;
      list = list.parentElement?.closest("ul, ol")
    ) {
      level += 1;
    }
    addText("indent", textStart(item), level);
  }
  // The start edge of the steps' icon buttons; text stays short of it.
  add(
    "action",
    firstInColumn(
      "[data-run-step-id] .opal-collapsible-fold",
      column
    )?.getBoundingClientRect().left
  );
  const header = document.querySelector("header")?.getBoundingClientRect();
  if (header) {
    rails.push({ kind: "header", axis: "y", at: round(header.bottom) });
  }
  return rails;
}

interface Measurements {
  rails: Rail[];
  textLines: TextLine[];
  textPads: TextPad[];
  iconBoxes: IconBox[];
}

function GuideOverlay({ enabled }: { enabled: readonly Layer[] }) {
  const t = useTranslations("devMode.guides");
  const [measurements, setMeasurements] = useState<Measurements>({
    rails: [],
    textLines: [],
    textPads: [],
    iconBoxes: [],
  });

  useEffect(() => {
    let last = "";
    function measure() {
      const next = {
        rails: railKinds.some((kind) => enabled.includes(kind))
          ? measureRails().filter((rail) => enabled.includes(rail.kind))
          : [],
        textLines: enabled.includes("textLines") ? measureTextLines() : [],
        textPads: enabled.includes("textPadding") ? measureTextPads() : [],
        iconBoxes: enabled.includes("iconBoxes") ? measureIconBoxes() : [],
      };
      const fingerprint = JSON.stringify(next);
      if (fingerprint !== last) {
        last = fingerprint;
        setMeasurements(next);
      }
    }
    measure();
    const timer = window.setInterval(measure, 100);
    return () => window.clearInterval(timer);
  }, [enabled]);

  const { rails, textLines, textPads, iconBoxes } = measurements;
  const railName = (rail: Rail) =>
    rail.level === undefined
      ? t(rail.kind)
      : t("indentLevel", { level: rail.level });
  if (typeof document === "undefined") return null;
  return createPortal(
    <div
      aria-hidden
      className="fixed inset-0 z-[9998] pointer-events-none"
      data-testid="chat-alignment-guides"
      data-chat-guides
    >
      {iconBoxes.map((icon, index) => (
        <div key={`icon-${index}`}>
          {icon.outer && (
            <div
              data-icon-outer
              className="fixed border border-status-warning-05 opacity-70"
              style={{ ...icon.outer }}
            />
          )}
          {!sameBox(icon.base, icon.content) && (
            <div
              data-icon-base
              className="fixed border border-theme-blue-05 opacity-70"
              style={{ ...icon.base }}
            />
          )}
          <div
            data-icon-content
            className="fixed opacity-30 bg-theme-purple-05"
            style={{ ...icon.content }}
          />
        </div>
      ))}
      {textPads.map((pad, index) => (
        <div
          key={`pad-${index}`}
          data-text-pad={Math.round(pad.width * 2) / 2}
          className={cn("fixed opacity-40", textPadColor(pad.width))}
          style={{
            left: pad.left,
            top: pad.top,
            width: pad.width,
            height: pad.height,
          }}
        />
      ))}
      {textLines.map((line, index) => (
        <div key={`line-${index}`}>
          <div
            data-baseline={Math.round(line.baseline)}
            className="fixed h-px opacity-70 bg-status-info-05"
            style={{
              left: line.left,
              top: line.baseline,
              width: line.width,
            }}
          />
          <div
            className="fixed h-px opacity-50 bg-theme-purple-05"
            style={{
              left: line.left,
              top: line.xHeight,
              width: line.width,
            }}
          />
          <div
            className="fixed h-px opacity-50 bg-status-success-05"
            style={{
              left: line.left,
              top: line.capHeight,
              width: line.width,
            }}
          />
        </div>
      ))}
      {rails.map((rail, index) =>
        rail.axis === "y" ? (
          <div
            key={`${rail.kind}-y-${index}`}
            className="absolute inset-x-0"
            style={{ top: rail.at }}
          >
            <div
              className={cn(
                "absolute inset-x-0 h-px opacity-60",
                RAIL_COLORS[rail.kind]
              )}
            />
            <div
              className={cn(
                "absolute end-2 top-0.5 px-0.5 rounded-04",
                RAIL_COLORS[rail.kind]
              )}
            >
              <Text font="secondary-mono" color="text-light-05">
                {`${railName(rail)} y ${rail.at}`}
              </Text>
            </div>
          </div>
        ) : (
          <div
            key={`${rail.kind}-${index}`}
            className="absolute inset-y-0"
            style={{ left: rail.at }}
          >
            <div
              className={cn(
                "absolute inset-y-0 w-px opacity-60",
                // A rail's line sits inside the box it bounds, so start
                // and end rails read the same gap to the content.
                rail.end ? "right-0" : "left-0",
                RAIL_COLORS[rail.kind]
              )}
            />
            {rail.band !== undefined && (
              <div
                className={cn(
                  "absolute inset-y-0 opacity-20",
                  rail.end ? "right-0" : "left-0",
                  RAIL_COLORS[rail.kind]
                )}
                style={{ width: rail.band }}
              />
            )}
            <div
              className={cn(
                "absolute px-0.5 rounded-04 whitespace-nowrap",
                rail.end && "right-0",
                RAIL_COLORS[rail.kind]
              )}
              style={{ top: 56 + index * 20 }}
            >
              <Text font="secondary-mono" color="text-light-05">
                {`${railName(rail)} ${rail.at}`}
              </Text>
            </div>
          </div>
        )
      )}
    </div>,
    document.body
  );
}

function readLayers(): Layer[] {
  if (typeof window === "undefined") return [];
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    if (value === "1") return [...railKinds];
    const saved: unknown = JSON.parse(value ?? "[]");
    return Array.isArray(saved)
      ? layers.filter((layer) => saved.includes(layer))
      : [];
  } catch {
    return [];
  }
}

export function ChatAlignmentGuides({ slot }: { slot: HTMLDivElement | null }) {
  const t = useTranslations("devMode.guides");
  const [enabled, setEnabled] = useState<Layer[]>(readLayers);
  const allOn = enabled.length === layers.length;

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(enabled));
    } catch {
      // The preview also works when the browser blocks storage.
    }
  }, [enabled]);

  function toggleAll() {
    setEnabled((current) =>
      current.length === layers.length ? [] : [...layers]
    );
  }

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (
        !event.repeat &&
        event.altKey &&
        event.shiftKey &&
        event.code === "KeyG"
      ) {
        event.preventDefault();
        toggleAll();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return (
    <>
      {slot &&
        createPortal(
          <Section width="full" height="fit" gap={0.25} data-chat-guides>
            <Button
              icon={SvgColumn}
              size="sm"
              prominence="tertiary"
              onClick={toggleAll}
            >
              {allOn ? t("allOff") : t("allOn")}
            </Button>
            {layers.map((layer) => {
              const on = enabled.includes(layer);
              return (
                <Button
                  key={layer}
                  size="sm"
                  prominence={on ? "secondary" : "tertiary"}
                  aria-pressed={on}
                  onClick={() =>
                    setEnabled((current) =>
                      current.includes(layer)
                        ? current.filter((entry) => entry !== layer)
                        : [...current, layer]
                    )
                  }
                >
                  {t(layer)}
                </Button>
              );
            })}
          </Section>,
          slot
        )}
      {enabled.length > 0 && <GuideOverlay enabled={enabled} />}
    </>
  );
}
