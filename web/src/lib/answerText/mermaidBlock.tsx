"use client";

import {
  memo,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import {
  Button,
  CodePanel,
  Modal,
  Text,
  useCreateModal,
  useModal,
} from "@opal/components";
import {
  SvgAlertCircle,
  SvgCode,
  SvgDownload,
  SvgEye,
  SvgMaximize2,
  SvgZoomIn,
  SvgZoomOut,
} from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { clickOnKeyDown } from "@opal/utils";
import { TextLoader } from "@opal/loaders";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { downloadFile } from "@/lib/download";
import {
  cachedMermaid,
  MERMAID_FONT_SIZE,
  renderMermaid,
  type MermaidDiagram,
  type MermaidRender,
} from "@/lib/answerText/mermaid";

/** Inline, labels shrink to fit the column down to this size, in pixels. */
const MIN_LABEL_SIZE = 11;
/** A diagram renders once its block is this close to the view. */
const RENDER_MARGIN = "800px 0px";

interface MermaidBlockProps {
  /** The diagram's Mermaid source. */
  source: string;
  /** Its closing fence has not arrived: it shows as code. */
  open: boolean;
  /** The answer still streams in. */
  streaming: boolean;
  /** A file name from the fence, shown in place of the language. */
  fileName?: string;
}

/**
 * A ```` ```mermaid ```` fence: while open, code; once closed, the diagram
 * in the same code panel, with a toggle to its source, copy, and a large
 * view. Source that Mermaid cannot show stays code, with a notice.
 */
export const MermaidBlock = memo(function MermaidBlock({
  source,
  open,
  streaming,
  fileName,
}: MermaidBlockProps) {
  const t = useTranslations("chat.messages.mermaidDiagram");
  const theme = useTheme().resolvedTheme === "dark" ? "dark" : "light";
  // A fence that streamed in as code keeps it until its diagram is ready.
  const [streamed] = useState(open);
  // The last finished render. It stays on screen while a new theme renders.
  const [rendered, setRendered] = useState<MermaidRender | undefined>(() =>
    cachedMermaid(source, theme)
  );
  const [showCode, setShowCode] = useState(false);
  const [element, setElement] = useState<HTMLDivElement | null>(null);
  const [near, setNear] = useState(false);
  const descriptionId = useId();
  const modal = useCreateModal();
  const result = open ? undefined : (cachedMermaid(source, theme) ?? rendered);

  useEffect(() => {
    if (!element) return;
    const observer = new IntersectionObserver(
      ([entry]) => setNear(entry?.isIntersecting ?? false),
      { rootMargin: RENDER_MARGIN }
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);

  useEffect(() => {
    if (open || !near || cachedMermaid(source, theme)) return;
    let live = true;
    void renderMermaid(source, theme).then(
      (next) => {
        if (live) setRendered(next);
      },
      (): void => {
        if (live) setRendered({ ok: false, message: "" });
      }
    );
    return () => {
      live = false;
    };
  }, [open, near, source, theme]);

  const diagram = result?.ok ? result.diagram : undefined;
  const label = diagram?.title ?? t("label");
  const toggleLabel = showCode ? t("showDiagram") : t("showCode");
  const minScale = MIN_LABEL_SIZE / MERMAID_FONT_SIZE;

  return (
    <div ref={setElement} data-chat-find-ignore={open ? undefined : ""}>
      <CodeBlockBody
        code={source}
        language="mermaid"
        fileName={fileName}
        streaming={streaming}
        controls={
          diagram && (
            <>
              <Button
                icon={showCode ? SvgEye : SvgCode}
                size="2xs"
                prominence="tertiary"
                tooltip={toggleLabel}
                aria-label={toggleLabel}
                onClick={() => setShowCode(!showCode)}
              />
              {!showCode && (
                <Button
                  icon={SvgMaximize2}
                  size="2xs"
                  prominence="tertiary"
                  tooltip={t("expandButton.label")}
                  aria-label={t("expandButton.label")}
                  aria-haspopup="dialog"
                  onClick={() => modal.toggle(true)}
                />
              )}
            </>
          )
        }
        notice={
          result?.ok === false && (
            <CodePanel.Content>
              <div role="status">
                <Content
                  icon={SvgAlertCircle}
                  title={t("renderError.title")}
                  description={result.message || undefined}
                  font="secondary-action"
                />
              </div>
            </CodePanel.Content>
          )
        }
        view={
          open || (!result && streamed) ? undefined : !result ? (
            <div
              className="answer-mermaid answer-mermaid-pending"
              style={{
                minHeight: `clamp(5rem, ${source.split("\n").length * 1.5}rem, 20rem)`,
              }}
            >
              <TextLoader font="secondary-body">{t("loading")}</TextLoader>
            </div>
          ) : diagram && !showCode ? (
            <div className="answer-mermaid">
              <div
                className="answer-mermaid-image"
                // Fits the column and at most 32rem of height, but never
                // below the smallest readable label; past that it scrolls.
                style={{
                  width: `max(${diagram.width * minScale}px, min(${diagram.width}px, 100%, ${(32 * diagram.width) / diagram.height}rem))`,
                }}
              >
                <div
                  role="img"
                  aria-label={label}
                  aria-describedby={
                    diagram.description ? descriptionId : undefined
                  }
                >
                  <div dangerouslySetInnerHTML={{ __html: diagram.svg }} />
                  {diagram.description && (
                    <span id={descriptionId} className="sr-only">
                      {diagram.description}
                    </span>
                  )}
                </div>
                {/* A pointer opens the large view from the diagram; the
                    keyboard has the Expand button. */}
                <div
                  role="button"
                  tabIndex={-1}
                  aria-hidden="true"
                  data-testid="mermaid-open"
                  className="answer-mermaid-open"
                  onClick={() => modal.toggle(true)}
                  onKeyDown={clickOnKeyDown(() => modal.toggle(true))}
                />
              </div>
            </div>
          ) : undefined
        }
      />
      {diagram && (
        <modal.Provider>
          <MermaidViewer diagram={diagram} label={label} />
        </modal.Provider>
      )}
    </div>
  );
});

interface View {
  scale: number;
  x: number;
  y: number;
}

const MIN_SCALE = 0.1;
const MAX_SCALE = 8;
/** Fit to view enlarges a small diagram up to this scale. */
const MAX_FIT_SCALE = 2;
const ZOOM_STEP = 1.25;
const FIT_MARGIN = 24;
const PAN_STEP = 48;
/** A wheel zoom ends when no wheel event came for this long, in ms. */
const WHEEL_END_MS = 150;

/** `view` scaled by `factor` about `point`, which stays in place. */
function zoomAt(
  view: View,
  factor: number,
  point: { x: number; y: number }
): View {
  const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, view.scale * factor));
  const applied = scale / view.scale;
  return {
    scale,
    x: point.x - (point.x - view.x) * applied,
    y: point.y - (point.y - view.y) * applied,
  };
}

interface MermaidViewerProps {
  diagram: MermaidDiagram;
  label: string;
}

/**
 * The large view of a diagram: drag or the arrow keys to pan; the wheel, a
 * pinch, the buttons or + / - / 0 to zoom and fit. Gestures move the
 * diagram once per frame, without a React render.
 */
function MermaidViewer({ diagram, label }: MermaidViewerProps) {
  const t = useTranslations("chat.messages.mermaidDiagram.viewer");
  const modal = useModal();
  const descriptionId = useId();
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const view = useRef<View>({ scale: 1, x: 0, y: 0 });
  const frame = useRef(0);
  const wheelEnd = useRef<ReturnType<typeof setTimeout>>(undefined);
  // The last position of each pointer that pans or pinches.
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  // The zoom level that the label and the limit buttons show.
  const [scale, setScale] = useState(1);
  const [announcement, setAnnouncement] = useState("");

  const paint = () => {
    frame.current = 0;
    const { x, y, scale: current } = view.current;
    if (canvas.current)
      canvas.current.style.transform = `translate(${x}px, ${y}px) scale(${current})`;
  };
  const move = (next: View) => {
    view.current = next;
    frame.current ||= requestAnimationFrame(paint);
  };
  const settle = (announce: boolean) => {
    setScale(view.current.scale);
    if (announce)
      setAnnouncement(t("zoomLevel", { scale: view.current.scale }));
  };
  const fit = () => {
    if (!viewport) return;
    const width = viewport.clientWidth;
    const height = viewport.clientHeight;
    const fitted = Math.min(
      MAX_FIT_SCALE,
      Math.max(
        MIN_SCALE,
        Math.min(
          (width - 2 * FIT_MARGIN) / diagram.width,
          (height - 2 * FIT_MARGIN) / diagram.height
        )
      )
    );
    move({
      scale: fitted,
      x: (width - diagram.width * fitted) / 2,
      y: (height - diagram.height * fitted) / 2,
    });
  };
  const zoomBy = (factor: number) => {
    move(
      zoomAt(view.current, factor, {
        x: (viewport?.clientWidth ?? 0) / 2,
        y: (viewport?.clientHeight ?? 0) / 2,
      })
    );
    settle(true);
  };

  // Fit before the first paint, once the viewport has its size.
  useLayoutEffect(() => {
    if (!viewport) return;
    fit();
    cancelAnimationFrame(frame.current);
    paint();
    setScale(view.current.scale);
  }, [viewport]);

  useEffect(() => {
    if (!viewport) return;
    // React's wheel listener is passive, so it cannot keep the page still.
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const box = viewport.getBoundingClientRect();
      // A pinch on a trackpad arrives as a wheel with the Control key.
      const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.002));
      move(
        zoomAt(view.current, factor, {
          x: event.clientX - box.left,
          y: event.clientY - box.top,
        })
      );
      clearTimeout(wheelEnd.current);
      wheelEnd.current = setTimeout(
        () => setScale(view.current.scale),
        WHEEL_END_MS
      );
    };
    viewport.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      viewport.removeEventListener("wheel", onWheel);
      clearTimeout(wheelEnd.current);
      cancelAnimationFrame(frame.current);
    };
  }, [viewport]);

  const endPointer = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!pointers.current.delete(event.pointerId)) return;
    if (pointers.current.size === 0) settle(false);
  };

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content
        width="viewport"
        height="full"
        onKeyDown={(event) => {
          if (event.ctrlKey || event.metaKey || event.altKey) return;
          if (event.key === "+" || event.key === "=") zoomBy(ZOOM_STEP);
          else if (event.key === "-" || event.key === "_")
            zoomBy(1 / ZOOM_STEP);
          else if (event.key === "0") {
            fit();
            settle(true);
          } else return;
          event.preventDefault();
        }}
      >
        <Modal.Header title={label} onClose={() => modal.toggle(false)} />
        <div
          ref={setViewport}
          // A keyboard stop for panning, as `scrollableMarkdown` gives a wide
          // table: a group that the arrow keys move.
          {...{
            role: "group",
            tabIndex: 0,
            "aria-label": t("canvas.label"),
            onKeyDown: (event: React.KeyboardEvent<HTMLDivElement>) => {
              const [dx, dy] =
                {
                  ArrowLeft: [PAN_STEP, 0],
                  ArrowRight: [-PAN_STEP, 0],
                  ArrowUp: [0, PAN_STEP],
                  ArrowDown: [0, -PAN_STEP],
                }[event.key] ?? [];
              if (dx === undefined || dy === undefined) return;
              event.preventDefault();
              move({
                ...view.current,
                x: view.current.x + dx,
                y: view.current.y + dy,
              });
            },
          }}
          data-testid="mermaid-viewer"
          dir="ltr"
          className="answer-mermaid-viewer"
          onPointerDown={(event) => {
            if (event.button !== 0) {
              pointers.current.clear();
              return;
            }
            event.currentTarget.setPointerCapture(event.pointerId);
            pointers.current.set(event.pointerId, {
              x: event.clientX,
              y: event.clientY,
            });
          }}
          onPointerMove={(event) => {
            const previous = pointers.current.get(event.pointerId);
            if (!previous) return;
            const current = { x: event.clientX, y: event.clientY };
            pointers.current.set(event.pointerId, current);
            const other = [...pointers.current].find(
              ([id]) => id !== event.pointerId
            )?.[1];
            if (!other) {
              move({
                ...view.current,
                x: view.current.x + current.x - previous.x,
                y: view.current.y + current.y - previous.y,
              });
              return;
            }
            const box = event.currentTarget.getBoundingClientRect();
            const zoomed = zoomAt(
              view.current,
              Math.hypot(current.x - other.x, current.y - other.y) /
                Math.max(
                  1,
                  Math.hypot(previous.x - other.x, previous.y - other.y)
                ),
              {
                x: (previous.x + other.x) / 2 - box.left,
                y: (previous.y + other.y) / 2 - box.top,
              }
            );
            move({
              ...zoomed,
              x: zoomed.x + (current.x - previous.x) / 2,
              y: zoomed.y + (current.y - previous.y) / 2,
            });
          }}
          onPointerUp={endPointer}
          onPointerCancel={endPointer}
          onLostPointerCapture={endPointer}
        >
          <div
            ref={canvas}
            role="img"
            aria-label={label}
            aria-describedby={diagram.description ? descriptionId : undefined}
            className="answer-mermaid-canvas"
            style={{ width: diagram.width, height: diagram.height }}
            dangerouslySetInnerHTML={{ __html: diagram.svg }}
          />
          {diagram.description && (
            <span id={descriptionId} className="sr-only">
              {diagram.description}
            </span>
          )}
        </div>
        <Modal.Footer>
          <Section flexDirection="row" justifyContent="between" gap={2}>
            <Section flexDirection="row" width="fit" gap={0.5}>
              <Button
                icon={SvgZoomOut}
                size="md"
                prominence="tertiary"
                tooltip={t("zoomOut.tooltip")}
                aria-label={t("zoomOut.label")}
                aria-keyshortcuts="-"
                disabled={scale <= MIN_SCALE}
                onClick={() => zoomBy(1 / ZOOM_STEP)}
              />
              <div
                className="answer-mermaid-zoom"
                data-testid="mermaid-zoom-level"
              >
                <Text font="secondary-mono" color="text-03">
                  {t("zoomLevel", { scale })}
                </Text>
              </div>
              <Button
                icon={SvgZoomIn}
                size="md"
                prominence="tertiary"
                tooltip={t("zoomIn.tooltip")}
                aria-label={t("zoomIn.label")}
                aria-keyshortcuts="+"
                disabled={scale >= MAX_SCALE}
                onClick={() => zoomBy(ZOOM_STEP)}
              />
              <Button
                size="md"
                prominence="tertiary"
                tooltip={t("fit.tooltip")}
                aria-keyshortcuts="0"
                onClick={() => {
                  fit();
                  settle(true);
                }}
              >
                {t("fit.label")}
              </Button>
              <span className="sr-only" aria-live="polite">
                {announcement}
              </span>
            </Section>
            <Button
              icon={SvgDownload}
              size="md"
              prominence="secondary"
              onClick={() =>
                downloadFile("diagram.svg", {
                  content: diagram.svg,
                  mimeType: "image/svg+xml",
                })
              }
            >
              {t("download")}
            </Button>
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
