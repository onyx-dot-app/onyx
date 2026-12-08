"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Modal, Text, useModal } from "@opal/components";
import { SvgDownload, SvgZoomIn, SvgZoomOut } from "@opal/icons";
import { Section } from "@opal/layouts";
import { downloadFile } from "@/lib/download";
import type { MermaidDiagram } from "@/lib/answerText/mermaid";

interface MermaidImageProps {
  diagram: MermaidDiagram;
  label: string;
  ref?: React.Ref<HTMLDivElement>;
  className?: string;
  style?: React.CSSProperties;
}

/** A diagram's SVG as one image, with its label and `accDescr`. */
export function MermaidImage({
  diagram,
  label,
  ref,
  className,
  style,
}: MermaidImageProps) {
  const descriptionId = useId();
  return (
    <div
      ref={ref}
      role="img"
      aria-label={label}
      aria-describedby={diagram.description ? descriptionId : undefined}
      className={className}
      style={style}
    >
      <div
        className="answer-mermaid-svg"
        dangerouslySetInnerHTML={{ __html: diagram.svg }}
      />
      {diagram.description && (
        <span id={descriptionId} className="sr-only">
          {diagram.description}
        </span>
      )}
    </div>
  );
}

interface View {
  scale: number;
  x: number;
  y: number;
}

interface Size {
  width: number;
  height: number;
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

/**
 * The view that fits `diagram` in `box`, centred: as large as fits, up to
 * `MAX_FIT_SCALE`, and never smaller than the diagram showed inline
 * (`inlineScale`), so the large view never shrinks it.
 */
export function fitView(box: Size, diagram: Size, inlineScale: number): View {
  const fits = Math.min(
    (box.width - 2 * FIT_MARGIN) / diagram.width,
    (box.height - 2 * FIT_MARGIN) / diagram.height
  );
  const scale = Math.min(
    MAX_SCALE,
    Math.max(MIN_SCALE, inlineScale, Math.min(fits, MAX_FIT_SCALE))
  );
  return {
    scale,
    x: (box.width - diagram.width * scale) / 2,
    y: (box.height - diagram.height * scale) / 2,
  };
}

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
  /** The diagram's scale inline, which the view starts no smaller than. */
  inlineScale: number;
}

/**
 * The large view of a diagram, opened through its `useCreateModal`
 * provider: drag or the arrow keys to pan; the wheel, a pinch, the buttons
 * or + / - / 0 to zoom and fit. Gestures move the diagram once per frame,
 * without a React render.
 */
export function MermaidViewer({
  diagram,
  label,
  inlineScale,
}: MermaidViewerProps) {
  const t = useTranslations("chat.messages.mermaidDiagram.viewer");
  const modal = useModal();
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const view = useRef<View>({ scale: 1, x: 0, y: 0 });
  const frame = useRef(0);
  // The user moved the view: a resize no longer fits it again.
  const moved = useRef(false);
  // The smallest scale a fit uses: the inline size until the user asks to
  // fit, then none, so Fit to view always shows the whole diagram.
  const fitFloor = useRef(0);
  const wheelEnd = useRef<ReturnType<typeof setTimeout>>(undefined);
  // The last position of each pointer that pans or pinches.
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  // The zoom level that the label and the limit buttons show.
  const [scale, setScale] = useState(1);
  const [announcement, setAnnouncement] = useState("");

  const paint = () => {
    cancelAnimationFrame(frame.current);
    frame.current = 0;
    const { x, y, scale: current } = view.current;
    if (canvas.current)
      canvas.current.style.transform = `translate(${x}px, ${y}px) scale(${current})`;
  };
  const move = (next: View) => {
    moved.current = true;
    view.current = next;
    frame.current ||= requestAnimationFrame(paint);
  };
  const fit = () => {
    if (!viewport) return;
    moved.current = false;
    view.current = fitView(
      { width: viewport.clientWidth, height: viewport.clientHeight },
      diagram,
      fitFloor.current
    );
    paint();
    setScale(view.current.scale);
  };
  const announce = () => {
    setScale(view.current.scale);
    setAnnouncement(t("zoomLevel", { scale: view.current.scale }));
  };
  const fitToView = () => {
    fitFloor.current = 0;
    fit();
    announce();
  };
  const zoomBy = (factor: number) => {
    move(
      zoomAt(view.current, factor, {
        x: (viewport?.clientWidth ?? 0) / 2,
        y: (viewport?.clientHeight ?? 0) / 2,
      })
    );
    announce();
  };

  // Fit before the first paint, and again while the card settles into its
  // size, until the user moves the view.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- fits the diagram before the first paint and observes the viewport size with ResizeObserver
  useLayoutEffect(() => {
    if (!viewport) return;
    fitFloor.current = inlineScale;
    fit();
    const observer = new ResizeObserver(() => {
      if (!moved.current) fit();
    });
    observer.observe(viewport);
    return () => observer.disconnect();
  }, [viewport]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- non-passive wheel listener on the viewport for zoom, with its timer and animation frame cleanup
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
    if (pointers.current.size === 0) setScale(view.current.scale);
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
          else if (event.key === "0") fitToView();
          else return;
          event.preventDefault();
        }}
      >
        <Modal.Header title={label} onClose={() => modal.toggle(false)} />
        {/* oxlint-disable jsx-a11y/no-noninteractive-tabindex, jsx-a11y/no-noninteractive-element-interactions -- the pan area is a keyboard stop so the arrow keys can move the diagram; no interactive role describes a pannable canvas */}
        <div
          ref={setViewport}
          role="group"
          tabIndex={0}
          aria-label={t("canvas.label")}
          onKeyDown={(event) => {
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
          {/* oxlint-enable jsx-a11y/no-noninteractive-tabindex, jsx-a11y/no-noninteractive-element-interactions */}
          <MermaidImage
            ref={canvas}
            diagram={diagram}
            label={label}
            className="answer-mermaid-canvas"
            style={{ width: diagram.width, height: diagram.height }}
          />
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
                onClick={fitToView}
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
