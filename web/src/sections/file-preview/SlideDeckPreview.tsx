"use client";

import { useCallback, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, SelectCard, Text } from "@opal/components";
import { useElementWidth, useHotkey } from "@opal/hooks";
import { SvgChevronLeft, SvgChevronRight } from "@opal/icons";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { chatFileSlideMediaUrl } from "@/lib/chat/svc";
import {
  PX_PER_PT,
  type DeckSlide,
  type PptxDeck,
  type ShapeElement,
  type SlideElement,
  type SlideParagraph,
  type SlideText,
  type TableElement,
} from "@/lib/filePreview/slides";
import SlideChart from "@/sections/file-preview/SlideChart";
import {
  boxStyle,
  DEFAULT_BACKGROUND,
  DEFAULT_TEXT,
  fontFamily,
  px,
} from "@/sections/file-preview/slideStyle";

const TABLE_BORDER = "#D4D4D8";
const MAIN_SLIDE_MAX_PX = 1100;
const THUMB_PX = 168;

/** The bullet before a paragraph: its character, or its number in a list. */
function bulletLabels(paragraphs: SlideParagraph[]): (string | null)[] {
  const counters = new Map<number, number>();
  return paragraphs.map((p) => {
    if (p.bullet !== "#") {
      counters.delete(p.level);
      return p.bullet;
    }
    const next = (counters.get(p.level) ?? 0) + 1;
    counters.set(p.level, next);
    return `${next}.`;
  });
}

interface SlideTextBlockProps {
  text: SlideText;
  /** In flow, so the text sizes its table cell. */
  flow?: boolean;
}

function SlideTextBlock({ text, flow = false }: SlideTextBlockProps) {
  const [left, top, right, bottom] = text.inset_emu;
  const bullets = bulletLabels(text.paragraphs);
  return (
    <div
      style={{
        position: flow ? "relative" : "absolute",
        inset: flow ? undefined : 0,
        display: "flex",
        flexDirection: "column",
        justifyContent:
          text.anchor === "middle"
            ? "center"
            : text.anchor === "bottom"
              ? "flex-end"
              : "flex-start",
        padding: `${px(top)}px ${px(right)}px ${px(bottom)}px ${px(left)}px`,
        writingMode: text.vertical ? "vertical-rl" : undefined,
        whiteSpace: text.wrap ? "pre-wrap" : "pre",
        overflowWrap: "break-word",
        lineHeight: 1.2,
      }}
    >
      {text.paragraphs.map((p, index) => {
        const bullet = bullets[index];
        const first = p.runs[0];
        const empty = p.runs.length === 0;
        return (
          <p
            key={index}
            style={{
              margin: 0,
              marginTop: index > 0 ? p.space_before_pt * PX_PER_PT : 0,
              textAlign: p.align,
              paddingInlineStart: px(p.indent_emu),
              fontSize: empty ? p.empty_size_pt * PX_PER_PT : undefined,
              minHeight: empty ? p.empty_size_pt * PX_PER_PT * 1.2 : undefined,
            }}
          >
            {bullet && first && (
              <span
                style={{
                  display: "inline-block",
                  minWidth: "1.1em",
                  marginInlineStart: p.indent_emu ? "-1.1em" : undefined,
                  fontSize: first.size_pt * PX_PER_PT,
                  color: p.bullet_color ?? first.color ?? DEFAULT_TEXT,
                  fontFamily: fontFamily(first.font),
                }}
              >
                {bullet}
              </span>
            )}
            {p.runs.map((run, runIndex) => (
              <span
                key={runIndex}
                style={{
                  fontSize: run.size_pt * PX_PER_PT,
                  fontWeight: run.bold ? 700 : 400,
                  fontStyle: run.italic ? "italic" : undefined,
                  textDecoration: run.underline ? "underline" : undefined,
                  color: run.color ?? DEFAULT_TEXT,
                  fontFamily: fontFamily(run.font),
                }}
              >
                {run.text}
              </span>
            ))}
          </p>
        );
      })}
    </div>
  );
}

function borderRadius(shape: ShapeElement): string | number | undefined {
  if (shape.geometry === "ellipse") return "50%";
  if (shape.geometry === "roundRect")
    return Math.min(px(shape.w), px(shape.h)) * 0.1667;
  return undefined;
}

function SlideShape({ shape }: { shape: ShapeElement }) {
  return (
    <div
      style={{
        ...boxStyle(shape),
        background: shape.fill ?? undefined,
        border: shape.line
          ? `${Math.max(px(shape.line_width_emu), 0.75)}px solid ${shape.line}`
          : undefined,
        borderRadius: borderRadius(shape),
        boxSizing: "border-box",
      }}
    >
      {shape.text && <SlideTextBlock text={shape.text} />}
    </div>
  );
}

function SlideTable({ table }: { table: TableElement }) {
  return (
    <div style={boxStyle(table)}>
      <table
        style={{
          width: "100%",
          tableLayout: "fixed",
          borderCollapse: "collapse",
        }}
      >
        <colgroup>
          {table.col_widths.map((width, index) => (
            <col key={index} style={{ width: px(width) }} />
          ))}
        </colgroup>
        <tbody>
          {table.rows.map((row, rowIndex) => (
            <tr
              key={rowIndex}
              style={{ height: px(table.row_heights[rowIndex] ?? 0) }}
            >
              {row.map((cell, cellIndex) =>
                cell.spanned ? null : (
                  <td
                    key={cellIndex}
                    rowSpan={cell.row_span}
                    colSpan={cell.col_span}
                    style={{
                      padding: 0,
                      verticalAlign:
                        cell.text.anchor === "middle"
                          ? "middle"
                          : cell.text.anchor === "bottom"
                            ? "bottom"
                            : "top",
                      background: cell.fill ?? undefined,
                      border: `1px solid ${TABLE_BORDER}`,
                    }}
                  >
                    <SlideTextBlock text={cell.text} flow />
                  </td>
                )
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface SlideElementViewProps {
  element: SlideElement;
  fileId: string;
  accents: string[];
}

function SlideElementView({ element, fileId, accents }: SlideElementViewProps) {
  switch (element.kind) {
    case "shape":
      return <SlideShape shape={element} />;
    case "line": {
      const w = Math.max(px(element.w), 1);
      const h = Math.max(px(element.h), 1);
      const [x1, x2] = element.flip_h ? [w, 0] : [0, w];
      const [y1, y2] = element.flip_v ? [h, 0] : [0, h];
      return (
        <svg
          // At least 1px: an SVG with no width or height does not paint.
          style={{
            ...boxStyle(element),
            width: w,
            height: h,
            overflow: "visible",
          }}
          aria-hidden
        >
          <line
            x1={x1}
            y1={px(element.h) === 0 ? 0 : y1}
            x2={x2}
            y2={px(element.h) === 0 ? 0 : y2}
            stroke={element.color ?? DEFAULT_TEXT}
            strokeWidth={Math.max(px(element.width_emu), 0.75)}
          />
        </svg>
      );
    }
    case "picture":
      return (
        <img
          src={chatFileSlideMediaUrl(fileId, element.media)}
          alt=""
          loading="lazy"
          draggable={false}
          style={{ ...boxStyle(element), objectFit: "fill" }}
        />
      );
    case "table":
      return <SlideTable table={element} />;
    case "chart":
      return <SlideChart chart={element} accents={accents} />;
  }
}

interface SlideCanvasProps {
  deck: PptxDeck;
  slide: DeckSlide;
  fileId: string;
  /** The rendered width in CSS pixels. */
  width: number;
}

/** One slide, drawn at its own size and scaled to `width`. */
function SlideCanvas({ deck, slide, fileId, width }: SlideCanvasProps) {
  const naturalW = px(deck.width_emu);
  const naturalH = px(deck.height_emu);
  const scale = width / naturalW;
  return (
    <div
      style={{
        position: "relative",
        width,
        height: naturalH * scale,
        overflow: "hidden",
        background: slide.background ?? DEFAULT_BACKGROUND,
        color: DEFAULT_TEXT,
      }}
    >
      <div
        style={{
          position: "absolute",
          left: 0,
          top: 0,
          width: naturalW,
          height: naturalH,
          transform: `scale(${scale})`,
          transformOrigin: "0 0",
        }}
      >
        {slide.elements.map((element, index) => (
          <SlideElementView
            key={index}
            element={element}
            fileId={fileId}
            accents={deck.accents}
          />
        ))}
      </div>
    </div>
  );
}

interface SlideDeckPreviewProps {
  deck: PptxDeck;
  fileId: string;
}

/**
 * A deck as slides: the current slide large, a counter with previous and
 * next, and a strip of every slide. The arrow keys page through it while
 * the focus is in it or nowhere.
 */
export default function SlideDeckPreview({
  deck,
  fileId,
}: SlideDeckPreviewProps) {
  const t = useTranslations("library.file.view.slides");
  const [current, setCurrent] = useState(0);
  const [frameRef, frameWidth] = useElementWidth<HTMLDivElement>();
  const thumbRefs = useRef<(HTMLDivElement | null)[]>([]);
  const total = deck.slides.length;
  const slide = deck.slides[current];

  function go(index: number) {
    const next = Math.max(0, Math.min(total - 1, index));
    setCurrent(next);
    thumbRefs.current[next]?.scrollIntoView({
      block: "nearest",
      inline: "nearest",
    });
  }

  const regionRef = useRef<HTMLDivElement>(null);
  const shouldHandle = useCallback(
    ({ target }: KeyboardEvent) =>
      target === document.body ||
      (target instanceof Node && regionRef.current?.contains(target) === true),
    []
  );
  useHotkey("ArrowRight", () => go(current + 1), { shouldHandle });
  useHotkey("ArrowDown", () => go(current + 1), { shouldHandle });
  useHotkey("PageDown", () => go(current + 1), { shouldHandle });
  useHotkey("ArrowLeft", () => go(current - 1), { shouldHandle });
  useHotkey("ArrowUp", () => go(current - 1), { shouldHandle });
  useHotkey("PageUp", () => go(current - 1), { shouldHandle });
  useHotkey("Home", () => go(0), { shouldHandle });
  useHotkey("End", () => go(total - 1), { shouldHandle });

  const mainWidth = Math.min(frameWidth, MAIN_SLIDE_MAX_PX);
  return (
    <div
      ref={regionRef}
      role="region"
      aria-label={t("label")}
      data-testid="library-file-slides"
      className="h-full overflow-y-auto bg-background-neutral-01 px-4 py-6 md:px-8 md:py-10"
    >
      <Section height="auto" alignItems="center" gap={4}>
        <div ref={frameRef} className="w-full max-w-[68.75rem]">
          {slide && mainWidth > 0 && (
            <div
              data-testid="library-slide-main"
              className="mx-auto overflow-hidden rounded-12 shadow-02"
              style={{ width: mainWidth }}
            >
              <SlideCanvas
                deck={deck}
                slide={slide}
                fileId={fileId}
                width={mainWidth}
              />
            </div>
          )}
        </div>
        <Section flexDirection="row" height="auto" width="auto" gap={2}>
          <Button
            size="sm"
            prominence="tertiary"
            icon={SvgChevronLeft}
            aria-label={t("previous")}
            tooltip={t("previous")}
            disabled={current === 0}
            onClick={() => go(current - 1)}
          />
          <Text
            font="main-ui-body"
            color="text-03"
            data-testid="library-slide-counter"
          >
            {t("counter", { current: current + 1, total })}
          </Text>
          <Button
            size="sm"
            prominence="tertiary"
            icon={SvgChevronRight}
            aria-label={t("next")}
            tooltip={t("next")}
            disabled={current >= total - 1}
            onClick={() => go(current + 1)}
          />
        </Section>
        <div
          role="list"
          aria-label={t("filmstrip")}
          className="w-full max-w-[68.75rem] overflow-x-auto pb-2"
        >
          <Section
            flexDirection="row"
            justifyContent="start"
            height="auto"
            width="auto"
            gap={3}
            className="mx-auto"
          >
            {deck.slides.map((each, index) => (
              <div
                key={each.number}
                role="listitem"
                ref={(el) => {
                  thumbRefs.current[index] = el;
                }}
                className={cn(
                  "shrink-0 rounded-08",
                  index === current &&
                    "outline outline-2 outline-offset-1 outline-action-selection-05"
                )}
              >
                <SelectCard
                  role="button"
                  aria-label={t("thumbnail", { number: index + 1 })}
                  aria-current={index === current ? "true" : undefined}
                  data-testid="library-slide-thumb"
                  state={index === current ? "selected" : "empty"}
                  border="solid"
                  padding={0}
                  rounding={2}
                  onClick={() => go(index)}
                >
                  <SlideCanvas
                    deck={deck}
                    slide={each}
                    fileId={fileId}
                    width={THUMB_PX}
                  />
                </SelectCard>
              </div>
            ))}
          </Section>
        </div>
      </Section>
    </div>
  );
}
